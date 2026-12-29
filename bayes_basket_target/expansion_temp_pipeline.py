"""End-to-End Closed-Loop Runtime Pipeline for Expansion Temperature Markets (`Daily T_min` + `NASA GISS`).

Connects all 7 production links inside an isolated hot-tier SSOT (`/Users/xiong/weather_hot/expansion_temp_ssot.db`)
with ZERO writes or interference to live `T_max` services (`bayes_basket_target_ssot.db`, `archive.db`):
  1. Market Registry Sync (`expansion_market_registry`) from official L2 frames & catalog cache.
  2. Daily Causal Rolling-60d Fitter (`expansion_model_artifacts`, `max_fit_end_minus_eval_day <= -1`,
     `sign_violations == 0` verified across all 6 Nocturnal SBL channels).
  3. Live `P0_TMIN -> Stage-A-Tmin -> U-Shaped Stage-B-Tmin (P1_TMIN)` & `P1_GISS` Envelope Serving
     on exact Polymarket listed bucket geometries (`expansion_probability_envelopes`).
  4. Multi-Level L2 Orderbook Join + Normalized Shannon Entropy Brake + Sub-Hourly MADIS/ASOS
     Soft-Undercut Guard + Pure Kelly Sizing (`expansion_trade_decisions`).
  5. Exact Production Gateway Payload Assembly (`order_submission.build_place_order_payload`):
     - Default `shadow_forward_no_live` (`live_submit_authorized=false`): validates the exact gateway
       payload and records `SHADOW_FILLED` intents at walked multi-level L2 VWAP (`expansion_order_intents`).
     - When `live_submit_authorized=true` + `live_intent_armed()` + no `live_paused.flag`: submits
       through the single local `ClobOrderServiceClient` gateway with content-addressed idempotency.
  6. Official Next-Day First-METAR Finality Truth Materialization & Automated Forward OOS LogScore /
     Shadow-and-Live PnL Reconciliation (`expansion_settlement_truth`).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo
import zlib

import numpy as np

from .contracts import content_sha256
from .lane_common import MIN_MARKETABLE_NOTIONAL_USDC, PAUSE_FLAG_PATH
from .macro_giss_loti import (
    competition_rank_descending,
    daily_anomalies_1951_1980_hundredths,
    parse_era5_climatepulse_csv,
    parse_giss_anomaly_bracket_hundredths,
    parse_giss_loti_table,
    predict_giss_month_strict_asof,
)
from .order_submission import (
    PLACE_ORDER_PATH,
    build_place_order_payload,
    classify_submission_response,
    fill_from_gateway_response,
    fill_quantities,
    live_intent_armed,
)
from .tmin_four_layer_engine import (
    P0_TMIN_DEFAULT_THETA,
    STAGE_A_DEFAULT_THETA,
    STAGE_A_OPERATOR_NAMES,
    STAGE_B_DEFAULT_THETA,
    build_synthetic_market_geometry_c,
    censor_p0_with_running_ceiling,
    decode_metar_sbl_observables,
    fit_p0_tmin_theta,
    fit_stage_a_tmin_theta,
    fit_stage_b_tmin_theta,
    fuse_stage_b_tmin,
    predict_p0_tmin_single,
    predict_stage_a_tmin_frame,
    validate_stage_a_tmin_sign_hygiene,
    winning_bucket_index,
)
from .tmin_settlement_truth import (
    QualifyingTminReport,
    celsius_to_settled_integer,
    evaluate_tmin_cold_spike_guard,
    is_routine_metar_report,
    match_polymarket_bucket_label,
    parse_polymarket_temp_bucket_bounds_c,
    qualifying_observation_temperature_c,
)

ROOT = Path(__file__).resolve().parents[1]
HOT = Path("/Users/xiong/weather_hot")
DEFAULT_EXPANSION_SSOT_DB = HOT / "expansion_temp_ssot.db"
DEFAULT_LANES_CONFIG_PATH = ROOT / "config" / "trading" / "expansion_temp_lanes_v1.json"
DEFAULT_L2_ARCHIVE_DIR = HOT / "l2_archive"

PURE_NATIVE_DET_SYSTEMS: frozenset[str] = frozenset({
    "ECMWF_IFS_HRES_NATIVE_POINT",
    "NOAA_GFS_025_NATIVE_POINT",
    "NOAA_GFS_025_HOURLY_NATIVE_POINT",
    "NOAA_GFS_SFLUX_13KM_NATIVE_POINT",
    "ECMWF_AIFS_SINGLE_POINT",
    "NOAA_AIGFS_025_NATIVE_POINT",
    "UKMO_GLOBAL_10KM_NATIVE_POINT",
    "DWD_ICON_GLOBAL_13KM_NATIVE_POINT",
    "METEOFRANCE_ARPEGE_025_NATIVE_POINT",
    "NCEP_NBM_POINT",
    "NCEP_HRRR_POINT",
})

EXPANSION_SSOT_DDL = """
CREATE TABLE IF NOT EXISTS expansion_market_registry (
    market_family TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    event_key TEXT NOT NULL,
    event_slug TEXT NOT NULL,
    settlement_timezone TEXT NOT NULL,
    settlement_unit TEXT NOT NULL,
    buckets_json TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    PRIMARY KEY (market_family, scope_id, event_key)
);

CREATE TABLE IF NOT EXISTS expansion_model_artifacts (
    artifact_key TEXT PRIMARY KEY,
    trained_through_date TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    artifact_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS expansion_closed_tmin_day_cache (
    station_id TEXT NOT NULL,
    event_date TEXT NOT NULL,
    unit TEXT NOT NULL,
    tmin_c REAL NOT NULL,
    settled_int INTEGER NOT NULL,
    det_json TEXT NOT NULL,
    ens_json TEXT NOT NULL,
    lc24_json TEXT,
    obs_pts_json TEXT NOT NULL,
    PRIMARY KEY (station_id, event_date)
);

CREATE TABLE IF NOT EXISTS expansion_probability_envelopes (
    envelope_id TEXT PRIMARY KEY,
    market_family TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    event_key TEXT NOT NULL,
    stage TEXT NOT NULL,
    as_of_utc TEXT NOT NULL,
    local_hour REAL,
    tau_info REAL,
    mu_val REAL,
    sd_val REAL,
    r_ceiling_c REAL,
    soft_undercut_c REAL,
    obs_age_sec REAL,
    buckets_probs_json TEXT NOT NULL,
    features_json TEXT NOT NULL,
    artifact_sha256 TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exp_env_scope
    ON expansion_probability_envelopes (market_family, scope_id, event_key, as_of_utc DESC);

CREATE TABLE IF NOT EXISTS expansion_latest_envelopes (
    market_family TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    event_key TEXT NOT NULL,
    envelope_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    as_of_utc TEXT NOT NULL,
    local_hour REAL,
    tau_info REAL,
    mu_val REAL,
    sd_val REAL,
    r_ceiling_c REAL,
    soft_undercut_c REAL,
    obs_age_sec REAL,
    buckets_probs_json TEXT NOT NULL,
    features_json TEXT NOT NULL,
    artifact_sha256 TEXT NOT NULL,
    PRIMARY KEY (market_family, scope_id, event_key)
);

CREATE TABLE IF NOT EXISTS expansion_trade_decisions (
    decision_id TEXT PRIMARY KEY,
    slot_utc TEXT NOT NULL,
    market_family TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    event_key TEXT NOT NULL,
    envelope_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    decided_state TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    candidate_bucket TEXT,
    p_model REAL,
    p_exec REAL,
    bid_px REAL,
    ask_px REAL,
    walked_px REAL,
    spread REAL,
    ask_depth_usdc REAL,
    req_edge REAL,
    net_edge REAL,
    created_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exp_dec_slot
    ON expansion_trade_decisions (slot_utc DESC, market_family);

CREATE TABLE IF NOT EXISTS expansion_order_intents (
    order_intent_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    decision_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    market_family TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    event_key TEXT NOT NULL,
    event_slug TEXT NOT NULL,
    bucket TEXT NOT NULL,
    token_id TEXT NOT NULL,
    limit_price REAL NOT NULL,
    requested_size REAL NOT NULL,
    notional_usdc REAL NOT NULL,
    execution_mode TEXT NOT NULL,
    intent_state TEXT NOT NULL,
    fill_price REAL,
    fill_shares REAL,
    fill_cost_usdc REAL,
    gateway_payload_json TEXT NOT NULL,
    gateway_receipt_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    settled_at_utc TEXT,
    settled_winning_bucket TEXT,
    settled_win INTEGER,
    settled_pnl_usdc REAL
);
CREATE INDEX IF NOT EXISTS idx_exp_intent_scope
    ON expansion_order_intents (market_family, scope_id, event_key);

CREATE TABLE IF NOT EXISTS expansion_settlement_truth (
    market_family TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    event_key TEXT NOT NULL,
    settled_int INTEGER NOT NULL,
    settled_raw_val REAL NOT NULL,
    winning_bucket TEXT NOT NULL,
    report_count INTEGER NOT NULL,
    p0_log_score REAL,
    p1_log_score REAL,
    finalized_at_utc TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    PRIMARY KEY (market_family, scope_id, event_key)
);
"""

GatewayTransport = Callable[[str, Mapping[str, Any]], Mapping[str, Any]]


def open_expansion_ssot(db_path: Path = DEFAULT_EXPANSION_SSOT_DB) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript(EXPANSION_SSOT_DDL)
    return conn


def load_expansion_lanes_config(config_path: Path = DEFAULT_LANES_CONFIG_PATH) -> dict[str, Any]:
    return json.loads(config_path.read_text(encoding="utf-8"))


def default_gateway_transport(path: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """Route authorized orders strictly through the single local `clob_order_service` gateway."""
    if path != PLACE_ORDER_PATH:
        raise ValueError(f"unsupported_gateway_path:{path}")
    from clob_order_service_client import ClobOrderServiceClient  # noqa: PLC0415

    return ClobOrderServiceClient(timeout_seconds=15.0).place_order(payload)


def normalized_shannon_entropy(probs: np.ndarray) -> float:
    alive = probs[probs > 1e-12]
    if len(alive) <= 1:
        return 0.0
    h = -float(np.sum(alive * np.log(alive)))
    return float(np.clip(h / math.log(len(alive)), 0.0, 1.0))


def _fok_whole_cent_shares_down(price: float, shares: float) -> float:
    """Largest share count `<= shares` (in hundredths) whose USDC cost at `price` is whole cents."""
    p = round(float(price) * 1000)
    if p <= 0:
        return 0.0
    s = int(math.floor(float(shares) * 100.0 + 1e-6))
    while s > 0 and (p * s) % 1000 != 0:
        s -= 1
    return s / 100.0


def _fok_whole_cent_shares_up(price: float, min_shares: float = 5.0) -> float:
    """Smallest share count `>= min_shares` (in hundredths) whose USDC cost at `price` is whole cents."""
    p = round(float(price) * 1000)
    if p <= 0:
        return float(min_shares)
    s = int(math.ceil(float(min_shares) * 100.0 - 1e-6))
    s = max(s, int(math.ceil(MIN_MARKETABLE_NOTIONAL_USDC * 100_000.0 / p - 1e-9)))
    while (p * s) % 1000 != 0:
        s += 1
    return s / 100.0


def walk_l2_ask_book(
    asks: Sequence[Sequence[float]],
    *,
    stake_usdc: float,
    tick_size: float,
    walk_ticks: int,
    max_ask: float,
) -> dict[str, Any] | None:
    """Walk multi-level L2 asks within `best_ask + walk_ticks * tick_size` to compute FOK-valid shares & VWAP."""
    if not asks:
        return None
    best_ask = float(asks[0][0])
    cap_px = min(float(max_ask), round(best_ask + max(0, int(walk_ticks)) * float(tick_size) + 1e-9, 4))
    if best_ask > cap_px + 1e-9:
        return None

    avail_depth_usdc = 0.0
    avail_shares = 0.0
    rem_usdc = float(stake_usdc)
    acc_shares = 0.0
    acc_cost = 0.0
    worst_px = best_ask

    for lv in asks:
        px, sh = float(lv[0]), float(lv[1])
        if px > cap_px + 1e-9 or sh <= 0.0:
            continue
        lv_usdc = px * sh
        avail_depth_usdc += lv_usdc
        avail_shares += sh
        if rem_usdc > 1e-9:
            take_usdc = min(rem_usdc, lv_usdc)
            take_sh = take_usdc / px
            acc_shares += take_sh
            acc_cost += take_usdc
            rem_usdc -= take_usdc
            worst_px = px

    # Polymarket FOK BUY venue invariant: >= 5.0 shares, >= $1.00 notional, and 2-decimal USDC maker amount
    shares_q = _fok_whole_cent_shares_down(worst_px, acc_shares)
    hard_notional_cap = max(MIN_MARKETABLE_NOTIONAL_USDC, float(stake_usdc) * 1.35, 5.25 * float(max_ask))
    if shares_q < 5.0:
        min_sh = _fok_whole_cent_shares_up(worst_px, 5.0)
        if avail_shares + 1e-6 >= min_sh and min_sh * worst_px <= hard_notional_cap + 1e-9:
            shares_q = min_sh
        else:
            return {
                "executable": False,
                "reason": "BELOW_VENUE_5SHARE_MIN_LOT",
                "best_ask": best_ask,
                "avail_depth_usdc": round(avail_depth_usdc, 4),
            }

    # Re-walk exact VWAP for `shares_q` across levels
    rem_sh = shares_q
    vwap_cost = 0.0
    for lv in asks:
        px, sh = float(lv[0]), float(lv[1])
        if px > worst_px + 1e-9 or sh <= 0.0 or rem_sh <= 1e-9:
            continue
        take_sh = min(rem_sh, sh)
        vwap_cost += take_sh * px
        rem_sh -= take_sh
    if rem_sh > 1e-6:
        vwap_cost += rem_sh * worst_px

    vwap_px = vwap_cost / max(1e-9, shares_q)
    notional_at_limit = round(shares_q * worst_px, 2)
    if notional_at_limit < MIN_MARKETABLE_NOTIONAL_USDC - 1e-9:
        return {
            "executable": False,
            "reason": "BELOW_1USDC_MARKETABLE_FLOOR",
            "best_ask": best_ask,
            "avail_depth_usdc": round(avail_depth_usdc, 4),
        }

    return {
        "executable": True,
        "best_ask": round(best_ask, 4),
        "limit_price": round(worst_px, 4),
        "vwap_price": round(min(worst_px, vwap_px), 4),
        "shares": round(shares_q, 2),
        "notional_usdc": notional_at_limit,
        "avail_depth_usdc": round(avail_depth_usdc, 4),
    }


def sync_registry_and_latest_books(
    ssot_conn: sqlite3.Connection,
    *,
    l2_archive_dir: Path = DEFAULT_L2_ARCHIVE_DIR,
    now_iso: str,
) -> tuple[str, dict[tuple[str, str, str], dict[str, Any]]]:
    """Upsert active scopes from `l2_archive` into `expansion_market_registry` and return `(slot_utc, latest_books)`."""
    db_files = sorted(l2_archive_dir.glob("expansion_temp_l2_frames_*.sqlite"))
    if not db_files:
        return "", {}

    # Also read catalog cache if present for market metadata
    cat_meta: dict[tuple[str, str, str], dict[str, Any]] = {}
    cat_p = l2_archive_dir / "expansion_temp_catalog_cache.json"
    if cat_p.is_file():
        try:
            for sc in (json.loads(cat_p.read_text(encoding="utf-8")).get("scopes") or []):
                pk = (str(sc["market_family"]), str(sc["scope_id"]), str(sc["event_key"]))
                cat_meta[pk] = sc
        except Exception:
            pass

    existing_reg_pks = {
        (str(r[0]), str(r[1]), str(r[2]))
        for r in ssot_conn.execute("SELECT market_family, scope_id, event_key FROM expansion_market_registry").fetchall()
    }

    l2_conn = sqlite3.connect(f"file:{db_files[-1]}?mode=ro", uri=True)
    l2_conn.execute("PRAGMA query_only=ON")
    try:
        row = l2_conn.execute("SELECT MAX(slot_utc) FROM official_expansion_l2_frames").fetchone()
        slot_utc = str((row[0] if row else "") or "")
        if not slot_utc:
            return "", {}
        frames = l2_conn.execute(
            """
            SELECT market_family, scope_id, event_key, event_slug, settlement_timezone,
                   settlement_unit, observed_at_utc, buckets_zlib
              FROM official_expansion_l2_frames
             WHERE slot_utc = ?
            """,
            (slot_utc,),
        ).fetchall()
        # Also catch up any earlier scopes from the archive file that closed before `slot_utc`
        hist_frames = l2_conn.execute(
            """
            SELECT market_family, scope_id, event_key, event_slug, settlement_timezone,
                   settlement_unit, MAX(observed_at_utc), buckets_zlib
              FROM official_expansion_l2_frames
             GROUP BY market_family, scope_id, event_key
            """
        ).fetchall()
    finally:
        l2_conn.close()

    latest_books: dict[tuple[str, str, str], dict[str, Any]] = {}
    reg_rows = []
    seen_pks: set[tuple[str, str, str]] = set()
    for fam, sc_id, ev_k, ev_slug, tz_n, unit_n, obs_iso, b_zlib in frames:
        bkts = json.loads(zlib.decompress(b_zlib).decode("utf-8"))
        pk = (str(fam), str(sc_id), str(ev_k))
        seen_pks.add(pk)
        c_sc = cat_meta.get(pk) or {}
        b_meta = [
            {"bucket_index": b["i"], "bucket": b["b"], "yes_token_id": b["tok"], "tick_size": b.get("t", 0.01)}
            for b in bkts
        ]
        if c_sc.get("buckets"):
            by_tok = {str(x.get("yes_token_id")): x for x in c_sc["buckets"]}
            for bm in b_meta:
                extra = by_tok.get(str(bm["yes_token_id"])) or {}
                bm["condition_id"] = extra.get("condition_id", "")
                bm["market_slug"] = extra.get("market_slug", "")
        reg_rows.append((
            str(fam), str(sc_id), str(ev_k), str(ev_slug),
            str(tz_n or "UTC"), str(unit_n or "C"),
            json.dumps(b_meta, ensure_ascii=False), now_iso,
        ))
        latest_books[pk] = {
            "slot_utc": slot_utc,
            "observed_at_utc": str(obs_iso),
            "event_slug": str(ev_slug),
            "settlement_timezone": str(tz_n or "UTC"),
            "settlement_unit": str(unit_n or "C"),
            "buckets": bkts,
        }

    for fam, sc_id, ev_k, ev_slug, tz_n, unit_n, _obs_iso, b_zlib in hist_frames:
        pk = (str(fam), str(sc_id), str(ev_k))
        if pk in seen_pks or pk in existing_reg_pks:
            continue
        bkts = json.loads(zlib.decompress(b_zlib).decode("utf-8"))
        b_meta = [
            {"bucket_index": b["i"], "bucket": b["b"], "yes_token_id": b["tok"], "tick_size": b.get("t", 0.01)}
            for b in bkts
        ]
        reg_rows.append((
            str(fam), str(sc_id), str(ev_k), str(ev_slug),
            str(tz_n or "UTC"), str(unit_n or "C"),
            json.dumps(b_meta, ensure_ascii=False), now_iso,
        ))

    with ssot_conn:
        ssot_conn.executemany(
            """
            INSERT INTO expansion_market_registry (
                market_family, scope_id, event_key, event_slug,
                settlement_timezone, settlement_unit, buckets_json, updated_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(market_family, scope_id, event_key) DO UPDATE SET
                event_slug=excluded.event_slug,
                buckets_json=excluded.buckets_json,
                updated_at_utc=excluded.updated_at_utc
            """,
            reg_rows,
        )
    return slot_utc, latest_books


def _local_day_utc_window(event_date: str, tz: ZoneInfo) -> tuple[str, str, float]:
    d = date.fromisoformat(event_date)
    s_loc = datetime(d.year, d.month, d.day, tzinfo=tz)
    e_loc = s_loc + timedelta(days=1)
    return (
        s_loc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        e_loc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        s_loc.timestamp(),
    )


def _interp_curve(curve: Sequence[Sequence[float]], h: float) -> float:
    if not curve:
        return 0.0
    if h <= curve[0][0]:
        return float(curve[0][1])
    if h >= curve[-1][0]:
        return float(curve[-1][1])
    for i in range(len(curve) - 1):
        h0, v0 = float(curve[i][0]), float(curve[i][1])
        h1, v1 = float(curve[i + 1][0]), float(curve[i + 1][1])
        if h0 <= h <= h1:
            w = (h - h0) / max(1e-6, h1 - h0)
            return v0 + w * (v1 - v0)
    return float(curve[-1][1])


def ensure_daily_tmin_causal_artifact(
    ssot_conn: sqlite3.Connection,
    *,
    stations_tz_unit: Mapping[str, tuple[str, str]],
    now_utc: datetime,
    archive_db_path: Path = HOT / "archive.db",
    det_db_path: Path = HOT / "regional_point_runs.sqlite",
    ens_db_path: Path = HOT / "runtime" / "member_trajectories.db",
    gfs_live_db_path: Path = HOT / "gfs025_upper_air_live.db",
    main_ssot_db_path: Path = HOT / "bayes_basket_target_ssot.db",
) -> dict[str, Any]:
    """Fit or load today's strict `< today` rolling-60d causal `Daily T_min` 4-layer artifact."""
    utc_day_str = now_utc.strftime("%Y-%m-%d")
    art_key = f"daily_tmin_rolling60d_{utc_day_str}"
    existing = ssot_conn.execute(
        "SELECT artifact_json, content_sha256 FROM expansion_model_artifacts WHERE artifact_key = ?",
        (art_key,),
    ).fetchone()
    if existing is not None:
        doc = json.loads(existing[0])
        doc["content_sha256"] = existing[1]
        return doc

    stations = sorted(stations_tz_unit.keys())
    if not stations or not archive_db_path.is_file() or not det_db_path.is_file():
        fallback = {
            "schema": "daily_tmin_rolling60d_artifact_v1",
            "artifact_key": art_key,
            "trained_through_date": (now_utc.date() - timedelta(days=1)).isoformat(),
            "n_closed_station_days": 0,
            "sign_violations": 0,
            "theta_p0": P0_TMIN_DEFAULT_THETA.tolist(),
            "theta_a": STAGE_A_DEFAULT_THETA.tolist(),
            "theta_b": STAGE_B_DEFAULT_THETA.tolist(),
            "system_global_bias": {},
            "system_global_rmse": {},
            "station_system_bias": {},
            "station_system_weight": {},
            "station_night_cloud_mean": {},
        }
        sha = content_sha256(fallback)
        fallback["content_sha256"] = sha
        return fallback

    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    start_d = now_utc.date() - timedelta(days=62)
    end_d = now_utc.date() - timedelta(days=1)

    # Enumerate strictly closed `(station, event_date)` windows (`target_day_end_utc <= now_iso`)
    closed_windows: dict[tuple[str, str], tuple[str, str, float]] = {}
    cur = start_d
    while cur <= end_d:
        ds = cur.isoformat()
        for st in stations:
            tz = ZoneInfo(stations_tz_unit[st][0])
            s_u, e_u, s_ep = _local_day_utc_window(ds, tz)
            if e_u <= now_iso:
                closed_windows[(st, ds)] = (s_u, e_u, s_ep)
        cur += timedelta(days=1)

    # Load already-cached immutable closed station-days from `expansion_closed_tmin_day_cache`
    truth_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    det_by_key: dict[tuple[str, str], dict[str, list[tuple[float, float]]]] = defaultdict(dict)
    ens_by_key: dict[tuple[str, str], dict[str, tuple[float, float, float, float]]] = defaultdict(dict)
    lowcloud_by_key: dict[tuple[str, str], list[float]] = {}

    st_ph_all = ",".join("?" for _ in stations)
    for c_st, c_d, c_u, c_tmin, c_sint, c_det_j, c_ens_j, c_lc_j, c_pts_j in ssot_conn.execute(
        f"""
        SELECT station_id, event_date, unit, tmin_c, settled_int, det_json, ens_json, lc24_json, obs_pts_json
          FROM expansion_closed_tmin_day_cache
         WHERE station_id IN ({st_ph_all}) AND event_date >= ? AND event_date <= ?
        """,
        (*stations, start_d.isoformat(), end_d.isoformat()),
    ):
        k = (str(c_st), str(c_d))
        if k not in closed_windows:
            continue
        truth_by_key[k] = {
            "tmin_c": float(c_tmin),
            "settled_int": int(c_sint),
            "unit": str(c_u),
            "pts": [tuple(x) for x in json.loads(c_pts_j)],
        }
        det_by_key[k] = {sk: [tuple(p) for p in pv] for sk, pv in json.loads(c_det_j).items()}
        ens_by_key[k] = {sk: tuple(pv) for sk, pv in json.loads(c_ens_j).items()}
        if c_lc_j:
            lowcloud_by_key[k] = [float(x) for x in json.loads(c_lc_j)]

    missing_windows = {k: v for k, v in closed_windows.items() if k not in truth_by_key}
    if missing_windows:
        miss_stations = sorted({k[0] for k in missing_windows})
        miss_min_d = min(k[1] for k in missing_windows)
        miss_max_d = max(k[1] for k in missing_windows)
        miss_st_ph = ",".join("?" for _ in miss_stations)
        min_utc = (
            datetime.fromisoformat(miss_min_d + "T00:00:00+00:00") - timedelta(hours=16)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

        # 1) Two-phase sorted-ROWID fetch on `archive.db` (`?mode=ro`) for missing closed windows only
        c_arch = sqlite3.connect(f"file:{archive_db_path}?mode=ro", uri=True)
        c_arch.execute("PRAGMA query_only=ON")
        obs_by_day: dict[tuple[str, str], dict[str, tuple[datetime, float, float, float, str]]] = defaultdict(dict)
        try:
            all_rids: list[int] = []
            for st in miss_stations:
                all_rids.extend(
                    int(r[0])
                    for r in c_arch.execute(
                        """
                        SELECT rowid FROM reported_trajectory_observations
                         WHERE source_lane='awc' AND station_id=?
                           AND valid_at >= ? AND valid_at <= ?
                        """,
                        (st, min_utc[:19], now_iso),
                    )
                )
            all_rids.sort()
            fetched_obs: list[tuple[str, str, str, Any, Any, Any]] = []
            for i in range(0, len(all_rids), 900):
                ch = all_rids[i : i + 900]
                rph = ",".join("?" for _ in ch)
                fetched_obs.extend(
                    c_arch.execute(
                        f"""
                        SELECT station_id, valid_at, canonical_committed_at, report_type, reported_temperature_c, raw_text
                          FROM reported_trajectory_observations
                         WHERE rowid IN ({rph})
                        """,
                        ch,
                    ).fetchall()
                )
            fetched_obs.sort(key=lambda r: (str(r[0]), str(r[1] or ""), str(r[2] or "")))
            for st, v_at, _comm_at, r_type, r_tc, raw_txt in fetched_obs:
                raw_s = str(raw_txt or "")
                if not is_routine_metar_report(raw_s, r_type):
                    continue
                q = qualifying_observation_temperature_c(raw_s, fallback_temp_c=r_tc)
                if q is None:
                    continue
                tc, res_c = q
                tz = ZoneInfo(stations_tz_unit[st][0])
                dt = datetime.fromisoformat(str(v_at).replace("Z", "+00:00")).astimezone(timezone.utc)
                lday = dt.astimezone(tz).strftime("%Y-%m-%d")
                win = missing_windows.get((st, lday))
                if win is None:
                    continue
                loc_h = (dt.timestamp() - win[2]) / 3600.0
                obs_by_day[(st, lday)][str(v_at)] = (dt, loc_h, tc, res_c, raw_s)
        finally:
            c_arch.close()

        new_truth_keys: list[tuple[str, str]] = []
        for (st, lday), smap in obs_by_day.items():
            if len(smap) < 12:
                continue
            unit = stations_tz_unit[st][1]
            items = sorted(smap.values(), key=lambda x: x[0])
            q_reps = [
                QualifyingTminReport(it[0], it[1], it[2], it[3], celsius_to_settled_integer(it[2], unit), it[4])
                for it in items
            ]
            surv = evaluate_tmin_cold_spike_guard(q_reps)["surviving_reports"]
            if len(surv) < 12:
                continue
            winner = min(surv, key=lambda r: (r.temp_c, r.valid_utc))
            truth_by_key[(st, lday)] = {
                "tmin_c": winner.temp_c,
                "settled_int": min(r.settled_int for r in surv),
                "unit": unit,
                "pts": [(round(r.local_hour, 3), round(r.temp_c, 2), r.raw_text) for r in surv],
            }
            new_truth_keys.append((st, lday))

        # 2) Covering-index `(ensemble_system_id, station_id, target_local_date, run_init_utc)` scan + sorted-ROWID fetch
        if new_truth_keys:
            new_truth_set = set(new_truth_keys)
            c_det = sqlite3.connect(f"file:{det_db_path}?mode=ro", uri=True)
            c_det.execute("PRAGMA query_only=ON")
            try:
                sys_list = sorted(PURE_NATIVE_DET_SYSTEMS)
                cand_rids: dict[tuple[str, str, str], list[tuple[str, int]]] = defaultdict(list)
                for sys_id in sys_list:
                    for st in miss_stations:
                        for rid, t_date, r_init in c_det.execute(
                            """
                            SELECT rowid, target_local_date, run_init_utc
                              FROM calibration_regional_point_run
                             WHERE ensemble_system_id=? AND station_id=?
                               AND target_local_date >= ? AND target_local_date <= ?
                            """,
                            (sys_id, st, miss_min_d, miss_max_d),
                        ):
                            win = missing_windows.get((st, t_date))
                            if win is None or (st, t_date) not in new_truth_set:
                                continue
                            ri = str(r_init or "")
                            if ri and ri[:19] <= win[0][:19]:
                                cand_rids[(st, t_date, sys_id)].append((ri, int(rid)))

                # Keep latest 2 candidate runs per `(st, t_date, sys_id)` (in case latest `run_init_utc` arrived after `s_u`)
                rids = sorted({rid for lst in cand_rids.values() for _, rid in sorted(lst)[-2:]})
                best_det_raw: dict[tuple[str, str, str], tuple[str, str]] = {}
                for i in range(0, len(rids), 800):
                    chunk = rids[i : i + 800]
                    rph = ",".join("?" for _ in chunk)
                    for sys_id, st, t_date, k_utc, h_json in c_det.execute(
                        f"SELECT ensemble_system_id, station_id, target_local_date, knowable_at_utc, hourly_c_json "
                        f"FROM calibration_regional_point_run WHERE rowid IN ({rph})",
                        chunk,
                    ):
                        win = missing_windows.get((st, t_date))
                        if win is None:
                            continue
                        ks = str(k_utc or "")
                        if not ks or ks[:19] > win[0][:19]:
                            continue
                        k3 = (str(st), str(t_date), str(sys_id))
                        if k3 not in best_det_raw or ks > best_det_raw[k3][0]:
                            best_det_raw[k3] = (ks, str(h_json or ""))

                for (st, t_date, sys_id), (_ks, h_json) in best_det_raw.items():
                    s_u, e_u, s_ep = missing_windows[(st, t_date)]
                    try:
                        hm = json.loads(h_json)
                    except Exception:
                        continue
                    pts = [
                        ((datetime.fromisoformat(tk.replace("Z", "+00:00")).timestamp() - s_ep) / 3600.0, float(v))
                        for tk, v in hm.items() if s_u[:19] <= tk[:19] < e_u[:19] and v is not None
                    ]
                    if len(pts) >= 6:
                        pts.sort(key=lambda x: x[0])
                        det_by_key[(st, t_date)][sys_id] = [(round(h, 3), round(v, 3)) for h, v in pts]
            finally:
                c_det.close()

            # 3) Winning 6-ensemble member trajectories for new closed days
            if ens_db_path.is_file():
                c_ens = sqlite3.connect(f"file:{ens_db_path}?mode=ro", uri=True)
                c_ens.execute("PRAGMA query_only=ON")
                try:
                    best_erid: dict[tuple[str, str, str], tuple[str, int]] = {}
                    for st in miss_stations:
                        for rid, sys_id, ev_d, q_utc in c_ens.execute(
                            """
                            SELECT rowid, ensemble_system_id, event_date, archive_query_at_utc
                              FROM native_member_trajectory
                             WHERE station_id=?
                               AND event_date >= ? AND event_date <= ?
                            """,
                            (st, miss_min_d, miss_max_d),
                        ):
                            win = missing_windows.get((st, ev_d))
                            if win is None or (st, ev_d) not in new_truth_set:
                                continue
                            qs = str(q_utc or "")
                            if not qs or qs[:19] > win[0][:19]:
                                continue
                            k3 = (st, ev_d, sys_id)
                            if k3 not in best_erid or qs > best_erid[k3][0]:
                                best_erid[k3] = (qs, int(rid))

                    erids = sorted(v[1] for v in best_erid.values())
                    for i in range(0, len(erids), 500):
                        chunk = erids[i : i + 500]
                        rph = ",".join("?" for _ in chunk)
                        for sys_id, st, ev_d, vt_j, mem_j in c_ens.execute(
                            f"SELECT ensemble_system_id, station_id, event_date, valid_times_json, members_json "
                            f"FROM native_member_trajectory WHERE rowid IN ({rph})",
                            chunk,
                        ):
                            s_u, e_u, s_ep = missing_windows[(st, ev_d)]
                            try:
                                vts = json.loads(vt_j)
                                mems = json.loads(mem_j)
                            except Exception:
                                continue
                            in_idx = [j for j, ts in enumerate(vts) if s_u[:19] <= str(ts)[:19] < e_u[:19]]
                            if len(in_idx) < 3 or not isinstance(mems, dict):
                                continue
                            lhs = [(datetime.fromisoformat(vts[j].replace("Z", "+00:00")).timestamp() - s_ep) / 3600.0 for j in in_idx]
                            mat = [
                                [float(arr[j]) for j in in_idx]
                                for arr in mems.values()
                                if isinstance(arr, list) and len(arr) > max(in_idx) and all(arr[j] is not None for j in in_idx)
                            ]
                            if len(mat) < 5:
                                continue
                            arr_m = np.asarray(mat, dtype=np.float64)
                            mmins = np.min(arr_m, axis=1)
                            mc = np.mean(arr_m, axis=0)
                            am_v = [mc[j] for j, lh in enumerate(lhs) if lh < 12.0]
                            pm_v = [mc[j] for j, lh in enumerate(lhs) if lh >= 12.0]
                            ens_by_key[(st, ev_d)][sys_id] = (
                                round(float(np.mean(mmins)), 4),
                                round(max(0.25, float(np.std(mmins, ddof=1))), 4),
                                round(float(min(am_v)) if am_v else float(np.mean(mmins)), 4),
                                round(float(min(pm_v)) if pm_v else float(np.mean(mmins)), 4),
                            )
                finally:
                    c_ens.close()

            # 4) Forward nocturnal lowcloud from main SSOT (`?mode=ro`) for new closed days
            if main_ssot_db_path.is_file():
                c_ss = sqlite3.connect(f"file:{main_ssot_db_path}?mode=ro", uri=True)
                c_ss.execute("PRAGMA query_only=ON")
                try:
                    lc_rows = c_ss.execute(
                        f"""
                        SELECT station_id, local_date, captured_at_utc, hourly_lowcloud_json
                          FROM calibration_station_forecast_lowcloud_hourly_version
                         WHERE capture_mode='forward' AND station_id IN ({miss_st_ph})
                           AND local_date >= ? AND local_date <= ?
                        """,
                        (*miss_stations, miss_min_d, miss_max_d),
                    ).fetchall()
                    lc_rows.sort(key=lambda r: str(r[2] or ""))
                    for st, lday, cap_u, raw_j in lc_rows:
                        win = missing_windows.get((st, lday))
                        if win is None or str(cap_u or "")[:19] > win[0][:19]:
                            continue
                        try:
                            arr = (json.loads(raw_j) or {}).get("cloud_low_pct")
                            if isinstance(arr, list) and len(arr) == 24 and all(v is not None for v in arr):
                                lowcloud_by_key[(st, lday)] = [round(float(v) / 100.0, 4) for v in arr]
                        except Exception:
                            continue
                except sqlite3.Error:
                    pass
                finally:
                    c_ss.close()

            # Persist newly extracted immutable closed station-days into `expansion_closed_tmin_day_cache`
            cache_inserts = []
            for st, lday in new_truth_keys:
                if (st, lday) not in det_by_key:
                    continue
                tr = truth_by_key[(st, lday)]
                lc_v = lowcloud_by_key.get((st, lday))
                cache_inserts.append((
                    st,
                    lday,
                    tr["unit"],
                    tr["tmin_c"],
                    tr["settled_int"],
                    json.dumps(det_by_key[(st, lday)], ensure_ascii=False),
                    json.dumps(ens_by_key.get((st, lday)) or {}, ensure_ascii=False),
                    json.dumps(lc_v) if lc_v is not None else None,
                    json.dumps(tr["pts"], ensure_ascii=False),
                ))
            if cache_inserts:
                with ssot_conn:
                    ssot_conn.executemany(
                        "INSERT OR REPLACE INTO expansion_closed_tmin_day_cache VALUES (?,?,?,?,?,?,?,?,?)",
                        cache_inserts,
                    )

    # Compute 25-day decay-weighted Empirical-Bayes station x system biases & weights (`n0 = 8.0`)
    sys_errs: dict[str, list[tuple[float, float]]] = defaultdict(list)
    st_sys_errs: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    st_cloud_vals: dict[str, list[float]] = defaultdict(list)

    valid_keys = sorted(k for k in truth_by_key if k in det_by_key)
    for st, lday in valid_keys:
        age_d = max(0, (end_d - date.fromisoformat(lday)).days)
        w_dec = math.exp(-age_d / 25.0)
        yc = truth_by_key[(st, lday)]["tmin_c"]
        if (st, lday) in lowcloud_by_key:
            lc24 = lowcloud_by_key[(st, lday)]
            st_cloud_vals[st].append(float(np.mean([lc24[h] for h in (0, 1, 2, 3, 4, 5, 6, 19, 20, 21, 22, 23)])))
        for sys_id, pts in det_by_key[(st, lday)].items():
            fm = min(v for _, v in pts)
            sys_errs[sys_id].append((w_dec, fm - yc))
            st_sys_errs[(st, sys_id)].append((w_dec, fm - yc))
        for sys_id, (em, _es, _ea, _ep) in ens_by_key.get((st, lday), {}).items():
            ek = "ENS:" + sys_id
            sys_errs[ek].append((w_dec, em - yc))
            st_sys_errs[(st, ek)].append((w_dec, em - yc))

    g_bias: dict[str, float] = {}
    g_rmse: dict[str, float] = {}
    for k, pairs in sys_errs.items():
        ws = np.array([p[0] for p in pairs])
        es = np.array([p[1] for p in pairs])
        gb = float(np.sum(ws * es) / np.sum(ws))
        g_bias[k] = round(gb, 4)
        g_rmse[k] = round(max(0.55, float(np.sqrt(np.sum(ws * np.square(es - gb)) / np.sum(ws)))), 4)

    st_bias_map: dict[str, float] = {}
    st_wt_map: dict[str, float] = {}
    for (st, k), pairs in st_sys_errs.items():
        gb = g_bias.get(k, 0.0)
        gr = g_rmse.get(k, 1.6)
        ws = np.array([p[0] for p in pairs])
        es = np.array([p[1] for p in pairs])
        w_sum = float(np.sum(ws))
        sm = float(np.sum(ws * es) / w_sum)
        b_sh = (w_sum * sm + 8.0 * gb) / (w_sum + 8.0)
        mse = float(np.sum(ws * np.square(es - b_sh)) / w_sum)
        r_sh = max(0.45, math.sqrt((w_sum * mse + 8.0 * gr * gr) / (w_sum + 8.0)))
        st_bias_map[f"{st}|{k}"] = round(b_sh, 4)
        st_wt_map[f"{st}|{k}"] = round(1.0 / (r_sh * r_sh), 4)

    st_cloud_mean = {st: round(float(np.mean(vs)), 4) for st, vs in st_cloud_vals.items() if vs}

    # Build training records for P0, Stage-A, and causal split Stage-B
    p0_train_recs: list[dict[str, Any]] = []
    for st, lday in valid_keys:
        tr = truth_by_key[(st, lday)]
        d_map = det_by_key[(st, lday)]
        d_vals, d_ams, d_pms, d_ws = [], [], [], []
        best_c, best_w, best_b = None, -1.0, 0.0
        for sys_id, pts in d_map.items():
            b_s = st_bias_map.get(f"{st}|{sys_id}", g_bias.get(sys_id, 0.0))
            w_s = st_wt_map.get(f"{st}|{sys_id}", 1.0 / (g_rmse.get(sys_id, 1.6) ** 2))
            vals = [v for _, v in pts]
            am_v = [v for h, v in pts if h < 12.0]
            pm_v = [v for h, v in pts if h >= 12.0]
            d_vals.append(min(vals) - b_s)
            d_ams.append((min(am_v) if am_v else min(vals)) - b_s)
            d_pms.append((min(pm_v) if pm_v else min(vals)) - b_s)
            d_ws.append(w_s)
            if w_s > best_w:
                best_w, best_c, best_b = w_s, pts, b_s

        wa = np.asarray(d_ws, dtype=np.float64)
        wa /= np.sum(wa)
        f_det = float(np.sum(wa * np.asarray(d_vals)))
        f_am = float(np.sum(wa * np.asarray(d_ams)))
        f_pm = float(np.sum(wa * np.asarray(d_pms)))
        z_det = float(np.sqrt(np.sum(wa * np.square(np.asarray(d_vals) - f_det)))) if len(d_vals) > 1 else 0.45

        e_map = ens_by_key.get((st, lday)) or {}
        if e_map:
            ems, esds, eams, epms, ews = [], [], [], [], []
            for sys_id, (em, es, ea, ep) in e_map.items():
                ek = "ENS:" + sys_id
                b_s = st_bias_map.get(f"{st}|{ek}", g_bias.get(ek, 0.0))
                w_s = st_wt_map.get(f"{st}|{ek}", 1.0 / (g_rmse.get(ek, 1.6) ** 2))
                ems.append(em - b_s)
                esds.append(es)
                eams.append(ea - b_s)
                epms.append(ep - b_s)
                ews.append(w_s)
            ew = np.asarray(ews, dtype=np.float64)
            ew /= np.sum(ew)
            mu_e = float(np.sum(ew * np.asarray(ems)))
            sd_e = max(0.35, math.sqrt(float(np.sum(ew * np.square(np.asarray(esds))) + np.sum(ew * np.square(np.asarray(ems) - mu_e)))))
            kappa_bi = 0.0
        else:
            mu_e = f_det
            sd_e = max(0.65, math.hypot(z_det, 1.05))
            kappa_bi = math.exp(-abs(f_pm - f_am) / 2.0)

        lc24 = lowcloud_by_key.get((st, lday))
        r_lw = (float(np.mean([lc24[h] for h in (0, 1, 2, 3, 4, 5, 6, 19, 20, 21, 22, 23)])) - st_cloud_mean.get(st, 0.35)) if lc24 else 0.0

        c_int = celsius_to_settled_integer(f_det, tr["unit"])
        lo_c, hi_c, rngs = build_synthetic_market_geometry_c(c_int, tr["unit"], n_buckets=11)
        p0_train_recs.append({
            "station": st,
            "event_date": lday,
            "mu_ens_c": mu_e,
            "sd_ens_c": sd_e,
            "f_det_c": f_det,
            "z_det_c": z_det,
            "kappa_bimodal": kappa_bi,
            "r_lw_anom": r_lw,
            "lo_c": lo_c,
            "hi_c": hi_c,
            "win_idx": winning_bucket_index(tr["settled_int"], rngs),
            "cal_curve": [(h, v - best_b) for h, v in (best_c or [])],
            "obs_pts": tr["pts"],
            "lc24": lc24,
        })

    theta_p0 = fit_p0_tmin_theta(p0_train_recs, bimodal_enabled=True)

    # Build intraday frames across 6 checkpoints; split first 70% days to fit Stage-A for Stage-B OOS training, then refit Stage-A on 100% closed days
    sbl_frames: list[dict[str, Any]] = []
    for rec in p0_train_recs:
        _p0v, mu0, sd0, df0 = predict_p0_tmin_single(rec, theta_p0, bimodal_enabled=True)
        curve = rec["cal_curve"]
        if len(curve) < 6:
            continue
        c_min = min(v for _, v in curve)
        anc = [(h, v + (mu0 - c_min)) for h, v in curve]
        for h_ev in (4.0, 7.0, 11.0, 15.0, 19.0, 22.0):
            fr = build_single_intraday_sbl_frame(
                anchored_curve=anc,
                p0_sd_c=sd0,
                p0_df=df0,
                obs_pts=rec["obs_pts"],
                h_eval=h_ev,
                lo_c=rec["lo_c"],
                hi_c=rec["hi_c"],
                lc24=rec["lc24"],
                t925_now=None,
                dt925_cool=0.0,
            )
            if fr is not None:
                fr["event_date"] = rec["event_date"]
                fr["win_idx"] = rec["win_idx"]
                sbl_frames.append(fr)

    split_idx = max(1, int(len(sbl_frames) * 0.65))
    th_a_early = fit_stage_a_tmin_theta(sbl_frames[:split_idx])
    sb_oos_frames = []
    for fr in sbl_frames[split_idx:]:
        p_sbl, _, _ = predict_stage_a_tmin_frame(fr, th_a_early)
        fr_b = dict(fr)
        fr_b["p_sbl"] = p_sbl
        sb_oos_frames.append(fr_b)
    theta_b = fit_stage_b_tmin_theta(sb_oos_frames)
    theta_a = fit_stage_a_tmin_theta(sbl_frames)
    hyg = validate_stage_a_tmin_sign_hygiene(theta_a)
    if hyg["sign_violations"] != 0:
        raise RuntimeError(f"FAIL_CLOSED_STAGE_A_SIGN_VIOLATION:{hyg}")

    trained_through = max((r["event_date"] for r in p0_train_recs), default=end_d.isoformat())
    assert trained_through < utc_day_str or date.fromisoformat(trained_through) <= end_d

    artifact_doc = {
        "schema": "daily_tmin_rolling60d_artifact_v1",
        "artifact_key": art_key,
        "trained_through_date": trained_through,
        "n_closed_station_days": len(p0_train_recs),
        "n_intraday_frames": len(sbl_frames),
        "sign_violations": 0,
        "stage_a_named_phis": dict(zip(STAGE_A_OPERATOR_NAMES, [round(float(x), 4) for x in theta_a[:6]])),
        "theta_p0": [round(float(x), 6) for x in theta_p0.tolist()],
        "theta_a": [round(float(x), 6) for x in theta_a.tolist()],
        "theta_b": [round(float(x), 6) for x in theta_b.tolist()],
        "system_global_bias": g_bias,
        "system_global_rmse": g_rmse,
        "station_system_bias": st_bias_map,
        "station_system_weight": st_wt_map,
        "station_night_cloud_mean": st_cloud_mean,
    }
    sha = content_sha256(artifact_doc)
    artifact_doc["content_sha256"] = sha
    with ssot_conn:
        ssot_conn.execute(
            """
            INSERT OR REPLACE INTO expansion_model_artifacts (
                artifact_key, trained_through_date, content_sha256, artifact_json, created_at_utc
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (art_key, trained_through, sha, json.dumps(artifact_doc, ensure_ascii=False), now_iso),
        )
    return artifact_doc


def build_single_intraday_sbl_frame(
    *,
    anchored_curve: Sequence[Sequence[float]],
    p0_sd_c: float,
    p0_df: float,
    obs_pts: Sequence[tuple[float, float, str]],
    h_eval: float,
    lo_c: np.ndarray,
    hi_c: np.ndarray,
    lc24: Sequence[float] | None,
    t925_now: float | None,
    dt925_cool: float,
) -> dict[str, Any] | None:
    """Build one strict-as-of (`<= h_eval`) 6-channel Nocturnal SBL frame."""
    past = [pt for pt in obs_pts if pt[0] <= h_eval]
    if not past:
        return None
    r_min_c = min(pt[1] for pt in past)
    last_h, last_tc, last_raw = past[-1]
    from .metar_precision import remark_temperature_c  # noqa: PLC0415

    r_res_c = (
        0.1
        if any(
            remark_temperature_c(pt[2]) is not None
            or (" RMK " in pt[2] and (" T0" in pt[2] or " T1" in pt[2]))
            for pt in past
            if abs(float(pt[1]) - float(r_min_c)) <= 1e-6
        )
        else 1.0
    )

    rem_curve = [(float(h), float(v)) for h, v in anchored_curve if float(h) > h_eval]
    if not rem_curve:
        rem_trough_h, mu_rem_base_c = 23.9, float(anchored_curve[-1][1])
    else:
        rem_trough_h, mu_rem_base_c = min(rem_curve, key=lambda x: x[1])

    fc_now_c = _interp_curve(anchored_curve, last_h)
    dt_now_c = last_tc - fc_now_c

    pm_rem_min = min((v for h, v in rem_curve if h >= 17.0), default=mu_rem_base_c)
    evening_threat = math.exp(-max(0.0, pm_rem_min - r_min_c) / 2.5)
    g_night = 1.0 if (h_eval <= 8.5 or h_eval >= 17.5) else (0.35 + 0.65 * evening_threat)

    if h_eval < 8.0:
        tau_info = 0.08 + 0.42 * (h_eval / 8.0)
    elif h_eval < 17.0:
        lock_margin = float(np.clip((pm_rem_min - r_min_c) / 3.0, -0.5, 1.0))
        tau_info = 0.55 + 0.20 * max(0.0, lock_margin) + 0.10 * ((h_eval - 8.0) / 9.0)
    else:
        tau_info = 0.68 + 0.26 * min(1.0, (h_eval - 17.0) / 7.0)

    sbl_obs = decode_metar_sbl_observables(last_raw)
    lcf_fc = lc24[min(23, max(0, int(round(h_eval))))] if lc24 and len(lc24) == 24 else None
    eff_t925 = t925_now if t925_now is not None else (fc_now_c - 3.5)

    dh_to_trough = max(0.5, rem_trough_h - last_h)
    x0 = dt_now_c * math.exp(-dh_to_trough / 6.0)
    x1 = ((float(sbl_obs["cloud_frac"]) - lcf_fc) * g_night) if (sbl_obs["cloud_frac"] is not None and lcf_fc is not None) else 0.0

    u_obs = float(sbl_obs["wind_mps"]) if sbl_obs["wind_mps"] is not None else 2.5
    inv_res = float(np.clip(max(0.0, eff_t925 - fc_now_c + 1.5) / 5.0, 0.0, 2.0))
    x2 = float(np.clip((u_obs - 2.2) / 4.0, -1.0, 1.0) * inv_res * g_night)

    dew_dep = sbl_obs["dew_dep_c"]
    s_sat = max(float(sbl_obs["has_fog"] or 0.0), math.exp(-float(dew_dep) / 1.5) if dew_dep is not None else 0.0)
    x3 = float(s_sat * min(4.0, max(0.0, fc_now_c - mu_rem_base_c)) * g_night)

    prev_3h = [pt for pt in past if last_h - 4.0 <= pt[0] <= last_h - 1.5]
    dp_3h = 0.0
    if prev_3h and sbl_obs["qnh_hpa"] is not None:
        pq = decode_metar_sbl_observables(prev_3h[-1][2])["qnh_hpa"]
        if pq is not None:
            dp_3h = max(0.0, float(sbl_obs["qnh_hpa"]) - float(pq))
    x4 = float((dp_3h / 3.0 + dt925_cool / 3.5) * np.clip(u_obs / 5.0, 0.0, 1.5) * max(0.1, (24.0 - h_eval) / 16.0))

    rh_approx = math.exp(-(float(dew_dep) if dew_dep is not None else 2.0) / 15.0)
    x5 = float((sbl_obs["has_precip"] or 0.0) * max(0.0, 1.0 - rh_approx) * 3.0)

    p0_rem_sd = p0_sd_c * ((1.0 - 0.5 * tau_info) ** 0.35)
    p0_cens = censor_p0_with_running_ceiling(mu_rem_base_c, p0_rem_sd, p0_df, r_min_c, r_res_c, lo_c, hi_c)

    return {
        "h_eval": h_eval,
        "tau_info": tau_info,
        "r_min_c": r_min_c,
        "r_res_c": r_res_c,
        "mu_rem_base_c": mu_rem_base_c,
        "p0_sd_c": p0_sd_c,
        "dt_now_c": dt_now_c,
        "x6": [x0, x1, x2, x3, x4, x5],
        "lo_c": lo_c,
        "hi_c": hi_c,
        "p0_cens": p0_cens,
    }


def serve_live_daily_tmin_envelopes(
    ssot_conn: sqlite3.Connection,
    *,
    latest_books: Mapping[tuple[str, str, str], Mapping[str, Any]],
    artifact: Mapping[str, Any],
    now_utc: datetime,
    archive_db_path: Path = HOT / "archive.db",
    det_db_path: Path = HOT / "regional_point_runs.sqlite",
    ens_db_path: Path = HOT / "runtime" / "member_trajectories.db",
    gfs_live_db_path: Path = HOT / "gfs025_upper_air_live.db",
    main_ssot_db_path: Path = HOT / "bayes_basket_target_ssot.db",
) -> int:
    """Serve live `P0_TMIN` (future listed days) & `P1_TMIN` (active local event day) across all active scopes."""
    tmin_pks = sorted(pk for pk in latest_books if pk[0] == "DAILY_TMIN")
    if not tmin_pks or not det_db_path.is_file():
        return 0

    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    theta_p0 = np.asarray(artifact["theta_p0"], dtype=np.float64)
    theta_a = np.asarray(artifact["theta_a"], dtype=np.float64)
    theta_b = np.asarray(artifact["theta_b"], dtype=np.float64)
    g_bias = artifact.get("system_global_bias") or {}
    g_rmse = artifact.get("system_global_rmse") or {}
    st_bias = artifact.get("station_system_bias") or {}
    st_wt = artifact.get("station_system_weight") or {}
    st_cl_mean = artifact.get("station_night_cloud_mean") or {}
    art_sha = str(artifact.get("content_sha256") or "")

    c_det = sqlite3.connect(f"file:{det_db_path}?mode=ro", uri=True)
    c_det.execute("PRAGMA query_only=ON")
    c_ens = sqlite3.connect(f"file:{ens_db_path}?mode=ro", uri=True) if ens_db_path.is_file() else None
    if c_ens:
        c_ens.execute("PRAGMA query_only=ON")
    c_arch = sqlite3.connect(f"file:{archive_db_path}?mode=ro", uri=True) if archive_db_path.is_file() else None
    if c_arch:
        c_arch.execute("PRAGMA query_only=ON")
    c_gfs = sqlite3.connect(f"file:{gfs_live_db_path}?mode=ro", uri=True) if gfs_live_db_path.is_file() else None
    if c_gfs:
        c_gfs.execute("PRAGMA query_only=ON")
    c_ss = sqlite3.connect(f"file:{main_ssot_db_path}?mode=ro", uri=True) if main_ssot_db_path.is_file() else None
    if c_ss:
        c_ss.execute("PRAGMA query_only=ON")

    sys_list = sorted(PURE_NATIVE_DET_SYSTEMS)
    sys_ph = ",".join("?" for _ in sys_list)
    env_rows = []
    latest_rows = []

    try:
        for pk in tmin_pks:
            _fam, st, ev_date = pk
            bk = latest_books[pk]
            tz = ZoneInfo(bk["settlement_timezone"])
            unit = bk["settlement_unit"]
            s_u, e_u, s_ep = _local_day_utc_window(ev_date, tz)
            if now_iso >= e_u:
                continue  # Event window already closed; awaiting settlement truth

            # Parse exact Polymarket listed bucket bounds `(lo_c, hi_c)`
            b_labels = [str(b["b"]) for b in bk["buckets"]]
            parsed_b = [parse_polymarket_temp_bucket_bounds_c(lbl) for lbl in b_labels]
            if not parsed_b or any(pb is None for pb in parsed_b):
                continue
            lo_c = np.array([pb[0] for pb in parsed_b if pb is not None], dtype=np.float64)
            hi_c = np.array([pb[1] for pb in parsed_b if pb is not None], dtype=np.float64)

            p0_cut_iso = min(now_iso, s_u)

            # Query latest deterministic runs strictly `<= p0_cut_iso` via 100% covering index `system_scope_idx`!
            det_map: dict[str, list[tuple[float, float]]] = {}
            cand_live_rids: list[int] = []
            for sys_id in sys_list:
                sys_cands = [
                    (str(ri or ""), int(rid))
                    for rid, ri in c_det.execute(
                        """
                        SELECT rowid, run_init_utc
                          FROM calibration_regional_point_run
                         WHERE ensemble_system_id=? AND station_id=? AND target_local_date=?
                        """,
                        (sys_id, st, ev_date),
                    )
                    if str(ri or "")[:19] <= p0_cut_iso[:19]
                ]
                if sys_cands:
                    sys_cands.sort(key=lambda x: x[0])
                    cand_live_rids.extend(rid for _, rid in sys_cands[-2:])
            if cand_live_rids:
                cand_live_rids.sort()
                dph = ",".join("?" for _ in cand_live_rids)
                best_live_raw: dict[str, tuple[str, str]] = {}
                for sys_id, k_u, h_j in c_det.execute(
                    f"SELECT ensemble_system_id, knowable_at_utc, hourly_c_json FROM calibration_regional_point_run WHERE rowid IN ({dph})",
                    cand_live_rids,
                ):
                    ks = str(k_u or "")
                    if not ks or ks[:19] > p0_cut_iso[:19]:
                        continue
                    s_id = str(sys_id)
                    if s_id not in best_live_raw or ks > best_live_raw[s_id][0]:
                        best_live_raw[s_id] = (ks, str(h_j or ""))
                for s_id, (_ks, h_j) in best_live_raw.items():
                    try:
                        hm = json.loads(h_j)
                    except Exception:
                        continue
                    pts = [
                        ((datetime.fromisoformat(tk.replace("Z", "+00:00")).timestamp() - s_ep) / 3600.0, float(v))
                        for tk, v in hm.items() if s_u[:19] <= tk[:19] < e_u[:19] and v is not None
                    ]
                    if len(pts) >= 6:
                        pts.sort(key=lambda x: x[0])
                        det_map[s_id] = pts

            if not det_map:
                continue

            d_vals, d_ams, d_pms, d_ws = [], [], [], []
            best_c, best_w, best_b = None, -1.0, 0.0
            for sys_id, pts in det_map.items():
                bs = float(st_bias.get(f"{st}|{sys_id}", g_bias.get(sys_id, 0.0)))
                ws = float(st_wt.get(f"{st}|{sys_id}", 1.0 / (float(g_rmse.get(sys_id, 1.6)) ** 2)))
                vals = [v for _, v in pts]
                am_v = [v for h, v in pts if h < 12.0]
                pm_v = [v for h, v in pts if h >= 12.0]
                d_vals.append(min(vals) - bs)
                d_ams.append((min(am_v) if am_v else min(vals)) - bs)
                d_pms.append((min(pm_v) if pm_v else min(vals)) - bs)
                d_ws.append(ws)
                if ws > best_w:
                    best_w, best_c, best_b = ws, pts, bs

            wa = np.asarray(d_ws, dtype=np.float64)
            wa /= np.sum(wa)
            f_det = float(np.sum(wa * np.asarray(d_vals)))
            f_am = float(np.sum(wa * np.asarray(d_ams)))
            f_pm = float(np.sum(wa * np.asarray(d_pms)))
            z_det = float(np.sqrt(np.sum(wa * np.square(np.asarray(d_vals) - f_det)))) if len(d_vals) > 1 else 0.45

            # Query latest 6-ensemble runs `<= p0_cut_iso` (2-phase rowid to read only winning member matrices)
            e_map: dict[str, tuple[float, float]] = {}
            if c_ens is not None:
                best_ens_rid: dict[str, tuple[str, int]] = {}
                for rid, sys_id, q_u in c_ens.execute(
                    """
                    SELECT rowid, ensemble_system_id, archive_query_at_utc
                      FROM native_member_trajectory
                     WHERE station_id=? AND event_date=?
                    """,
                    (st, ev_date),
                ):
                    qs = str(q_u or "")
                    if not qs or qs[:19] > p0_cut_iso[:19]:
                        continue
                    s_id = str(sys_id)
                    if s_id not in best_ens_rid or qs > best_ens_rid[s_id][0]:
                        best_ens_rid[s_id] = (qs, int(rid))
                if best_ens_rid:
                    erids_live = sorted(v[1] for v in best_ens_rid.values())
                    eph = ",".join("?" for _ in erids_live)
                    for sys_id, vt_j, mem_j in c_ens.execute(
                        f"SELECT ensemble_system_id, valid_times_json, members_json FROM native_member_trajectory WHERE rowid IN ({eph})",
                        erids_live,
                    ):
                        try:
                            vts = json.loads(vt_j)
                            mems = json.loads(mem_j)
                        except Exception:
                            continue
                        in_idx = [j for j, ts in enumerate(vts) if s_u[:19] <= str(ts)[:19] < e_u[:19]]
                        if len(in_idx) < 3 or not isinstance(mems, dict):
                            continue
                        mat = [
                            [float(arr[j]) for j in in_idx]
                            for arr in mems.values()
                            if isinstance(arr, list) and len(arr) > max(in_idx) and all(arr[j] is not None for j in in_idx)
                        ]
                        if len(mat) >= 5:
                            mmins = np.min(np.asarray(mat, dtype=np.float64), axis=1)
                            e_map[str(sys_id)] = (float(np.mean(mmins)), max(0.25, float(np.std(mmins, ddof=1))))

            if e_map:
                ems, esds, ews = [], [], []
                for sys_id, (em, es) in e_map.items():
                    ek = "ENS:" + sys_id
                    bs = float(st_bias.get(f"{st}|{ek}", g_bias.get(ek, 0.0)))
                    ws = float(st_wt.get(f"{st}|{ek}", 1.0 / (float(g_rmse.get(ek, 1.6)) ** 2)))
                    ems.append(em - bs)
                    esds.append(es)
                    ews.append(ws)
                ew = np.asarray(ews, dtype=np.float64)
                ew /= np.sum(ew)
                mu_e = float(np.sum(ew * np.asarray(ems)))
                sd_e = max(0.35, math.sqrt(float(np.sum(ew * np.square(np.asarray(esds))) + np.sum(ew * np.square(np.asarray(ems) - mu_e)))))
                kappa_bi = 0.0
            else:
                mu_e = f_det
                sd_e = max(0.65, math.hypot(z_det, 1.05))
                kappa_bi = math.exp(-abs(f_pm - f_am) / 2.0)

            lc24: list[float] | None = None
            if c_ss is not None:
                try:
                    for cap_u, raw_j in c_ss.execute(
                        """
                        SELECT captured_at_utc, hourly_lowcloud_json
                          FROM calibration_station_forecast_lowcloud_hourly_version
                         WHERE capture_mode='forward' AND station_id=? AND local_date=?
                         ORDER BY captured_at_utc ASC
                        """,
                        (st, ev_date),
                    ):
                        if str(cap_u or "")[:19] + "Z" <= now_iso:
                            arr = (json.loads(raw_j) or {}).get("cloud_low_pct")
                            if isinstance(arr, list) and len(arr) == 24 and all(v is not None for v in arr):
                                lc24 = [float(v) / 100.0 for v in arr]
                except sqlite3.Error:
                    pass

            r_lw = (float(np.mean([lc24[h] for h in (0, 1, 2, 3, 4, 5, 6, 19, 20, 21, 22, 23)])) - float(st_cl_mean.get(st, 0.35))) if lc24 else 0.0
            p0_rec = {
                "mu_ens_c": mu_e, "sd_ens_c": sd_e, "f_det_c": f_det, "z_det_c": z_det,
                "kappa_bimodal": kappa_bi, "r_lw_anom": r_lw, "lo_c": lo_c, "hi_c": hi_c,
            }
            p0_probs, mu0, sd0, df0 = predict_p0_tmin_single(p0_rec, theta_p0, bimodal_enabled=True)

            # Decide pre-day P0_TMIN vs active intraday P1_TMIN
            stage = "P0_TMIN"
            final_probs = p0_probs
            loc_h_now = (now_utc.timestamp() - s_ep) / 3600.0
            tau_val = 0.0
            mu_served = mu0
            sd_served = sd0
            r_ceil_c: float | None = None
            soft_under_c: float | None = None
            obs_age_s: float | None = None
            feat_meta: dict[str, Any] = {
                "n_det_systems": len(det_map),
                "n_ens_systems": len(e_map),
                "lo_c": [None if math.isinf(x) else round(float(x), 4) for x in lo_c],
                "hi_c": [None if math.isinf(x) else round(float(x), 4) for x in hi_c],
            }

            if s_u <= now_iso < e_u and c_arch is not None:
                # Active event day: read routine AWC METARs AND sub-hourly MADIS/ASOS/SPECI observations!
                # Direct seek on `idx_reported_trajectory_observations_station_time(station_id, valid_at)`
                routine_map: dict[str, tuple[datetime, float, float, float, str]] = {}
                subhourly_mins: list[float] = []
                live_obs_rows = c_arch.execute(
                    """
                    SELECT source_lane, valid_at, canonical_committed_at, report_type, reported_temperature_c, raw_text
                      FROM reported_trajectory_observations
                     WHERE station_id=? AND valid_at >= ? AND valid_at <= ?
                    """,
                    (st, s_u[:19], now_iso),
                ).fetchall()
                live_obs_rows.sort(key=lambda r: (str(r[1] or ""), str(r[2] or "")))
                for s_lane, v_at, _comm_at, r_type, r_tc, raw_txt in live_obs_rows:
                    raw_s = str(raw_txt or "")
                    q = qualifying_observation_temperature_c(raw_s, fallback_temp_c=r_tc)
                    if q is not None:
                        subhourly_mins.append(q[0])
                    if s_lane == "awc" and is_routine_metar_report(raw_s, r_type) and q is not None:
                        dt = datetime.fromisoformat(str(v_at).replace("Z", "+00:00")).astimezone(timezone.utc)
                        lh = (dt.timestamp() - s_ep) / 3600.0
                        routine_map[str(v_at)] = (dt, lh, q[0], q[1], raw_s)

                if subhourly_mins:
                    soft_under_c = round(min(subhourly_mins), 2)

                if routine_map and best_c:
                    items = sorted(routine_map.values(), key=lambda x: x[0])
                    q_reps = [
                        QualifyingTminReport(it[0], it[1], it[2], it[3], celsius_to_settled_integer(it[2], unit), it[4])
                        for it in items
                    ]
                    surv = evaluate_tmin_cold_spike_guard(q_reps)["surviving_reports"]
                    if surv:
                        obs_age_s = round(max(0.0, (now_utc - surv[-1].valid_utc).total_seconds()), 1)
                        obs_pts = [(round(r.local_hour, 3), round(r.temp_c, 2), r.raw_text) for r in surv]
                        cal_curve = [(h, v - best_b) for h, v in best_c]
                        c_min = min(v for _, v in cal_curve)
                        anc = [(h, v + (mu0 - c_min)) for h, v in cal_curve]

                        # Optional live GFS `t925_c` profile
                        t925_now, dt925_cool = None, 0.0
                        if c_gfs is not None:
                            g_rows = c_gfs.execute(
                                """
                                SELECT valid_utc, t925_c FROM gfs025_upper_air_live
                                 WHERE station_id=? AND valid_utc >= ? AND valid_utc <= ? AND published_at_utc <= ?
                                 ORDER BY valid_utc ASC, published_at_utc DESC
                                """,
                                (st, s_u, e_u, now_iso),
                            ).fetchall()
                            if g_rows:
                                # Deduplicate valid_utc keeping newest published_at_utc (first per valid_utc via ORDER BY)
                                by_vt_gfs: dict[str, float] = {}
                                for v_u_g, t9_g in g_rows:
                                    if t9_g is None:
                                        continue
                                    vs_g = str(v_u_g)[:19] + "Z"
                                    if vs_g not in by_vt_gfs:
                                        by_vt_gfs[vs_g] = float(t9_g)
                                if by_vt_gfs:
                                    vt_sorted = sorted(by_vt_gfs.items())
                                    now_ts_g = now_utc.timestamp()
                                    t925_now = min(
                                        vt_sorted,
                                        key=lambda kv: abs(
                                            datetime.fromisoformat(kv[0].replace("Z", "+00:00")).timestamp() - now_ts_g
                                        ),
                                    )[1]
                                    rem_t925 = [val_g for vs_g, val_g in vt_sorted if vs_g >= now_iso[:19] + "Z"]
                                    if rem_t925 and t925_now is not None:
                                        dt925_cool = max(0.0, float(t925_now) - min(rem_t925))

                        fr = build_single_intraday_sbl_frame(
                            anchored_curve=anc,
                            p0_sd_c=sd0,
                            p0_df=df0,
                            obs_pts=obs_pts,
                            h_eval=max(0.05, min(23.95, loc_h_now)),
                            lo_c=lo_c,
                            hi_c=hi_c,
                            lc24=lc24,
                            t925_now=t925_now,
                            dt925_cool=dt925_cool,
                        )
                        if fr is not None:
                            p_sbl, mu_rem, sd_rem = predict_stage_a_tmin_frame(fr, theta_a)
                            p1_probs = fuse_stage_b_tmin(
                                fr["p0_cens"], p_sbl, fr["tau_info"], theta_b, local_hour=fr["h_eval"]
                            )
                            stage = "P1_TMIN"
                            final_probs = p1_probs
                            tau_val = round(float(fr["tau_info"]), 4)
                            r_ceil_c = round(float(fr["r_min_c"]), 2)
                            mu_served = round(min(float(fr["r_min_c"]), mu_rem), 3)
                            sd_served = round(sd_rem, 3)
                            feat_meta["sbl_x6"] = [round(float(x), 4) for x in fr["x6"]]

            b_probs_map = {lbl: round(float(p), 6) for lbl, p in zip(b_labels, final_probs.tolist())}
            env_id = f"env_{pk[0]}_{st}_{ev_date}_{stage}_{hashlib.sha256((now_iso + json.dumps(b_probs_map, sort_keys=True)).encode()).hexdigest()[:16]}"
            row_tuple = (
                env_id, "DAILY_TMIN", st, ev_date, stage, now_iso,
                round(loc_h_now, 3), tau_val, round(mu_served, 3), round(sd_served, 3),
                r_ceil_c, soft_under_c, obs_age_s,
                json.dumps(b_probs_map, ensure_ascii=False),
                json.dumps(feat_meta, ensure_ascii=False),
                art_sha,
            )
            env_rows.append(row_tuple)
            latest_rows.append((
                "DAILY_TMIN", st, ev_date, env_id, stage, now_iso,
                round(loc_h_now, 3), tau_val, round(mu_served, 3), round(sd_served, 3),
                r_ceil_c, soft_under_c, obs_age_s,
                json.dumps(b_probs_map, ensure_ascii=False),
                json.dumps(feat_meta, ensure_ascii=False),
                art_sha,
            ))
    finally:
        c_det.close()
        if c_ens:
            c_ens.close()
        if c_arch:
            c_arch.close()
        if c_gfs:
            c_gfs.close()
        if c_ss:
            c_ss.close()

    with ssot_conn:
        ssot_conn.executemany(
            "INSERT OR REPLACE INTO expansion_probability_envelopes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            env_rows,
        )
        ssot_conn.executemany(
            "INSERT OR REPLACE INTO expansion_latest_envelopes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            latest_rows,
        )
    return len(latest_rows)


def serve_live_macro_giss_envelopes(
    ssot_conn: sqlite3.Connection,
    *,
    latest_books: Mapping[tuple[str, str, str], Mapping[str, Any]],
    giss_text: str,
    era5_2t_text: str,
    nwp_traj_01c: Mapping[date, float],
    now_utc: datetime,
) -> int:
    """Serve live `P1_GISS` probability envelopes for all active NASA GISS contracts."""
    macro_pks = sorted(pk for pk in latest_books if pk[0] == "MACRO_GISS_LOTI")
    if not macro_pks:
        return 0

    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    as_of_d = now_utc.date()
    giss_parsed = parse_giss_loti_table(giss_text)
    giss_m = giss_parsed["monthly"]
    giss_jd = giss_parsed["annual_jd"]
    anom_2t = daily_anomalies_1951_1980_hundredths(parse_era5_climatepulse_csv(era5_2t_text))

    m_lookup = {
        "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
        "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    }
    post_cache: dict[tuple[int, int], Any] = {}

    def _get_post(y: int, m: int):
        if (y, m) not in post_cache:
            post_cache[(y, m)] = predict_giss_month_strict_asof(
                y, m, as_of_date=as_of_d, giss_monthly=giss_m, anom_2t=anom_2t,
                forecast_2t_anom_hundredths=nwp_traj_01c, era5_operational_lag_days=2,
            )
        return post_cache[(y, m)]

    env_rows = []
    latest_rows = []
    for pk in macro_pks:
        _fam, sc_id, slug = pk
        bk = latest_books[pk]
        b_labels = [str(b["b"]) for b in bk["buckets"]]

        # Identify target year & month from slug
        parts = slug.split("-")
        b_probs_map: dict[str, float] = {}
        mu_c, sd_c, tau_v = 0.0, 0.0, 0.5

        if parts[0] in m_lookup and len(parts) >= 2 and parts[1].isdigit():
            tm = m_lookup[parts[0]]
            ty = int(parts[1])
            post = _get_post(ty, tm)
            mu_c = round(post.mu_hundredths / 100.0, 4)
            sd_c = round(post.sigma_hundredths / 100.0, 4)
            tau_v = round(post.observed_days_in_month / float(post.total_days_in_month), 4)
            if sc_id == "GISS_LOTI_ANOMALY":
                for lbl in b_labels:
                    lo, hi = parse_giss_anomaly_bracket_hundredths(lbl)
                    b_probs_map[lbl] = round(post.bracket_prob(lo, hi), 6)
            else:
                priors = [giss_m[(u, tm)] for u in range(1880, ty) if (u, tm) in giss_m]
                rk_p = post.monthly_rank_probs(priors, max_named_rank=3)
                for lbl in b_labels:
                    s = lbl.strip()
                    k = "1" if s.startswith("1") else ("2" if s.startswith("2") else ("3" if s.startswith("3") else "4+"))
                    b_probs_map[lbl] = round(rk_p.get(k, 0.0), 6)
        elif "where-will-" in slug and "-rank-among-the-hottest-years" in slug:
            ty = int(slug.split("where-will-")[1].split("-")[0])
            prior_jds = [giss_jd[u] for u in range(1880, ty) if u in giss_jd]
            if all((ty, m_i) in giss_m for m_i in range(1, 12)):
                post12 = _get_post(ty, 12)
                s11 = sum(giss_m[(ty, m_i)] for m_i in range(1, 12))
                ann_p = {str(r): 0.0 for r in range(1, 6)}
                ann_p["6+"] = 0.0
                for dv, dp in zip(post12.grid_values.tolist(), post12.grid_probs.tolist()):
                    if dp > 1e-9:
                        jd_i = int(math.floor((s11 + dv) / 12.0 + 0.5))
                        rk = competition_rank_descending(jd_i, prior_jds)
                        ann_p[str(rk) if rk <= 5 else "6+"] += dp
                mu_c = round((s11 + post12.mu_hundredths) / 1200.0, 4)
                sd_c = round(post12.sigma_hundredths / 1200.0, 4)
                tau_v = round((11.0 + post12.observed_days_in_month / 31.0) / 12.0, 4)
                for lbl in b_labels:
                    s = lbl.strip()
                    k = s[0] if s and s[0] in "12345" else "6+"
                    b_probs_map[lbl] = round(ann_p.get(k, 0.0), 6)

        if not b_probs_map:
            continue

        art_sha = hashlib.sha256(b"macro_giss_loti_three_stage_v2").hexdigest()
        env_id = f"env_GISS_{slug}_{hashlib.sha256((now_iso + json.dumps(b_probs_map, sort_keys=True)).encode()).hexdigest()[:16]}"
        feat_j = json.dumps({"nwp_days_in_traj": len(nwp_traj_01c)}, ensure_ascii=False)
        env_rows.append((
            env_id, "MACRO_GISS_LOTI", sc_id, slug, "P1_GISS", now_iso,
            None, tau_v, mu_c, sd_c, None, None, None,
            json.dumps(b_probs_map, ensure_ascii=False), feat_j, art_sha,
        ))
        latest_rows.append((
            "MACRO_GISS_LOTI", sc_id, slug, env_id, "P1_GISS", now_iso,
            None, tau_v, mu_c, sd_c, None, None, None,
            json.dumps(b_probs_map, ensure_ascii=False), feat_j, art_sha,
        ))

    with ssot_conn:
        ssot_conn.executemany(
            "INSERT OR REPLACE INTO expansion_probability_envelopes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            env_rows,
        )
        ssot_conn.executemany(
            "INSERT OR REPLACE INTO expansion_latest_envelopes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            latest_rows,
        )
    return len(latest_rows)


def evaluate_and_execute_expansion_lanes(
    ssot_conn: sqlite3.Connection,
    *,
    slot_utc: str,
    latest_books: Mapping[tuple[str, str, str], Mapping[str, Any]],
    lanes_config: Mapping[str, Any],
    now_utc: datetime,
    transport: GatewayTransport | None = None,
) -> dict[str, Any]:
    """Run downstream entropy-braked Kelly execution, sub-hourly guards, and `build_place_order_payload` gateway bridge."""
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    today_prefix = now_iso[:10]
    month_prefix = now_iso[:7]
    lanes_map = lanes_config.get("lanes") or {}

    # Query already-committed active order cost & open scopes for deduplication & budget caps
    existing_scopes = {
        (r[0], r[1], r[2])
        for r in ssot_conn.execute(
            "SELECT market_family, scope_id, event_key FROM expansion_order_intents "
            "WHERE intent_state IN ('SHADOW_FILLED', 'LIVE_FILLED', 'LIVE_SUBMITTED')"
        ).fetchall()
    }
    daily_tmin_spent = float(
        ssot_conn.execute(
            "SELECT COALESCE(SUM(fill_cost_usdc), 0.0) FROM expansion_order_intents "
            "WHERE market_family='DAILY_TMIN' AND substr(created_at_utc, 1, 10)=? "
            "AND intent_state IN ('SHADOW_FILLED', 'LIVE_FILLED', 'LIVE_SUBMITTED')",
            (today_prefix,),
        ).fetchone()[0]
    )
    monthly_giss_spent = float(
        ssot_conn.execute(
            "SELECT COALESCE(SUM(fill_cost_usdc), 0.0) FROM expansion_order_intents "
            "WHERE market_family='MACRO_GISS_LOTI' AND substr(created_at_utc, 1, 7)=? "
            "AND intent_state IN ('SHADOW_FILLED', 'LIVE_FILLED', 'LIVE_SUBMITTED')",
            (month_prefix,),
        ).fetchone()[0]
    )

    envelopes = ssot_conn.execute(
        """
        SELECT market_family, scope_id, event_key, envelope_id, stage, as_of_utc,
               tau_info, soft_undercut_c, obs_age_sec, buckets_probs_json, features_json
          FROM expansion_latest_envelopes
         ORDER BY market_family, scope_id, event_key
        """
    ).fetchall()

    decisions_out = []
    intents_minted = 0
    live_sent = 0
    shadow_filled = 0

    for fam, sc_id, ev_k, env_id, stage, _env_ts, tau_info, soft_under_c, obs_age_s, probs_j, feat_j in envelopes:
        pk = (str(fam), str(sc_id), str(ev_k))
        bk = latest_books.get(pk)
        lane_key = "daily_tmin_sbl" if fam == "DAILY_TMIN" else "macro_giss_loti"
        cfg = lanes_map.get(lane_key) or {}

        dec_id = f"dec_{slot_utc}_{fam}_{sc_id}_{ev_k}"
        if not cfg.get("enabled", False):
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "LANE_DISABLED", None, None, None, None, None, None, None, None, None, None, now_iso))
            continue
        if bk is None:
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "NO_FRESH_L2_BOOK", None, None, None, None, None, None, None, None, None, None, now_iso))
            continue

        obs_dt = datetime.fromisoformat(bk["observed_at_utc"].replace("Z", "+00:00")).astimezone(timezone.utc)
        book_age = (now_utc - obs_dt).total_seconds()
        if book_age > float(cfg.get("max_book_age_seconds", 600.0)):
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "STALE_L2_BOOK", None, None, None, None, None, None, None, None, None, None, now_iso))
            continue

        if fam == "DAILY_TMIN":
            if stage == "P0_TMIN" and not cfg.get("allow_pre_day_p0_entries", False):
                decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "PRE_DAY_P0_WAIT_FOR_INTRADAY", None, None, None, None, None, None, None, None, None, None, now_iso))
                continue
            if float(tau_info or 0.0) < float(cfg.get("min_entry_tau_info", 0.25)):
                decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "BELOW_MIN_ENTRY_TAU", None, None, None, None, None, None, None, None, None, None, now_iso))
                continue
            if obs_age_s is None or float(obs_age_s) > float(cfg.get("max_observation_age_seconds", 4500.0)):
                decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "STALE_OR_MISSING_METAR", None, None, None, None, None, None, None, None, None, None, now_iso))
                continue

        probs_map: dict[str, float] = json.loads(probs_j)
        feat_map: dict[str, Any] = json.loads(feat_j)
        b_list = bk["buckets"]
        p_arr = np.array([float(probs_map.get(str(b["b"]), 0.0)) for b in b_list], dtype=np.float64)
        h_norm = normalized_shannon_entropy(p_arr)
        c_h = float(cfg.get("shannon_entropy_brake_c_h", 0.025))
        p_exec_arr = np.maximum(0.0, np.where(p_arr > 0.0, p_arr - c_h * h_norm, 0.0))

        # Anchor strictly on the probability mode bucket (preventing tail/shoulder negative-EV bleed!)
        mode_idx = int(np.argmax(p_arr))
        b_cand = b_list[mode_idx]
        cand_lbl = str(b_cand["b"])
        p_mod = float(p_arr[mode_idx])
        p_ex = float(p_exec_arr[mode_idx])
        asks = b_cand.get("a") or []
        bids = b_cand.get("d") or []
        best_ask = float(asks[0][0]) if asks else None
        best_bid = float(bids[0][0]) if bids else None
        tick = float(b_cand.get("t") or 0.01)

        # Sub-hourly MADIS 5m / ASOS 1m soft-undercut guard on DAILY_TMIN
        if fam == "DAILY_TMIN" and cfg.get("enable_subhourly_soft_undercut_guard", True) and soft_under_c is not None:
            lo_list = feat_map.get("lo_c") or []
            if mode_idx < len(lo_list) and lo_list[mode_idx] is not None:
                if float(soft_under_c) < float(lo_list[mode_idx]) - 0.05:
                    decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "REFUSED_SUBHOURLY_SOFT_UNDERCUT", cand_lbl, round(p_mod, 4), round(p_ex, 4), best_bid, best_ask, None, None, None, None, None, now_iso))
                    continue

        if best_ask is None:
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "NO_ASK_LIQUIDITY", cand_lbl, round(p_mod, 4), round(p_ex, 4), best_bid, None, None, None, 0.0, None, None, now_iso))
            continue
        if best_bid is None:
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "FAIL_CLOSED_NO_BID_SIDE", cand_lbl, round(p_mod, 4), round(p_ex, 4), None, best_ask, None, None, None, None, None, now_iso))
            continue

        spread = round(max(0.0, best_ask - best_bid), 4)
        if spread > float(cfg.get("max_spread", 0.10)) + 1e-9:
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "SPREAD_TOO_WIDE", cand_lbl, round(p_mod, 4), round(p_ex, 4), best_bid, best_ask, None, spread, None, None, None, now_iso))
            continue
        if not (float(cfg.get("min_ask", 0.05)) <= best_ask <= float(cfg.get("max_ask", 0.85))):
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "ASK_OUTSIDE_PRICE_BAND", cand_lbl, round(p_mod, 4), round(p_ex, 4), best_bid, best_ask, None, spread, None, None, None, now_iso))
            continue

        # Fractional Kelly target stake sizing (clamped to `[min_stake_usdc, stake_usdc]`)
        dial_cap = float(cfg.get("stake_usdc", 3.0))
        min_stake = min(dial_cap, max(1.0, float(cfg.get("min_stake_usdc", 1.5))))
        bankroll = max(10.0, float(cfg.get("kelly_bankroll_usdc", 40.0)))
        k_frac = max(0.05, float(cfg.get("kelly_fraction", 0.25)))
        prelim_edge = max(0.0, p_ex - best_ask)
        target_stake = float(np.clip(
            bankroll * k_frac * prelim_edge / max(0.15, 1.0 - best_ask),
            min_stake,
            dial_cap,
        ))

        walk = walk_l2_ask_book(
            asks,
            stake_usdc=target_stake,
            tick_size=tick,
            walk_ticks=int(cfg.get("walk_ticks", 1)),
            max_ask=float(cfg.get("max_ask", 0.85)),
        )
        if walk is None or not walk.get("executable"):
            rsn = (walk or {}).get("reason", "WALK_UNEXECUTABLE")
            dep = (walk or {}).get("avail_depth_usdc", 0.0)
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", rsn, cand_lbl, round(p_mod, 4), round(p_ex, 4), best_bid, best_ask, None, spread, dep, None, None, now_iso))
            continue

        if walk["avail_depth_usdc"] < float(cfg.get("min_ask_depth_usdc", 5.0)):
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "INSUFFICIENT_ASK_DEPTH", cand_lbl, round(p_mod, 4), round(p_ex, 4), best_bid, best_ask, walk["limit_price"], spread, walk["avail_depth_usdc"], None, None, now_iso))
            continue

        walk_px = walk["limit_price"]
        req_edge = float(cfg.get("min_net_edge", 0.03)) + float(cfg.get("spread_penalty_frac", 0.50)) * spread
        net_edge = p_ex - walk_px
        if net_edge < req_edge - 1e-9:
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "EDGE_BELOW_KELLY_HURDLE", cand_lbl, round(p_mod, 4), round(p_ex, 4), best_bid, best_ask, walk_px, spread, walk["avail_depth_usdc"], round(req_edge, 4), round(net_edge, 4), now_iso))
            continue

        if cfg.get("one_entry_per_scope", True) and pk in existing_scopes:
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "ALREADY_ENTERED_ON_SCOPE", cand_lbl, round(p_mod, 4), round(p_ex, 4), best_bid, best_ask, walk_px, spread, walk["avail_depth_usdc"], round(req_edge, 4), round(net_edge, 4), now_iso))
            continue

        if fam == "DAILY_TMIN" and daily_tmin_spent + walk["notional_usdc"] > float(cfg.get("max_daily_cost_usdc", 24.0)):
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "DAILY_BUDGET_EXHAUSTED", cand_lbl, round(p_mod, 4), round(p_ex, 4), best_bid, best_ask, walk_px, spread, walk["avail_depth_usdc"], round(req_edge, 4), round(net_edge, 4), now_iso))
            continue
        if fam == "MACRO_GISS_LOTI" and monthly_giss_spent + walk["notional_usdc"] > float(cfg.get("max_monthly_cost_usdc", 25.0)):
            decisions_out.append((dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage, "REFUSED", "MONTHLY_BUDGET_EXHAUSTED", cand_lbl, round(p_mod, 4), round(p_ex, 4), best_bid, best_ask, walk_px, spread, walk["avail_depth_usdc"], round(req_edge, 4), round(net_edge, 4), now_iso))
            continue

        # Build & validate exact production gateway payload via `order_submission.build_place_order_payload`!
        strat_id = str(cfg.get("strategy_id") or lane_key)
        intent_seed = f"{strat_id}|{fam}|{sc_id}|{ev_k}|{cand_lbl}"
        idem_key = hashlib.sha256(intent_seed.encode("utf-8")).hexdigest()
        intent_id = f"exp_intent_{idem_key[:24]}"
        gateway_payload = build_place_order_payload(
            {
                "order_intent_id": intent_id,
                "idempotency_key": idem_key,
                "token_id": str(b_cand["tok"]),
                "side": "YES",
                "order_action": "BUY",
                "execution_candidate": "TAKER_FOK",
                "order_type": "FOK",
                "post_only": False,
                "limit_price": walk_px,
                "fok_price_cap": walk_px,
                "tick_size": tick,
                "requested_size": walk["shares"],
            },
            strategy_id=strat_id,
        )

        is_live_auth = (
            bool(cfg.get("live_submit_authorized", False))
            and str(lanes_config.get("execution_mode") or "") == "production_live"
            and live_intent_armed()
            and not PAUSE_FLAG_PATH.exists()
        )

        if is_live_auth:
            eff_transport = transport or default_gateway_transport
            resp = dict(eff_transport(PLACE_ORDER_PATH, gateway_payload))
            classified = classify_submission_response(resp, order_type="FOK")
            ev_type = str(classified["event_type"])
            fill_info = classified.get("fill") or fill_from_gateway_response(resp)
            f_sh, f_usdc = fill_quantities(fill_info, event_type=ev_type, order_action="BUY", limit_price=walk_px)
            if ev_type == "FILL" and f_sh > 0:
                i_state = "LIVE_FILLED"
                f_px = round(f_usdc / f_sh, 4) if f_usdc > 0 else walk_px
                f_cost = round(f_usdc if f_usdc > 0 else (f_sh * walk_px), 4)
            elif ev_type in ("POST_ACK", "UNKNOWN_POST"):
                i_state = "LIVE_SUBMITTED"
                f_px, f_sh, f_cost = walk_px, walk["shares"], walk["notional_usdc"]
            else:
                i_state = f"LIVE_{ev_type}"
                f_px, f_sh, f_cost = None, 0.0, 0.0
            exec_mode_used = "production_live"
            live_sent += 1
        else:
            resp = {
                "shadow_forward": True,
                "live_submit_authorized": False,
                "simulated_book_slot_utc": slot_utc,
                "vwap_fill_price": walk["vwap_price"],
            }
            i_state = "SHADOW_FILLED"
            f_px = walk["vwap_price"]
            f_sh = walk["shares"]
            f_cost = round(f_sh * f_px, 4)
            exec_mode_used = "shadow_forward_no_live"
            shadow_filled += 1

        with ssot_conn:
            ssot_conn.execute(
                """
                INSERT OR IGNORE INTO expansion_order_intents (
                    order_intent_id, idempotency_key, decision_id, strategy_id,
                    market_family, scope_id, event_key, event_slug, bucket, token_id,
                    limit_price, requested_size, notional_usdc, execution_mode,
                    intent_state, fill_price, fill_shares, fill_cost_usdc,
                    gateway_payload_json, gateway_receipt_json, created_at_utc
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    intent_id, idem_key, dec_id, strat_id,
                    fam, sc_id, ev_k, bk["event_slug"], cand_lbl, str(b_cand["tok"]),
                    walk_px, walk["shares"], walk["notional_usdc"], exec_mode_used,
                    i_state, f_px, f_sh, f_cost,
                    json.dumps(gateway_payload, ensure_ascii=False, sort_keys=True),
                    json.dumps(resp, ensure_ascii=False, sort_keys=True),
                    now_iso,
                ),
            )
        intents_minted += 1
        if i_state in ("SHADOW_FILLED", "LIVE_FILLED", "LIVE_SUBMITTED"):
            existing_scopes.add(pk)
            if fam == "DAILY_TMIN":
                daily_tmin_spent += float(f_cost or 0.0)
            else:
                monthly_giss_spent += float(f_cost or 0.0)

        decisions_out.append((
            dec_id, slot_utc, fam, sc_id, ev_k, env_id, stage,
            i_state, "QUALIFIED_ENTRY", cand_lbl,
            round(p_mod, 4), round(p_ex, 4), best_bid, best_ask, walk_px,
            spread, walk["avail_depth_usdc"], round(req_edge, 4), round(net_edge, 4), now_iso,
        ))

    with ssot_conn:
        ssot_conn.executemany(
            "INSERT OR REPLACE INTO expansion_trade_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            decisions_out,
        )

    return {
        "decisions_evaluated": len(decisions_out),
        "intents_minted": intents_minted,
        "shadow_filled": shadow_filled,
        "live_sent": live_sent,
    }


def materialize_closed_truth_and_reconcile_pnl(
    ssot_conn: sqlite3.Connection,
    *,
    now_utc: datetime,
    lanes_config: Mapping[str, Any],
    archive_db_path: Path = HOT / "archive.db",
    giss_text: str | None = None,
) -> dict[str, int]:
    """Finalize closed `DAILY_TMIN` (on next-day first routine METAR) & `MACRO_GISS_LOTI` truths and settle PnL."""
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    unsettled = ssot_conn.execute(
        """
        SELECT r.market_family, r.scope_id, r.event_key, r.settlement_timezone, r.settlement_unit, r.buckets_json
          FROM expansion_market_registry r
          LEFT JOIN expansion_settlement_truth t
            ON t.market_family = r.market_family AND t.scope_id = r.scope_id AND t.event_key = r.event_key
         WHERE t.scope_id IS NULL
        """
    ).fetchall()

    truths_finalized = 0
    intents_settled = 0
    giss_parsed = parse_giss_loti_table(giss_text) if giss_text else {"monthly": {}, "annual_jd": {}}

    c_arch = sqlite3.connect(f"file:{archive_db_path}?mode=ro", uri=True) if archive_db_path.is_file() else None
    if c_arch:
        c_arch.execute("PRAGMA query_only=ON")

    try:
        for fam, sc_id, ev_k, tz_n, unit_n, b_json in unsettled:
            b_list = json.loads(b_json)
            b_labels = [str(x["bucket"]) for x in b_list]

            if fam == "DAILY_TMIN" and c_arch is not None:
                tz = ZoneInfo(tz_n)
                s_u, e_u, s_ep = _local_day_utc_window(ev_k, tz)
                if now_iso <= e_u:
                    continue
                # Polymarket finality rule: first routine METAR on the day following observation date (or +28h fallback)
                nxt_row = c_arch.execute(
                    """
                    SELECT raw_text, report_type FROM reported_trajectory_observations
                     WHERE source_lane='awc' AND station_id=? AND valid_at >= ? AND valid_at <= ?
                     LIMIT 5
                    """,
                    (sc_id, e_u[:19], now_iso),
                ).fetchall()
                has_next_routine = any(is_routine_metar_report(str(r[0] or ""), r[1]) for r in nxt_row)
                deadline_passed = (now_utc - datetime.fromisoformat(e_u.replace("Z", "+00:00"))).total_seconds() >= 28 * 3600
                if not has_next_routine and not deadline_passed:
                    continue

                rows = c_arch.execute(
                    """
                    SELECT valid_at, canonical_committed_at, report_type, reported_temperature_c, raw_text
                      FROM reported_trajectory_observations
                     WHERE source_lane='awc' AND station_id=? AND valid_at >= ? AND valid_at < ?
                    """,
                    (sc_id, s_u[:19], e_u[:19]),
                ).fetchall()
                rows.sort(key=lambda r: (str(r[0] or ""), str(r[1] or "")))
                by_v: dict[str, tuple[Any, Any, str]] = {}
                for va, _ca, rt, rtc, rtxt in rows:
                    by_v[str(va)] = (rt, rtc, str(rtxt or ""))
                q_reps: list[QualifyingTminReport] = []
                for va, (rt, rtc, raw_s) in sorted(by_v.items()):
                    if not is_routine_metar_report(raw_s, rt):
                        continue
                    q = qualifying_observation_temperature_c(raw_s, fallback_temp_c=rtc)
                    if q is not None:
                        dt = datetime.fromisoformat(va.replace("Z", "+00:00")).astimezone(timezone.utc)
                        loc_h = (dt.timestamp() - s_ep) / 3600.0
                        q_reps.append(
                            QualifyingTminReport(dt, loc_h, q[0], q[1], celsius_to_settled_integer(q[0], unit_n), raw_s)
                        )
                surv = evaluate_tmin_cold_spike_guard(q_reps)["surviving_reports"]
                if not surv:
                    continue
                settled_int = min(r.settled_int for r in surv)
                win_bkt = match_polymarket_bucket_label(settled_int, b_labels)
                if not win_bkt:
                    continue
                settled_raw = round(min(r.temp_c for r in surv), 2)
                rep_cnt = len(surv)
            elif fam == "MACRO_GISS_LOTI" and giss_parsed["monthly"]:
                m_lookup = {
                    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
                    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
                }
                parts = ev_k.split("-")
                if parts[0] not in m_lookup or len(parts) < 2 or not parts[1].isdigit():
                    continue
                tm, ty = m_lookup[parts[0]], int(parts[1])
                if (ty, tm) not in giss_parsed["monthly"]:
                    continue
                val_01c = giss_parsed["monthly"][(ty, tm)]
                settled_int = val_01c
                settled_raw = val_01c / 100.0
                rep_cnt = 1
                win_bkt = None
                if sc_id == "GISS_LOTI_ANOMALY":
                    for lbl in b_labels:
                        lo, hi = parse_giss_anomaly_bracket_hundredths(lbl)
                        if lo <= val_01c <= hi:
                            win_bkt = lbl
                            break
                else:
                    priors = [giss_parsed["monthly"][(u, tm)] for u in range(1880, ty) if (u, tm) in giss_parsed["monthly"]]
                    rk = competition_rank_descending(val_01c, priors)
                    for lbl in b_labels:
                        if (rk <= 3 and lbl.strip().startswith(str(rk))) or (rk >= 4 and lbl.strip().startswith("4")):
                            win_bkt = lbl
                            break
                if not win_bkt:
                    continue
            else:
                continue

            # Score committed P0 & latest P1 envelopes on this scope
            p0_ls = None
            p1_ls = None
            for stg, pj in ssot_conn.execute(
                """
                SELECT stage, buckets_probs_json FROM expansion_probability_envelopes
                 WHERE market_family=? AND scope_id=? AND event_key=?
                 ORDER BY as_of_utc ASC
                """,
                (fam, sc_id, ev_k),
            ).fetchall():
                pmap = json.loads(pj)
                pw = max(1e-6, float(pmap.get(win_bkt, 1e-6)))
                if stg.startswith("P0") and p0_ls is None:
                    p0_ls = round(-math.log(pw), 5)
                if stg.startswith("P1"):
                    p1_ls = round(-math.log(pw), 5)

            lane_key = "daily_tmin_sbl" if fam == "DAILY_TMIN" else "macro_giss_loti"
            rec_fee = float(((lanes_config.get("lanes") or {}).get(lane_key) or {}).get("recycle_fee_per_win_share_usdc", 0.001))

            with ssot_conn:
                ssot_conn.execute(
                    """
                    INSERT OR REPLACE INTO expansion_settlement_truth (
                        market_family, scope_id, event_key, settled_int, settled_raw_val,
                        winning_bucket, report_count, p0_log_score, p1_log_score,
                        finalized_at_utc, evidence_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        fam, sc_id, ev_k, settled_int, settled_raw, win_bkt,
                        rep_cnt, p0_ls, p1_ls, now_iso,
                        json.dumps({"finality": "official_contract_verified"}, ensure_ascii=False),
                    ),
                )
                truths_finalized += 1

                open_intents = ssot_conn.execute(
                    """
                    SELECT order_intent_id, bucket, fill_shares, fill_cost_usdc
                      FROM expansion_order_intents
                     WHERE market_family=? AND scope_id=? AND event_key=?
                       AND settled_win IS NULL
                       AND intent_state IN ('SHADOW_FILLED', 'LIVE_FILLED')
                    """,
                    (fam, sc_id, ev_k),
                ).fetchall()
                for iid, ibkt, f_sh, f_cost in open_intents:
                    won = 1 if str(ibkt) == str(win_bkt) else 0
                    sh_v = float(f_sh or 0.0)
                    cost_v = float(f_cost or 0.0)
                    pnl = round(sh_v * (1.0 - rec_fee) - cost_v, 4) if won else round(-cost_v, 4)
                    ssot_conn.execute(
                        """
                        UPDATE expansion_order_intents
                           SET settled_at_utc=?, settled_winning_bucket=?, settled_win=?, settled_pnl_usdc=?
                         WHERE order_intent_id=?
                        """,
                        (now_iso, win_bkt, won, pnl, iid),
                    )
                    intents_settled += 1
    finally:
        if c_arch:
            c_arch.close()

    return {"truths_finalized": truths_finalized, "intents_settled": intents_settled}
