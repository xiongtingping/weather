#!/usr/bin/env python3
"""Permanent, Strictly Read-Only Live-Regime Multi-Point L2 CLOB Replay Judge.

Upgrades offline CLOB replay from single end-of-hour snapshots (and synthetic 1-level
100-share Autumn L1 books) to the **true live continuous-scan multi-point L2 regime**:
  1. 100% REAL multi-level L2 official Polymarket CLOB WS books for ALL 60 days:
     - AUTUMN_49D (2026-09-23..2026-11-10; strict OOS AUTUMN_34D = 2026-10-08..2026-11-10)
       from cold_main (`basket_official_ws_snapshot.sqlite`)
     - WINTER_11D (2026-11-26..2026-12-09; strict OOS)
       from cold_main + cold_dec + hot_mws (`basket_official_ws_snapshot`)
  2. 3 intra-hour real L2 checkpoints per local hour H in [8..21]:
     - sub=0 (`H:03`, window [H:00, H:10]): captures morning window-open burst & early falling knives
     - sub=1 (`H:25`, window [H:11, H:35]): captures mid-hour / post-:20 report
     - sub=2 (`H:45`, window [H:36, H:58]): captures post-half-hour / end-of-hour state
  3. Strict-as-of causal METAR guard (`metar_raw_2yr_full_v1.sqlite` valid_utc <= book_obs_ts - 60s):
     - Recomputes `rmax_asof` and `ex_idx` strictly as-of each checkpoint's exact `obs_ts` (ZERO future leakage).
     - Selects `frame(H)` only when hour-H settling METAR already arrived <= `obs_ts - 60s`,
       else falls back causally to `frame(H-1)` (or skips when `max_evidence_lag_hours=0`).
  4. Strict-as-of pre-entry price trajectory / falling-knife features per bucket:
     - `ask_drop_60m`, `ask_drop_30m`, `ask_drop_prev`, `mid_drop_60m` (<= 0 means market fell before entry).
  5. Strictly imports production `seb_edge_stop_lane.py`, `obs_vs_fc_shift_lane.py`, and
     `strategy_lanes.py` (ZERO duplicated equations, ZERO edits to live configs/SSOT).

Usage:
  /Users/xiong/weather_hot/.venv/bin/python scripts/replay_live_regime_clob.py --build
  /Users/xiong/weather_hot/.venv/bin/python scripts/replay_live_regime_clob.py --audit
  /Users/xiong/weather_hot/.venv/bin/python scripts/replay_live_regime_clob.py --ablate
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import pickle
import re
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

for _ek in ("OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_ek, "1")

import numpy as np

ROOT = Path("/Users/xiong/weather_ssd")
HOT = Path("/Users/xiong/weather_hot")
COLD_WS_DIR = Path("/Volumes/weather_data/weather_cold/ssot_rows")
COLD_MAIN_WS = COLD_WS_DIR / "basket_official_ws_snapshot.sqlite"
COLD_DEC_WS = COLD_WS_DIR / "basket_official_ws_snapshot_2026_12.sqlite"
HOT_MWS_WS = HOT / "market_ws_official_evidence.sqlite"
ARCHIVE_DB = HOT / "archive.db"
METAR_2YR_DB = HOT / "cache" / "metar_raw_2yr_full_v1.sqlite"
META_PATH = ROOT / "config/stations/station_archetypes_and_regimes_v1.json"

V23_FRESH_PKL = Path("/Users/xiong/.gemini/antigravity/brain/a7ce077f-d95a-4218-a172-3fd466729251/scratch/stage_c_cross_season_clob_v23_fresh.pkl")
SKELETON_CACHE_PKL = HOT / "cache" / "live_regime_l2_clob_60d.pkl"
DEFAULT_CACHE_PKL = HOT / "cache" / "live_regime_l2_clob_60d_current.pkl"
CURRENT_MANIFEST_JSON = HOT / "cache" / "live_regime_l2_clob_current.json"
POST_CUTOFF_PANEL_PKL = HOT / "cache" / "live_regime_l2_post_cutoff_oos_current.pkl"


def classify_window_oos_status(
    days: Sequence[str],
    *,
    physics_train_cutoff: str | None,
    pool_train_cutoff: str | None,
) -> str:
    """Classify whether an L2 evaluation date set is genuinely post-cutoff OOS vs overlapping Stage-A/B pool training."""
    ds = [str(d) for d in days if d]
    if not ds:
        return "EMPTY_WINDOW"
    min_d = min(ds)
    phys_cut = str(physics_train_cutoff or "").strip()
    pool_cut = str(pool_train_cutoff or "").strip()
    if pool_cut and min_d <= pool_cut:
        return "IN_SAMPLE_POOL_OVERLAP"
    if phys_cut and min_d <= phys_cut:
        return "IN_SAMPLE_PHYSICS_OVERLAP"
    return "STRICT_POST_CUTOFF_OOS"


def resolve_panel_train_cutoffs(panel: Mapping[str, Any]) -> tuple[str, str]:
    """Return `(physics_train_cutoff, pool_train_cutoff)` from the panel metadata or active SEB artifact."""
    phys_c = str(panel.get("physics_train_cutoff") or "").strip()
    pool_c = str(panel.get("pool_train_cutoff") or "").strip()
    if phys_c and pool_c:
        return phys_c, pool_c
    art = _load_panel_artifact(panel)
    if isinstance(art, Mapping):
        phys_c = phys_c or str(art.get("physics_train_cutoff") or "").strip()
        pool_c = pool_c or str(art.get("pool_train_cutoff") or "").strip()
    if not (phys_c and pool_c):
        try:
            mp = json.loads((ROOT / "config" / "trading" / "mos_bayes_production_v1.json").read_text(encoding="utf-8"))
            ap = (ROOT / str(mp["seb_artifact_path"])).resolve()
            if ap.is_file():
                adoc = json.loads(ap.read_text(encoding="utf-8"))
                phys_c = phys_c or str(adoc.get("physics_train_cutoff") or "").strip()
                pool_c = pool_c or str(adoc.get("pool_train_cutoff") or "").strip()
        except Exception:
            pass
    return phys_c, pool_c


def resolve_default_l2_panel_path(*, auto_rebuild: bool = True) -> Path:
    """Resolve the active version-synced L2 panel matching `mos_bayes_production_v1.json` SHA256."""
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import build_live_regime_l2_v29_panel as _sync
    return _sync.sync_active_l2_panel(auto_rebuild=auto_rebuild)

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target.metar_precision import (
    REMARK_RESOLUTION_C,
    WHOLE_DEGREE_RESOLUTION_C,
    official_temperature_c,
)
from bayes_basket_target.metar_trajectory import (
    hard_bound_excluded_buckets,
    quantization_safe_hard_bound_c,
)
from bayes_basket_target.settlement_basis import report_settles
from bayes_basket_target.strategy_lanes import load_strategy_lanes, resolve_kelly_leg_sizing


SUB_TARGETS = (
    (0, 3, 0, 10),    # sub=0: :00..:10, target :03
    (1, 25, 11, 35),  # sub=1: :11..:35, target :25
    (2, 45, 36, 58),  # sub=2: :36..:58, target :45
)

RETIRED_STATIONS = frozenset({"KBKF"})

CLUSTERS_5 = {
    "C1_COAST": (
        "KLAX", "KSFO", "FACT", "LLBG", "LTFM", "RJTT", "RCSS", "RKSI", "NZWN", "OEJN", "KLGA",
        "CYYZ", "EGLC", "EHAM", "KHOU", "KORD", "KSEA", "RKPK", "RPLL", "SAEZ", "WMKK", "WSSS", "ZSPD", "ZSQD",
    ),
    "C2_BASIN": ("ZUCK", "ZUUU", "ZHHH", "LIMC"),
    "C3_HIGHLAND": ("MMMX", "KDEN", "LTAC", "SBGR", "LEMD", "ZBAA"),
    "C4_HIGHLAT": ("EDDM", "EFHK", "EPWA", "LFPB", "UUWW"),
    "C5_DRYLINE_MONSOON": ("KAUS", "KDAL", "KATL", "VILK", "OPKC", "MPMG", "ZGGG", "ZGSZ", "KMIA"),
}
ST_TO_CLUSTER5 = {st: cname for cname, sts in CLUSTERS_5.items() for st in sts}


def _parse_iso(ts: str) -> datetime:
    s = str(ts).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _normalize_l2_book(raw_rows: list[dict[str, Any]], ordered: list[str], top_n: int = 3) -> dict[str, Any]:
    """Parse real multi-level L2 WS book aligned to `ordered` into compact tuples (bounded RSS <150MB)."""
    by_bkt: dict[str, dict[str, Any]] = {}
    for r in raw_rows:
        if isinstance(r, dict) and r.get("bucket") is not None:
            by_bkt[str(r["bucket"])] = r
    ticks: list[float] = []
    ask_lvls_all: list[tuple[tuple[float, float], ...]] = []
    bid_lvls_all: list[tuple[tuple[float, float], ...]] = []
    asks: list[float | None] = []
    bids: list[float | None] = []
    ask_depth_usd: list[float] = []
    bid_depth_sh: list[float] = []
    for b in ordered:
        r = by_bkt.get(b)
        if not r:
            ticks.append(0.01)
            ask_lvls_all.append(())
            bid_lvls_all.append(())
            asks.append(None)
            bids.append(None)
            ask_depth_usd.append(0.0)
            bid_depth_sh.append(0.0)
            continue
        tick = float(r.get("price_tick_size") or 0.01)
        ask_lvls: list[tuple[float, float]] = []
        for lv in (r.get("ask_levels") or ()):
            try:
                px, sh = float(lv["price"]), float(lv["shares"])
                if 0.0 < px < 1.0 and sh > 0.0:
                    ask_lvls.append((round(px, 4), round(sh, 4)))
            except Exception:
                pass
        ask_lvls.sort(key=lambda x: x[0])
        ask_t = tuple(ask_lvls[:top_n])
        bid_lvls: list[tuple[float, float]] = []
        for lv in (r.get("bid_levels") or ()):
            try:
                px, sh = float(lv["price"]), float(lv["shares"])
                if 0.0 < px < 1.0 and sh > 0.0:
                    bid_lvls.append((round(px, 4), round(sh, 4)))
            except Exception:
                pass
        bid_lvls.sort(key=lambda x: -x[0])
        bid_t = tuple(bid_lvls[:2])
        ba = ask_t[0][0] if ask_t else None
        bb = bid_t[0][0] if bid_t else None
        dep_usd = round(ask_t[0][0] * ask_t[0][1], 4) if ask_t else 0.0
        b_sh = round(bid_t[0][1], 4) if bid_t else 0.0
        ticks.append(tick)
        ask_lvls_all.append(ask_t)
        bid_lvls_all.append(bid_t)
        asks.append(ba)
        bids.append(bb)
        ask_depth_usd.append(dep_usd)
        bid_depth_sh.append(b_sh)
    return {
        "asks": tuple(asks),
        "bids": tuple(bids),
        "ask_depth_usd": tuple(ask_depth_usd),
        "bid_depth_sh": tuple(bid_depth_sh),
        "ticks": tuple(ticks),
        "ask_lvls": tuple(ask_lvls_all),
        "bid_lvls": tuple(bid_lvls_all),
    }


def materialize_book_rows(ordered: Sequence[str], bk: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Materialize production-schema `book_rows` (including `ask_drop_60m` & `mid_drop_60m`) from compact tuple L2 book."""
    if "book_rows" in bk:
        return list(bk["book_rows"])
    ticks = bk["ticks"]
    ask_lvls = bk["ask_lvls"]
    bid_lvls = bk["bid_lvls"]
    drop60 = bk.get("ask_drop_60m") or ()
    mid_drop60 = bk.get("mid_drop_60m") or ()
    has_d60 = len(drop60) == len(ordered)
    has_md60 = len(mid_drop60) == len(ordered)
    return [
        {
            "bucket": str(b),
            "price_tick_size": float(ticks[i]),
            "ask_available": bool(ask_lvls[i]),
            "ask_levels": [{"price": px, "shares": sh} for px, sh in ask_lvls[i]],
            "bid_levels": [{"price": px, "shares": sh} for px, sh in bid_lvls[i]],
            "ask_drop_60m": float(drop60[i]) if has_d60 else 0.0,
            "mid_drop_60m": float(mid_drop60[i]) if has_md60 else (float(drop60[i]) if has_d60 else 0.0),
        }
        for i, b in enumerate(ordered)
    ]


def _match_hours_slot_ready(
    metar_ts_list: Sequence[float],
    *,
    axis_h_ts: float,
    cutoff_ts: float,
) -> bool:
    """Exact production `mos_prefix_acceptance.match_hours` slot-H availability check.

    Routine METARs across the 49-station fleet arrive at `:00`, `:40–:45` (MMMX), or
    `:50–:56` (EU/UK/ME/US ASOS). Under `match_hours`, any report valid in
    `[axis[H] - 1500s, min(cutoff_ts, axis[H] + 1800s)]` belongs to hour slot `H`
    (never truncated to `H-1` by `int(loc.hour)`).
    """
    hi_ts = min(float(cutoff_ts), float(axis_h_ts) + 1800.0)
    lo_ts = float(axis_h_ts) - 1500.0
    if hi_ts < lo_ts:
        return False
    for ts in metar_ts_list:
        if ts > hi_ts:
            break
        if ts >= lo_ts:
            return True
    return False


def _matched_metar_hour_asof(
    metar_ts_list: Sequence[float],
    *,
    d_obj: Any,
    tz: ZoneInfo,
    H: int,
    cutoff_ts: float,
) -> int | None:
    """Return the freshest local slot hour `<= H` whose METAR landed `<= cutoff_ts` via `match_hours`."""
    for cand_h in (H, H - 1):
        if cand_h < 0:
            continue
        ax_ts = datetime(d_obj.year, d_obj.month, d_obj.day, cand_h, 0, tzinfo=tz).timestamp()
        if _match_hours_slot_ready(metar_ts_list, axis_h_ts=ax_ts, cutoff_ts=cutoff_ts):
            return cand_h
    return None


def build_causal_slot_arrival_map(
    panel: Mapping[str, Any],
    meta_all: Mapping[str, Any] | None = None,
    *,
    metar_db_path: Path = METAR_2YR_DB,
) -> dict[tuple[str, str, int, int], int | None]:
    """Compute canonical `match_hours`-aligned `matched_metar_h` per `(st, day, H, sub)`."""
    mp_books = panel.get("mp_books") or {}
    if not mp_books:
        return {}
    # Fast-path: reuse pre-attached `matched_metar_h` when every checkpoint already carries it
    if all("matched_metar_h" in bk for bk in mp_books.values()):
        return {k: bk.get("matched_metar_h") for k, bk in mp_books.items()}
    if not metar_db_path.exists() and not ARCHIVE_DB.exists():
        return {}
    if meta_all is None:
        meta_all = json.loads(META_PATH.read_text())["stations"]
    sd_meta = panel["sd_meta"]
    metar_by_sd = _load_metar_day_series(
        list(sd_meta.keys()),
        meta_all,
        archive_db_path=ARCHIVE_DB if metar_db_path == METAR_2YR_DB else Path("/nonexistent_archive_override"),
        metar_db_path=metar_db_path,
    )
    zi_cache: dict[str, ZoneInfo] = {}
    for st, _ in sd_meta:
        tz_s = str((meta_all.get(st) or {}).get("settlement_timezone") or "UTC")
        if tz_s not in zi_cache:
            zi_cache[tz_s] = ZoneInfo(tz_s)
    metar_ts_by_sd: dict[tuple[str, str], list[float]] = {
        sd_k: [float(item[0]) for item in series]
        for sd_k, series in metar_by_sd.items()
    }

    out: dict[tuple[str, str, int, int], int | None] = {}
    d_cache: dict[str, Any] = {}
    for (st, d, H, sub), bk in mp_books.items():
        if "obs_ts" not in bk:
            continue
        tz_s = str((meta_all.get(st) or {}).get("settlement_timezone") or "UTC")
        tz = zi_cache[tz_s]
        d_obj = d_cache.get(d)
        if d_obj is None:
            d_obj = datetime.fromisoformat(d).date()
            d_cache[d] = d_obj
        out[(st, d, H, sub)] = _matched_metar_hour_asof(
            metar_ts_by_sd.get((st, d), ()),
            d_obj=d_obj,
            tz=tz,
            H=H,
            cutoff_ts=float(bk["obs_ts"]) - 60.0,
        )
    return out


def resolve_checkpoint_evidence_hour(
    bk: Mapping[str, Any],
    *,
    key: tuple[str, str, int, int],
    max_evidence_lag_hours: int = 0,
    slot_h_map: Mapping[tuple[str, str, int, int], int | None] | None = None,
) -> int | None:
    """Resolve strictly-causal evidence hour under `match_hours` & `max_evidence_lag_hours` (no `sub==0` bypass)."""
    H = int(key[2])
    if "matched_metar_h" in bk:
        ev_h = bk.get("matched_metar_h")
    elif slot_h_map is not None and key in slot_h_map:
        ev_h = slot_h_map[key]
    else:
        ev_h = bk.get("last_metar_h")
    if ev_h is None:
        return None
    ev_i = int(ev_h)
    lag = H - ev_i
    if lag < 0 or lag > max(0, int(max_evidence_lag_hours)):
        return None
    return ev_i


def frame_leaks_future_vs_book(
    fr: Mapping[str, Any],
    bk: Mapping[str, Any],
    *,
    H: int,
) -> str | None:
    """Return a non-empty leak reason if frame `fr` contains future observations vs book `bk`.

    Enforces four zero-future-leakage invariants on real L2 checkpoints:
      1. `future_dead_bucket`: `fr["ex_idx"]` already zeroed a bucket still alive in `bk["causal_ex_idx"]`.
      2. `future_rmax_c`: `fr["rmax_c"] > bk["rmax_asof"] + 1e-6`.
      3. `future_metar_clock`: `fr["eff_local_hour"] > H + local_minute / 60.0 + 1e-4`.
      4. `future_p0_decision_ts`: `fr["p0_decision_ts"] > bk["obs_ts"] + 1e-6` (or `fr["p1_decision_ts"] > bk["obs_ts"] + 1e-6`).
    """
    obs_ts_bk = bk.get("obs_ts")
    if obs_ts_bk is not None:
        p0_dec_ts = fr.get("p0_decision_ts")
        if p0_dec_ts is not None:
            try:
                if float(p0_dec_ts) > float(obs_ts_bk) + 1e-6:
                    return "future_p0_decision_ts"
            except (TypeError, ValueError):
                pass
        p1_dec_ts = fr.get("p1_decision_ts")
        if p1_dec_ts is not None:
            try:
                if float(p1_dec_ts) > float(obs_ts_bk) + 1e-6:
                    return "future_p1_decision_ts"
            except (TypeError, ValueError):
                pass
    rm_bk = bk.get("rmax_asof")
    if rm_bk is not None:
        ex_fr = {int(x) for x in (fr.get("ex_idx") or ())}
        ex_bk = {int(x) for x in (bk.get("causal_ex_idx") or ())}
        if ex_fr - ex_bk:
            return "future_dead_bucket"
        rm_fr = fr.get("rmax_c")
        if rm_fr is not None and float(rm_fr) > float(rm_bk) + 1e-6:
            return "future_rmax_c"
    eff_lh = fr.get("eff_local_hour")
    loc_min = bk.get("local_minute")
    if eff_lh is not None and loc_min is not None:
        try:
            eff_f = float(eff_lh)
            bk_lh = float(H) + float(loc_min) / 60.0
            if math.isfinite(eff_f) and eff_f > bk_lh + 1e-4:
                return "future_metar_clock"
        except (TypeError, ValueError):
            pass
    return None


def resolve_causal_checkpoint_frame(
    frames: Mapping[tuple[str, str, int], Mapping[str, Any]],
    bk: Mapping[str, Any],
    *,
    key: tuple[str, str, int, int],
    max_evidence_lag_hours: int = 0,
    slot_h_map: Mapping[tuple[str, str, int, int], int | None] | None = None,
    frames_early: Mapping[tuple[str, str, int], Mapping[str, Any]] | None = None,
) -> tuple[int, Mapping[str, Any]] | tuple[None, None]:
    """Resolve `(ev_h, fr)` strictly causally: never admit a frame containing intra-hour future obs.

    When `frames_early` (built at H:03 with sat_locked=1) is supplied on a Zero-Leakage Panel v2:
      - `sub == 0` (:03) strictly uses `frames_early` (never peeks at H:25 METAR/satellite!).
      - `sub == 1` (:25) tries `frames` (H:25) first, falling back to `frames_early` (H:03) if an
        intra-hour SPECI arrived between book `obs_ts` and H:25.
    """
    st, day, H_raw, sub_raw = key
    H = int(H_raw)
    sub = int(sub_raw)
    ev_h = resolve_checkpoint_evidence_hour(
        bk, key=key, max_evidence_lag_hours=max_evidence_lag_hours, slot_h_map=slot_h_map
    )
    if ev_h is None:
        return None, None
    max_lag = max(0, int(max_evidence_lag_hours))
    cand_h = int(ev_h)
    while cand_h >= 0 and (H - cand_h) <= max_lag:
        cands: list[Mapping[str, Any] | None] = []
        if cand_h == H and isinstance(bk.get("causal_frame_override"), Mapping):
            cands.append(bk["causal_frame_override"])
        if frames_early is not None and sub == 0 and cand_h == H:
            cands.append(frames_early.get((st, day, cand_h)))
        elif frames_early is not None and sub == 1 and cand_h == H:
            cands.extend([frames.get((st, day, cand_h)), frames_early.get((st, day, cand_h))])
        else:
            cands.append(frames.get((st, day, cand_h)))
        for fr in cands:
            if fr is not None and frame_leaks_future_vs_book(fr, bk, H=H) is None:
                return cand_h, fr
        cand_h -= 1
    return None, None


def attach_joint_auxiliary_fields(joint: Mapping[str, Any] | None, fr: Mapping[str, Any]) -> dict[str, Any] | None:
    """Attach canonical physical fields required by `select_seb_bsm_p1_action`."""
    if joint is None:
        return None
    out = dict(joint)
    pure_p1 = bool(out.get("pure_p1_mode"))
    for dst_k, src_k in (
        ("tau", "tau"),
        ("hours_to_peak", "hours_to_peak"),
        ("p_peak_locked", "p_peak_locked"),
        ("peak_regime", "peak_regime"),
        ("post_pk_adv", "post_pk_adv"),
        ("rmax_c", "rmax_c"),
        ("cooling_from_peak_c", "raw_cool_c"),
        ("p0_mu_c", "p0_mu_c"),
    ):
        if dst_k == "p_peak_locked" and pure_p1 and out.get("p_peak_locked") is not None:
            continue
        if src_k in fr and fr[src_k] is not None:
            out[dst_k] = fr[src_k]
    return out


_METAR_BODY_STOP = frozenset({"RMK", "TREND", "BECMG", "TEMPO", "NOSIG", "PROB30", "PROB40"})
_METAR_TD_RE = re.compile(r"^(M?\d{2}|/{1,2})/(M?\d{2}|/{1,2})$")
_METAR_CCA_RE = re.compile(r"^CC[A-Z]$")


def _decode_settling_metar_entry(
    *,
    station: str,
    valid_utc: str,
    raw_text: str | None,
    fallback_tmp_c: float | None,
    reported_type: str | None,
    tz: ZoneInfo,
    allowed_days: set[str],
) -> tuple[str, tuple[float, int, float, float]] | None:
    """Decode one raw observation with Charter-276 `report_settles` & RMK tenths vs 1°C resolution parity."""
    raw_s = str(raw_text or "").strip()
    eff_type: str
    tc: float | None = None
    res_c: float = WHOLE_DEGREE_RESOLUTION_C
    if raw_s:
        toks = raw_s.rstrip("=").split()
        stop_i = next((i for i, t in enumerate(toks) if t in _METAR_BODY_STOP), len(toks))
        body = toks[:stop_i]
        if "NIL" in body or "COR" in body or any(_METAR_CCA_RE.fullmatch(t) for t in body[:5]):
            return None
        is_speci = (str(reported_type or "").strip().upper() == "SPECI") or (
            bool(toks) and toks[0].upper() == "SPECI"
        )
        eff_type = "SPECI" if is_speci else "METAR"
        whole_c: int | None = None
        for tok in body:
            m_td = _METAR_TD_RE.match(tok)
            if m_td is not None:
                t_part = m_td.group(1)
                if t_part.startswith("/"):
                    return None
                whole_c = -int(t_part[1:]) if t_part.startswith("M") else int(t_part)
                break
        if whole_c is None:
            if fallback_tmp_c is None or not math.isfinite(float(fallback_tmp_c)):
                return None
            whole_c = int(round(float(fallback_tmp_c)))
        tc_val, res_val = official_temperature_c(raw_s, whole_degree_c=whole_c)
        tc = float(tc_val)
        res_c = float(res_val)
    else:
        if fallback_tmp_c is None or not math.isfinite(float(fallback_tmp_c)):
            return None
        tc = float(fallback_tmp_c)
        eff_type = "SPECI" if str(reported_type or "").strip().upper() == "SPECI" else "METAR"
        res_c = REMARK_RESOLUTION_C if abs(tc - round(tc)) > 1e-6 else WHOLE_DEGREE_RESOLUTION_C

    if tc is None:
        return None
    dt = _parse_iso(valid_utc)
    loc = dt.astimezone(tz)
    d_loc = loc.strftime("%Y-%m-%d")
    if d_loc not in allowed_days:
        return None
    if not report_settles(station, d_loc, eff_type):
        return None
    return d_loc, (dt.timestamp(), int(loc.hour), float(tc), float(res_c))


def _load_metar_day_series(
    stations_days: Sequence[tuple[str, str]],
    meta_all: Mapping[str, Any],
    *,
    archive_db_path: Path = ARCHIVE_DB,
    metar_db_path: Path = METAR_2YR_DB,
) -> dict[tuple[str, str], list[tuple[float, int, float, float]]]:
    """Load strictly-causal settling METAR `(valid_ts, local_hour, temp_c, resolution_c)` per `(station, day)`.

    Prefers the dedicated SSD sidecar `METAR_2YR_DB` (zero live `archive.db` read IOPS) and falls back
    to `archive_db_path` for any uncovered station-days or synthetic unit-test DBs.
    Enforces Charter 276 (`report_settles`), NIL/COR rejection, and canonical sub-degree (`0.1°C` RMK T)
    vs whole-degree (`1.0°C`) resolution parity with `mos_bayes_runtime.read_scope` & `build_zero_leakage_panel_v2`.
    """
    t0 = time.time()
    by_st_days: dict[str, set[str]] = defaultdict(set)
    for st, d in stations_days:
        by_st_days[st].add(d)

    out: dict[tuple[str, str], list[tuple[float, int, float, float]]] = defaultdict(list)
    zi_cache: dict[str, ZoneInfo] = {}
    mcon = (
        sqlite3.connect(f"file:{metar_db_path}?mode=ro", uri=True, timeout=15.0)
        if metar_db_path.is_file()
        else None
    )
    if mcon is not None:
        mcon.execute("PRAGMA query_only=ON")
    acon: sqlite3.Connection | None = None

    try:
        m_has_raw = False
        m_has_rtype = False
        if mcon is not None:
            m_cols = {str(r[1]) for r in mcon.execute("PRAGMA table_info(metar_full_reports)")}
            m_has_raw = "raw_text" in m_cols
            m_has_rtype = "report_type" in m_cols
        raw_sel = "raw_text" if m_has_raw else "NULL AS raw_text"
        rtype_sel = "report_type" if m_has_rtype else "NULL AS report_type"

        for st, dset in sorted(by_st_days.items()):
            tz_s = str((meta_all.get(st) or {}).get("settlement_timezone") or ("America/Denver" if st == "KBKF" else "UTC"))
            if tz_s not in zi_cache:
                zi_cache[tz_s] = ZoneInfo(tz_s)
            tz = zi_cache[tz_s]
            d_min = min(dset)
            d_max = max(dset)
            t_lo = (datetime.fromisoformat(d_min) - timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z")
            t_hi = (datetime.fromisoformat(d_max) + timedelta(days=2)).strftime("%Y-%m-%dT00:00:00Z")

            loaded_days: set[str] = set()
            untyped_post276_days: set[str] = set()
            if mcon is not None:
                by_ts_m: dict[float, tuple[str, tuple[float, int, float, float]]] = {}
                for v_utc, tmp_c, raw_txt, rtype in mcon.execute(
                    f"SELECT valid_utc, tmp_c, {raw_sel}, {rtype_sel} FROM metar_full_reports "
                    "WHERE station=? AND valid_utc>=? AND valid_utc<=? AND tmp_c IS NOT NULL ORDER BY valid_utc ASC",
                    (st, t_lo, t_hi),
                ):
                    if not raw_txt and not rtype and str(v_utc)[:10] >= "2026-10-22":
                        dt_u = _parse_iso(str(v_utc)).astimezone(tz)
                        d_u = dt_u.strftime("%Y-%m-%d")
                        if d_u >= "2026-10-23" and d_u in dset:
                            untyped_post276_days.add(d_u)
                            continue
                    parsed = _decode_settling_metar_entry(
                        station=st,
                        valid_utc=str(v_utc),
                        raw_text=raw_txt,
                        fallback_tmp_c=tmp_c,
                        reported_type=rtype,
                        tz=tz,
                        allowed_days=dset,
                    )
                    if parsed is not None:
                        by_ts_m[parsed[1][0]] = parsed
                for d_loc, entry in sorted(by_ts_m.values(), key=lambda x: x[1][0]):
                    if d_loc in untyped_post276_days:
                        continue
                    out[(st, d_loc)].append(entry)
                    loaded_days.add(d_loc)

            missing_days = (dset - loaded_days) | untyped_post276_days
            if missing_days and archive_db_path.is_file():
                if acon is None:
                    acon = sqlite3.connect(f"file:{archive_db_path}?mode=ro", uri=True, timeout=15.0)
                    acon.execute("PRAGMA query_only=ON")
                by_ts_arch: dict[float, tuple[str, tuple[float, int, float, float]]] = {}
                for rtype, v_utc, rep_c, raw_txt in acon.execute(
                    """
                    SELECT report_type, valid_at, reported_temperature_c, raw_text
                    FROM reported_trajectory_observations
                    WHERE source_lane='awc' AND station_id=? AND valid_at>=? AND valid_at<=?
                      AND correction_suspected=0
                    ORDER BY valid_at ASC, canonical_committed_at ASC
                    """,
                    (st, t_lo, t_hi),
                ):
                    parsed = _decode_settling_metar_entry(
                        station=st,
                        valid_utc=str(v_utc),
                        raw_text=raw_txt,
                        fallback_tmp_c=rep_c,
                        reported_type=rtype,
                        tz=tz,
                        allowed_days=missing_days,
                    )
                    if parsed is not None:
                        by_ts_arch[parsed[1][0]] = parsed
                for d_loc, entry in sorted(by_ts_arch.values(), key=lambda x: x[1][0]):
                    out[(st, d_loc)].append(entry)
    finally:
        if mcon is not None:
            mcon.close()
        if acon is not None:
            acon.close()

    for sd_k in out:
        out[sd_k].sort(key=lambda x: x[0])
    print(f"[METAR] Loaded {sum(len(v) for v in out.values())} settling obs across {len(out)} station-days in {time.time()-t0:.1f}s", flush=True)
    return dict(out)


def causal_metar_bounds_asof(
    m_series: Sequence[tuple[Any, ...]],
    hi_map: Mapping[str, float | None],
    *,
    cutoff_ts: float,
) -> tuple[float | None, float | None, int | None, float | None]:
    """Compute `(rmax_asof, hard_bound_asof, last_m_h, last_m_ts)` strictly `<= cutoff_ts`.

    Applies `quantization_safe_hard_bound_c` per report resolution (`0.1°C` RMK T-group vs `1.0°C`
    whole-degree body) so non-1°C ladders (such as US 2°F markets) never falsely hard-exclude a
    live winning bucket from a whole-degree rounded observation.
    """
    rmax_asof: float | None = None
    hard_bound_asof: float | None = None
    last_m_h: int | None = None
    last_m_ts: float | None = None
    for item in m_series:
        mts = float(item[0])
        if mts > cutoff_ts:
            break
        mh = int(item[1])
        tc = float(item[2])
        res_c = (
            float(item[3])
            if len(item) >= 4 and item[3] is not None
            else (REMARK_RESOLUTION_C if abs(tc - round(tc)) > 1e-6 else WHOLE_DEGREE_RESOLUTION_C)
        )
        safe_b = float(quantization_safe_hard_bound_c(tc, hi_map, resolution_c=res_c))
        if rmax_asof is None or tc > rmax_asof:
            rmax_asof = tc
        if hard_bound_asof is None or safe_b > hard_bound_asof:
            hard_bound_asof = safe_b
        last_m_h = mh
        last_m_ts = mts
    return rmax_asof, hard_bound_asof, last_m_h, last_m_ts


def _extract_multipoint_l2_books(
    sd_meta: Mapping[tuple[str, str], Mapping[str, Any]],
    meta_all: Mapping[str, Any],
) -> dict[tuple[str, str, int, int], dict[str, Any]]:
    """Fast 2-phase covering-index + sorted-rowid extraction of 3 intra-hour real L2 books
    per (station, day, local_hour in 8..21) across cold_main + cold_dec + hot_mws.
    """
    t0 = time.time()
    zi_cache: dict[str, ZoneInfo] = {}

    def get_zi(st: str) -> ZoneInfo:
        tz_s = str((meta_all.get(st) or {}).get("settlement_timezone") or "UTC")
        if tz_s not in zi_cache:
            zi_cache[tz_s] = ZoneInfo(tz_s)
        return zi_cache[tz_s]

    # Route each day to its authoritative real L2 WS DB
    day_to_sds: dict[str, list[str]] = defaultdict(list)
    for st, d in sorted(sd_meta.keys()):
        day_to_sds[d].append(st)

    sources = [
        ("cold_main", COLD_MAIN_WS, [d for d in sorted(day_to_sds) if d <= "2026-12-03"]),
        ("cold_dec", COLD_DEC_WS, [d for d in sorted(day_to_sds) if "2026-12-04" <= d <= "2026-12-08"]),
        ("hot_mws", HOT_MWS_WS, [d for d in sorted(day_to_sds) if d >= "2026-12-08"]),
    ]

    books_out: dict[tuple[str, str, int, int], dict[str, Any]] = {}
    for src_name, db_path, days in sources:
        if not days or not db_path.exists():
            continue
        t_src = time.time()
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30.0)
        # Phase 1: Covering-index scan (station_id, event_date, state, observed_at) -> pick rowids ONLY
        chosen_rowids: dict[int, tuple[str, str, int, int, float, str, int]] = {}
        for d in days:
            d_obj = datetime.fromisoformat(d).date()
            for st in day_to_sds[d]:
                tz = get_zi(st)
                # Include 07:00..21:59 so H=8..21 all have 60m lookback!
                t_day0 = datetime(d_obj.year, d_obj.month, d_obj.day, 7, 0, tzinfo=tz).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
                t_day1 = datetime(d_obj.year, d_obj.month, d_obj.day, 21, 59, 59, tzinfo=tz).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
                best_for_sd: dict[tuple[int, int], tuple[float, int, float, str, int]] = {}
                for rid, obs_at in con.execute(
                    "SELECT rowid, observed_at FROM basket_official_ws_snapshot "
                    "WHERE station_id=? AND event_date=? AND state='COMMITTED' "
                    "AND observed_at>=? AND observed_at<=? ORDER BY observed_at ASC",
                    (st, d, t_day0, t_day1),
                ):
                    dt = _parse_iso(obs_at)
                    loc = dt.astimezone(tz)
                    if loc.date() != d_obj:
                        continue
                    H, m = int(loc.hour), int(loc.minute)
                    if not (7 <= H <= 21):
                        continue
                    sub = 0 if m <= 10 else (1 if m <= 35 else 2)
                    tgt = 3 if sub == 0 else (25 if sub == 1 else 45)
                    score = abs((m + loc.second / 60.0) - tgt)
                    k_hs = (H, sub)
                    cur = best_for_sd.get(k_hs)
                    if cur is None or score < cur[0]:
                        best_for_sd[k_hs] = (score, int(rid), dt.timestamp(), str(obs_at), m)
                for (H, sub), (_sc, rid, obs_ts, obs_iso, minute) in best_for_sd.items():
                    if (st, d, H, sub) not in books_out:
                        chosen_rowids[rid] = (st, d, H, sub, obs_ts, obs_iso, minute)
        t_idx = time.time() - t_src
        print(f"  [{src_name}] Phase-1 covering-index: {len(days)} days -> {len(chosen_rowids)} checkpoints in {t_idx:.1f}s", flush=True)

        # Phase 2: Globally sorted rowid ASC sequential fetch of buckets_json!
        sorted_rids = sorted(chosen_rowids.keys())
        fetched = 0
        t_f0 = time.time()
        chunk_sz = 500
        for i in range(0, len(sorted_rids), chunk_sz):
            chunk = sorted_rids[i : i + chunk_sz]
            ph = ",".join("?" for _ in chunk)
            for rid, bj in con.execute(
                f"SELECT rowid, buckets_json FROM basket_official_ws_snapshot WHERE rowid IN ({ph})",
                chunk,
            ):
                if not bj:
                    continue
                st, d, H, sub, obs_ts, obs_iso, minute = chosen_rowids[int(rid)]
                ordered = list(sd_meta[(st, d)]["ordered"])
                try:
                    raw_rows = json.loads(bj)
                except Exception:
                    continue
                if not isinstance(raw_rows, list) or not raw_rows:
                    continue
                norm = _normalize_l2_book(raw_rows, ordered, top_n=5)
                norm["obs_ts"] = obs_ts
                norm["obs_iso"] = obs_iso
                norm["local_minute"] = minute
                books_out[(st, d, H, sub)] = norm
                fetched += 1
            if (i // chunk_sz) % 40 == 39:
                print(f"    [{src_name}] fetched {fetched}/{len(sorted_rids)} books ({time.time()-t_f0:.1f}s)...", flush=True)
        con.close()
        print(f"  [{src_name}] Phase-2 sequential L2 fetch done: {fetched} real L2 books in {time.time()-t_f0:.1f}s", flush=True)

    print(f"[L2 BOOKS] Total extracted: {len(books_out)} multi-point real L2 books in {time.time()-t0:.1f}s", flush=True)
    return books_out


def _attach_price_momentum_and_causal_metar(
    mp_books: dict[tuple[str, str, int, int], dict[str, Any]],
    sd_meta: Mapping[tuple[str, str], Mapping[str, Any]],
    metar_by_sd: Mapping[tuple[str, str], list[tuple[float, int, float]]],
    meta_all: Mapping[str, Any] | None = None,
) -> None:
    """Attach strictly-causal pre-entry price drops (falling-knife features), causal METAR rmax_asof,
    and canonical `match_hours`-aligned `matched_metar_h`."""
    t0 = time.time()
    if meta_all is None:
        meta_all = json.loads(META_PATH.read_text())["stations"]
    zi_cache: dict[str, ZoneInfo] = {}
    by_sd: dict[tuple[str, str], list[tuple[int, int, dict[str, Any]]]] = defaultdict(list)
    for (st, d, H, sub), bk in mp_books.items():
        by_sd[(st, d)].append((H, sub, bk))

    for (st, d), items in by_sd.items():
        items.sort(key=lambda x: x[2]["obs_ts"])
        ordered = list(sd_meta[(st, d)]["ordered"])
        ivs = dict(zip(ordered, sd_meta[(st, d)]["intervals"]))
        hi_map = {b: ivs[b][1] for b in ordered}
        K = len(ordered)
        m_series = metar_by_sd.get((st, d), ())
        m_ts_list = [x[0] for x in m_series]
        tz_s = str((meta_all.get(st) or {}).get("settlement_timezone") or "UTC")
        if tz_s not in zi_cache:
            zi_cache[tz_s] = ZoneInfo(tz_s)
        tz = zi_cache[tz_s]
        d_obj = datetime.fromisoformat(d).date()

        for idx, (H, sub, bk) in enumerate(items):
            ts_now = bk["obs_ts"]
            asks_now = bk["asks"]
            bids_now = bk["bids"]

            # Strictly-causal pre-entry price trajectory (only checkpoints strictly <= ts_now - 300s)
            drop_60m = [0.0] * K
            drop_30m = [0.0] * K
            drop_prev = [0.0] * K
            mid_drop_60m = [0.0] * K

            prev_items = [items[j][2] for j in range(idx) if 300.0 <= (ts_now - items[j][2]["obs_ts"]) <= 4500.0]
            prev_30 = [p for p in prev_items if (ts_now - p["obs_ts"]) <= 2400.0]
            prev_one = items[idx - 1][2] if idx > 0 and (ts_now - items[idx - 1][2]["obs_ts"]) <= 2400.0 else None

            for k in range(K):
                a_now = asks_now[k]
                b_now = bids_now[k]
                m_now = 0.5 * (a_now + b_now) if (a_now is not None and b_now is not None) else a_now
                if a_now is not None:
                    a60 = [p["asks"][k] for p in prev_items if p["asks"][k] is not None]
                    if a60:
                        drop_60m[k] = round(a_now - max(a60), 4)
                    a30 = [p["asks"][k] for p in prev_30 if p["asks"][k] is not None]
                    if a30:
                        drop_30m[k] = round(a_now - max(a30), 4)
                    if prev_one is not None and prev_one["asks"][k] is not None:
                        drop_prev[k] = round(a_now - prev_one["asks"][k], 4)
                if m_now is not None:
                    m60 = []
                    for p in prev_items:
                        pa, pb = p["asks"][k], p["bids"][k]
                        pm = 0.5 * (pa + pb) if (pa is not None and pb is not None) else pa
                        if pm is not None:
                            m60.append(pm)
                    if m60:
                        mid_drop_60m[k] = round(m_now - max(m60), 4)

            bk["ask_drop_60m"] = drop_60m
            bk["ask_drop_30m"] = drop_30m
            bk["ask_drop_prev"] = drop_prev
            bk["mid_drop_60m"] = mid_drop_60m

            # Strictly-causal settling METAR running max & quantization-safe hard bound <= ts_now - 60s
            rmax_asof, hard_bound_asof, last_m_h, last_m_ts = causal_metar_bounds_asof(
                m_series, hi_map, cutoff_ts=ts_now - 60.0
            )
            bk["rmax_asof"] = rmax_asof
            bk["hard_bound_asof"] = hard_bound_asof
            bk["last_metar_h"] = last_m_h
            bk["matched_metar_h"] = _matched_metar_hour_asof(
                m_ts_list, d_obj=d_obj, tz=tz, H=H, cutoff_ts=ts_now - 60.0
            )
            bk["metar_age_min"] = round((ts_now - last_m_ts) / 60.0, 2) if last_m_ts is not None else None
            if hard_bound_asof is not None:
                ex_keys = set(hard_bound_excluded_buckets(ordered, hi_map, hard_bound_asof))
                bk["causal_ex_idx"] = [i for i, b in enumerate(ordered) if b in ex_keys]
            else:
                bk["causal_ex_idx"] = []

    print(f"[CAUSAL] Attached falling-knife price trajectories & strict-as-of METAR bounds in {time.time()-t0:.1f}s", flush=True)


def refresh_mp_books_causal_metar(
    mp_books: dict[tuple[str, str, int, int], dict[str, Any]],
    sd_meta: Mapping[tuple[str, str], Mapping[str, Any]],
    metar_by_sd: Mapping[tuple[str, str], Sequence[tuple[Any, ...]]] | None = None,
    *,
    meta_all: Mapping[str, Any] | None = None,
) -> None:
    """Refresh causal METAR fields (`rmax_asof`, `hard_bound_asof`, `causal_ex_idx`, `matched_metar_h`)
    on existing `mp_books` in-place without re-extracting L2 orderbooks or altering `ask_drop_60m`."""
    if meta_all is None:
        meta_all = json.loads(META_PATH.read_text())["stations"]
    if metar_by_sd is None:
        metar_by_sd = _load_metar_day_series(list(sd_meta.keys()), meta_all)
    zi_cache: dict[str, ZoneInfo] = {}
    by_sd: dict[tuple[str, str], list[tuple[int, int, dict[str, Any]]]] = defaultdict(list)
    for (st, d, H, sub), bk in mp_books.items():
        by_sd[(st, d)].append((H, sub, bk))

    for (st, d), items in by_sd.items():
        if (st, d) not in sd_meta:
            continue
        ordered = list(sd_meta[(st, d)]["ordered"])
        ivs = dict(zip(ordered, sd_meta[(st, d)]["intervals"]))
        hi_map = {b: ivs[b][1] for b in ordered}
        m_series = metar_by_sd.get((st, d), ())
        m_ts_list = [float(x[0]) for x in m_series]
        tz_s = str((meta_all.get(st) or {}).get("settlement_timezone") or ("America/Denver" if st == "KBKF" else "UTC"))
        if tz_s not in zi_cache:
            zi_cache[tz_s] = ZoneInfo(tz_s)
        tz = zi_cache[tz_s]
        d_obj = datetime.fromisoformat(d).date()
        for H, _sub, bk in items:
            if "obs_ts" not in bk:
                continue
            ts_now = float(bk["obs_ts"])
            rmax_asof, hard_bound_asof, last_m_h, last_m_ts = causal_metar_bounds_asof(
                m_series, hi_map, cutoff_ts=ts_now - 60.0
            )
            bk["rmax_asof"] = rmax_asof
            bk["hard_bound_asof"] = hard_bound_asof
            bk["last_metar_h"] = last_m_h
            bk["matched_metar_h"] = _matched_metar_hour_asof(
                m_ts_list, d_obj=d_obj, tz=tz, H=H, cutoff_ts=ts_now - 60.0
            )
            bk["metar_age_min"] = round((ts_now - last_m_ts) / 60.0, 2) if last_m_ts is not None else None
            if hard_bound_asof is not None:
                ex_keys = set(hard_bound_excluded_buckets(ordered, hi_map, hard_bound_asof))
                bk["causal_ex_idx"] = [i for i, b in enumerate(ordered) if b in ex_keys]
            else:
                bk["causal_ex_idx"] = []


def build_panel(cache_path: Path = DEFAULT_CACHE_PKL) -> dict[str, Any]:
    import gc
    t0 = time.time()
    print(f"[BUILD] Loading base synced frames from {V23_FRESH_PKL}...", flush=True)
    with V23_FRESH_PKL.open("rb") as fh:
        base = pickle.load(fh)
    meta_all = json.loads(META_PATH.read_text())["stations"]
    sd_meta = base["sd_meta"]
    metar_by_sd = _load_metar_day_series(list(sd_meta.keys()), meta_all)
    mp_books = _extract_multipoint_l2_books(sd_meta, meta_all)
    _attach_price_momentum_and_causal_metar(mp_books, sd_meta, metar_by_sd, meta_all=meta_all)
    del metar_by_sd
    gc.collect()

    # Drop H=7 helper books in-place after momentum calculation (keep H=8..21 only)
    for k in [k for k in mp_books if k[2] < 8]:
        del mp_books[k]

    # Build station cluster map
    st_cluster = {}
    for st, info in meta_all.items():
        st_cluster[st] = str(info.get("archetype") or info.get("cluster") or "UNKNOWN")

    out = {
        "schema": "live_regime_multipoint_l2_clob_v2_compact",
        "built_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "windows": base["windows"],
        "sd_meta": sd_meta,
        "frames": base["frames"],
        "legacy_books": base["books"],
        "mp_books": mp_books,
        "st_cluster": st_cluster,
    }
    del base
    gc.collect()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cache_path.with_suffix(".pkl.tmp")
    with tmp_path.open("wb") as fh:
        pickle.dump(out, fh, protocol=pickle.HIGHEST_PROTOCOL)
    tmp_path.replace(cache_path)
    sz_mb = cache_path.stat().st_size / (1024 * 1024)
    print(f"[BUILD DONE] Saved {cache_path} ({sz_mb:.1f} MB) in {time.time()-t0:.1f}s", flush=True)
    return out


def _renorm_causal_probs(vec: Sequence[float], ex_set: set[int]) -> list[float]:
    raw = [0.0 if i in ex_set else float(v) for i, v in enumerate(vec)]
    s = sum(raw)
    if s > 1e-12:
        return [v / s for v in raw]
    return list(vec)


_PANEL_ARTIFACT_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _load_panel_artifact(panel: Mapping[str, Any]) -> dict[str, Any] | None:
    """Load & cache the validated SEB artifact matching the panel's `artifact_path` / `artifact_version`."""
    art_path_s = str(panel.get("artifact_path") or "").strip()
    art_ver = str(panel.get("artifact_version") or "").strip()
    art_sha = str(panel.get("artifact_sha256") or "").strip()
    if not art_path_s and art_ver:
        cand = ROOT / "config" / "artifacts" / f"{art_ver}.json"
        if cand.is_file():
            art_path_s = str(cand)
    if not art_path_s:
        return None
    ckey = (art_path_s, art_sha)
    if ckey in _PANEL_ARTIFACT_CACHE:
        return _PANEL_ARTIFACT_CACHE[ckey]
    p = Path(art_path_s)
    if not p.is_file():
        return None
    raw = json.loads(p.read_text(encoding="utf-8"))
    art = seb_p1.validate_artifact(raw)
    if art_sha and str(art.get("content_sha256") or "") != art_sha:
        raise ValueError(
            f"FAIL_CLOSED_PANEL_ARTIFACT_SHA_MISMATCH: panel artifact_sha256={art_sha} "
            f"!= loaded {p.name} content_sha256={art.get('content_sha256')}"
        )
    _PANEL_ARTIFACT_CACHE[ckey] = art
    return art


def recompute_causal_probs_native(
    panel: Mapping[str, Any],
    *,
    meta: Mapping[str, Any],
    fr: Mapping[str, Any],
    ex_set: set[int],
    hard_bound_c: float | None = None,
) -> tuple[list[float], list[float], Mapping[str, Any]]:
    """P0-5: Native left-censored `seb_p1.infer` when sub-hourly METAR shifts dead-bucket mask `ex_set`.

    Replaces proportional `_renorm_causal_probs` division (which spread dead-bucket mass across tail
    buckets and distorted probabilities by up to 21.5 pp) with exact production left-censoring + D3
    PCHIP + Stage-B mass folding into the new live floor bucket `b0`. Falls back to `_renorm_causal_probs`
    only on synthetic unit-test fixtures that do not carry `infer_kw_base`.
    """
    fr_ex = set(fr.get("ex_idx") or ())
    if ex_set == fr_ex:
        return list(fr["p1_vec"]), list(fr["pseb_vec"]), fr

    kw_base = fr.get("infer_kw_base")
    art = _load_panel_artifact(panel) if isinstance(kw_base, Mapping) else None
    if art is not None and isinstance(kw_base, Mapping):
        ordered = list(meta["ordered"])
        ivd = dict(zip(ordered, list(meta["intervals"])))
        p0_map = fr.get("p0_probs") or meta.get("p0_probs") or {}
        p0_u = [float(p0_map.get(b, 0.0)) for b in ordered]
        s0 = sum(p0_u)
        if s0 > 1e-12:
            p0_u = [x / s0 for x in p0_u]
            eff_hb = (
                float(hard_bound_c)
                if (hard_bound_c is not None and math.isfinite(float(hard_bound_c)))
                else float(fr.get("hard_bound_c", fr.get("rmax_c", kw_base.get("rmax_c", 0.0))))
            )
            eff_hb = max(eff_hb, float(kw_base.get("rmax_c", eff_hb)))
            kw = {
                **kw_base,
                "artifact": art,
                "ordered_buckets": ordered,
                "bucket_intervals_c": ivd,
                "prior_p0": p0_u,
                "excluded_indices": sorted(ex_set),
                "rmax_c": eff_hb,
            }
            res = seb_p1.infer(**kw)
            p1_v = list(res["probabilities_vec"])
            pseb_v = list(res["canonical_pseb_vec"])
            e_disc = float(
                seb_p1.compute_discrete_bucket_expectation_c(
                    ordered_buckets=ordered,
                    bucket_intervals_c=ivd,
                    probabilities_vec=pseb_v,
                )
            )
            p0_mu_v = float(fr.get("p0_mu_c", kw_base.get("p0_mu_c", 0.0)))
            fr_upd = {
                **fr,
                "ex_idx": sorted(ex_set),
                "hard_bound_c": eff_hb,
                "p1_vec": p1_v,
                "pseb_vec": pseb_v,
                "mu_fut_c": float(res["mu_fut_c"]),
                "sigma_fut_c": float(res["sigma_fut_c"]),
                "sigma_fut_eff_c": float(res["sigma_fut_eff_c"]),
                "rem_climb_c": float(res["rem_climb_c"]),
                "p_peak_locked": float(res["p_peak_locked"]),
                "delta_total_c": float(e_disc - p0_mu_v),
                "implied_tmax_c": e_disc,
            }
            return p1_v, pseb_v, fr_upd

    return (
        _renorm_causal_probs(fr["p1_vec"], ex_set),
        _renorm_causal_probs(fr["pseb_vec"], ex_set),
        fr,
    )


def recycle_friction_usdc(shares: float, tick_size: float | None, hit: bool) -> float:
    """P0-7: Deduct 0.001 USDC/share `0.999` recycle friction ONLY on 0.001-tick books (`0.0` on 0.01-tick)."""
    if not hit or shares <= 0.0:
        return 0.0
    if tick_size is not None and math.isfinite(float(tick_size)) and float(tick_size) <= 0.001 + 1e-9:
        return round(0.001 * float(shares), 4)
    return 0.0


def _logit(p: float) -> float:
    pc = min(max(float(p), 1e-4), 1.0 - 1e-4)
    return math.log(pc / (1.0 - pc))


def _expit(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def resolve_live_disagree_penalty_k() -> float:
    """Read active live `seb_edge_stop.disagree_penalty_k` from `strategy_lanes_v1.json`."""
    cfg = load_strategy_lanes()["lanes"]["seb_edge_stop"]
    return float(cfg.get("disagree_penalty_k", 0.0))


def resolve_live_brake_config(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Read active live `seb_edge_stop` brake mode & parameters from `strategy_lanes_v1.json`."""
    c = load_strategy_lanes()["lanes"]["seb_edge_stop"] if cfg is None else cfg
    return {
        "disagree_penalty_k": float(c.get("disagree_penalty_k", 0.0)),
        "brake_mode": str(c.get("brake_mode", "p1_entropy_brake")).strip().lower() or "p1_entropy_brake",
        "brake_entropy_c": float(c.get("brake_entropy_c", 0.055)),
        "brake_lcb_lambda": float(c.get("brake_lcb_lambda", 0.75)),
        "brake_var_c0": float(c.get("brake_var_c0", 0.06)),
        "brake_center_c1": float(c.get("brake_center_c1", 0.02)),
    }


def resolve_live_max_evidence_lag_hours(cfg: Mapping[str, Any] | None = None) -> int:
    """Read active `max_evidence_lag_hours` matching `seb_edge_stop_lane._evidence_clock_refusal`."""
    c = load_strategy_lanes()["lanes"]["seb_edge_stop"] if cfg is None else cfg
    if bool(c.get("require_current_evidence_hour", False)):
        return 0
    return max(0, int(c.get("max_evidence_lag_hours", 0)))


def precompute_multipoint_joints(
    panel: Mapping[str, Any],
    disagree_k: float | None = None,
    *,
    max_evidence_lag_hours: int | None = None,
    slot_h_map: Mapping[tuple[str, str, int, int], int | None] | None = None,
    brake_mode: str | None = None,
    brake_entropy_c: float | None = None,
    brake_lcb_lambda: float | None = None,
    brake_var_c0: float | None = None,
    brake_center_c1: float | None = None,
) -> dict[tuple[str, str, int, int], dict[str, Any]]:
    """Precompute `compute_seb_bsm_p1_joint_belief` once per active multi-point checkpoint
    under canonical `match_hours`, `max_evidence_lag_hours`, and active `strategy_lanes_v1` brake config."""
    t0 = time.time()
    live_brake = resolve_live_brake_config()
    eff_disagree_k = live_brake["disagree_penalty_k"] if disagree_k is None else float(disagree_k)
    if brake_mode is not None:
        eff_brake_mode = str(brake_mode).strip().lower()
    elif disagree_k is not None:
        eff_brake_mode = "legacy_disagree_k"
    else:
        eff_brake_mode = live_brake["brake_mode"]
    eff_ent_c = live_brake["brake_entropy_c"] if brake_entropy_c is None else float(brake_entropy_c)
    eff_lam = live_brake["brake_lcb_lambda"] if brake_lcb_lambda is None else float(brake_lcb_lambda)
    eff_c0 = live_brake["brake_var_c0"] if brake_var_c0 is None else float(brake_var_c0)
    eff_c1 = live_brake["brake_center_c1"] if brake_center_c1 is None else float(brake_center_c1)
    eff_max_lag = resolve_live_max_evidence_lag_hours() if max_evidence_lag_hours is None else max(0, int(max_evidence_lag_hours))
    eff_slot_map = build_causal_slot_arrival_map(panel) if slot_h_map is None else slot_h_map
    frames = panel["frames"]
    frames_early = panel.get("frames_early")
    mp_books = panel["mp_books"]
    sd_meta = panel["sd_meta"]
    cache: dict[tuple[str, str, int, int], dict[str, Any]] = {}
    for (st, day, H, sub), bk in mp_books.items():
        if H < 7 or H > 21:
            continue
        ev_h, fr = resolve_causal_checkpoint_frame(
            frames, bk, key=(st, day, H, sub), max_evidence_lag_hours=eff_max_lag,
            slot_h_map=eff_slot_map, frames_early=frames_early,
        )
        if ev_h is None or fr is None:
            continue
        meta = sd_meta[(st, day)]
        ordered = meta["ordered"]
        K = len(ordered)
        ex_set = set(bk.get("causal_ex_idx") or ())
        if ev_h < H:
            ex_set |= set(fr["ex_idx"])
        if len(ex_set) >= K:
            continue
        p1_vec, pseb_vec, fr = recompute_causal_probs_native(
            panel,
            meta=meta,
            fr=fr,
            ex_set=ex_set,
            hard_bound_c=bk.get("hard_bound_asof"),
        )
        hard_ex = [ordered[i] for i in sorted(ex_set)]
        joint = seb_lane.compute_seb_bsm_p1_joint_belief(
            ordered_buckets=ordered,
            geometry=meta["geom"],
            p1_probabilities=dict(zip(ordered, p1_vec)),
            p_seb=dict(zip(ordered, pseb_vec)),
            mu_fut_c=fr["mu_fut_c"],
            tau=fr["tau"],
            cooling_from_peak_c=fr["raw_cool_c"],
            rad_forcing_c=fr["rad_forcing_c"],
            wind_forcing_c=fr["wind_forcing_c"],
            upper_air_forcing_c=fr["upper_air_forcing_c"],
            shallow_inv_forcing_c=fr["shallow_inv_forcing_c"],
            snow_melt_pin=fr["snow_melt_pin"],
            rem_climb_c=fr["rem_climb_c"],
            p_peak_locked=fr["p_peak_locked"],
            peak_regime=fr["peak_regime"],
            post_pk_adv=fr["post_pk_adv"],
            hard_excluded_buckets=hard_ex,
            is_integer_metar=bool(meta["is_int"]),
            disagree_penalty_k=eff_disagree_k,
            sigma_fut_eff_c=fr["sigma_fut_eff_c"],
            p0_mu_c=fr["p0_mu_c"],
            brake_mode=eff_brake_mode,
            brake_entropy_c=eff_ent_c,
            brake_lcb_lambda=eff_lam,
            brake_var_c0=eff_c0,
            brake_center_c1=eff_c1,
            p0_probabilities=fr.get("p0_probs") or meta.get("p0_probs"),
        )
        joint = attach_joint_auxiliary_fields(joint, fr)
        if joint is not None:
            cache[(st, day, H, sub)] = joint
    print(f"[PRECOMP] Precomputed {len(cache)} multi-point joint beliefs (max_lag={eff_max_lag}) in {time.time()-t0:.1f}s", flush=True)
    return cache


def simulate_seb_regime(
    panel: Mapping[str, Any],
    days_subset: Sequence[str],
    *,
    mode: str = "live_multipoint",  # "legacy_eoh" | "real_l2_eoh" | "live_multipoint"
    cfg_overrides: Mapping[str, Any] | None = None,
    ablation: Mapping[str, Any] | None = None,
    joint_cache: Mapping[tuple[str, str, int, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Simulate `seb_edge_stop` strictly aligned with live production `seb_edge_stop_lane.py`
    and `strategy_lanes_v1.json`, supporting:
      - `legacy_eoh`: original 1-snap/hr panel books (fake 100-share Autumn L1)
      - `real_l2_eoh`: real multi-level L2 WS books, single sub=2 (:45) checkpoint/hr
      - `live_multipoint`: real multi-level L2 WS books, 3 checkpoints/hr (:03, :25, :45),
        strictly causal frame selection & METAR hard bounds, real L2 bid-depth stop-loss.
    """
    lanes_doc = load_strategy_lanes()["lanes"]
    cfg = copy.deepcopy(lanes_doc["seb_edge_stop"])
    if cfg_overrides:
        cfg.update(cfg_overrides)
    abl = dict(ablation or {})

    frames = panel["frames"]
    frames_early = panel.get("frames_early")
    sd_meta = panel["sd_meta"]
    legacy_books = panel["legacy_books"]
    mp_books = panel["mp_books"]
    st_cluster = panel.get("st_cluster") or {}
    days_set = set(days_subset)

    entry_hours = {int(h) for h in cfg.get("entry_local_hours", range(7, 21))}
    stop_hours = {int(h) for h in cfg.get("stop_local_hours", range(7, 23))}
    daily_cap = float(cfg.get("max_daily_cost_usdc", 50.0))
    brake_cfg = resolve_live_brake_config(cfg)
    disagree_k = brake_cfg["disagree_penalty_k"]
    brake_mode_cfg = brake_cfg["brake_mode"]
    brake_ent_cfg = brake_cfg["brake_entropy_c"]
    brake_lam_cfg = brake_cfg["brake_lcb_lambda"]
    brake_c0_cfg = brake_cfg["brake_var_c0"]
    brake_c1_cfg = brake_cfg["brake_center_c1"]
    pure_p1_cfg = seb_lane.is_pure_p1_mode(brake_mode=brake_mode_cfg, cfg=cfg)
    stop_policy_raw = str(cfg.get("stop_policy") or "p1_mid").strip().lower()
    stop_policy_eff = "p1_mid" if (pure_p1_cfg and stop_policy_raw == "dual_model_mid") else stop_policy_raw
    enable_stop_loss = bool(cfg.get("enable_stop_loss", True))
    max_ev_lag = resolve_live_max_evidence_lag_hours(cfg)
    min_ask_base = float(abl.get("min_ask", cfg.get("min_ask", 0.18)))
    max_ask_base = float(cfg.get("max_ask", 0.76))
    max_ask_us_pm = float(cfg.get("f_afternoon_max_ask") or max_ask_base)
    max_spread = float(cfg.get("max_spread", 0.10))
    min_ask_depth = float(cfg.get("min_ask_depth_usdc", 1.50))
    stop_min_bid = float(cfg.get("stop_min_bid", 0.02))
    stop_min_bid_sh = float(abl.get("stop_min_bid_depth_shares", cfg.get("stop_min_bid_depth_shares", 1.0)))
    max_stop_spread = float(cfg.get("max_stop_spread", 0.05))
    stop_walk = int(cfg.get("stop_walk_ticks", 1))
    min_entry_tau_cfg = float(abl.get("min_entry_tau", cfg.get("min_entry_tau", 0.0) or 0.0))
    slot_h_map = build_causal_slot_arrival_map(panel) if mode != "legacy_eoh" else {}

    # Edge threshold parameters (exact production defaults from strategy_lanes_v1.json / seb_edge_stop_lane.py)
    knife_k = float(cfg.get("knife_edge_penalty_k", 0.0) or 0.0)
    uncens_k = float(cfg.get("uncensored_sigma_penalty_k", 0.0) or 0.0)
    wall_k = float(cfg.get("steady_ask_depth_wall_k", 0.0) or 0.0)
    h2p_k = float(cfg.get("prepeak_horizon_penalty_k", 0.0) or 0.0)
    steady_kelly_f = float(abl.get("steady_min_kelly_f", cfg.get("steady_min_kelly_f", 0.28)))
    lock_min_p = float(abl.get("lock_cap_min_p_peak_locked", 0.72))
    lock_min_tau = float(abl.get("lock_cap_min_tau", 0.0))

    # Ablation knobs (0 = baseline off)
    fk60_k = float(abl.get("fk60_pen_k", 0.0))           # continuous penalty k * max(0, -ask_drop_60m)
    fk60_low_k = float(abl.get("fk60_low_k", 0.0))       # low-px weighted falling-knife penalty k * max(0, -d60) * max(0, 1 - ba/0.45)
    fk30_k = float(abl.get("fk30_pen_k", 0.0))           # continuous penalty k * max(0, -ask_drop_30m)
    fk_hard_60 = abl.get("fk_hard_60", None)             # hard veto if ask_drop_60m <= fk_hard_60
    skip_open_sub0 = bool(abl.get("skip_open_sub0", False))  # skip 09-10h sub=0 opening burst
    skip_all_sub0 = bool(abl.get("skip_all_sub0", False))    # skip all sub=0
    min_hour_abl = int(abl.get("min_hour", min(entry_hours)))
    max_h2p_abl = float(abl.get("max_h2p", cfg.get("max_entry_hours_to_peak", 0.0) or 0.0))
    mkt_shrink_w = float(abl.get("mkt_shrink_w", 0.0))       # linear shrinkage p_eff = (1-w)*p_exec + w*mid
    mkt_logit_w = float(abl.get("mkt_logit_w", 0.0))         # log-odds shrinkage toward mid
    dis_quad_k = float(abl.get("dis_quad_k", 0.0))           # convex penalty k * max(0, p_exec - ask - 0.15)^2
    low_px_shrink_w = float(abl.get("low_px_shrink_w", 0.0)) # continuous shrinkage weighted by (1 - mid)^2 toward mid
    all_regime_kelly_f = float(abl.get("all_regime_kelly_f", 0.0)) # apply Kelly floor f*(1-ask) across all regimes (incl SURGE_SWING)
    max_entries_per_sd = max(1, int(abl.get("max_entries_per_station_day", cfg.get("max_entries_per_station_day", 2))))

    by_day_sds: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for st, d in sd_meta:
        if d in days_set and st not in RETIRED_STATIONS:
            by_day_sds[d].append((st, d))

    trades: list[dict[str, Any]] = []
    sub_list = (2,) if mode in ("legacy_eoh", "real_l2_eoh") else (0, 1, 2)
    stop_min_sell_sh = float(cfg.get("min_shares", 5.0))

    for day in sorted(by_day_sds):
        day_spend = 0.0
        st_states: dict[str, dict[str, Any]] = {
            st: {"open_pos": None, "rounds_used": 0, "has_2b": False, "exited_bkts": set()}
            for st, _ in by_day_sds[day]
        }

        # P0-7: Global UTC `obs_ts` chronological ordering across all stations for daily budget parity
        events: list[tuple[float, str, int, int]] = []
        for st, _ in by_day_sds[day]:
            for H in range(7, 23):
                for sub in sub_list:
                    if mode == "legacy_eoh":
                        bk = legacy_books.get((st, day, H))
                        if bk is None or frames.get((st, day, H)) is None:
                            continue
                        sort_ts = float(bk.get("obs_ts") or (H * 3600 + sub * 1200))
                    else:
                        bk = mp_books.get((st, day, H, sub))
                        if bk is None:
                            continue
                        sort_ts = float(bk.get("obs_ts") or (H * 3600 + sub * 1200))
                    events.append((sort_ts, st, H, sub))
        events.sort(key=lambda x: (x[0], x[1], x[2], x[3]))

        for _sort_ts, st, H, sub in events:
            meta = sd_meta[(st, day)]
            ordered = meta["ordered"]
            K = len(ordered)
            geom = meta["geom"]
            is_int = bool(meta["is_int"])
            st_unit = str(meta["unit"])
            winner_k = int(meta["winner"])
            cluster = ST_TO_CLUSTER5.get(st, st_cluster.get(st, "UNKNOWN"))
            st_st = st_states[st]
            open_pos = st_st["open_pos"]
            rounds_used = st_st["rounds_used"]
            has_2b = st_st["has_2b"]
            exited_bkts = st_st["exited_bkts"]

            if mode == "legacy_eoh":
                bk = legacy_books.get((st, day, H))
                fr = frames.get((st, day, H))
                if bk is None or fr is None:
                    continue
                ex_set = set(fr["ex_idx"])
                p1_vec = list(fr["p1_vec"])
                pseb_vec = list(fr["pseb_vec"])
                ev_h = H
                loc_min = 45
                drop60 = [0.0] * K
                drop30 = [0.0] * K
                bid_sh_arr = [100.0 if b is not None else 0.0 for b in bk["bids"]]
            else:
                bk = mp_books.get((st, day, H, sub))
                if bk is None:
                    continue
                # Canonical `match_hours` causal evidence hour + zero intra-hour future obs guard
                stop_lag_cap = max(max_ev_lag, int(cfg.get("stop_max_evidence_lag_hours", 1)))
                ev_h, fr = resolve_causal_checkpoint_frame(
                    frames, bk, key=(st, day, H, sub), max_evidence_lag_hours=stop_lag_cap,
                    slot_h_map=slot_h_map, frames_early=frames_early,
                )
                if ev_h is None or fr is None:
                    continue
                # Strict-as-of causal hard excluded buckets from rmax_asof <= obs_ts - 60s
                ex_set = set(bk.get("causal_ex_idx") or ())
                # Never un-exclude buckets already dead in causal prior frame
                if ev_h < H:
                    ex_set |= set(fr["ex_idx"])
                if len(ex_set) >= K:
                    continue
                p1_vec, pseb_vec, fr = recompute_causal_probs_native(
                    panel,
                    meta=meta,
                    fr=fr,
                    ex_set=ex_set,
                    hard_bound_c=bk.get("hard_bound_asof"),
                )
                loc_min = int(bk.get("local_minute", 45))
                drop60 = bk.get("ask_drop_60m") or ([0.0] * K)
                drop30 = bk.get("ask_drop_30m") or ([0.0] * K)
                bid_sh_arr = bk.get("bid_depth_sh") or ([0.0] * K)

            p1_map = dict(zip(ordered, p1_vec))
            pseb_map = dict(zip(ordered, pseb_vec))
            hard_ex = [ordered[i] for i in sorted(ex_set)]
            ticks_arr = bk.get("ticks") or (0.01,) * K

            # 1) STOP-LOSS CHECK on open 1B position (real L2 bid & depth, min_shares=5.0, partial fill stays open!)
            if (
                enable_stop_loss
                and open_pos is not None
                and len(open_pos["buckets"]) == 1
                and H in stop_hours
                and ((open_pos["buckets"][0] in ex_set) or ev_h > open_pos["entry_ev_h"])
            ):
                bk_i = open_pos["buckets"][0]
                bb = bk["bids"][bk_i]
                ba = bk["asks"][bk_i]
                bsh = float(bid_sh_arr[bk_i])
                is_dead = bk_i in ex_set
                tick_st = float(ticks_arr[bk_i] if bk_i < len(ticks_arr) and ticks_arr[bk_i] else 0.01)
                st_ev = seb_lane.evaluate_stop_loss_mid(
                    entry_px=open_pos["eff_price"],
                    p_seb_bucket=float(pseb_vec[bk_i]),
                    best_bid=bb,
                    best_ask=ba,
                    p1_bucket=float(p1_vec[bk_i]),
                    is_dead_bucket=is_dead,
                    stop_min_bid=stop_min_bid,
                    max_stop_spread=max_stop_spread,
                    stop_policy=stop_policy_eff,
                    stop_walk_ticks=stop_walk,
                    tick_size=tick_st,
                )
                rem_open_sh = float(open_pos.get("remaining_shares", open_pos["shares"]))
                target_sell_sh = rem_open_sh
                rem_after_fak = max(0.0, rem_open_sh - bsh)
                if 1e-6 < rem_after_fak < stop_min_sell_sh - 1e-6:
                    trimmed_sh = math.floor((rem_open_sh - stop_min_sell_sh) * 100.0 + 1e-9) / 100.0
                    target_sell_sh = trimmed_sh if trimmed_sh + 1e-9 >= stop_min_sell_sh else 0.0
                sold_sh = min(target_sell_sh, bsh)
                if st_ev["trigger"] and bb is not None and bsh >= stop_min_bid_sh and sold_sh >= stop_min_sell_sh - 1e-9:
                    stop_step = max(tick_st, 0.01) if tick_st < 0.01 else tick_st
                    spx = max(stop_min_bid, round(float(bb) - stop_walk * stop_step, 6))
                    new_rem_sh = max(0.0, rem_open_sh - sold_sh)
                    stop_proc = float(open_pos.get("stop_proceeds", 0.0)) + spx * sold_sh
                    open_pos["stop_proceeds"] = round(stop_proc, 6)
                    open_pos["remaining_shares"] = round(new_rem_sh, 4)
                    rem_rec = recycle_friction_usdc(new_rem_sh, open_pos.get("entry_tick_size"), bool(open_pos["hit"]))
                    rem_pay = (new_rem_sh - rem_rec) if open_pos["hit"] else 0.0
                    open_pos["pnl_net"] = round(stop_proc + rem_pay - open_pos["cost_net"], 4)
                    open_pos["exit_price"] = spx
                    open_pos["stopped_h"] = H
                    if new_rem_sh < 1e-6:
                        open_pos["exit_type"] = "SELL_STOP"
                        exited_bkts.add(bk_i)
                        open_pos = None
                        st_st["open_pos"] = None
                    else:
                        open_pos["exit_type"] = "PARTIAL_SELL_STOP"

            # H2c reentry unlock if all open buckets became physically dead
            if open_pos is not None and all(bi in ex_set for bi in open_pos["buckets"]) and H > open_pos["entry_h"]:
                for bi in open_pos["buckets"]:
                    exited_bkts.add(bi)
                open_pos = None
                st_st["open_pos"] = None

            # 2) ENTRY CHECK (100% LIVE-HEAD `select_seb_bsm_p1_action` + `resolve_kelly_leg_sizing` + `small_stake_taker_take` / `dual_bucket_equal_payout_take`)
            if open_pos is not None or rounds_used >= max_entries_per_sd or has_2b:
                continue
            if H not in entry_hours or H < min_hour_abl:
                continue
            if day_spend >= daily_cap:
                continue
            # Strictly enforce production `max_evidence_lag_hours` across ALL sub-checkpoints (zero `sub==0` bypass)
            if mode == "live_multipoint" and (H - ev_h) > max_ev_lag:
                continue
            if skip_all_sub0 and sub == 0:
                continue
            if skip_open_sub0 and sub == 0 and H in (9, 10):
                continue

            _brake_overridden = bool(
                cfg_overrides
                and any(
                    k in cfg_overrides
                    for k in ("brake_mode", "brake_entropy_c", "brake_lcb_lambda", "brake_var_c0", "brake_center_c1", "disagree_penalty_k")
                )
            )
            joint = (
                joint_cache.get((st, day, H, sub))
                if (joint_cache is not None and mode == "live_multipoint" and not _brake_overridden)
                else attach_joint_auxiliary_fields(
                    seb_lane.compute_seb_bsm_p1_joint_belief(
                        ordered_buckets=ordered,
                        geometry=geom,
                        p1_probabilities=p1_map,
                        p_seb=pseb_map,
                        mu_fut_c=fr["mu_fut_c"],
                        tau=fr["tau"],
                        cooling_from_peak_c=fr["raw_cool_c"],
                        rad_forcing_c=fr["rad_forcing_c"],
                        wind_forcing_c=fr["wind_forcing_c"],
                        upper_air_forcing_c=fr["upper_air_forcing_c"],
                        shallow_inv_forcing_c=fr["shallow_inv_forcing_c"],
                        snow_melt_pin=fr["snow_melt_pin"],
                        rem_climb_c=fr["rem_climb_c"],
                        p_peak_locked=fr["p_peak_locked"],
                        peak_regime=fr["peak_regime"],
                        post_pk_adv=fr["post_pk_adv"],
                        hard_excluded_buckets=hard_ex,
                        is_integer_metar=is_int,
                        disagree_penalty_k=disagree_k,
                        sigma_fut_eff_c=fr["sigma_fut_eff_c"],
                        p0_mu_c=fr["p0_mu_c"],
                        brake_mode=brake_mode_cfg,
                        brake_entropy_c=brake_ent_cfg,
                        brake_lcb_lambda=brake_lam_cfg,
                        brake_var_c0=brake_c0_cfg,
                        brake_center_c1=brake_c1_cfg,
                        p0_probabilities=fr.get("p0_probs") or meta.get("p0_probs"),
                    ),
                    fr,
                )
            )
            if joint is None:
                continue
            if "tau" not in joint or "rmax_c" not in joint:
                joint = attach_joint_auxiliary_fields(joint, fr)

            # P1-10: Pass pure-P1 `joint["p_peak_locked"]` (NOT Stage-A `fr["p_peak_locked"]`) to entry gates!
            _j_plk = joint.get("p_peak_locked") if isinstance(joint, Mapping) else None
            eff_p_peak_locked = float(_j_plk if _j_plk is not None else (fr.get("p_peak_locked") or 0.0))
            h2p = fr.get("hours_to_peak")
            h2p_ref = seb_lane.hours_to_peak_entry_refusal(
                local_hour=H,
                hours_to_peak=h2p,
                max_entry_hours_to_peak=max_h2p_abl,
                p_peak_locked=eff_p_peak_locked,
                peak_regime=fr["peak_regime"],
                post_pk_adv=fr["post_pk_adv"],
                rmax_c=fr["rmax_c"],
                cooling_from_peak_c=fr["raw_cool_c"],
                p0_mu_c=fr["p0_mu_c"],
            )
            if h2p_ref is not None:
                continue
            tau_ref = seb_lane.solar_tau_entry_refusal(
                tau=fr["tau"],
                min_entry_tau=min_entry_tau_cfg,
                local_hour=H,
                p_peak_locked=eff_p_peak_locked,
                peak_regime=fr["peak_regime"],
                post_pk_adv=fr["post_pk_adv"],
                rmax_c=fr["rmax_c"],
                cooling_from_peak_c=fr["raw_cool_c"],
                p0_mu_c=fr["p0_mu_c"],
            )
            if tau_ref is not None:
                continue

            # Optional ablation on LOCK_CAP strictness
            if lock_min_p > 0.72 or lock_min_tau > 0.0:
                if str(joint.get("seb_regime") or joint.get("regime")) == "LOCK_CAP":
                    if eff_p_peak_locked < lock_min_p or float(fr["tau"]) < lock_min_tau:
                        joint = dict(joint)
                        joint["seb_regime"] = "STEADY"
                        joint["regime"] = "STEADY"

            # Optional Ablation Axis 2: Bayesian market-prior shrinkage on p_exec before selection
            if mkt_shrink_w > 0.0 or mkt_logit_w > 0.0 or low_px_shrink_w > 0.0:
                joint = dict(joint)
                new_pexec = dict(joint.get("p_exec") or {})
                for k_i, b_nm in enumerate(ordered):
                    pe0 = float(new_pexec.get(b_nm, 0.0))
                    ba_k = bk["asks"][k_i]
                    bb_k = bk["bids"][k_i]
                    if ba_k is None:
                        continue
                    mid_k = 0.5 * (ba_k + bb_k) if bb_k is not None else ba_k
                    pe1 = pe0
                    if mkt_shrink_w > 0.0:
                        pe1 = (1.0 - mkt_shrink_w) * pe1 + mkt_shrink_w * mid_k
                    if mkt_logit_w > 0.0:
                        pe1 = _expit((1.0 - mkt_logit_w) * _logit(pe1) + mkt_logit_w * _logit(mid_k))
                    if low_px_shrink_w > 0.0:
                        w_eff = low_px_shrink_w * (max(0.0, 1.0 - mid_k / 0.50) ** 2)
                        pe1 = (1.0 - w_eff) * pe1 + w_eff * mid_k
                    new_pexec[b_nm] = round(pe1, 6)
                joint["p_exec"] = new_pexec
                live_pe = [float(new_pexec.get(ordered[i], 0.0)) for i in range(K) if i not in ex_set]
                if live_pe:
                    joint["mode_p_exec"] = max(live_pe)
                    best_idx = max([i for i in range(K) if i not in ex_set], key=lambda idx: (float(new_pexec.get(ordered[idx], 0.0)), -idx))
                    joint["mode_bucket"] = ordered[best_idx]

            cfg_sel = cfg
            if "min_ask" in abl or "steady_min_kelly_f" in abl or "fk60_low_k" in abl:
                cfg_sel = {
                    **cfg,
                    "min_ask": min_ask_base,
                    "steady_min_kelly_f": steady_kelly_f,
                    **({"falling_knife_low_px_k": fk60_low_k} if "fk60_low_k" in abl else {}),
                }

            book_rows_cur = materialize_book_rows(ordered, bk)
            sel_wrap = seb_lane.select_seb_bsm_p1_action(
                ordered_buckets=ordered,
                belief=joint,
                book_buckets=book_rows_cur,
                hard_excluded_buckets=hard_ex,
                blocked_buckets=[ordered[i] for i in exited_bkts],
                local_hour=H,
                settlement_unit=st_unit,
                hours_to_peak=h2p,
                cfg=cfg_sel,
            )
            selected = sel_wrap.get("selected") if isinstance(sel_wrap, Mapping) else None
            if not isinstance(selected, Mapping):
                continue

            if selected.get("execution_mode") == "TAKER_1B":
                bk_name = str(selected["bucket"])
                bk_i = ordered.index(bk_name)
                ba = float(selected["best_ask"])
                bb = bk["bids"][bk_i]
                mid = 0.5 * (ba + bb) if bb is not None else ba
                sp = (ba - bb) if bb is not None else float(selected.get("spread") or 0.0)
                dep_usd = float(bk["ask_depth_usd"][bk_i])
                p1_b = float(p1_vec[bk_i])
                ps_b = float(pseb_vec[bk_i])
                p_exec_orig = float(joint["p_exec"][bk_name])
                p_eff = float(selected["p_exec"])
                regime = str(selected.get("seb_regime") or joint.get("seb_regime") or "STEADY")

                # Optional extra ablation checks (NOTE: `falling_knife_low_px_k` runs natively ONCE inside `select_seb_bsm_p1_action`!)
                d60 = float(drop60[bk_i])
                d30 = float(drop30[bk_i])
                if fk_hard_60 is not None and d60 <= float(fk_hard_60):
                    continue
                extra_pen = (
                    fk60_k * max(0.0, -d60)
                    + fk30_k * max(0.0, -d30)
                    + dis_quad_k * (max(0.0, p_exec_orig - ba - 0.15) ** 2)
                )
                adj_ed = float(selected.get("adj_edge") or 0.0)
                req_ed = float(selected.get("req_edge") or 0.08)
                if all_regime_kelly_f > 0.0:
                    req_ed = max(req_ed, round(all_regime_kelly_f * (1.0 - ba), 6))
                wall_pen_1b = max(0.0, float(selected.get("steady_wall_penalty") or 0.0))
                h2p_pen_1b = max(0.0, float(selected.get("prepeak_horizon_penalty") or 0.0))
                fk_pen_native = max(0.0, float(selected.get("falling_knife_penalty") or 0.0))
                # `selected["req_edge"]` ALREADY includes `wall_pen_1b + h2p_pen_1b + fk_pen_native`!
                req_ed_eff = round(req_ed + extra_pen, 6)
                if (extra_pen > 0.0 or all_regime_kelly_f > 0.0) and adj_ed < req_ed_eff - 1e-9:
                    continue

                # Exact production Kelly sizing + L2 book sweep
                kelly_eff_edge = adj_ed - wall_pen_1b - h2p_pen_1b - fk_pen_native - extra_pen
                tau_for_caps = float(fr["tau"]) if (cfg_sel.get("f_afternoon_min_tau") is not None or bool(cfg_sel.get("min_entry_tau"))) else None
                eff_max_ask, scope_max_leg = seb_lane.effective_1b_caps(
                    cfg=cfg_sel,
                    settlement_unit=st_unit,
                    local_hour=H,
                    stake_usdc=float(cfg_sel.get("stake_usdc", 3.0)),
                    tau=tau_for_caps,
                )
                sp_pen_r = float(cfg_sel.get("spread_penalty_k", 0.35))
                sp_free_r = float(cfg_sel.get("spread_free_allowance", 0.04))
                sp_v_r = selected.get("spread")
                sp_cost_r = round(sp_pen_r * max(0.0, float(sp_v_r) - sp_free_r), 6) if sp_v_r is not None else 0.0
                min_conf_r = float(cfg_sel.get("min_model_confirm_edge", 0.04))
                conf_cap_r = (
                    round(float(selected["p1"]) - min_conf_r, 6)
                    if pure_p1_cfg
                    else round(min(float(selected["p1"]), float(selected["p_seb"])) - min_conf_r, 6)
                )
                max_buy_cap = min(eff_max_ask, round(p_eff - req_ed_eff - sp_cost_r, 6), conf_cap_r)
                target_stake, hard_cap = resolve_kelly_leg_sizing(
                    eff_edge=kelly_eff_edge,
                    price=ba,
                    cfg=cfg_sel,
                    fallback_stake=float(cfg_sel.get("stake_usdc", 3.0)),
                    fallback_max_leg_notional=scope_max_leg,
                )
                tick_1b = selected["book_row"].get("price_tick_size") or (ticks_arr[bk_i] if bk_i < len(ticks_arr) else 0.01)
                sized = seb_lane.small_stake_taker_take(
                    selected["book_row"],
                    target_stake,
                    tick_size=tick_1b,
                    min_shares=float(cfg_sel.get("min_shares", 5.0)),
                    walk_ticks=int(cfg_sel.get("walk_ticks", 1)),
                    min_ask_depth_usdc=min_ask_depth,
                    max_leg_notional_usdc=hard_cap,
                    max_price_cap=max_buy_cap,
                    walk_only_when_needed=True,
                )
                if sized.get("refusal"):
                    continue
                eff_px = float(sized["limit_price"])
                shares = float(sized["shares"])
                cost_net = round(float(sized["cost_usdc"]), 4)
                if bool(cfg_sel.get("min5_post_rounding_net_ev_filter", False)):
                    fric_1b = 0.001 if float(tick_1b or 0.01) <= 0.001 + 1e-9 else 0.0
                    if seb_lane.min5_post_rounding_net_ev_1b_refusal(
                        shares=shares,
                        cost_usdc=cost_net,
                        p_exec=p_eff,
                        p1=p1_b,
                        req_edge=req_ed_eff,
                        spread=(float(sp_v_r) if sp_v_r is not None else None),
                        spread_penalty_k=sp_pen_r,
                        spread_free_allowance=sp_free_r,
                        min_model_confirm_edge=min_conf_r,
                        recycle_friction_per_share=fric_1b,
                    ) is not None:
                        continue
                if cost_net <= 0.0 or cost_net > (daily_cap - day_spend) + 1e-6:
                    continue

                hit = (bk_i == winner_k)
                recycle_cost = recycle_friction_usdc(shares, tick_1b, hit)
                hold_pnl = round((shares - recycle_cost if hit else 0.0) - cost_net, 4)

                tr = {
                    "station": st,
                    "day": day,
                    "season": meta["season"],
                    "cluster": cluster,
                    "unit": st_unit,
                    "H": H,
                    "entry_h": H,
                    "entry_ev_h": ev_h,
                    "sub": sub,
                    "minute": loc_min,
                    "regime": regime,
                    "buckets": (bk_i,),
                    "bucket_k": bk_i,
                    "bucket": ordered[bk_i],
                    "winner": ordered[winner_k],
                    "hit": hit,
                    "p1": round(p1_b, 4),
                    "p_seb": round(ps_b, 4),
                    "p_exec": round(p_exec_orig, 4),
                    "p_eff": round(p_eff, 4),
                    "eff_price": round(eff_px, 4),
                    "mid": round(mid, 4),
                    "spread": round(sp, 4),
                    "ask_depth_usdc": round(dep_usd, 2),
                    "drop60": round(d60, 4),
                    "drop30": round(d30, 4),
                    "tau": round(float(fr["tau"]), 4),
                    "shares": round(shares, 4),
                    "remaining_shares": round(shares, 4),
                    "entry_tick_size": float(tick_1b or 0.01),
                    "cost_net": cost_net,
                    "pnl_net": hold_pnl,
                    "hold_pnl": hold_pnl,
                    "exit_type": "HOLD",
                    "exit_price": None,
                    "stopped_h": None,
                }
                trades.append(tr)
                st_st["open_pos"] = tr
                st_st["rounds_used"] = rounds_used + 1
                day_spend += cost_net

            elif selected.get("execution_mode") == "TAKER_2B" and rounds_used == 0:
                b1_nm, b2_nm = selected["buckets"]
                i1, i2 = ordered.index(b1_nm), ordered.index(b2_nm)
                d60_2b = min(float(drop60[i1]), float(drop60[i2]))
                if fk_hard_60 is not None and d60_2b <= float(fk_hard_60):
                    continue
                extra_2b = fk60_k * max(0.0, -d60_2b)
                if extra_2b > 0.0 and float(selected["adj_edge"]) < float(selected["req_edge"]) + extra_2b - 1e-9:
                    continue
                pair_stake, max_leg_n, base_pair_cap_2b, max_cost_per_min_sh_2b = seb_lane.resolve_2b_notional_caps(cfg_sel)
                eff_pair_stake, kelly_leg_cap_2b = resolve_kelly_leg_sizing(
                    eff_edge=float(selected["adj_edge"]) - extra_2b,
                    price=float(selected["pair_cost_sum"]),
                    cfg=cfg_sel,
                    fallback_stake=pair_stake,
                    fallback_max_leg_notional=max_leg_n,
                )
                eff_leg_cap_2b = max(max_leg_n, kelly_leg_cap_2b)
                eff_pair_cap_2b = (
                    max(5.5, min(7.5, round(eff_pair_stake * 1.4, 2)))
                    if bool(cfg_sel.get("kelly_sizing_enabled", False))
                    else base_pair_cap_2b
                )
                min_leg_2b = max(0.01, float(abl.get("pair_min_leg_ask", cfg_sel.get("pair_min_leg_ask", 0.04))))
                tick_2b_1 = book_rows_cur[i1].get("price_tick_size") or (ticks_arr[i1] if i1 < len(ticks_arr) else 0.01)
                tick_2b_2 = book_rows_cur[i2].get("price_tick_size") or (ticks_arr[i2] if i2 < len(ticks_arr) else 0.01)
                pt2 = seb_lane.dual_bucket_equal_payout_take(
                    book_rows_cur[i1],
                    book_rows_cur[i2],
                    eff_pair_stake,
                    tick_size_1=tick_2b_1,
                    tick_size_2=tick_2b_2,
                    min_shares_1=5.0,
                    min_shares_2=5.0,
                    walk_ticks=int(cfg_sel.get("walk_ticks", 1)),
                    max_pair_cost=(0.99 if bool(cfg_sel.get("enable_zero_magic_2b_v_bracket", False)) else float(cfg_sel.get("max_pair_cost_2b", 0.85))),
                    min_leg_ask=min_leg_2b,
                    min_leg_depth_usdc=min_ask_depth,
                    max_leg_notional_usdc=eff_leg_cap_2b,
                    max_pair_notional_usdc=eff_pair_cap_2b,
                )
                if pt2.get("refusal"):
                    continue
                # P0-7: Post-walk confirm & spread-adjusted Kelly edge re-check matching `seb_edge_stop_lane.py`
                walked_csum_2b = float(pt2["pair_cost_sum"])
                min_conf_2b = float(cfg_sel.get("min_model_confirm_edge", 0.04))
                leg_probs_2b = selected.get("leg_probs")
                if isinstance(leg_probs_2b, Sequence) and len(leg_probs_2b) == 2:
                    lp1_2b, lp2_2b = leg_probs_2b[0], leg_probs_2b[1]
                    p1_1_w, p1_2_w = float(lp1_2b["p1"]), float(lp2_2b["p1"])
                    ps_1_w, ps_2_w = float(lp1_2b["p_seb"]), float(lp2_2b["p_seb"])
                    pe_orig_2b = float(lp1_2b["p_exec"]) + float(lp2_2b["p_exec"])
                else:
                    p1_1_w, p1_2_w = float(p1_vec[i1]), float(p1_vec[i2])
                    ps_1_w, ps_2_w = float(pseb_vec[i1]), float(pseb_vec[i2])
                    pe_orig_2b = float(joint["p_exec"][b1_nm]) + float(joint["p_exec"][b2_nm])
                p1_sum = p1_1_w + p1_2_w
                ps_sum = ps_1_w + ps_2_w
                if p1_sum < walked_csum_2b + min_conf_2b - 1e-9 or ((not pure_p1_cfg) and ps_sum < walked_csum_2b + min_conf_2b - 1e-9):
                    continue
                sp_pen_2b = float(cfg_sel.get("spread_penalty_k", 0.35))
                sp_free_2b = float(cfg_sel.get("spread_free_allowance", 0.04))
                sp_sum_2b = float(selected.get("spread") or 0.0)
                adj_ed_2b_walk = round(pe_orig_2b - walked_csum_2b - sp_pen_2b * max(0.0, sp_sum_2b - 2.0 * sp_free_2b), 6)
                steady_kf_2b = max(0.0, float(cfg_sel.get("steady_min_kelly_f") or 0.0))
                req_2b_walk = (
                    round(steady_kf_2b * max(0.0, 1.0 - walked_csum_2b), 6)
                    if steady_kf_2b > 0.0
                    else float(selected.get("req_edge") or 0.085)
                )
                if adj_ed_2b_walk < req_2b_walk + extra_2b - 1e-9:
                    continue

                q1_s = float(pt2["legs"][0]["shares"])
                q2_s = float(pt2["legs"][1]["shares"])
                tot_c_s = round(float(pt2["total_cost_usdc"]), 4)
                if bool(cfg_sel.get("enable_zero_magic_2b_v_bracket", False)):
                    eff_max_ask_2b_r, _ = seb_lane.effective_1b_caps(
                        cfg=cfg_sel,
                        settlement_unit=st_unit,
                        local_hour=H,
                        stake_usdc=float(cfg_sel.get("stake_usdc", 3.0)),
                        tau=float(fr["tau"]) if bool(cfg_sel.get("min_entry_tau")) else None,
                    )
                    if float(pt2["legs"][0]["limit_price"]) > eff_max_ask_2b_r + 1e-9 or float(pt2["legs"][1]["limit_price"]) > eff_max_ask_2b_r + 1e-9:
                        continue
                    pe1_r = float(lp1_2b["p_exec"]) if (isinstance(leg_probs_2b, Sequence) and len(leg_probs_2b) == 2) else float(joint["p_exec"][b1_nm])
                    pe2_r = float(lp2_2b["p_exec"]) if (isinstance(leg_probs_2b, Sequence) and len(leg_probs_2b) == 2) else float(joint["p_exec"][b2_nm])
                    if seb_lane.post_rounding_2b_conditional_kelly_refusal(
                        shares_1=q1_s,
                        shares_2=q2_s,
                        pe_1=pe1_r,
                        pe_2=pe2_r,
                        total_cost_usdc=tot_c_s,
                        spread_sum=sp_sum_2b,
                        steady_min_kelly_f=steady_kf_2b,
                        spread_penalty_k=sp_pen_2b,
                        spread_free_allowance=sp_free_2b,
                        extra_edge_req=extra_2b,
                        max_cost_per_min_share=max_cost_per_min_sh_2b,
                    ) is not None:
                        continue
                min_share_ev_roi = float(cfg_sel.get("min_pair_share_ev_roi_2b", 0.06))
                if bool(cfg_sel.get("min5_post_rounding_net_ev_filter", False)):
                    fric_2b = 0.001 if min(float(tick_2b_1 or 0.01), float(tick_2b_2 or 0.01)) <= 0.001 + 1e-9 else 0.0
                    if seb_lane.min5_post_rounding_net_ev_2b_refusal(
                        shares_1=q1_s,
                        shares_2=q2_s,
                        p1_1=p1_1_w,
                        p1_2=p1_2_w,
                        total_cost_usdc=tot_c_s,
                        min_pair_share_ev_roi_2b=min_share_ev_roi,
                        recycle_friction_per_share=fric_2b,
                    ) is not None:
                        continue
                ev_p1_2b = q1_s * p1_1_w + q2_s * p1_2_w
                ev_ps_2b = q1_s * ps_1_w + q2_s * ps_2_w
                ev_chk_2b = ev_p1_2b if pure_p1_cfg else min(ev_p1_2b, ev_ps_2b)
                if tot_c_s <= 0.0 or ev_chk_2b < tot_c_s * (1.0 + min_share_ev_roi) - 1e-9:
                    continue
                if tot_c_s > (daily_cap - day_spend) + 1e-6:
                    continue
                hit2 = winner_k in (i1, i2)
                win_sh = q1_s if winner_k == i1 else (q2_s if winner_k == i2 else 0.0)
                win_tick = tick_2b_1 if winner_k == i1 else (tick_2b_2 if winner_k == i2 else None)
                rec2 = recycle_friction_usdc(win_sh, win_tick, hit2)
                pnl2 = round((win_sh - rec2 if hit2 else 0.0) - tot_c_s, 4)
                tr2 = {
                    "station": st,
                    "day": day,
                    "season": meta["season"],
                    "cluster": cluster,
                    "unit": st_unit,
                    "H": H,
                    "entry_h": H,
                    "entry_ev_h": ev_h,
                    "sub": sub,
                    "minute": loc_min,
                    "regime": "TAKER_2B",
                    "buckets": (i1, i2),
                    "bucket_k": i1,
                    "bucket": f"{b1_nm}+{b2_nm}",
                    "winner": ordered[winner_k],
                    "hit": hit2,
                    "p1": round(p1_sum, 4),
                    "p_seb": round(ps_sum, 4),
                    "p_exec": round(pe_orig_2b, 4),
                    "p_eff": round(float(selected["p_exec"]), 4),
                    "eff_price": round(walked_csum_2b, 4),
                    "mid": round(walked_csum_2b, 4),
                    "spread": round(sp_sum_2b, 4),
                    "ask_depth_usdc": round(min(float(bk["ask_depth_usd"][i1]), float(bk["ask_depth_usd"][i2])), 2),
                    "drop60": round(d60_2b, 4),
                    "drop30": round(min(float(drop30[i1]), float(drop30[i2])), 4),
                    "tau": round(float(fr["tau"]), 4),
                    "shares": round(min(q1_s, q2_s), 4),
                    "cost_net": tot_c_s,
                    "pnl_net": pnl2,
                    "hold_pnl": pnl2,
                    "exit_type": "HOLD",
                    "exit_price": None,
                    "stopped_h": None,
                }
                trades.append(tr2)
                st_st["open_pos"] = tr2
                st_st["rounds_used"] = rounds_used + 1
                st_st["has_2b"] = True
                day_spend += tot_c_s

    return {"trades": trades}


def summarize(trades: Sequence[Mapping[str, Any]], days_list: Sequence[str]) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {"n": 0, "wr": 0.0, "cost": 0.0, "pnl": 0.0, "roi": 0.0, "sharpe": 0.0, "max_dd": 0.0, "avg_px": 0.0, "avg_pe": 0.0}
    w = sum(1 for t in trades if t["hit"])
    cost = sum(float(t["cost_net"]) for t in trades)
    pnl = sum(float(t["pnl_net"]) for t in trades)
    by_d = defaultdict(float)
    for t in trades:
        by_d[t["day"]] += float(t["pnl_net"])
    daily = [by_d.get(d, 0.0) for d in sorted(days_list)]
    mu = float(np.mean(daily)) if daily else 0.0
    sd = float(np.std(daily, ddof=1)) if len(daily) > 1 else 0.0
    sharpe = (mu / sd * math.sqrt(365.0)) if sd > 1e-9 else 0.0
    eq = peak = max_dd = 0.0
    for v in daily:
        eq += v
        if eq > peak:
            peak = eq
        if eq - peak < max_dd:
            max_dd = eq - peak
    avg_px = sum(float(t["eff_price"]) for t in trades) / n
    avg_pe = sum(float(t["p_exec"]) for t in trades) / n
    lt40 = sum(1 for t in trades if float(t["eff_price"]) < 0.40) / n * 100.0
    stopped = sum(1 for t in trades if t["exit_type"] == "SELL_STOP")
    return {
        "n": n,
        "wr": round(w / n * 100.0, 2),
        "cost": round(cost, 2),
        "pnl": round(pnl, 2),
        "roi": round(pnl / cost * 100.0, 2) if cost > 0 else 0.0,
        "sharpe": round(sharpe, 2),
        "max_dd": round(max_dd, 2),
        "avg_px": round(avg_px * 100.0, 1),
        "avg_pe": round(avg_pe * 100.0, 1),
        "overconf": round((avg_pe - w / n) * 100.0, 1),
        "lt40_pct": round(lt40, 1),
        "stopped": stopped,
    }


def compare_trades(base_trades: Sequence[Mapping[str, Any]], cand_trades: Sequence[Mapping[str, Any]], days_list: Sequence[str]) -> dict[str, Any]:
    b_map = {(t["day"], t["station"], t["bucket"]): t for t in base_trades}
    c_map = {(t["day"], t["station"], t["bucket"]): t for t in cand_trades}
    dropped = [b_map[k] for k in b_map if k not in c_map]
    added = [c_map[k] for k in c_map if k not in b_map]
    miskilled_w = [t for t in dropped if t["pnl_net"] > 0]
    avoided_l = [t for t in dropped if t["pnl_net"] <= 0]

    # Paired daily bootstrap P(delta_pnl > 0)
    bd = defaultdict(float); cd = defaultdict(float)
    for t in base_trades: bd[t["day"]] += float(t["pnl_net"])
    for t in cand_trades: cd[t["day"]] += float(t["pnl_net"])
    diffs = np.array([cd.get(d, 0.0) - bd.get(d, 0.0) for d in sorted(days_list)], float)
    rng = np.random.default_rng(20261217)
    boot = rng.choice(diffs, size=(4000, len(diffs)), replace=True).sum(axis=1)
    p_gt0 = float(np.mean(boot > 0.0) * 100.0)

    ret_pct = (len(cand_trades) / len(base_trades) * 100.0) if base_trades else 100.0
    return {
        "retention_pct": round(ret_pct, 1),
        "delta_pnl": round(sum(t["pnl_net"] for t in cand_trades) - sum(t["pnl_net"] for t in base_trades), 2),
        "boot_p_gt0": round(p_gt0, 1),
        "dropped_n": len(dropped),
        "miskilled_w_n": len(miskilled_w),
        "miskilled_w_pnl": round(sum(t["pnl_net"] for t in miskilled_w), 2),
        "avoided_l_n": len(avoided_l),
        "avoided_l_pnl": round(sum(t["pnl_net"] for t in avoided_l), 2),
        "added_n": len(added),
        "added_pnl": round(sum(t["pnl_net"] for t in added), 2),
    }


def run_audit(panel: Mapping[str, Any]) -> None:
    phys_cut, pool_cut = resolve_panel_train_cutoffs(panel)
    if "DEC_POST_CUTOFF_FULL_DAYS" in panel.get("windows", {}):
        full_d = sorted(panel["windows"]["DEC_POST_CUTOFF_FULL_DAYS"])
        all_d = sorted(panel["windows"].get("DEC_POST_CUTOFF_ALL_SETTLED", full_d))
        st_full = classify_window_oos_status(full_d, physics_train_cutoff=phys_cut, pool_train_cutoff=pool_cut)
        print(f"\n================ POST-CUTOFF BLIND L2 AUDIT [{st_full} > pool_cutoff={pool_cut}] ================")
        res = simulate_seb_regime(panel, all_d, mode="live_multipoint")["trades"]
        for lbl, ds in [("DEC_FULL", full_d), ("DEC_ALL", all_d)]:
            s = summarize([t for t in res if t["day"] in set(ds)], ds)
            nd = max(len(ds), 1)
            print(f"    {lbl:<10} ({len(ds)}d): n={s['n']:>3} ({s['n']/nd:>4.1f}/d) | WR={s['wr']:>5.1f}% | AvgPx={s['avg_px']:>4.1f}% (<40c:{s['lt40_pct']:>4.1f}%) | AvgPe={s['avg_pe']:>4.1f}% (Overconf {s['overconf']:>+5.1f}pp) | PnL=${s['pnl']:>+7.2f} ({s['roi']:>+5.1f}%) | Sh={s['sharpe']:>+5.2f} | DD=${s['max_dd']:>+6.2f} | Stop={s['stopped']}")
        return

    aut49 = sorted(panel["windows"]["AUTUMN_49D"])
    aut34 = sorted(panel["windows"]["AUTUMN_34D"])
    win11 = sorted(panel["windows"]["WINTER_11D"])
    oos45 = sorted(set(aut34) | set(win11))
    all60 = sorted(set(aut49) | set(win11))
    oos45_tag = classify_window_oos_status(oos45, physics_train_cutoff=phys_cut, pool_train_cutoff=pool_cut)

    print(f"\n================ 1. THREE-REGIME ALIGNMENT AUDIT (45d/60d [{oos45_tag}: pool_train_cutoff={pool_cut or 'unknown'}]) ================")
    for mode in ("legacy_eoh", "real_l2_eoh", "live_multipoint"):
        res = simulate_seb_regime(panel, all60, mode=mode)["trades"]
        s60 = summarize(res, all60)
        s45 = summarize([t for t in res if t["day"] in set(oos45)], oos45)
        s34 = summarize([t for t in res if t["day"] in set(aut34)], aut34)
        s11 = summarize([t for t in res if t["day"] in set(win11)], win11)
        print(f"\n  [{mode.upper()}]")
        for lbl, s, nd in [("ALL 60d", s60, 60), ("HIST 45d", s45, 45), ("AUT 34d", s34, 34), ("WIN 11d", s11, 11)]:
            print(f"    {lbl:<8} [{oos45_tag}]: n={s['n']:>3} ({s['n']/nd:>4.1f}/d) | WR={s['wr']:>5.1f}% | AvgPx={s['avg_px']:>4.1f}% (<40c:{s['lt40_pct']:>4.1f}%) | AvgPe={s['avg_pe']:>4.1f}% (Overconf {s['overconf']:>+5.1f}pp) | PnL=${s['pnl']:>+7.2f} ({s['roi']:>+5.1f}%) | Sh={s['sharpe']:>+5.2f} | DD=${s['max_dd']:>+6.2f} | Stop={s['stopped']}")

    if POST_CUTOFF_PANEL_PKL.is_file():
        try:
            with POST_CUTOFF_PANEL_PKL.open("rb") as fh_pc:
                pc_panel = pickle.load(fh_pc)
            pc_days = sorted(pc_panel["windows"].get("DEC_POST_CUTOFF_FULL_DAYS") or pc_panel["windows"].get("DEC_POST_CUTOFF_ALL_SETTLED") or ())
            if pc_days:
                pc_tag = classify_window_oos_status(pc_days, physics_train_cutoff=phys_cut, pool_train_cutoff=pool_cut)
                pc_tr = simulate_seb_regime(pc_panel, pc_days, mode="live_multipoint")["trades"]
                spc = summarize(pc_tr, pc_days)
                print(f"\n  [DEC_POST_CUTOFF_OOS ({pc_days[0]}..{pc_days[-1]}, {len(pc_days)}d) [{pc_tag}]]")
                print(f"    POST_OOS [{pc_tag}]: n={spc['n']:>3} ({spc['n']/len(pc_days):>4.1f}/d) | WR={spc['wr']:>5.1f}% | AvgPx={spc['avg_px']:>4.1f}% (<40c:{spc['lt40_pct']:>4.1f}%) | AvgPe={spc['avg_pe']:>4.1f}% (Overconf {spc['overconf']:>+5.1f}pp) | PnL=${spc['pnl']:>+7.2f} ({spc['roi']:>+5.1f}%) | Sh={spc['sharpe']:>+5.2f} | DD=${spc['max_dd']:>+6.2f} | Stop={spc['stopped']}")
        except Exception as exc:
            print(f"\n  [DEC_POST_CUTOFF_OOS] Warning: could not load {POST_CUTOFF_PANEL_PKL.name}: {exc}")

    # Detailed microstructure slices on REAL_L2_LIVE_MULTIPOINT (45d historical regression slice)
    mp_all = simulate_seb_regime(panel, all60, mode="live_multipoint")["trades"]
    mp_45 = [t for t in mp_all if t["day"] in set(oos45)]

    print(f"\n================ 2. LIVE_MULTIPOINT (45d [{oos45_tag}]) MICROSTRUCTURE SLICES ================")
    print("  --- By Intra-Hour Checkpoint (sub=0 :00-:10 vs sub=1 :11-:35 vs sub=2 :36-:58) ---")
    for sub, lbl in ((0, ":00-:10 (sub=0)"), (1, ":11-:35 (sub=1)"), (2, ":36-:58 (sub=2)")):
        sub_t = [t for t in mp_45 if t["sub"] == sub]
        s = summarize(sub_t, oos45)
        fk_n = sum(1 for t in sub_t if t["drop60"] <= -0.05)
        print(f"    {lbl:<18}: n={s['n']:>3} | WR={s['wr']:>5.1f}% | AvgPx={s['avg_px']:>4.1f}% | FK(<=-5c)={fk_n:>2} | PnL=${s['pnl']:>+7.2f} ({s['roi']:>+6.1f}%)")

    print("  --- By Pre-Entry 60m Market Drop (Falling Knife Slice, 45d OOS) ---")
    for lbl, pred in [
        ("Crash    (drop60 <= -0.10)", lambda t: t["drop60"] <= -0.10),
        ("Drop     (-0.10 < d <= -0.05)", lambda t: -0.10 < t["drop60"] <= -0.05),
        ("Mild     (-0.05 < d <= -0.01)", lambda t: -0.05 < t["drop60"] <= -0.01),
        ("Flat/Up  (drop60 > -0.01)", lambda t: t["drop60"] > -0.01),
    ]:
        sub_t = [t for t in mp_45 if pred(t)]
        s = summarize(sub_t, oos45)
        print(f"    {lbl:<30}: n={s['n']:>3} | WR={s['wr']:>5.1f}% | AvgPx={s['avg_px']:>4.1f}% | AvgPe={s['avg_pe']:>4.1f}% | PnL=${s['pnl']:>+7.2f} ({s['roi']:>+6.1f}%)")

    print("  --- By Entry Price Bucket (45d OOS) ---")
    for lbl, lo, hi in [("<0.20", 0, 0.20), ("0.20-0.30", 0.20, 0.30), ("0.30-0.40", 0.30, 0.40), ("0.40-0.55", 0.40, 0.55), (">=0.55", 0.55, 1.01)]:
        sub_t = [t for t in mp_45 if lo <= t["eff_price"] < hi]
        s = summarize(sub_t, oos45)
        print(f"    px {lbl:<10}: n={s['n']:>3} | WR={s['wr']:>5.1f}% | AvgPx={s['avg_px']:>4.1f}% | AvgPe={s['avg_pe']:>4.1f}% (Overconf {s['overconf']:>+5.1f}pp) | PnL=${s['pnl']:>+7.2f} ({s['roi']:>+6.1f}%)")

    print("  --- By 09-10h Opening Burst (:00-:10 vs :11-:58, 45d OOS) ---")
    for hl, hpred in [("09-10h", lambda t: t["H"] in (9, 10)), ("11-12h", lambda t: t["H"] in (11, 12)), ("13-18h", lambda t: t["H"] >= 13)]:
        s0 = summarize([t for t in mp_45 if hpred(t) and t["sub"] == 0], oos45)
        s1 = summarize([t for t in mp_45 if hpred(t) and t["sub"] > 0], oos45)
        print(f"    {hl} | sub=0(:00-:10): n={s0['n']:>2} WR={s0['wr']:>5.1f}% PnL=${s0['pnl']:>+6.2f} ({s0['roi']:>+5.1f}%) || sub>0(:11-:58): n={s1['n']:>3} WR={s1['wr']:>5.1f}% PnL=${s1['pnl']:>+7.2f} ({s1['roi']:>+5.1f}%)")


def run_ablations(panel: Mapping[str, Any], out_json: Path | None = None) -> dict[str, Any]:
    aut49 = sorted(panel["windows"]["AUTUMN_49D"])
    aut34 = sorted(panel["windows"]["AUTUMN_34D"])
    win11 = sorted(panel["windows"]["WINTER_11D"])
    oos45 = sorted(set(aut34) | set(win11))
    all60 = sorted(set(aut49) | set(win11))

    jcache = precompute_multipoint_joints(panel)
    base_60 = simulate_seb_regime(panel, all60, mode="live_multipoint", joint_cache=jcache)["trades"]
    base_45 = [t for t in base_60 if t["day"] in set(oos45)]

    candidates = [
        ("BASE_LIVE_HEAD", {}),
        # Axis 1: Entry Timing & Low-Px Falling-Knife Protection
        ("A1_MINH10", {"min_hour": 10}),
        ("A2_MINH10_SKIP_10OPEN", {"min_hour": 10, "skip_open_sub0": True}),
        ("A3_MINH11", {"min_hour": 11}),
        ("A4_H2P_5.0", {"max_h2p": 5.0}),
        ("A5_FK60_LOWPX_k0.35", {"fk60_low_k": 0.35}),
        ("A5_FK60_LOWPX_k0.60", {"fk60_low_k": 0.60}),
        ("A6_FK60_ALL_k0.25", {"fk60_pen_k": 0.25}),
        ("A7_FK60_HARD_-15c", {"fk_hard_60": -0.15}),
        # Axis 2: 20-40c Overconfidence, Market-Prior Shrinkage & 2B Dying-Leg Guard
        ("B1_LIN_SHRINK_w0.10", {"mkt_shrink_w": 0.10}),
        ("B1_LIN_SHRINK_w0.15", {"mkt_shrink_w": 0.15}),
        ("B2_LOGIT_SHRINK_w0.15", {"mkt_logit_w": 0.15}),
        ("B3_LOWPX_SHRINK_w0.20", {"low_px_shrink_w": 0.20}),
        ("B3_LOWPX_SHRINK_w0.30", {"low_px_shrink_w": 0.30}),
        ("B4_ALLREG_KELLY_f0.26", {"all_regime_kelly_f": 0.26}),
        ("B4_ALLREG_KELLY_f0.30", {"all_regime_kelly_f": 0.30}),
        ("B5_MIN_ASK_0.24", {"min_ask": 0.24}),
        ("B5_MIN_ASK_0.28", {"min_ask": 0.28}),
        ("B6_2B_MIN_LEG_0.15", {"pair_min_leg_ask": 0.15}),
        # Axis 3: High-Retention Orthogonal Combos
        ("C1_H10_SKIP0+KELLY0.26+FKL0.4", {"min_hour": 10, "skip_open_sub0": True, "all_regime_kelly_f": 0.26, "fk60_low_k": 0.40}),
        ("C2_H11+KELLY0.26+FKL0.35", {"min_hour": 11, "all_regime_kelly_f": 0.26, "fk60_low_k": 0.35}),
        ("C3_H10_SKIP0+LOWPX0.25+FKL0.35", {"min_hour": 10, "skip_open_sub0": True, "low_px_shrink_w": 0.25, "fk60_low_k": 0.35}),
        ("C4_H11+LOWPX0.25+FKL0.35", {"min_hour": 11, "low_px_shrink_w": 0.25, "fk60_low_k": 0.35}),
    ]

    print("\n================ 3. CROSS-SEASON ABLATIONS ON LIVE_MULTIPOINT REAL L2 (45d STRICT OOS) ================")
    hdr = f"{'Candidate':<28} | {'45d n(Ret%)':>12} {'WR%':>5} {'PnL($)':>8} {'ROI%':>6} {'Sh':>5} {'P>0':>5} | {'AUT34($/n)':>12} {'WIN11($/n)':>11} | {'Drop W/L':>9} {'Miskill$':>8}"
    print(hdr)
    print("-" * len(hdr))
    report = {}
    for name, abl in candidates:
        t60 = base_60 if not abl else simulate_seb_regime(panel, all60, mode="live_multipoint", ablation=abl, joint_cache=jcache)["trades"]
        t45 = [t for t in t60 if t["day"] in set(oos45)]
        t34 = [t for t in t60 if t["day"] in set(aut34)]
        t11 = [t for t in t60 if t["day"] in set(win11)]
        s45 = summarize(t45, oos45)
        s34 = summarize(t34, aut34)
        s11 = summarize(t11, win11)
        s60 = summarize(t60, all60)
        cmp45 = compare_trades(base_45, t45, oos45)
        # Cluster breakdown on 45d OOS
        by_cl = {}
        for cl in sorted({t["cluster"] for t in base_45} | {t["cluster"] for t in t45}):
            sc_b = summarize([t for t in base_45 if t["cluster"] == cl], oos45)
            sc_c = summarize([t for t in t45 if t["cluster"] == cl], oos45)
            by_cl[cl] = {"base_pnl": sc_b["pnl"], "cand_pnl": sc_c["pnl"], "delta_pnl": round(sc_c["pnl"] - sc_b["pnl"], 2), "n": sc_c["n"]}
        report[name] = {"ablation": abl, "oos45": s45, "aut34": s34, "win11": s11, "all60": s60, "cmp45": cmp45, "clusters45": by_cl}
        print(
            f"{name:<28} | {s45['n']:>3} ({cmp45['retention_pct']:>5.1f}%) {s45['wr']:>5.1f} {s45['pnl']:>+8.2f} {s45['roi']:>+5.1f}% {s45['sharpe']:>+5.2f} {cmp45['boot_p_gt0']:>4.1f}% | "
            f"{s34['pnl']:>+6.1f}/{s34['n']:<3d}  {s11['pnl']:>+6.1f}/{s11['n']:<2d}  | "
            f"{cmp45['miskilled_w_n']:>2}W/{cmp45['avoided_l_n']:<2d}L   {cmp45['miskilled_w_pnl']:>+7.2f}"
        )

    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(f"\nSaved full ablation report to {out_json}")
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true", help="Build & cache 60d real multi-point L2 CLOB panel")
    ap.add_argument("--audit", action="store_true", help="Run 3-regime alignment audit & microstructure slices")
    ap.add_argument("--ablate", action="store_true", help="Run cross-season ablations on both core issues")
    ap.add_argument("--cache", default=None, help="Explicit panel .pkl path (defaults to SHA256-synced active panel)")
    ap.add_argument("--no-auto-sync", action="store_true", help="Fail closed instead of auto-rebuilding if panel SHA256 != live artifact")
    ap.add_argument("--out-json", default=str(HOT / "cache" / "live_regime_l2_ablation_report.json"))
    args = ap.parse_args()

    if args.cache:
        cache_p = Path(args.cache)
    elif args.build:
        cache_p = SKELETON_CACHE_PKL
    else:
        cache_p = resolve_default_l2_panel_path(auto_rebuild=not args.no_auto_sync)

    if args.build or not cache_p.exists():
        panel = build_panel(cache_p)
    else:
        with cache_p.open("rb") as fh:
            panel = pickle.load(fh)
        print(f"[LOAD] Loaded {cache_p} (ver={panel.get('artifact_version', 'v23')}, {len(panel['mp_books'])} multi-point real L2 books)", flush=True)

    if args.audit:
        run_audit(panel)
    if args.ablate:
        run_ablations(panel, Path(args.out_json))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
