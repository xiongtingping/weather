#!/usr/bin/env python3
"""Build & Auto-Sync Strictly Post-Cutoff (`> pool_train_cutoff`) Real Multi-Level L2 Blind Panel.

Eliminates Stage-A / Stage-B in-sample pool overlap (`pool_train_cutoff = 2026-12-16`) by
constructing `/Users/xiong/weather_hot/cache/live_regime_l2_post_cutoff_oos_current.pkl` strictly
from settled station-days with `event_date > max(physics_train_cutoff, pool_train_cutoff)`:
  1) Real 5-minute official Polymarket CLOB WS multi-level L2 snapshots from
     `/Users/xiong/weather_hot/l2_archive/official_l2_frames_*.sqlite` sampled at the canonical
     3 intra-hour sub-windows (`sub=0` `:03`, `sub=1` `:25`, `sub=2` `:45` for `H in 8..22`),
     with strict causal pre-entry `ask_drop_60m` (`[obs_ts - 4500s, obs_ts - 300s]`) and
     Charter-276 quantization-safe METAR bounds (`valid_utc <= obs_ts - 60s`).
  2) Fast 2-phase covering-index (`basket_probability_envelope_asof_idx`) + unique-`rowid` fetch
     of ONLY the live-committed `stage='P1'` & bound `stage='P0'` envelopes needed at each
     checkpoint (`p1_decision_ts <= obs_ts` AND `p0_decision_ts <= obs_ts` AND `evidence_hour == ev_h`),
     with `@ref/<sha256>` lineage rehydration via `materialization.rehydrate_lineage_documents`.
  3) Formal closed-day settlement truth labels from `basket_station_day_settlement_label`.

100% READ-ONLY (`?mode=ro` + `PRAGMA query_only=ON`). Never modifies SSOT or live trading configs.
"""
from __future__ import annotations

import os
for _ek in ("OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_ek, "1")

import argparse
import bisect
from collections import defaultdict
from datetime import datetime, timezone
import gc
import json
import math
from pathlib import Path
import pickle
import sqlite3
import sys
import time
from typing import Any, Mapping
import zlib
from zoneinfo import ZoneInfo

import numpy as np

ROOT = Path("/Users/xiong/weather_ssd")
HOT = Path("/Users/xiong/weather_hot")
CACHE_DIR = HOT / "cache"
L2_ARCHIVE_DIR = HOT / "l2_archive"
SSOT_DB = HOT / "bayes_basket_target_ssot.db"
MOS_PROD_PATH = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
OUT_PANEL_PKL = CACHE_DIR / "live_regime_l2_post_cutoff_oos_current.pkl"
OUT_MANIFEST_JSON = CACHE_DIR / "live_regime_l2_post_cutoff_oos_current.json"
FULL_DAY_MIN_STATIONS = 40

for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from bayes_basket_target.delta_v2_settlement_label import _winning_bucket  # noqa: E402
from bayes_basket_target.mos_native_shape import p0_unmasked_mean_c  # noqa: E402
from bayes_basket_target.station_archetypes import F_UNIT_STATIONS  # noqa: E402
import build_live_regime_l2_v29_panel as b29  # noqa: E402
import replay_live_regime_clob as rlc  # noqa: E402


def _extract_ref_sha(val: Any) -> str | None:
    if isinstance(val, str) and val.startswith("@ref/") and len(val) == 69:
        return val[5:]
    return None


def _batch_fetch_lineage_docs(con: sqlite3.Connection, shas: set[str]) -> dict[str, str]:
    """Batch-fetch ONLY the deduplicated `@ref/<sha256>` documents actually needed (cuts 60 GB SSOT I/O >10x)."""
    if not shas:
        return {}
    out: dict[str, str] = {}
    sorted_shas = sorted(shas)
    for i in range(0, len(sorted_shas), 250):
        chunk = sorted_shas[i : i + 250]
        ph = ",".join("?" for _ in chunk)
        for sha, doc in con.execute(
            f"SELECT document_sha256, document FROM basket_probability_lineage_document WHERE document_sha256 IN ({ph})",
            chunk,
        ):
            if doc is not None:
                out[str(sha)] = doc.decode("utf-8") if isinstance(doc, (bytes, bytearray)) else str(doc)
    return out


def _ro_conn(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30.0)
    con.execute("PRAGMA query_only=ON")
    return con


def _parse_iso_ts(val: str) -> float:
    s = str(val).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return float(dt.timestamp())


def resolve_active_train_cutoffs(mos_prod_path: Path = MOS_PROD_PATH) -> dict[str, str]:
    """Read `physics_train_cutoff` and `pool_train_cutoff` from the active production SEB artifact."""
    mp = json.loads(mos_prod_path.read_text(encoding="utf-8"))
    art_path = (ROOT / str(mp["seb_artifact_path"])).resolve()
    art_doc = json.loads(art_path.read_text(encoding="utf-8"))
    phys_c = str(art_doc.get("physics_train_cutoff") or "2026-10-08").strip()
    pool_c = str(art_doc.get("pool_train_cutoff") or "2026-12-16").strip()
    eff_c = max(phys_c, pool_c)
    return {
        "posterior_version": str(mp.get("posterior_version") or art_doc.get("posterior_version") or ""),
        "artifact_sha256": str(mp.get("seb_artifact_content_sha256") or art_doc.get("content_sha256") or ""),
        "artifact_path": str(art_path),
        "physics_train_cutoff": phys_c,
        "pool_train_cutoff": pool_c,
        "effective_blind_cutoff": eff_c,
    }


def query_settled_post_cutoff_scopes(
    *,
    effective_cutoff: str,
    ssot_db_path: Path = SSOT_DB,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Return all `(station_id, event_date)` with `event_date > effective_cutoff` and formal settled truth."""
    if not ssot_db_path.is_file():
        return {}
    con = _ro_conn(ssot_db_path)
    out: dict[tuple[str, str], dict[str, Any]] = {}
    try:
        for st_r, d_r, rev_no, sbkt, stmax in con.execute(
            """
            SELECT station_id, event_date, truth_revision_no, settled_bucket, settled_tmax_c
            FROM basket_station_day_settlement_label
            WHERE event_date > ? AND settled_tmax_c IS NOT NULL
            ORDER BY station_id ASC, event_date ASC, truth_revision_no ASC
            """,
            (str(effective_cutoff),),
        ):
            st_u = str(st_r).strip().upper()
            d_s = str(d_r).strip()
            if not st_u or st_u in rlc.RETIRED_STATIONS:
                continue
            out[(st_u, d_s)] = {
                "truth_revision_no": int(rev_no or 0),
                "settled_bucket": str(sbkt or "").strip(),
                "settled_tmax_c": float(stmax),
            }
    finally:
        con.close()
    return out


def _decompress_l2_archive_rows(blob: bytes) -> list[dict[str, Any]]:
    raw = json.loads(zlib.decompress(blob))
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping) or item.get("b") is None:
            continue
        out.append(
            {
                "bucket": str(item["b"]),
                "price_tick_size": float(item.get("t") or 0.01),
                "ask_levels": [{"price": float(px), "shares": float(sh)} for px, sh in (item.get("a") or ())],
                "bid_levels": [{"price": float(px), "shares": float(sh)} for px, sh in (item.get("d") or ())],
            }
        )
    return out


def _asof_sql(con: sqlite3.Connection, stage: str) -> str:
    has_idx = any(
        str(r[1]) == "basket_probability_envelope_asof_idx"
        for r in con.execute("PRAGMA index_list(basket_probability_envelope)").fetchall()
    )
    hint = " INDEXED BY basket_probability_envelope_asof_idx" if has_idx else ""
    return (
        f"SELECT rowid, decision_at_utc FROM basket_probability_envelope{hint} "
        f"WHERE station_id = ? AND event_date = ? AND state = 'COMMITTED' AND +stage = '{stage}' "
        "ORDER BY decision_at_utc ASC"
    )


def build_post_cutoff_l2_panel(
    *,
    mos_prod_path: Path = MOS_PROD_PATH,
    ssot_db_path: Path = SSOT_DB,
    l2_archive_dir: Path = L2_ARCHIVE_DIR,
    out_pkl: Path = OUT_PANEL_PKL,
    out_manifest: Path = OUT_MANIFEST_JSON,
) -> dict[str, Any]:
    t0 = time.time()
    cut_info = resolve_active_train_cutoffs(mos_prod_path)
    eff_cut = cut_info["effective_blind_cutoff"]
    settled_scopes = query_settled_post_cutoff_scopes(effective_cutoff=eff_cut, ssot_db_path=ssot_db_path)
    if not settled_scopes:
        raise RuntimeError(f"no_settled_post_cutoff_scopes_after:{eff_cut}")

    meta_all = json.loads(rlc.META_PATH.read_text(encoding="utf-8"))["stations"]
    settled_days = sorted({d for (_st, d) in settled_scopes})
    min_d, max_d = settled_days[0], settled_days[-1]
    zi_cache: dict[str, ZoneInfo] = {}

    def _get_tz(st_u: str) -> ZoneInfo:
        tz_s = str((meta_all.get(st_u) or {}).get("settlement_timezone") or "UTC")
        if tz_s not in zi_cache:
            zi_cache[tz_s] = ZoneInfo(tz_s)
        return zi_cache[tz_s]

    # 1. FIRST scan official 5m L2 archive DBs to discover exact `(st, day, H, sub)` checkpoints & `obs_ts`!
    archive_dbs = sorted(l2_archive_dir.glob("official_l2_frames_*.sqlite"))
    best_l2: dict[tuple[str, str, int, int], tuple[float, float, str, int, bytes]] = {}
    for db_p in archive_dbs:
        con_l = _ro_conn(db_p)
        try:
            for st_r, d_r, lh_r, lm_r, obs_u, b_zlib in con_l.execute(
                """
                SELECT station_id, event_date, local_hour, local_minute, observed_at_utc, buckets_zlib
                FROM official_l2_scope_frames
                WHERE event_date >= ? AND event_date <= ?
                  AND local_hour >= 7 AND local_hour <= 22
                  AND buckets_zlib IS NOT NULL
                """,
                (min_d, max_d),
            ):
                st_u = str(st_r).upper()
                d_s = str(d_r)
                if (st_u, d_s) not in settled_scopes:
                    continue
                obs_ts = _parse_iso_ts(str(obs_u))
                dt_loc = datetime.fromtimestamp(obs_ts, tz=timezone.utc).astimezone(_get_tz(st_u))
                if dt_loc.strftime("%Y-%m-%d") != d_s:
                    continue
                H = int(dt_loc.hour)
                m = int(dt_loc.minute)
                if not (7 <= H <= 22):
                    continue
                sub = 0 if m <= 10 else (1 if m <= 35 else 2)
                tgt = 3 if sub == 0 else (25 if sub == 1 else 45)
                score = abs((float(m) + float(dt_loc.second) / 60.0) - float(tgt))
                k_ck = (st_u, d_s, H, sub)
                prev = best_l2.get(k_ck)
                if prev is None or score < prev[0]:
                    best_l2[k_ck] = (score, obs_ts, str(obs_u), m, bytes(b_zlib))
        finally:
            con_l.close()

    active_sds = sorted({(st_u, d_s) for (st_u, d_s, H, _sub) in best_l2 if H >= 8})
    if not active_sds:
        raise RuntimeError(f"no_l2_archive_frames_for_settled_post_cutoff_after:{eff_cut}")
    print(
        f"[POST-OOS 1/4] Scanned L2 archive: {len(best_l2)} checkpoints across {len(active_sds)} settled station-days ({time.time()-t0:.1f}s)",
        flush=True,
    )

    # 2. Fast 2-phase covering-index lookup on hot SSOT (`basket_probability_envelope`):
    #    Phase 2a: Index-only scan of `(rowid, decision_at_utc)` per `(st, day)` -> pick ONLY the
    #              newest P1 rowid `<= obs_ts` per `(st, day, H, sub)` (skips ~95% of redundant 35s rows!).
    #    Phase 2b: Sequential `rowid IN (...)` fetch + deduplicated batch fetch of ONLY `mos_bayes_update_json`
    #              `@ref/<sha>` blobs and referenced `p0_root_checkpoint_id`s!
    con_s = _ro_conn(ssot_db_path)
    p1_sql = _asof_sql(con_s, "P1")
    p0_sql = _asof_sql(con_s, "P0")

    ck_by_sd: dict[tuple[str, str], list[tuple[int, int, float]]] = defaultdict(list)
    for (st_u, d_s, H, sub), (_sc, obs_ts, _obs_u, _loc_m, _bz) in best_l2.items():
        if H >= 8:
            ck_by_sd[(st_u, d_s)].append((H, sub, obs_ts))

    needed_p1_rids: set[int] = set()
    needed_p0_rids: set[int] = set()
    ck_cand_p1_rids: dict[tuple[str, str, int, int], list[int]] = {}
    sd_p0_timeline_rids: dict[tuple[str, str], list[tuple[float, int]]] = {}

    try:
        for st_u, d_s in active_sds:
            p1_idx = [(int(rid), _parse_iso_ts(str(du))) for rid, du in con_s.execute(p1_sql, (st_u, d_s))]
            p0_idx = [(int(rid), _parse_iso_ts(str(du))) for rid, du in con_s.execute(p0_sql, (st_u, d_s))]
            if p0_idx:
                sd_p0_timeline_rids[(st_u, d_s)] = [(ts, rid) for rid, ts in p0_idx]
                needed_p0_rids.add(p0_idx[0][0])
            if not p1_idx:
                continue
            p1_ts_arr = [x[1] for x in p1_idx]
            for H, sub, obs_ts in ck_by_sd[(st_u, d_s)]:
                hi = bisect.bisect_right(p1_ts_arr, obs_ts + 1e-6)
                if hi <= 0:
                    continue
                rid_top = p1_idx[hi - 1][0]
                needed_p1_rids.add(rid_top)
                ck_cand_p1_rids[(st_u, d_s, H, sub)] = [rid_top]

        print(
            f"[POST-OOS 2a/4] Covering-index selected {len(needed_p1_rids)} unique P1 rowids ({time.time()-t0:.1f}s)",
            flush=True,
        )

        # Phase 2b: Fetch ONLY unique needed P1 rowids sequentially; defer @ref/ fetch to one deduplicated batch!
        staged_p1: dict[int, dict[str, Any]] = {}
        needed_p0_ckpts: set[str] = set()
        needed_ref_shas: set[str] = set()
        sorted_p1_rids = sorted(needed_p1_rids)
        for i in range(0, len(sorted_p1_rids), 250):
            chunk = sorted_p1_rids[i : i + 250]
            ph = ",".join("?" for _ in chunk)
            for rid, st_r, d_r, tz_r, dec_u, pver_r, b_json, pr_json, lin_json in con_s.execute(
                f"SELECT rowid, station_id, event_date, settlement_timezone, decision_at_utc, posterior_version, "
                f"bucket_ordinals_json, probabilities_json, lineage_json "
                f"FROM basket_probability_envelope WHERE rowid IN ({ph})",
                chunk,
            ):
                pver_s = str(pver_r or "")
                if not (pver_s.startswith("p0_seb_bayes_") or pver_s == "p0_mos_bayes_v10"):
                    continue
                try:
                    ordered = [str(b) for b in json.loads(b_json)]
                    p1_probs = {str(k): float(v) for k, v in json.loads(pr_json).items()}
                    lin_raw = json.loads(lin_json) if lin_json else {}
                except Exception:
                    continue
                if not ordered or not isinstance(lin_raw, Mapping):
                    continue
                mbu_ref = _extract_ref_sha(lin_raw.get("mos_bayes_update_json"))
                if mbu_ref is not None:
                    needed_ref_shas.add(mbu_ref)
                p0_root_id = str(lin_raw.get("p0_root_checkpoint_id") or "")
                if p0_root_id:
                    needed_p0_ckpts.add(p0_root_id)
                staged_p1[int(rid)] = {
                    "station_id": str(st_r).upper(),
                    "event_date": str(d_r),
                    "tz": str(tz_r or "UTC"),
                    "decision_at_utc": str(dec_u),
                    "decision_ts": _parse_iso_ts(str(dec_u)),
                    "ordered": ordered,
                    "p1_probs": p1_probs,
                    "lin_raw": lin_raw,
                    "mbu_ref": mbu_ref,
                    "p0_root_id": p0_root_id,
                }

        # Fetch ONLY referenced P0 roots (by checkpoint_id) + earliest morning P0 rowids
        staged_p0: list[tuple[int, str, str, str, str, str, Mapping[str, Any]]] = []
        seen_p0_rids: set[int] = set()
        sorted_ckpts = sorted(needed_p0_ckpts)
        for i in range(0, len(sorted_ckpts), 250):
            chunk = sorted_ckpts[i : i + 250]
            ph = ",".join("?" for _ in chunk)
            for row in con_s.execute(
                f"SELECT rowid, checkpoint_id, settlement_timezone, decision_at_utc, "
                f"bucket_ordinals_json, probabilities_json, lineage_json "
                f"FROM basket_probability_envelope WHERE checkpoint_id IN ({ph}) AND +state = 'COMMITTED'",
                chunk,
            ):
                rid_v = int(row[0])
                if rid_v in seen_p0_rids:
                    continue
                seen_p0_rids.add(rid_v)
                try:
                    lin_raw = json.loads(row[6]) if row[6] else {}
                except Exception:
                    continue
                for rk in ("bucket_intervals_c_json", "p0_ngr_json"):
                    sha_r = _extract_ref_sha(lin_raw.get(rk))
                    if sha_r is not None:
                        needed_ref_shas.add(sha_r)
                staged_p0.append((rid_v, str(row[1]), str(row[2]), str(row[3]), str(row[4]), str(row[5]), lin_raw))

        rem_p0_rids = sorted(needed_p0_rids - seen_p0_rids)
        for i in range(0, len(rem_p0_rids), 250):
            chunk = rem_p0_rids[i : i + 250]
            ph = ",".join("?" for _ in chunk)
            for row in con_s.execute(
                f"SELECT rowid, checkpoint_id, settlement_timezone, decision_at_utc, "
                f"bucket_ordinals_json, probabilities_json, lineage_json "
                f"FROM basket_probability_envelope WHERE rowid IN ({ph})",
                chunk,
            ):
                rid_v = int(row[0])
                if rid_v in seen_p0_rids:
                    continue
                seen_p0_rids.add(rid_v)
                try:
                    lin_raw = json.loads(row[6]) if row[6] else {}
                except Exception:
                    continue
                for rk in ("bucket_intervals_c_json", "p0_ngr_json"):
                    sha_r = _extract_ref_sha(lin_raw.get(rk))
                    if sha_r is not None:
                        needed_ref_shas.add(sha_r)
                staged_p0.append((rid_v, str(row[1]), str(row[2]), str(row[3]), str(row[4]), str(row[5]), lin_raw))

        ref_docs = _batch_fetch_lineage_docs(con_s, needed_ref_shas)
        print(
            f"[POST-OOS 2b/4] Fetched {len(staged_p1)} P1 rows, {len(staged_p0)} P0 roots, {len(ref_docs)} dedup @ref docs ({time.time()-t0:.1f}s)",
            flush=True,
        )

        raw_p1_by_rid: dict[int, dict[str, Any]] = {}
        for rid, st_item in staged_p1.items():
            lin_raw = st_item["lin_raw"]
            mbu_raw = ref_docs.get(st_item["mbu_ref"]) if st_item["mbu_ref"] else lin_raw.get("mos_bayes_update_json")
            try:
                mbu = json.loads(mbu_raw) if isinstance(mbu_raw, str) else (mbu_raw or {})
            except Exception:
                continue
            seb = mbu.get("seb_bayes_p1") or {}
            if not isinstance(seb, Mapping) or not seb:
                continue
            p0_root_id = st_item["p0_root_id"] or str(mbu.get("root_checkpoint_id") or "")
            raw_p1_by_rid[rid] = {
                "station_id": st_item["station_id"],
                "event_date": st_item["event_date"],
                "tz": st_item["tz"],
                "decision_at_utc": st_item["decision_at_utc"],
                "decision_ts": st_item["decision_ts"],
                "ordered": st_item["ordered"],
                "p1_probs": st_item["p1_probs"],
                "lin": lin_raw,
                "mbu": mbu,
                "seb": seb,
                "p0_root_id": p0_root_id,
            }
        del staged_p1

        p0_by_ckpt: dict[str, dict[str, Any]] = {}
        p0_by_rid: dict[int, dict[str, Any]] = {}
        for rid_v, ckpt_id, tz_r, dec_u, b_json, pr_json, lin_raw in staged_p0:
            try:
                ordered = [str(b) for b in json.loads(b_json)]
                probs_map = {str(k): float(v) for k, v in json.loads(pr_json).items()}
                iv_src = lin_raw.get("bucket_intervals_c_json")
                iv_sha = _extract_ref_sha(iv_src)
                if iv_sha is not None:
                    iv_src = ref_docs.get(iv_sha)
                iv_map = json.loads(iv_src) if isinstance(iv_src, str) else (iv_src or {})
                ngr_src = lin_raw.get("p0_ngr_json")
                ngr_sha = _extract_ref_sha(ngr_src)
                if ngr_sha is not None:
                    ngr_src = ref_docs.get(ngr_sha)
                p0_ngr = json.loads(ngr_src) if isinstance(ngr_src, str) else (ngr_src or {})
                dec_ts = _parse_iso_ts(dec_u)
            except Exception:
                continue
            if not ordered or not iv_map:
                continue
            ivs = [
                (
                    None if iv_map[b][0] is None else float(iv_map[b][0]),
                    None if iv_map[b][1] is None else float(iv_map[b][1]),
                )
                for b in ordered
                if b in iv_map
            ]
            if len(ivs) != len(ordered):
                continue
            mu_c = p0_ngr.get("mu_c")
            if mu_c is None or not math.isfinite(float(mu_c)):
                mu_c = p0_unmasked_mean_c(
                    {
                        "ordered_buckets": ordered,
                        "bucket_intervals_c": dict(zip(ordered, ivs)),
                        "probabilities": probs_map,
                    }
                )
            parsed = {
                "rowid": rid_v,
                "checkpoint_id": ckpt_id,
                "decision_ts": dec_ts,
                "decision_at_utc": dec_u,
                "ordered": ordered,
                "intervals": ivs,
                "p0_probs": probs_map,
                "p0_mu_c": float(mu_c),
                "tz": tz_r or "UTC",
            }
            p0_by_ckpt[ckpt_id] = parsed
            p0_by_rid[rid_v] = parsed
        del staged_p0, ref_docs
    finally:
        con_s.close()

    # Build normalized replay frame dicts for fetched P1 rowids + `sd_meta`
    # Charter 255 guard: homogeneously rescore historical cross-version envelopes through the active production
    # artifact (`Stage-A + Stage-B`) via `incremental_closed_days` strict-as-of rows + causal OU2D Kalman,
    # while attaching `infer_kw_base` and recording `historical_served_seb_version` for audit.
    from bayes_basket_target import incremental_closed_days as icd_mod  # noqa: PLC0415
    from bayes_basket_target import p2_intraday_kalman as p2_kf_mod  # noqa: PLC0415
    from bayes_basket_target import seb_bayes_p1 as seb_p1_mod  # noqa: PLC0415
    from bayes_basket_target import stage_b_runtime as sb_rt_mod  # noqa: PLC0415
    from bayes_basket_target.metar_trajectory import hard_bound_excluded_buckets as hb_excl_mod  # noqa: PLC0415

    active_base_art = json.loads(Path(cut_info["artifact_path"]).read_text(encoding="utf-8"))
    active_art, active_sb_meta = sb_rt_mod.maybe_overlay_active_stage_b(active_base_art)
    active_art_ver = str(active_art.get("posterior_version") or active_art.get("artifact_version") or "")
    active_feat_prof = str(active_art.get("feature_profile") or "")

    inc_sync = icd_mod.sync_incremental_closed_day_rows(force_rebuild=False)
    inc_lookup: dict[tuple[str, str, int], dict[str, Any]] = {}
    for r_inc in inc_sync.get("rows") or ():
        k_inc = (str(r_inc["st"]).upper(), str(r_inc["day"]), int(r_inc["H"]))
        if k_inc not in inc_lookup:
            inc_lookup[k_inc] = r_inc

    inc_kf_by_mode: dict[str, dict[tuple[str, str, int], tuple[float, float, float]]] = {}
    if inc_lookup:
        inc_keys = sorted(inc_lookup.keys())
        packed_inc = p2_kf_mod.pack_causal_trajectories(
            np.array([k[0] for k in inc_keys], dtype=object),
            np.array([k[1] for k in inc_keys], dtype=object),
            np.array([int(k[2]) for k in inc_keys], dtype=np.int32),
            np.array([float(inc_lookup[k]["state"]["eff_local_hour"]) for k in inc_keys], dtype=np.float64),
            np.array([float(inc_lookup[k]["state"]["t_obs_c"]) for k in inc_keys], dtype=np.float64),
            np.array(
                [float(inc_lookup[k]["state"]["t_obs_c"]) - float(inc_lookup[k]["state"]["t_dev_c"]) for k in inc_keys],
                dtype=np.float64,
            ),
        )
        for m_nm in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            if seb_p1_mod.resolve_mode_stage_a_physics_schema(active_art, m_nm) != seb_p1_mod.STAGE_A_PHYSICS_SCHEMA_V34:
                continue
            p2_p = active_art["modes"][m_nm]["v34_0_p2_kalman_params"]
            kf_i = p2_kf_mod.run_causal_ou2d_kalman(
                packed_inc,
                float(p2_p["lam"]),
                float(p2_p["kap"]),
                float(p2_p["s_bet"]),
                float(p2_p["r_obs"]),
                prior_nis_df=float(p2_p.get("prior_nis_df", 2.0)),
            )
            inc_kf_by_mode[m_nm] = {
                kk: (float(kf_i["b_hat"][ii]), float(kf_i["v_hat"][ii]), float(kf_i["nis"][ii]))
                for ii, kk in enumerate(inc_keys)
            }

    n_homog_rescored = 0
    frame_by_rid: dict[int, dict[str, Any]] = {}
    sd_ladder: dict[tuple[str, str], dict[str, Any]] = {}
    for rid, item in raw_p1_by_rid.items():
        key_sd = (item["station_id"], item["event_date"])
        ordered = item["ordered"]
        p0_rec = p0_by_ckpt.get(item["p0_root_id"])
        if p0_rec is None:
            tl_r = sd_p0_timeline_rids.get(key_sd)
            if tl_r:
                p0_rec = p0_by_rid.get(tl_r[0][1])
        if p0_rec is None or list(p0_rec["ordered"]) != ordered:
            continue
        mbu = item["mbu"]
        seb = item["seb"]
        lin = item["lin"]
        geom = mbu.get("geometry")
        if isinstance(geom, Mapping) and geom:
            geom_d = dict(geom)
            geom_d.setdefault("ordered_buckets", ordered)
            geom_d.setdefault("bucket_intervals_c", dict(zip(ordered, p0_rec["intervals"])))
            sd_ladder.setdefault(
                key_sd,
                {
                    "ordered": ordered,
                    "intervals": p0_rec["intervals"],
                    "geom": geom_d,
                    "tz": item["tz"],
                    "first_p0": p0_rec,
                },
            )

        p1_vec = [max(0.0, float(item["p1_probs"].get(b, 0.0))) for b in ordered]
        s_p1 = sum(p1_vec)
        if s_p1 <= 1e-12:
            continue
        p1_vec = [v / s_p1 for v in p1_vec]

        raw_ps = seb.get("canonical_pseb_vec")
        if isinstance(raw_ps, list) and len(raw_ps) == len(ordered):
            pseb_vec = [max(0.0, float(v)) for v in raw_ps]
        elif isinstance(seb.get("canonical_pseb_bucket_probabilities"), Mapping):
            pm = seb["canonical_pseb_bucket_probabilities"]
            pseb_vec = [max(0.0, float(pm.get(b, 0.0))) for b in ordered]
        else:
            pseb_vec = list(p1_vec)
        s_ps = sum(pseb_vec)
        pseb_vec = [v / s_ps for v in pseb_vec] if s_ps > 1e-12 else list(p1_vec)

        math_rc = mbu.get("math_receipt") if isinstance(mbu.get("math_receipt"), Mapping) else {}
        ev_h_raw = mbu.get("evidence_hour")
        ev_h_val = int(ev_h_raw) if isinstance(ev_h_raw, (int, float)) and not isinstance(ev_h_raw, bool) else None
        ex_idx_raw = seb.get("excluded_indices")
        if isinstance(ex_idx_raw, list):
            ex_idx = [int(x) for x in ex_idx_raw]
        else:
            hex_set = {str(b) for b in (lin.get("hard_excluded_buckets") or ())}
            ex_idx = [i for i, b in enumerate(ordered) if b in hex_set]

        rm_v = seb.get("rmax_c")
        if rm_v is None:
            rm_v = lin.get("metar_trajectory_running_high_c")
        rm_f = float(rm_v) if (rm_v is not None and math.isfinite(float(rm_v))) else 0.0
        hb_v = math_rc.get("hard_bound_c") if math_rc else None
        if hb_v is None:
            hb_v = lin.get("metar_trajectory_hard_bound_c")
        hb_f = float(hb_v) if (hb_v is not None and math.isfinite(float(hb_v))) else rm_f
        cool_v = math_rc.get("cooling_from_peak_c") if math_rc else None
        cool_f = float(cool_v) if (cool_v is not None and math.isfinite(float(cool_v))) else 0.0

        p0_mu_c = float(p0_rec["p0_mu_c"])
        delta_c = float(
            seb["delta_total_c"]
            if seb.get("delta_total_c") is not None
            else (mbu.get("delta_total_c") or 0.0)
        )
        imp_c = float(
            seb["implied_tmax_c"]
            if seb.get("implied_tmax_c") is not None
            else (p0_mu_c + delta_c)
        )
        h2p_v = seb["hours_to_peak_true"] if seb.get("hours_to_peak_true") is not None else seb.get("hours_to_peak")
        pk_reg = str(seb.get("peak_regime_true") or seb.get("peak_regime") or "NORMAL_SOLAR")
        padv_v = seb["post_pk_adv_true"] if seb.get("post_pk_adv_true") is not None else seb.get("post_pk_adv")

        dt_p1_loc = datetime.fromtimestamp(item["decision_ts"], tz=timezone.utc).astimezone(_get_tz(item["station_id"]))
        eff_lh = (
            round(float(dt_p1_loc.hour) + float(dt_p1_loc.minute) / 60.0 + float(dt_p1_loc.second) / 3600.0, 4)
            if dt_p1_loc.strftime("%Y-%m-%d") == item["event_date"]
            else None
        )

        hist_served_ver = str(seb.get("posterior_version") or "")
        ev_mode_f = str(seb.get("evidence_mode") or "FULL_SAT")
        infer_kw_base_pc: dict[str, Any] | None = None
        r_inc_m = inc_lookup.get((item["station_id"], item["event_date"], int(ev_h_val))) if ev_h_val is not None else None
        if r_inc_m is not None:
            s_inc = dict(r_inc_m["state"])
            s_inc["feature_profile"] = active_feat_prof
            ev_mode_inc = "FULL_SAT" if bool(r_inc_m.get("has_full_sat", True)) else "METAR_ONLY_NO_SAT"
            kf_tup = (inc_kf_by_mode.get(ev_mode_inc) or {}).get((item["station_id"], item["event_date"], int(ev_h_val)))
            if kf_tup is not None:
                s_inc["kalman_b_hat"], s_inc["kalman_v_hat"], s_inc["kalman_nis"] = kf_tup
            iv_dict_f = dict(zip(ordered, p0_rec["intervals"]))
            hi_map_f = {b: iv_dict_f[b][1] for b in ordered}
            p0_u_f = [max(0.0, float(p0_rec["p0_probs"].get(b, 0.0))) for b in ordered]
            s0_f = sum(p0_u_f)
            if s0_f > 1e-12:
                p0_u_f = [x / s0_f for x in p0_u_f]
                hb_eff_f = max(hb_f, float(r_inc_m.get("hard_bound_c") if r_inc_m.get("hard_bound_c") is not None else rm_f))
                ex_keys_f = set(hb_excl_mod(ordered, hi_map_f, hb_eff_f))
                ex_idx_f = sorted(set(ex_idx) | {i for i, b in enumerate(ordered) if b in ex_keys_f})
                if len(ex_idx_f) < len(ordered):
                    try:
                        kw_pc = seb_p1_mod.build_canonical_infer_kwargs(
                            artifact=active_art,
                            station_id=item["station_id"],
                            event_date=item["event_date"],
                            evidence_mode=ev_mode_inc,
                            ordered_buckets=ordered,
                            bucket_intervals_c=iv_dict_f,
                            prior_p0=p0_u_f,
                            p0_mu_c=p0_mu_c,
                            excluded_indices=ex_idx_f,
                            seb_state=s_inc,
                            rmax_c=hb_eff_f,
                            cool_from_peak_c=float(s_inc["cool_day_c"]),
                            hours_since_peak=float(s_inc["hrs_since_day_peak"]),
                        )
                        res_pc = seb_p1_mod.infer(**kw_pc)
                        infer_kw_base_pc = {
                            kk: vv
                            for kk, vv in kw_pc.items()
                            if kk not in ("artifact", "ordered_buckets", "bucket_intervals_c", "prior_p0", "intraday_obs_series")
                        }
                        # Charter 255: eliminate cross-version cutover mixing by serving homogeneous active-chain strict-as-of outputs
                        p1_vec = [float(x) for x in res_pc["probabilities_vec"]]
                        pseb_vec = [float(x) for x in res_pc["canonical_pseb_vec"]]
                        ev_mode_f = ev_mode_inc
                        ex_idx = ex_idx_f
                        hb_f = hb_eff_f
                        e_disc_pc = float(
                            seb_p1_mod.compute_discrete_bucket_expectation_c(
                                ordered_buckets=ordered,
                                bucket_intervals_c=iv_dict_f,
                                probabilities_vec=pseb_vec,
                            )
                        )
                        imp_c = e_disc_pc
                        delta_c = float(e_disc_pc - p0_mu_c)
                        seb = {
                            **seb,
                            "posterior_version": active_art_ver,
                            "tau": float(res_pc["tau"]),
                            "mu_fut_c": float(res_pc["mu_fut_c"]),
                            "sigma_fut_c": float(res_pc["sigma_fut_c"]),
                            "sigma_fut_eff_c": float(res_pc["sigma_fut_eff_c"]),
                            "nu": float(res_pc["nu"]),
                            "rad_forcing_c": float(res_pc["rad_forcing_c"]),
                            "wind_forcing_c": float(res_pc["wind_forcing_c"]),
                            "upper_air_forcing_c": float(res_pc["upper_air_forcing_c"]),
                            "shallow_inv_forcing_c": float(res_pc["shallow_inv_forcing_c"]),
                            "snow_melt_pin": float(res_pc["snow_melt_pin"]),
                            "rem_climb_c": float(res_pc["rem_climb_c"]),
                            "p_peak_locked": float(res_pc["p_peak_locked"]),
                        }
                        if s_inc.get("hours_to_peak_true") is not None:
                            h2p_v = float(s_inc["hours_to_peak_true"])
                        if s_inc.get("peak_regime_true"):
                            pk_reg = str(s_inc["peak_regime_true"])
                        if s_inc.get("post_pk_adv_true") is not None:
                            padv_v = float(s_inc["post_pk_adv_true"])
                        n_homog_rescored += 1
                    except Exception:
                        infer_kw_base_pc = None

        extra_pc = {
            "p0_probs": dict(p0_rec["p0_probs"]),
            "p0_decision_ts": float(p0_rec["decision_ts"]),
            "p1_decision_ts": float(item["decision_ts"]),
            "evidence_hour": ev_h_val,
            "served_seb_version": str(seb.get("posterior_version") or ""),
            "historical_served_seb_version": hist_served_ver,
            "evidence_mode": ev_mode_f,
            "ex_idx": ex_idx,
            "rmax_c": rm_f,
            "hard_bound_c": hb_f,
            "raw_cool_c": cool_f,
            "p0_mu_c": p0_mu_c,
            "eff_local_hour": eff_lh,
            "tau": float(seb.get("tau") or 0.0),
            "hours_to_peak": float(h2p_v) if h2p_v is not None else 0.0,
            "peak_regime": pk_reg,
            "post_pk_adv": float(padv_v) if padv_v is not None else 0.0,
            "mu_fut_c": float(seb.get("mu_fut_c") if seb.get("mu_fut_c") is not None else p0_mu_c),
            "sigma_fut_c": float(seb.get("sigma_fut_c") or 1.0),
            "sigma_fut_eff_c": float(seb.get("sigma_fut_eff_c") or seb.get("sigma_fut_c") or 1.0),
            "nu": float(seb.get("nu") or 6.0),
            "delta_total_c": delta_c,
            "implied_tmax_c": imp_c,
            "rad_forcing_c": float(seb.get("rad_forcing_c") or 0.0),
            "wind_forcing_c": float(seb.get("wind_forcing_c") or 0.0),
            "upper_air_forcing_c": float(seb.get("upper_air_forcing_c") or 0.0),
            "shallow_inv_forcing_c": float(seb.get("shallow_inv_forcing_c") or 0.0),
            "snow_melt_pin": float(seb.get("snow_melt_pin") or 0.0),
            "rem_climb_c": float(seb.get("rem_climb_c") or 0.0),
            "p_peak_locked": float(seb.get("p_peak_locked") or 0.0),
        }
        if infer_kw_base_pc is not None:
            extra_pc["infer_kw_base"] = infer_kw_base_pc

        frame_by_rid[rid] = b29.sync_clob_replay_frame(
            {},
            ordered_buckets=ordered,
            p1_vec=p1_vec,
            pseb_vec=pseb_vec,
            extra_fields=extra_pc,
        )
    del raw_p1_by_rid

    sd_meta: dict[tuple[str, str], dict[str, Any]] = {}
    for key_sd, lad in sorted(sd_ladder.items()):
        st_u, d_s = key_sd
        truth_info = settled_scopes[key_sd]
        ordered = list(lad["ordered"])
        ivs = list(lad["intervals"])
        iv_dict = dict(zip(ordered, ivs))
        sbkt = truth_info["settled_bucket"]
        if sbkt in ordered:
            win_idx = ordered.index(sbkt)
        else:
            wb = _winning_bucket(official_tmax_c=truth_info["settled_tmax_c"], bucket_intervals=iv_dict)
            win_idx = ordered.index(wb)
        unit = "F" if st_u in F_UNIT_STATIONS else "C"
        sd_meta[key_sd] = {
            "ordered": ordered,
            "intervals": ivs,
            "geom": lad["geom"],
            "unit": unit,
            "is_int": unit != "F",
            "winner": int(win_idx),
            "settled_tmax_c": float(truth_info["settled_tmax_c"]),
            "season": "WINTER_DEC_POST_CUTOFF",
            "p0_probs": dict(lad["first_p0"]["p0_probs"]),
        }

    # 3. Materialize normalized L2 books + strict causal price momentum & METAR bounds
    mp_books: dict[tuple[str, str, int, int], dict[str, Any]] = {}
    for (st_u, d_s, H, sub), (_sc, obs_ts, obs_u, loc_m, b_zlib) in sorted(best_l2.items()):
        if (st_u, d_s) not in sd_meta:
            continue
        raw_rows = _decompress_l2_archive_rows(b_zlib)
        if not raw_rows:
            continue
        ordered = list(sd_meta[(st_u, d_s)]["ordered"])
        norm = rlc._normalize_l2_book(raw_rows, ordered, top_n=5)
        norm["obs_ts"] = obs_ts
        norm["obs_iso"] = obs_u
        norm["local_minute"] = loc_m
        mp_books[(st_u, d_s, H, sub)] = norm
    del best_l2

    metar_by_sd = rlc._load_metar_day_series(list(sd_meta.keys()), meta_all)
    rlc._attach_price_momentum_and_causal_metar(mp_books, sd_meta, metar_by_sd, meta_all=meta_all)
    del metar_by_sd
    gc.collect()

    for k_drop in [k for k in mp_books if k[2] < 8]:
        del mp_books[k_drop]

    # 4. Bind each `(st, day, H, sub)` strictly to its causal live-committed P1 frame `<= obs_ts`
    frames: dict[tuple[str, str, int], dict[str, Any]] = {}
    frames_early: dict[tuple[str, str, int], dict[str, Any]] = {}
    n_bound_exact_h = 0
    n_bound_lag1 = 0
    n_unready_skipped = 0
    served_versions_counts: dict[str, int] = defaultdict(int)

    for (st_u, d_s, H, sub), bk in sorted(mp_books.items()):
        raw_mm_h = bk.get("matched_metar_h")
        cand_rids = ck_cand_p1_rids.get((st_u, d_s, H, sub)) or ()
        if raw_mm_h is None or not cand_rids:
            bk["matched_metar_h"] = None
            n_unready_skipped += 1
            continue

        chosen_fr: dict[str, Any] | None = None
        chosen_ev_h: int | None = None
        for target_ev_h in (int(H), int(H) - 1):
            if target_ev_h < 0 or int(raw_mm_h) < target_ev_h:
                continue
            for rid in cand_rids:
                cand = frame_by_rid.get(rid)
                if cand is None:
                    continue
                ev_c = cand.get("evidence_hour")
                if ev_c is not None and int(ev_c) != target_ev_h:
                    continue
                if rlc.frame_leaks_future_vs_book(cand, bk, H=int(H)) is None:
                    chosen_fr = cand
                    chosen_ev_h = target_ev_h
                    break
            if chosen_fr is not None:
                break

        if chosen_fr is None or chosen_ev_h is None:
            bk["matched_metar_h"] = None
            n_unready_skipped += 1
            continue

        bk["matched_metar_h"] = int(chosen_ev_h)
        if chosen_ev_h == int(H):
            bk["causal_frame_override"] = chosen_fr
            if int(sub) == 0:
                frames_early[(st_u, d_s, int(H))] = chosen_fr
            elif int(sub) == 1 or (st_u, d_s, int(H)) not in frames:
                frames[(st_u, d_s, int(H))] = chosen_fr
            n_bound_exact_h += 1
            sv = str(chosen_fr.get("served_seb_version") or "unknown")
            served_versions_counts[sv] += 1
        else:
            frames.setdefault((st_u, d_s, int(chosen_ev_h)), chosen_fr)
            n_bound_lag1 += 1

    for k_fe, fr_fe in frames_early.items():
        frames.setdefault(k_fe, fr_fe)

    st_by_day: dict[str, set[str]] = defaultdict(set)
    for st_u, d_s in sd_meta:
        st_by_day[d_s].add(st_u)
    all_settled_days = sorted(st_by_day)
    full_days = sorted(d for d, sts in st_by_day.items() if len(sts) >= FULL_DAY_MIN_STATIONS)
    if not full_days:
        full_days = list(all_settled_days)

    oos_status = rlc.classify_window_oos_status(
        all_settled_days,
        physics_train_cutoff=cut_info["physics_train_cutoff"],
        pool_train_cutoff=cut_info["pool_train_cutoff"],
    )
    if oos_status != "STRICT_POST_CUTOFF_OOS":
        raise RuntimeError(f"FAIL_CLOSED_POST_CUTOFF_PANEL_NOT_STRICT_OOS:{oos_status} days={all_settled_days}")

    st_cluster = {st: str(info.get("archetype") or info.get("cluster") or "UNKNOWN") for st, info in meta_all.items()}
    built_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    panel = {
        "schema": "live_regime_multipoint_l2_post_cutoff_oos_v1",
        "built_at_utc": built_at,
        "oos_status": oos_status,
        "physics_train_cutoff": cut_info["physics_train_cutoff"],
        "pool_train_cutoff": cut_info["pool_train_cutoff"],
        "effective_blind_cutoff": eff_cut,
        "artifact_version": cut_info["posterior_version"],
        "artifact_sha256": cut_info["artifact_sha256"],
        "artifact_path": cut_info["artifact_path"],
        "served_seb_versions_histogram": dict(sorted(served_versions_counts.items())),
        "retired_stations_excluded": ["KBKF"],
        "windows": {
            "DEC_POST_CUTOFF_FULL_DAYS": full_days,
            "DEC_POST_CUTOFF_ALL_SETTLED": all_settled_days,
        },
        "station_counts_by_day": {d: len(st_by_day[d]) for d in all_settled_days},
        "sd_meta": sd_meta,
        "frames": frames,
        "frames_early": frames_early,
        "legacy_books": {},
        "mp_books": mp_books,
        "st_cluster": st_cluster,
        "binding_stats": {
            "n_sd_meta": len(sd_meta),
            "n_mp_books": len(mp_books),
            "n_frames": len(frames),
            "n_frames_early": len(frames_early),
            "n_bound_exact_h": n_bound_exact_h,
            "n_bound_lag1": n_bound_lag1,
            "n_unready_skipped": n_unready_skipped,
            "n_homogeneous_active_rescored": n_homog_rescored,
            "charter_255_homogeneous_rescore_v1": True,
        },
    }

    out_pkl.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = out_pkl.with_suffix(".pkl.tmp")
    with tmp_p.open("wb") as fh:
        pickle.dump(panel, fh, protocol=pickle.HIGHEST_PROTOCOL)
    tmp_p.replace(out_pkl)

    manifest = {
        "schema": "live_regime_l2_post_cutoff_oos_manifest_v1",
        "built_at_utc": built_at,
        "panel_path": str(out_pkl.resolve()),
        "oos_status": oos_status,
        "physics_train_cutoff": cut_info["physics_train_cutoff"],
        "pool_train_cutoff": cut_info["pool_train_cutoff"],
        "effective_blind_cutoff": eff_cut,
        "active_posterior_version": cut_info["posterior_version"],
        "active_artifact_sha256": cut_info["artifact_sha256"],
        "n_ssot_settled_scopes": len(settled_scopes),
        "full_days": full_days,
        "all_settled_days": all_settled_days,
        "station_counts_by_day": panel["station_counts_by_day"],
        "served_seb_versions_histogram": panel["served_seb_versions_histogram"],
        "binding_stats": panel["binding_stats"],
        "elapsed_s": round(time.time() - t0, 2),
    }
    tmp_m = out_manifest.with_suffix(".json.tmp")
    tmp_m.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp_m.replace(out_manifest)
    return manifest


def sync_post_cutoff_l2_panel(
    *,
    force: bool = False,
    mos_prod_path: Path = MOS_PROD_PATH,
    ssot_db_path: Path = SSOT_DB,
    l2_archive_dir: Path = L2_ARCHIVE_DIR,
    out_pkl: Path = OUT_PANEL_PKL,
    out_manifest: Path = OUT_MANIFEST_JSON,
) -> dict[str, Any]:
    """Fast-path sync check (<15ms): rebuilds only when active cutoff/artifact changes or new post-cutoff scopes settle."""
    cut_info = resolve_active_train_cutoffs(mos_prod_path)
    settled = query_settled_post_cutoff_scopes(
        effective_cutoff=cut_info["effective_blind_cutoff"],
        ssot_db_path=ssot_db_path,
    )
    if not settled:
        return {"ok": False, "reason": "no_settled_post_cutoff_scopes"}
    st_by_d: dict[str, int] = defaultdict(int)
    for _st, d in settled:
        st_by_d[d] += 1
    if not force and out_pkl.is_file() and out_manifest.is_file():
        try:
            man = json.loads(out_manifest.read_text(encoding="utf-8"))
            if (
                man.get("active_artifact_sha256") == cut_info["artifact_sha256"]
                and man.get("effective_blind_cutoff") == cut_info["effective_blind_cutoff"]
                and man.get("oos_status") == "STRICT_POST_CUTOFF_OOS"
                and bool((man.get("binding_stats") or {}).get("charter_255_homogeneous_rescore_v1"))
                and int(man.get("n_ssot_settled_scopes") or sum((man.get("station_counts_by_day") or {}).values())) >= len(settled)
            ):
                return {"ok": True, "skipped": True, "manifest": man}
        except Exception:
            pass
    man = build_post_cutoff_l2_panel(
        mos_prod_path=mos_prod_path,
        ssot_db_path=ssot_db_path,
        l2_archive_dir=l2_archive_dir,
        out_pkl=out_pkl,
        out_manifest=out_manifest,
    )
    return {"ok": True, "skipped": False, "manifest": man}


def main() -> int:
    ap = argparse.ArgumentParser(description="Build/sync strictly post-cutoff (> pool_train_cutoff) real L2 blind panel")
    ap.add_argument("--auto", action="store_true", help="Skip rebuild if post-cutoff settled scope count & artifact SHA match")
    ap.add_argument("--force", action="store_true", help="Force full rebuild")
    args = ap.parse_args()
    res = sync_post_cutoff_l2_panel(force=bool(args.force or not args.auto))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
