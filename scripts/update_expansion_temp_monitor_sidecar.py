#!/usr/bin/env python3
"""Read-Only Dual-Track Expansion Temperature Monitor Sidecar (`Daily T_min` + `NASA GISS LOTI`).

Generates:
  1. `/Users/xiong/weather_hot/runtime/expansion_temp_monitor_v1.json` (read-only JSON sidecar for dashboard)
  2. `/Users/xiong/weather_hot/runtime/expansion_temp_monitor_v1.html` (standalone zero-dependency monitoring card)

Invariants:
  - 100% read-only on upstream SQLite stores (`?mode=ro` + `PRAGMA query_only=ON`).
  - Zero touches on live `T_max` trading state, `bayes_basket_target_ssot.db`, or order gateways.
  - Caches NASA GISS `GLB.Ts+dSST.txt` and ECMWF ERA5 `2t_global` CSV with a 6-hour TTL.
  - Extracts cosine-latitude-weighted 49-station 6-ensemble 15-day global temperature anomaly delta trajectory
    from `member_trajectories.db`, delta-anchored to the latest observed ERA5 day (`γ_land_to_glb = 0.35`),
    and prices all active `MACRO_GISS_LOTI` contracts alongside live archived CLOB L2 books.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import html
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time
import zlib

import httpx
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
HOT = Path("/Users/xiong/weather_hot")
RUNTIME_DIR = HOT / "runtime"
L2_ARCHIVE_DIR = HOT / "l2_archive"
GISS_CACHE_DIR = HOT / "cache" / "macro_giss_inputs"
ATLAS_PATH = ROOT / "config" / "stations" / "station_climate_terrain_atlas_v1.json"

DEFAULT_JSON_OUT = RUNTIME_DIR / "expansion_temp_monitor_v1.json"
DEFAULT_HTML_OUT = RUNTIME_DIR / "expansion_temp_monitor_v1.html"

GISS_URL = "https://data.giss.nasa.gov/gistemp/tabledata_v4/GLB.Ts+dSST.txt"
ERA5_2T_URL = "https://sites.ecmwf.int/data/climatepulse/data/series/era5_daily_series_2t_global.csv"
INPUT_TTL_SECONDS = 6 * 3600.0
LAND_TO_GLOBAL_DAMPING = 0.35  # 30% global land area + partial coastal marine coupling

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target.macro_giss_loti import (  # noqa: E402
    competition_rank_descending,
    daily_anomalies_1951_1980_hundredths,
    parse_era5_climatepulse_csv,
    parse_giss_anomaly_bracket_hundredths,
    parse_giss_loti_table,
    predict_giss_month_strict_asof,
)


def _candidate_proxies() -> list[str | None]:
    seen: list[str | None] = []
    for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        v = str(os.environ.get(k) or "").strip()
        if v and v not in seen:
            seen.append(v)
    if None not in seen:
        seen.append(None)
    if "http://127.0.0.1:1082" not in seen:
        seen.append("http://127.0.0.1:1082")
    return seen


def _fetch_text_cached(url: str, cache_file: Path, *, ttl_sec: float = INPUT_TTL_SECONDS, force: bool = False) -> str:
    now_ts = time.time()
    if not force and cache_file.is_file() and cache_file.stat().st_size > 200:
        if now_ts - cache_file.stat().st_mtime <= ttl_sec:
            return cache_file.read_text(encoding="utf-8")

    cache_file.parent.mkdir(parents=True, exist_ok=True)
    last_exc: Exception | None = None
    for px in _candidate_proxies():
        try:
            with httpx.Client(proxy=px, trust_env=False, timeout=25.0, follow_redirects=True) as cl:
                r = cl.get(url, headers={"User-Agent": "weather-macro-giss-monitor/1"})
                r.raise_for_status()
                txt = r.text
                if len(txt) > 200:
                    tmp = cache_file.with_suffix(f".{os.getpid()}.tmp")
                    tmp.write_text(txt, encoding="utf-8")
                    os.replace(tmp, cache_file)
                    return txt
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    if cache_file.is_file() and cache_file.stat().st_size > 200:
        return cache_file.read_text(encoding="utf-8")
    raise RuntimeError(f"macro_input_fetch_failed:{url}:{last_exc}")


def extract_global_ensemble_15d_trajectory_hundredths(
    *,
    as_of_utc: datetime,
    era5_anchor_date: date,
    era5_anchor_anom_01c: float,
    member_db_path: Path = RUNTIME_DIR / "member_trajectories.db",
    atlas_path: Path = ATLAS_PATH,
) -> tuple[dict[date, float], dict[str, Any]]:
    """Compute cosine-latitude-weighted 6-ensemble global anomaly trajectory delta-anchored to `era5_anchor_date`."""
    if not member_db_path.is_file():
        return {}, {"available": False, "reason": "member_trajectories_db_missing"}

    cos_weights: dict[str, float] = {}
    if atlas_path.is_file():
        try:
            st_map = (json.loads(atlas_path.read_text(encoding="utf-8")).get("stations")) or {}
            for st, info in st_map.items():
                if isinstance(info, dict) and info.get("latitude") is not None:
                    cos_weights[str(st).upper()] = max(0.15, math.cos(math.radians(float(info["latitude"]))))
        except Exception:
            pass

    cutoff_iso = as_of_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    min_ev = (era5_anchor_date - timedelta(days=1)).isoformat()
    max_ev = (as_of_utc.date() + timedelta(days=16)).isoformat()

    conn = sqlite3.connect(f"file:{member_db_path}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    try:
        # Select latest run per `(ensemble_system_id, station_id, event_date)` strictly `archive_query_at_utc <= cutoff_iso`
        best_rid: dict[tuple[str, str, str], tuple[str, int]] = {}
        for rid, sys_id, st, ev_d, q_utc in conn.execute(
            """
            SELECT rowid, ensemble_system_id, station_id, event_date, archive_query_at_utc
              FROM native_member_trajectory
             WHERE event_date >= ? AND event_date <= ?
            """,
            (min_ev, max_ev),
        ):
            qs = str(q_utc or "")
            if not qs or qs[:19] + "Z" > cutoff_iso:
                continue
            k = (str(sys_id), str(st), str(ev_d))
            prev = best_rid.get(k)
            if prev is None or qs > prev[0]:
                best_rid[k] = (qs, int(rid))

        # Accumulate daily UTC mean temperature per `(station_id, utc_date)` across ensembles
        st_day_vals: dict[tuple[str, date], list[float]] = defaultdict(list)
        systems_seen: set[str] = set()
        rids = sorted(v[1] for v in best_rid.values())
        for i in range(0, len(rids), 500):
            chunk = rids[i : i + 500]
            ph = ",".join("?" for _ in chunk)
            for sys_id, st, vt_j, mem_j in conn.execute(
                f"SELECT ensemble_system_id, station_id, valid_times_json, members_json "
                f"FROM native_member_trajectory WHERE rowid IN ({ph})",
                chunk,
            ):
                try:
                    vts = json.loads(vt_j)
                    mems = json.loads(mem_j)
                except Exception:
                    continue
                if not isinstance(vts, list) or not isinstance(mems, dict) or not mems:
                    continue
                systems_seen.add(str(sys_id))
                arrs = [a for a in mems.values() if isinstance(a, list) and len(a) == len(vts)]
                if not arrs:
                    continue
                for step_i, ts_s in enumerate(vts):
                    step_vals = [float(a[step_i]) for a in arrs if a[step_i] is not None]
                    if step_vals:
                        d_u = date.fromisoformat(str(ts_s)[:10])
                        st_day_vals[(str(st).upper(), d_u)].append(float(np.mean(step_vals)))
    finally:
        conn.close()

    by_date_st: dict[date, dict[str, float]] = defaultdict(dict)
    for (st, d_u), vs in st_day_vals.items():
        by_date_st[d_u][st] = float(np.mean(vs))

    # Reference anchor stations present on `era5_anchor_date` (or nearest day within +/- 1d)
    anchor_candidates = [era5_anchor_date, era5_anchor_date + timedelta(days=1), era5_anchor_date - timedelta(days=1)]
    ref_day = next((c_d for c_d in anchor_candidates if len(by_date_st.get(c_d, {})) >= 15), None)
    if ref_day is None:
        return {}, {"available": False, "reason": "insufficient_anchor_stations", "systems": sorted(systems_seen)}

    ref_map = by_date_st[ref_day]
    traj_01c: dict[date, float] = {}
    for d_u in sorted(by_date_st.keys()):
        if d_u <= era5_anchor_date or d_u > as_of_utc.date() + timedelta(days=15):
            continue
        cur_map = by_date_st[d_u]
        shared = [st for st in cur_map if st in ref_map]
        if len(shared) < 15:
            continue
        ws = np.array([cos_weights.get(st, 0.75) for st in shared], dtype=np.float64)
        diffs_c = np.array([cur_map[st] - ref_map[st] for st in shared], dtype=np.float64)
        fleet_delta_c = float(np.sum(ws * diffs_c) / np.sum(ws))
        traj_01c[d_u] = round(era5_anchor_anom_01c + LAND_TO_GLOBAL_DAMPING * fleet_delta_c * 100.0, 2)

    return traj_01c, {
        "available": bool(traj_01c),
        "anchor_date": ref_day.isoformat(),
        "forecast_days_count": len(traj_01c),
        "first_forecast_date": min(traj_01c).isoformat() if traj_01c else "",
        "last_forecast_date": max(traj_01c).isoformat() if traj_01c else "",
        "ensemble_systems": sorted(systems_seen),
    }


def _read_latest_l2_frames(archive_dir: Path) -> tuple[dict[str, Any], dict[str, list[dict]], list[dict]]:
    status_p = archive_dir / "expansion_temp_latest_status.json"
    status_doc = json.loads(status_p.read_text(encoding="utf-8")) if status_p.is_file() else {}
    db_files = sorted(archive_dir.glob("expansion_temp_l2_frames_*.sqlite"))
    if not db_files:
        return status_doc, {}, []

    conn = sqlite3.connect(f"file:{db_files[-1]}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    try:
        max_slot_row = conn.execute("SELECT MAX(slot_utc) FROM official_expansion_l2_frames").fetchone()
        latest_slot = str((max_slot_row[0] if max_slot_row else "") or "")
        macro_books: dict[str, list[dict]] = {}
        tmin_scopes: list[dict] = []
        for fam, sc_id, ev_k, ev_slug, unit, n_b, n_a, n_d, bz in conn.execute(
            """
            SELECT market_family, scope_id, event_key, event_slug, settlement_unit,
                   n_buckets, n_live_asks, n_live_bids, buckets_zlib
              FROM official_expansion_l2_frames
             WHERE slot_utc = ?
             ORDER BY market_family, scope_id, event_key
            """,
            (latest_slot,),
        ):
            bkts = json.loads(zlib.decompress(bz).decode("utf-8"))
            if fam == "MACRO_GISS_LOTI":
                macro_books[str(ev_slug)] = bkts
            elif fam == "DAILY_TMIN":
                ask_liq = sum((b["a"][0][0] * b["a"][0][1]) for b in bkts if b.get("a"))
                bid_liq = sum((b["d"][0][0] * b["d"][0][1]) for b in bkts if b.get("d"))
                best_mode = min(
                    (b for b in bkts if b.get("a")),
                    key=lambda x: abs(x["a"][0][0] - 0.35),
                    default=None,
                )
                tmin_scopes.append({
                    "station_id": str(sc_id),
                    "event_date": str(ev_k),
                    "unit": str(unit),
                    "n_buckets": int(n_b),
                    "n_live_asks": int(n_a),
                    "top1_ask_notional_usdc": round(ask_liq, 2),
                    "top1_bid_notional_usdc": round(bid_liq, 2),
                    "anchor_bucket": best_mode["b"] if best_mode else "",
                    "anchor_ask": best_mode["a"][0][0] if best_mode else None,
                    "anchor_bid": (best_mode["d"][0][0] if best_mode and best_mode.get("d") else None),
                })
    finally:
        conn.close()
    tmin_scopes.sort(key=lambda x: (-x["top1_ask_notional_usdc"], x["station_id"], x["event_date"]))
    return status_doc, macro_books, tmin_scopes


def build_monitor_payload(
    *,
    now_utc: datetime | None = None,
    archive_dir: Path = L2_ARCHIVE_DIR,
    cache_dir: Path = GISS_CACHE_DIR,
    giss_text: str | None = None,
    era5_2t_text: str | None = None,
    force_refresh_inputs: bool = False,
) -> dict[str, Any]:
    now_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    as_of_d = now_dt.date()

    raw_giss = giss_text if giss_text is not None else _fetch_text_cached(
        GISS_URL, cache_dir / "GLB.Ts+dSST.txt", force=force_refresh_inputs
    )
    raw_era5 = era5_2t_text if era5_2t_text is not None else _fetch_text_cached(
        ERA5_2T_URL, cache_dir / "era5_daily_series_2t_global.csv", force=force_refresh_inputs
    )

    giss_parsed = parse_giss_loti_table(raw_giss)
    giss_m = giss_parsed["monthly"]
    giss_jd = giss_parsed["annual_jd"]
    anom_2t = daily_anomalies_1951_1980_hundredths(parse_era5_climatepulse_csv(raw_era5))

    era5_latest = max(d for d in anom_2t if d <= as_of_d - timedelta(days=2))
    nwp_traj, nwp_meta = extract_global_ensemble_15d_trajectory_hundredths(
        as_of_utc=now_dt,
        era5_anchor_date=era5_latest,
        era5_anchor_anom_01c=anom_2t[era5_latest],
    )

    # Current & next month targets
    cur_y, cur_m = as_of_d.year, as_of_d.month
    nxt_y, nxt_m = (cur_y + 1, 1) if cur_m == 12 else (cur_y, cur_m + 1)

    post_cur = predict_giss_month_strict_asof(
        cur_y, cur_m, as_of_date=as_of_d, giss_monthly=giss_m, anom_2t=anom_2t,
        forecast_2t_anom_hundredths=nwp_traj, era5_operational_lag_days=2,
    )
    post_nxt = predict_giss_month_strict_asof(
        nxt_y, nxt_m, as_of_date=as_of_d, giss_monthly=giss_m, anom_2t=anom_2t,
        forecast_2t_anom_hundredths=nwp_traj, era5_operational_lag_days=2,
    )

    status_doc, macro_books, tmin_scopes = _read_latest_l2_frames(archive_dir)

    def _join_anom_book(slug: str, post) -> list[dict]:
        rows = []
        for b in macro_books.get(slug, []):
            lo, hi = parse_giss_anomaly_bracket_hundredths(b["b"])
            pm = post.bracket_prob(lo, hi)
            bid = b["d"][0][0] if b.get("d") else None
            ask = b["a"][0][0] if b.get("a") else None
            sh = b["a"][0][1] if b.get("a") else 0.0
            rows.append({
                "bucket": b["b"],
                "model_prob": round(pm, 4),
                "bid": bid,
                "ask": ask,
                "ask_usdc": round((ask or 0.0) * sh, 2),
                "edge_vs_ask": round(pm - ask, 4) if ask is not None else None,
            })
        return rows

    def _join_rank_book(slug: str, rk_map: dict[str, float]) -> list[dict]:
        rows = []
        for b in macro_books.get(slug, []):
            lbl = b["b"].strip()
            k = "1" if lbl.startswith("1") else ("2" if lbl.startswith("2") else ("3" if lbl.startswith("3") else ("4+" if "4+" in rk_map else ("4" if lbl.startswith("4") else ("5" if lbl.startswith("5") else "6+")))))
            pm = rk_map.get(k, 0.0)
            bid = b["d"][0][0] if b.get("d") else None
            ask = b["a"][0][0] if b.get("a") else None
            sh = b["a"][0][1] if b.get("a") else 0.0
            rows.append({
                "bucket": lbl,
                "model_prob": round(pm, 4),
                "bid": bid,
                "ask": ask,
                "ask_usdc": round((ask or 0.0) * sh, 2),
                "edge_vs_ask": round(pm - ask, 4) if ask is not None else None,
            })
        return rows

    prior_cur_m = sorted([giss_m[(u, cur_m)] for u in range(1880, cur_y) if (u, cur_m) in giss_m], reverse=True)
    prior_nxt_m = sorted([giss_m[(u, nxt_m)] for u in range(1880, nxt_y) if (u, nxt_m) in giss_m], reverse=True)
    prior_jds = sorted([giss_jd[u] for u in range(1880, cur_y) if u in giss_jd], reverse=True)

    m_names = ("", "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
    cur_anom_slug = f"{m_names[cur_m]}-{cur_y}-temperature-increase-c"
    cur_rank_slug = f"{m_names[cur_m]}-{cur_y}-1st-2nd-or-3rd-hottest-on-record"
    nxt_anom_slug = f"{m_names[nxt_m]}-{nxt_y}-temperature-increase-c"
    nxt_rank_slug = f"{m_names[nxt_m]}-{nxt_y}-1st-2nd-or-3rd-hottest-on-record"
    ann_rank_slug = f"where-will-{cur_y}-rank-among-the-hottest-years-on-record"

    ann_probs = {str(r): 0.0 for r in range(1, 6)}
    ann_probs["6+"] = 0.0
    if cur_m == 12 and all((cur_y, m_i) in giss_m for m_i in range(1, 12)):
        s11 = sum(giss_m[(cur_y, m_i)] for m_i in range(1, 12))
        for dv, dp in zip(post_cur.grid_values.tolist(), post_cur.grid_probs.tolist()):
            if dp > 1e-9:
                jd_i = int(math.floor((s11 + dv) / 12.0 + 0.5))
                rk = competition_rank_descending(jd_i, prior_jds)
                ann_probs[str(rk) if rk <= 5 else "6+"] += dp

    slots_accum = int(status_doc.get("slots") or 0)
    target_slots_14d = 14 * 288

    return {
        "schema": "expansion_temp_monitor_sidecar_v1",
        "generated_at_utc": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "l2_archiver": {
            "available": bool(status_doc),
            "slots_accumulated": slots_accum,
            "target_slots_14d": target_slots_14d,
            "accumulation_pct_14d": round(min(100.0, 100.0 * slots_accum / target_slots_14d), 2),
            "rows": int(status_doc.get("rows") or 0),
            "first_slot_utc": str(status_doc.get("first_slot_utc") or ""),
            "last_slot_utc": str(status_doc.get("last_slot_utc") or ""),
            "size_mb": float(status_doc.get("size_mb") or 0.0),
        },
        "track1_daily_tmin": {
            "fleet_icao_cities": 24,
            "active_l2_scopes": len(tmin_scopes),
            "settled_parity_audit": "89 / 89 (100.0% 零误差)",
            "p0_2yr_rolling60d_delta_ls_bps": -93.9,
            "stage_a_6ch_sbl_delta_ls_bps_vs_p0_cens": -770.1,
            "stage_a_6ch_sbl_delta_ls_bps_vs_persist": -22.4,
            "top_liquid_scopes": tmin_scopes[:12],
        },
        "track2_macro_giss_loti": {
            "era5_last_obs_date": post_cur.era5_last_obs_date.isoformat(),
            "nwp_15d_trajectory": nwp_meta,
            "oos_311mo_post_close_mae_c": 0.0377,
            "markets": [
                {
                    "title": f"{m_names[cur_m].capitalize()} {cur_y} Temperature Increase (ºC)",
                    "slug": cur_anom_slug,
                    "coverage": f"ERA5 {post_cur.observed_days_in_month}/{post_cur.total_days_in_month}d + NWP {post_cur.nwp_forecast_days_in_month}d",
                    "mu_c": round(post_cur.mu_hundredths / 100.0, 4),
                    "sd_c": round(post_cur.sigma_hundredths / 100.0, 4),
                    "rows": _join_anom_book(cur_anom_slug, post_cur),
                },
                {
                    "title": f"{m_names[cur_m].capitalize()} {cur_y} Hottest Rank",
                    "slug": cur_rank_slug,
                    "coverage": f"Record #1 threshold: +{prior_cur_m[0]/100.0:.2f}ºC",
                    "mu_c": round(post_cur.mu_hundredths / 100.0, 4),
                    "sd_c": round(post_cur.sigma_hundredths / 100.0, 4),
                    "rows": _join_rank_book(cur_rank_slug, post_cur.monthly_rank_probs(prior_cur_m, 3)),
                },
                {
                    "title": f"{cur_y} Annual Hottest Year Rank (J-D)",
                    "slug": ann_rank_slug,
                    "coverage": f"Record #1 threshold: +{prior_jds[0]/100.0:.2f}ºC (2024)",
                    "mu_c": None,
                    "sd_c": None,
                    "rows": _join_rank_book(ann_rank_slug, ann_probs),
                },
                {
                    "title": f"{m_names[nxt_m].capitalize()} {nxt_y} Temperature Increase (ºC)",
                    "slug": nxt_anom_slug,
                    "coverage": f"ERA5 {post_nxt.observed_days_in_month}/{post_nxt.total_days_in_month}d + NWP {post_nxt.nwp_forecast_days_in_month}d",
                    "mu_c": round(post_nxt.mu_hundredths / 100.0, 4),
                    "sd_c": round(post_nxt.sigma_hundredths / 100.0, 4),
                    "rows": _join_anom_book(nxt_anom_slug, post_nxt),
                },
                {
                    "title": f"{m_names[nxt_m].capitalize()} {nxt_y} Hottest Rank",
                    "slug": nxt_rank_slug,
                    "coverage": f"Record #1 threshold: +{prior_nxt_m[0]/100.0:.2f}ºC",
                    "mu_c": round(post_nxt.mu_hundredths / 100.0, 4),
                    "sd_c": round(post_nxt.sigma_hundredths / 100.0, 4),
                    "rows": _join_rank_book(nxt_rank_slug, post_nxt.monthly_rank_probs(prior_nxt_m, 3)),
                },
            ],
        },
    }


def render_standalone_monitor_html(payload: dict[str, Any]) -> str:
    h = lambda s: html.escape(str(s if s is not None else "—"))  # noqa: E731
    arch = payload.get("l2_archiver") or {}
    t1 = payload.get("track1_daily_tmin") or {}
    t2 = payload.get("track2_macro_giss_loti") or {}
    nwp = t2.get("nwp_15d_trajectory") or {}

    mkt_cards = []
    for m in t2.get("markets") or []:
        trs = []
        for r in m.get("rows") or []:
            ed = r.get("edge_vs_ask")
            ed_cls = "pos" if (ed is not None and ed >= 0.01) else ("neg" if (ed is not None and ed <= -0.02) else "mut")
            bid_s = "—" if r["bid"] is None else f"{r['bid']:.3f}"
            ask_s = "—" if r["ask"] is None else f"{r['ask']:.3f}"
            ed_s = "—" if ed is None else f"{ed * 100:+.2f}%"
            trs.append(
                f"<tr><td>{h(r['bucket'])}</td>"
                f"<td class='num'><b>{r['model_prob']*100:.2f}%</b></td>"
                f"<td class='num'>{bid_s} / {ask_s}</td>"
                f"<td class='num'>${r['ask_usdc']:.2f}</td>"
                f"<td class='num {ed_cls}'>{ed_s}</td></tr>"
            )
        mu_txt = f"μ={m['mu_c']:+.3f}ºC ± {m['sd_c']:.3f}ºC · " if m.get("mu_c") is not None else ""
        mkt_cards.append(
            f"<div class='card'><h3>{h(m['title'])}</h3>"
            f"<div class='sub'>{h(mu_txt)}{h(m['coverage'])}</div>"
            f"<table><thead><tr><th>桶</th><th>模型后验</th><th>CLOB Bid/Ask</th><th>卖一深度</th><th>对卖一 Edge</th></tr></thead>"
            f"<tbody>{''.join(trs) or '<tr><td colspan=5>暂无盘口快照</td></tr>'}</tbody></table></div>"
        )

    t1_rows = "".join(
        f"<tr><td><b>{h(s['station_id'])}</b></td><td>{h(s['event_date'])}</td><td>{h(s['unit'])}</td>"
        f"<td class='num'>{s['n_live_asks']}/{s['n_buckets']}</td>"
        f"<td class='num'>${s['top1_ask_notional_usdc']:.2f}</td>"
        f"<td>{h(s['anchor_bucket'])} ({ '—' if s['anchor_bid'] is None else s['anchor_bid'] }/{ '—' if s['anchor_ask'] is None else s['anchor_ask'] })</td></tr>"
        for s in (t1.get("top_liquid_scopes") or [])
    )

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>温度新市场双线只读监控面板</title>
<style>
  body {{ background:#0d1117; color:#e6edf3; font:14px/1.5 -apple-system,BlinkMacSystemFont,sans-serif; margin:24px; }}
  h1 {{ font-size:20px; margin:0 0 6px; }} h2 {{ font-size:16px; margin:22px 0 10px; color:#d2a8ff; }}
  h3 {{ font-size:14.5px; margin:0 0 4px; }}
  .sub {{ color:#8b949e; font-size:12.5px; margin-bottom:10px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(420px,1fr)); gap:14px; }}
  .card {{ background:#161b22; border:1px solid #30363d; border-radius:8px; padding:14px; }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  th,td {{ padding:5px 6px; border-bottom:1px solid #21262d; text-align:left; }}
  th {{ color:#8b949e; font-weight:600; }}
  .num {{ text-align:right; font-variant-numeric:tabular-nums; font-family:ui-monospace,monospace; }}
  .pos {{ color:#3fb950; font-weight:600; }} .neg {{ color:#8b949e; }} .mut {{ color:#c9d1d9; }}
  .pill {{ display:inline-block; padding:2px 8px; border-radius:12px; background:#23863633; color:#3fb950; font-size:12px; }}
</style></head><body>
<h1>温度新市场双线只读监控面板 <span class="pill">只读零侵入侧车</span></h1>
<div class="sub">生成时间：{h(payload.get('generated_at_utc'))} · 5m 官方多档 L2 归档槽数：{arch.get('slots_accumulated',0)} 槽（{arch.get('rows',0)} 帧，最新 {h(arch.get('last_slot_utc'))}，14d 积累进度 {arch.get('accumulation_pct_14d',0)}%）</div>
<h2>赛道 II：NASA GISS 全球月度距平与最热排名（ERA5 实测至 {h(t2.get('era5_last_obs_date'))} + {len(nwp.get('ensemble_systems') or [])} 大全球集合 {nwp.get('forecast_days_count',0)}d 前瞻）</h2>
<div class="grid">{''.join(mkt_cards)}</div>
<h2>赛道 I：24 城 Daily T_min 盘口流动性前排（已结算对账 {h(t1.get('settled_parity_audit'))} · P0 -93.9 bps · Stage-A 6CH -770.1 bps）</h2>
<div class="card"><table><thead><tr><th>ICAO 站</th><th>事件日</th><th>单位</th><th>有卖盘桶</th><th>卖一总深度</th><th>主力桶 (Bid/Ask)</th></tr></thead>
<tbody>{t1_rows}</tbody></table></div>
</body></html>
"""


def write_monitor_sidecar(
    *,
    json_out: Path = DEFAULT_JSON_OUT,
    html_out: Path = DEFAULT_HTML_OUT,
    force_refresh_inputs: bool = False,
) -> dict[str, Any]:
    payload = build_monitor_payload(force_refresh_inputs=force_refresh_inputs)
    json_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_j = json_out.with_suffix(f".{os.getpid()}.tmp")
    tmp_j.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_j, json_out)

    html_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_h = html_out.with_suffix(f".{os.getpid()}.tmp")
    tmp_h.write_text(render_standalone_monitor_html(payload), encoding="utf-8")
    os.replace(tmp_h, html_out)
    return payload


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate read-only dual-track expansion temperature monitor JSON & HTML sidecar.")
    ap.add_argument("--json-out", type=Path, default=DEFAULT_JSON_OUT)
    ap.add_argument("--html-out", type=Path, default=DEFAULT_HTML_OUT)
    ap.add_argument("--force-refresh-inputs", action="store_true")
    args = ap.parse_args()
    payload = write_monitor_sidecar(
        json_out=args.json_out,
        html_out=args.html_out,
        force_refresh_inputs=args.force_refresh_inputs,
    )
    print(json.dumps({
        "ok": True,
        "generated_at_utc": payload["generated_at_utc"],
        "json_out": str(args.json_out),
        "html_out": str(args.html_out),
        "l2_slots": payload["l2_archiver"]["slots_accumulated"],
        "nwp_15d_days": payload["track2_macro_giss_loti"]["nwp_15d_trajectory"].get("forecast_days_count", 0),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
