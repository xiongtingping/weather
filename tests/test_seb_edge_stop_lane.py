"""Unit and integration tests for SEB-BSM x P1 Mode-Anchored Hybrid Execution Lane (``seb_edge_stop`` v2)."""

from __future__ import annotations

import json
import math
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bayes_basket_target import exit_orders, lane_orders  # noqa: E402
from bayes_basket_target import seb_edge_stop_lane as L  # noqa: E402
from bayes_basket_target import strategy_lanes  # noqa: E402
from bayes_basket_target.contracts import (  # noqa: E402
    P0_MOS_POSTERIOR_VERSION,
    ProbabilityEnvelope,
    content_sha256,
)
from bayes_basket_target.mos_increment_likelihood import finite_geometry  # noqa: E402
from bayes_basket_target.seb_bayes_p1 import censored_bucket_logprobs  # noqa: E402
from bayes_basket_target.ssot import apply_production_ssot_schema  # noqa: E402

ORDERED_C = ["<=18°C", "19°C", "20°C", "21°C", "22°C", "23°C", ">=24°C"]
INTERVALS_C = {
    "<=18°C": [None, 18.5],
    "19°C": [18.5, 19.5],
    "20°C": [19.5, 20.5],
    "21°C": [20.5, 21.5],
    "22°C": [21.5, 22.5],
    "23°C": [22.5, 23.5],
    ">=24°C": [23.5, None],
}
GEOM_C = finite_geometry(ORDERED_C, INTERVALS_C)


def _fill_transport(sent: list, *, fill: bool = True, maker_rest: bool = False):
    def transport(path, payload):
        sent.append((path, payload))
        if maker_rest and payload.get("post_only"):
            return {
                "ok": True,
                "orderID": f"0xrest{len(sent)}",
                "status": "live",
                "size_matched": "0",
                "exchange_response": {"orderID": f"0xrest{len(sent)}", "status": "live"},
            }
        if not fill:
            return {"ok": True, "orderID": f"0xkill{len(sent)}", "status": "unmatched"}
        is_sell = str(payload.get("side") or "").upper() == "SELL"
        notional = round(float(payload["size"]) * float(payload["price"]), 2)
        return {
            "ok": True,
            "orderID": f"0xfill{len(sent)}",
            "status": "matched",
            "size_matched": payload["size"],
            "exchange_response": (
                {"makingAmount": payload["size"], "takingAmount": notional}
                if is_sell
                else {"makingAmount": notional, "takingAmount": payload["size"]}
            ),
        }

    return transport


def _book_rows(
    ordered: list[str],
    asks: dict[str, float],
    bids: dict[str, float],
    depths: dict[str, float] | None = None,
    bid_depths: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    out = []
    for idx, b in enumerate(ordered):
        ba = asks[b]
        bp = bids[b]
        asz = float((depths or {}).get(b, 80.0))
        bsz = float((bid_depths or {}).get(b, 80.0))
        out.append({
            "ordinal": idx,
            "bucket": b,
            "best_ask": ba,
            "bid_price": bp,
            "ask_available": True,
            "bid_available": True,
            "ask_levels": [{"price": ba, "shares": asz}],
            "bid_levels": [{"price": bp, "shares": bsz}],
            "price_tick_size": 0.01,
            "min_order_size": 5.0,
        })
    return out


def _default_p1_from_seb(
    mu_fut_c: float,
    sigma_fut_c: float,
    nu: float = 8.0,
    excluded_indices: list[int] | None = None,
    hard_excluded: str = "NONE",
) -> dict[str, float]:
    hard_list = [] if hard_excluded == "NONE" else [x.strip() for x in hard_excluded.split(",") if x.strip()]
    computed = L.compute_pure_seb_probabilities(
        geometry=GEOM_C,
        mu_fut_c=mu_fut_c,
        sigma_fut_c=sigma_fut_c,
        nu=nu,
        excluded_indices=excluded_indices or [],
        hard_excluded_buckets=hard_list,
    )
    assert computed is not None
    _, p_seb = computed
    p0_prior = {"<=18°C": 0.02, "19°C": 0.08, "20°C": 0.20, "21°C": 0.42, "22°C": 0.18, "23°C": 0.07, ">=24°C": 0.03}
    ex_set = set(hard_list) | {ORDERED_C[i] for i in (excluded_indices or []) if 0 <= i < len(ORDERED_C)}
    raw = {
        b: (0.0 if b in ex_set else 0.15 * p0_prior[b] + 0.85 * p_seb[b])
        for b in ORDERED_C
    }
    tot = sum(raw.values())
    probs = {b: round(v / tot, 6) for b, v in raw.items()}
    live_last = [b for b in ORDERED_C if b not in ex_set][-1]
    probs[live_last] = round(1.0 - sum(v for k, v in probs.items() if k != live_last), 6)
    return probs


def _insert_p1_envelope(
    conn: sqlite3.Connection,
    *,
    checkpoint_id: str,
    station: str,
    day: str,
    tz: str,
    decision_at_utc: str,
    fresh_until_utc: str,
    evidence_hour: int,
    mu_fut_c: float,
    sigma_fut_c: float,
    nu: float = 8.0,
    tau: float = 0.55,
    hours_to_peak: float | None = None,
    cooling_from_peak_c: float = 0.0,
    rad_forcing_c: float = 0.0,
    wind_forcing_c: float = 0.0,
    upper_air_forcing_c: float = 0.0,
    p1_probabilities: dict[str, float] | None = None,
    excluded_indices: list[int] | None = None,
    hard_excluded: str = "NONE",
    evidence_mode: str = "FULL_SAT_MOS",
    satellite_source_mode: str = "HIMAWARI_L2",
    p0_root_id: str = "p0_root_test_1",
    p0_root_sha: str = "",
) -> None:
    ordinals = {b: i for i, b in enumerate(ORDERED_C)}
    ex_list = list(excluded_indices or [])
    p1_probs = p1_probabilities or _default_p1_from_seb(
        mu_fut_c, sigma_fut_c, nu=nu, excluded_indices=ex_list, hard_excluded=hard_excluded
    )
    upd = {
        "schema": "mos_bayes_update_v10",
        "evidence_hour": int(evidence_hour),
        "forecast_tmax_c": 21.0,
        "delta_total_c": round(mu_fut_c - 21.0, 4),
        "sky_forcing_c": float(rad_forcing_c),
        "geometry": GEOM_C,
        "root_checkpoint_id": p0_root_id,
        "root_content_sha256": p0_root_sha,
        "seb_bayes_p1": {
            "mu_fut_c": float(mu_fut_c),
            "sigma_fut_c": float(sigma_fut_c),
            "nu": float(nu),
            "excluded_indices": ex_list,
            "tau": float(tau),
            "rad_forcing_c": float(rad_forcing_c),
            "wind_forcing_c": float(wind_forcing_c),
            "upper_air_forcing_c": float(upper_air_forcing_c),
            "raw_expected_tmax_c": float(mu_fut_c),
            **({"hours_to_peak": float(hours_to_peak)} if hours_to_peak is not None else {}),
        },
        "math_receipt": {
            "mu_fut_c": float(mu_fut_c),
            "effective_noise_sd_c": float(sigma_fut_c),
            "nu": float(nu),
            "tau": float(tau),
            "cooling_from_peak_c": float(cooling_from_peak_c),
            "sky_forcing_c": float(rad_forcing_c),
            "wind_forcing_c": float(wind_forcing_c),
            "excluded_indices": ex_list,
        },
    }
    p1_env = ProbabilityEnvelope.from_mapping({
        "checkpoint_id": checkpoint_id,
        "stage": "P1",
        "station_id": station,
        "event_date": day,
        "settlement_timezone": tz,
        "decision_at_utc": decision_at_utc,
        "fresh_until_utc": fresh_until_utc,
        "bucket_ordinals": ordinals,
        "probabilities": p1_probs,
        "posterior_version": P0_MOS_POSTERIOR_VERSION,
        "posterior_sha256": "d" * 64,
        "bridge_sha256": "e" * 64,
        "lineage": {
            "p0_root_checkpoint_id": p0_root_id,
            "p0_root_content_sha256": p0_root_sha,
            "mos_evidence_valid_until_utc": fresh_until_utc,
            "mos_bayes_evidence_mode": evidence_mode,
            "mos_satellite_source_mode": satellite_source_mode,
            "mos_bayes_sky_forcing_c": str(rad_forcing_c),
            "mos_bayes_native_shape_systems": "IFS,GFS,ICON",
            "hard_excluded_buckets": hard_excluded,
            "mos_bayes_update_json": json.dumps(upd, sort_keys=True),
        },
    })
    conn.execute(
        "INSERT INTO basket_probability_envelope(checkpoint_id,stage,station_id,event_date,"
        "settlement_timezone,decision_at_utc,fresh_until_utc,bucket_ordinals_json,"
        "probabilities_json,posterior_version,posterior_sha256,bridge_sha256,"
        "lineage_json,content_sha256,state,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'COMMITTED',?)",
        (
            p1_env.checkpoint_id, p1_env.stage, p1_env.station_id, p1_env.event_date,
            p1_env.settlement_timezone, p1_env.decision_at_utc, p1_env.fresh_until_utc,
            json.dumps(p1_env.bucket_ordinals), json.dumps(p1_env.probabilities),
            p1_env.posterior_version, p1_env.posterior_sha256, p1_env.bridge_sha256,
            json.dumps(p1_env.lineage), p1_env.content_sha256, decision_at_utc,
        ),
    )


def _insert_ws_snapshot(
    conn: sqlite3.Connection,
    *,
    seq: int,
    station: str,
    day: str,
    tz: str,
    observed_at: str,
    asks: dict[str, float],
    bids: dict[str, float],
    depths: dict[str, float] | None = None,
    bid_depths: dict[str, float] | None = None,
    fresh_until_utc: str = "2026-12-01T16:00:00Z",
    cash_usdc: float = 100.0,
) -> None:
    rows = _book_rows(ORDERED_C, asks, bids, depths=depths, bid_depths=bid_depths)
    snap_id = f"snap_{station}_{day}_{seq}"
    conn.execute(
        "INSERT INTO basket_official_ws_snapshot("
        " snapshot_id, market_id, station_id, event_date, settlement_timezone, sequence,"
        " observed_at, quote_version, quote_observed_at, quote_expires_at,"
        " quote_freshness_policy_sha256, quote_source, inventory_version, order_state_version,"
        " remaining_budget_usdc, buckets_json, cash_phase_input_json, content_sha256,"
        " state, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            snap_id, f"mkt_{station}_{day}", station, day, tz, int(seq),
            observed_at, "qv1", observed_at, fresh_until_utc,
            "d" * 64, "OFFICIAL_CLOB_WS", "iv1", "ov1",
            float(cash_usdc), json.dumps(rows), "{}",
            content_sha256({"s": snap_id, "r": rows}), "COMMITTED", observed_at,
        ),
    )


def _seed_store(
    tmp_path: Path,
    *,
    station: str = "ZUUU",
    day: str = "2026-12-01",
    tz: str = "Asia/Shanghai",
    mu_fut_c: float = 20.0,
    sigma_fut_c: float = 0.55,
    nu: float = 8.0,
    tau: float = 0.55,
    hours_to_peak: float | None = None,
    cooling_from_peak_c: float = 0.0,
    rad_forcing_c: float = 0.0,
    wind_forcing_c: float = 0.0,
    p1_probabilities: dict[str, float] | None = None,
    evidence_hour: int = 11,
    decision_at_utc: str = "2026-12-01T03:05:00Z",
    fresh_until_utc: str = "2026-12-01T05:05:00Z",
    book_observed_at: str = "2026-12-01T03:06:00Z",
    asks: dict[str, float] | None = None,
    bids: dict[str, float] | None = None,
    depths: dict[str, float] | None = None,
    cash_usdc: float = 100.0,
    evidence_mode: str = "FULL_SAT_MOS",
    satellite_source_mode: str = "HIMAWARI_L2",
    hard_excluded: str = "NONE",
    excluded_indices: list[int] | None = None,
) -> tuple[sqlite3.Connection, str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(tmp_path / "ssot.db", isolation_level=None)
    apply_production_ssot_schema(conn)
    ordinals = {b: i for i, b in enumerate(ORDERED_C)}
    p0_vec = {"<=18°C": 0.02, "19°C": 0.08, "20°C": 0.20, "21°C": 0.42, "22°C": 0.18, "23°C": 0.07, ">=24°C": 0.03}
    p0_env = ProbabilityEnvelope.from_mapping({
        "checkpoint_id": "p0_root_test_1",
        "stage": "P0",
        "station_id": station,
        "event_date": day,
        "settlement_timezone": tz,
        "decision_at_utc": "2026-12-01T00:00:00Z",
        "fresh_until_utc": "2026-12-01T16:00:00Z",
        "bucket_ordinals": ordinals,
        "probabilities": p0_vec,
        "posterior_version": "p0_ngr_v10",
        "posterior_sha256": "b" * 64,
        "bridge_sha256": "c" * 64,
        "lineage": {"kind": "test_p0"},
    })
    conn.execute(
        "INSERT INTO basket_probability_envelope(checkpoint_id,stage,station_id,event_date,"
        "settlement_timezone,decision_at_utc,fresh_until_utc,bucket_ordinals_json,"
        "probabilities_json,posterior_version,posterior_sha256,bridge_sha256,"
        "lineage_json,content_sha256,state,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'COMMITTED',?)",
        (
            p0_env.checkpoint_id, p0_env.stage, p0_env.station_id, p0_env.event_date,
            p0_env.settlement_timezone, p0_env.decision_at_utc, p0_env.fresh_until_utc,
            json.dumps(p0_env.bucket_ordinals), json.dumps(p0_env.probabilities),
            p0_env.posterior_version, p0_env.posterior_sha256, p0_env.bridge_sha256,
            json.dumps(p0_env.lineage), p0_env.content_sha256, p0_env.decision_at_utc,
        ),
    )
    _insert_p1_envelope(
        conn,
        checkpoint_id="p1_test_h11",
        station=station,
        day=day,
        tz=tz,
        decision_at_utc=decision_at_utc,
        fresh_until_utc=fresh_until_utc,
        evidence_hour=evidence_hour,
        mu_fut_c=mu_fut_c,
        sigma_fut_c=sigma_fut_c,
        nu=nu,
        tau=tau,
        cooling_from_peak_c=cooling_from_peak_c,
        rad_forcing_c=rad_forcing_c,
        wind_forcing_c=wind_forcing_c,
        p1_probabilities=p1_probabilities,
        excluded_indices=excluded_indices,
        hard_excluded=hard_excluded,
        evidence_mode=evidence_mode,
        satellite_source_mode=satellite_source_mode,
        p0_root_id=p0_env.checkpoint_id,
        p0_root_sha=p0_env.content_sha256,
    )
    default_asks = asks or {
        "<=18°C": 0.05, "19°C": 0.14, "20°C": 0.35, "21°C": 0.42,
        "22°C": 0.12, "23°C": 0.06, ">=24°C": 0.04,
    }
    default_bids = bids or {b: max(0.01, round(v - 0.03, 2)) for b, v in default_asks.items()}
    _insert_ws_snapshot(
        conn,
        seq=1,
        station=station,
        day=day,
        tz=tz,
        observed_at=book_observed_at,
        asks=default_asks,
        bids=default_bids,
        depths=depths,
        cash_usdc=cash_usdc,
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS basket_target_market_registry ("
        " station_id TEXT, event_date TEXT, outcome TEXT, settlement_unit TEXT, yes_token TEXT,"
        " registry_json TEXT, market_accepting_orders INTEGER, refreshed_at TEXT)"
    )
    for i, b in enumerate(ORDERED_C):
        reg_json = json.dumps({"order_min_size": 5.0, "order_price_min_tick_size": 0.01})
        conn.execute(
            "INSERT INTO basket_target_market_registry(station_id,event_date,outcome,"
            "settlement_unit,yes_token,registry_json,market_accepting_orders,refreshed_at)"
            " VALUES(?,?,?,?,?,?,1,?)",
            (station, day, b, "C", f"tok_{station}_{i}", reg_json, book_observed_at),
        )
    return conn, p0_env.content_sha256


# ---------------------------------------------------------------------------
# Pure domain unit tests: SEB-BSM x P1 joint belief, 3 regimes, Mode anchor, Stop-Loss.


def test_compute_pure_seb_probabilities_matches_censored_student_t_and_excludes() -> None:
    res = L.compute_pure_seb_probabilities(
        geometry=GEOM_C,
        mu_fut_c=20.0,
        sigma_fut_c=0.55,
        nu=8.0,
        excluded_indices=[0],
        hard_excluded_buckets=["19°C"],
    )
    assert res is not None
    ordered, probs = res
    assert ordered == ORDERED_C
    assert probs["<=18°C"] == 0.0
    assert probs["19°C"] == 0.0
    assert abs(sum(probs.values()) - 1.0) < 1e-6

    intervals = [GEOM_C["bucket_intervals_c"][b] for b in ORDERED_C]
    log_q = censored_bucket_logprobs(20.0, 0.55, 8.0, intervals, excluded_indices=[0, 1])
    for i, b in enumerate(ORDERED_C):
        exp_p = 0.0 if i in (0, 1) else math.exp(float(log_q[i]))
        assert abs(probs[b] - exp_p) < 1e-6

    assert L.compute_pure_seb_probabilities(geometry=GEOM_C, mu_fut_c=20.0, sigma_fut_c=0.0, nu=8.0) is None
    assert L.compute_pure_seb_probabilities(geometry=GEOM_C, mu_fut_c=20.0, sigma_fut_c=0.5, nu=1.0) is None


def test_seb_bsm_p1_joint_belief_regimes_damping_and_disagreement_gate() -> None:
    # 1) Option-1 P1-anchored conservative belief: P_exec = max(0, P1 - dis_k * |P1 - P_seb|),
    #    default dis_k == 0.25, zero secondary tau re-blending (alpha_seb == 0.0).
    p1 = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.50, "21°C": 0.30, "22°C": 0.12, "23°C": 0.06, ">=24°C": 0.02}
    ps = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.52, "21°C": 0.28, "22°C": 0.12, "23°C": 0.06, ">=24°C": 0.02}
    j_lock = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1, p_seb=ps,
        mu_fut_c=20.0, tau=0.65, cooling_from_peak_c=0.50, p_peak_locked=0.72,
        hard_excluded_buckets=["<=18°C", "19°C"],
    )
    assert j_lock is not None
    assert j_lock["seb_regime"] == L.REGIME_LOCK_CAP
    assert j_lock["alpha_seb"] == 0.0
    assert j_lock["disagree_penalty_k"] == pytest.approx(0.25)
    assert j_lock["mode_bucket"] == "20°C"
    # P1=0.30, P_seb=0.28 -> P_exec = 0.30 - 0.25*0.02 = 0.295
    assert j_lock["p_exec"]["21°C"] == pytest.approx(0.295, abs=1e-5)
    # P1=0.50, P_seb=0.52 -> P_exec = 0.50 - 0.25*0.02 = 0.495
    assert j_lock["p_exec"]["20°C"] == pytest.approx(0.495, abs=1e-5)

    # Stale P0 divergence (P1=0.52 vs P_seb=0.14 on 21°C -> 0.52 - 0.25*0.38 = 0.425;
    # unilateral P_seb=0.64 vs P1=0.32 on 20°C -> 0.32 - 0.25*0.32 = 0.240)
    j_stale_p0 = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C,
        p1_probabilities={"<=18°C": 0.01, "19°C": 0.05, "20°C": 0.32, "21°C": 0.52, "22°C": 0.07, "23°C": 0.02, ">=24°C": 0.01},
        p_seb={"<=18°C": 0.02, "19°C": 0.14, "20°C": 0.64, "21°C": 0.14, "22°C": 0.04, "23°C": 0.01, ">=24°C": 0.01},
        mu_fut_c=20.0, tau=0.65, cooling_from_peak_c=0.50, wind_forcing_c=-0.22,
    )
    assert j_stale_p0 is not None
    assert j_stale_p0["p_exec"]["21°C"] == pytest.approx(0.425, abs=1e-5)
    assert j_stale_p0["p_exec"]["20°C"] == pytest.approx(0.240, abs=1e-5)

    # Floor-locked running-high bucket (i == min_live_idx) with consensus keeps full 0.90!
    j_floor = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C,
        p1_probabilities={**p1, "<=18°C": 0.0, "19°C": 0.0, "20°C": 0.90, "21°C": 0.08, "22°C": 0.02, "23°C": 0.0, ">=24°C": 0.0},
        p_seb={**ps, "<=18°C": 0.0, "19°C": 0.0, "20°C": 0.90, "21°C": 0.08, "22°C": 0.02, "23°C": 0.0, ">=24°C": 0.0},
        mu_fut_c=19.2, tau=0.85, cooling_from_peak_c=0.80, hard_excluded_buckets=["<=18°C", "19°C"],
    )
    assert j_floor is not None and j_floor["p_exec"]["20°C"] == pytest.approx(0.90, abs=1e-5)

    # 2) SURGE_SWING regime (cloud breakup rad_forcing=+0.35 on upward target > b0): P_exec invariant to tau!
    j_surge = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1, p_seb=ps,
        mu_fut_c=21.0, tau=0.45, rad_forcing_c=0.35,
    )
    assert j_surge is not None
    assert j_surge["seb_regime"] == L.REGIME_SURGE_SWING
    assert j_surge["p_exec"]["20°C"] == pytest.approx(0.495, abs=1e-5)

    # 3) Early-morning unpooled SEB hallucination (live KAUS pattern: P_seb=0.56 vs P1=0.19 vs ask=0.30)
    #    must be blocked by both disagreement penalty and dual-model confirmation!
    p1_div = {"<=18°C": 0.02, "19°C": 0.08, "20°C": 0.19, "21°C": 0.45, "22°C": 0.18, "23°C": 0.05, ">=24°C": 0.03}
    ps_div = {"<=18°C": 0.02, "19°C": 0.12, "20°C": 0.56, "21°C": 0.20, "22°C": 0.06, "23°C": 0.02, ">=24°C": 0.02}
    j_div = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1_div, p_seb=ps_div,
        mu_fut_c=20.2, tau=0.30,
    )
    assert j_div is not None and j_div["seb_regime"] == L.REGIME_STEADY
    asks_div = {"<=18°C": 0.05, "19°C": 0.10, "20°C": 0.30, "21°C": 0.38, "22°C": 0.14, "23°C": 0.05, ">=24°C": 0.03}
    bids_div = {b: max(0.01, round(v - 0.02, 2)) for b, v in asks_div.items()}
    sel_div = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=j_div, book_buckets=_book_rows(ORDERED_C, asks_div, bids_div), local_hour=10,
    )
    assert sel_div["selected"] is None


def test_mode_anchor_blocks_rank1_shoulder_and_admits_wide_spread_mode() -> None:
    # Mode is 20°C (P_exec ~ 0.62); Rank-1 shoulder 21°C has P_exec ~ 0.24 with cheap ask=0.05 (raw edge +0.19).
    # When 20°C ask=0.58 (no Taker edge), Rank-1 shoulder MUST NOT be bought!
    p1 = {"<=18°C": 0.01, "19°C": 0.05, "20°C": 0.62, "21°C": 0.24, "22°C": 0.05, "23°C": 0.02, ">=24°C": 0.01}
    ps = {"<=18°C": 0.01, "19°C": 0.05, "20°C": 0.62, "21°C": 0.24, "22°C": 0.05, "23°C": 0.02, ">=24°C": 0.01}
    belief = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1, p_seb=ps,
        mu_fut_c=20.2, tau=0.60,
    )
    assert belief is not None
    asks_trap = {"<=18°C": 0.03, "19°C": 0.06, "20°C": 0.58, "21°C": 0.05, "22°C": 0.04, "23°C": 0.03, ">=24°C": 0.02}
    bids_trap = {b: max(0.01, round(v - 0.02, 2)) for b, v in asks_trap.items()}
    sel_trap = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=belief, book_buckets=_book_rows(ORDERED_C, asks_trap, bids_trap),
        local_hour=11, cfg={"enable_2b_cover": False, "enable_maker_wide": False},
    )
    assert sel_trap["selected"] is None

    # Wide spread 0.13 (bid=0.25, ask=0.38) on Mode 20°C:
    # Pack B B3c default max_spread=0.10 blocks 0.13 spread; explicit max_spread=0.18, spread_penalty_k=0.35 admits it!
    asks_wide = {**asks_trap, "20°C": 0.38}
    bids_wide = {**bids_trap, "20°C": 0.25}
    sel_wide_blocked = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=belief, book_buckets=_book_rows(ORDERED_C, asks_wide, bids_wide),
        local_hour=11, cfg={"enable_2b_cover": False},
    )
    assert sel_wide_blocked["selected"] is None
    sel_wide = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=belief, book_buckets=_book_rows(ORDERED_C, asks_wide, bids_wide),
        local_hour=11, cfg={"enable_2b_cover": False, "max_spread": 0.18, "spread_penalty_k": 0.35},
    )
    assert sel_wide["selected"] is not None
    assert sel_wide["selected"]["execution_mode"] == L.MODE_TAKER_1B
    assert sel_wide["selected"]["bucket"] == "20°C"
    assert abs(sel_wide["selected"]["adj_edge"] - 0.2085) < 1e-4


def test_select_seb_edge_candidate_enforces_spread_ask_and_picks_max_edge() -> None:
    p_seb = {"<=18°C": 0.01, "19°C": 0.15, "20°C": 0.60, "21°C": 0.55, "22°C": 0.05, "23°C": 0.02, ">=24°C": 0.01}
    asks = {"<=18°C": 0.05, "19°C": 0.14, "20°C": 0.30, "21°C": 0.36, "22°C": 0.10, "23°C": 0.05, ">=24°C": 0.04}
    bids = {"<=18°C": 0.03, "19°C": 0.11, "20°C": 0.24, "21°C": 0.32, "22°C": 0.07, "23°C": 0.03, ">=24°C": 0.02}
    sel = L.select_seb_edge_candidate(
        ordered_buckets=ORDERED_C,
        p_seb=p_seb,
        book_buckets=_book_rows(ORDERED_C, asks, bids),
        min_edge=0.15,
        min_ask=0.08,
        max_ask=0.65,
        max_spread=0.05,
    )
    assert sel["refusal"] is None
    assert sel["candidate"]["bucket"] == "21°C"
    assert abs(sel["candidate"]["edge"] - 0.19) < 1e-6


def test_evaluate_stop_loss_mid_dual_model_and_dead_bucket() -> None:
    # Losing AND BOTH P_seb <= mid and P1 <= mid -> TRIGGER
    r1 = L.evaluate_stop_loss_mid(entry_px=0.40, p_seb_bucket=0.28, p1_bucket=0.30, best_bid=0.30, best_ask=0.34)
    assert r1["trigger"] is True and r1["reason"] == "stop_loss_mid_triggered"

    # Losing AND P_seb <= mid BUT P1 > mid -> HOLD (avoids integer-METAR single-model whipsaw!)
    r_hold = L.evaluate_stop_loss_mid(entry_px=0.40, p_seb_bucket=0.25, p1_bucket=0.41, best_bid=0.30, best_ask=0.34)
    assert r_hold["trigger"] is False and r_hold["reason"] == "edge_still_positive"

    # Losing AND hard-excluded dead bucket -> TRIGGER immediately
    r_dead = L.evaluate_stop_loss_mid(
        entry_px=0.40, p_seb_bucket=0.0, p1_bucket=0.0, is_dead_bucket=True, best_bid=0.15, best_ask=0.20
    )
    assert r_dead["trigger"] is True and r_dead["reason"] == "stop_loss_dead_bucket"

    # Winning (bid >= entry_px) even when P_seb & P1 <= mid -> HOLD (never truncate right tail!)
    r2 = L.evaluate_stop_loss_mid(entry_px=0.40, p_seb_bucket=0.42, p1_bucket=0.42, best_bid=0.45, best_ask=0.49)
    assert r2["trigger"] is False and r2["reason"] == "not_losing"

    # Bid below floor -> HOLD
    r4 = L.evaluate_stop_loss_mid(entry_px=0.40, p_seb_bucket=0.00, p1_bucket=0.00, best_bid=0.01, best_ask=0.03)
    assert r4["trigger"] is False and r4["reason"] == "stop_bid_below_floor"


# ---------------------------------------------------------------------------
# End-to-end integration tests: Schema migration, Smart Clock, 1B/2B/Maker, Stop-Loss.


def test_ensure_lane_schema_migrates_v1_table_without_data_loss(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "mig.db", isolation_level=None)
    conn.execute(
        f"CREATE TABLE {L.EVALUATION_TABLE} ("
        " evaluation_id TEXT PRIMARY KEY, lane TEXT NOT NULL, action TEXT NOT NULL,"
        " station_id TEXT NOT NULL, event_date TEXT NOT NULL, bucket TEXT NOT NULL,"
        " side TEXT NOT NULL, evaluated_at_utc TEXT NOT NULL, evidence_hour INTEGER,"
        " rule_version TEXT NOT NULL, p_seb REAL, sent INTEGER NOT NULL DEFAULT 0,"
        " filled_shares REAL NOT NULL DEFAULT 0)"
    )
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id,lane,action,station_id,event_date,"
        "bucket,side,evaluated_at_utc,evidence_hour,rule_version,p_seb,sent,filled_shares)"
        " VALUES('v1_row','seb_edge_stop','BUY','ZUUU','2026-12-06','20°C','YES','2026-12-06T04:00:00Z',12,'v1',0.65,0,0)"
    )
    L.ensure_lane_schema(conn)
    cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({L.EVALUATION_TABLE})").fetchall()}
    for expected in (
        "execution_mode", "seb_regime", "pair_group_id", "pair_leg_index",
        "pair_other_bucket", "pair_cost_sum", "p1_prob", "p_exec", "adj_edge",
    ):
        assert expected in cols
    saved = conn.execute(f"SELECT bucket, p_seb FROM {L.EVALUATION_TABLE} WHERE evaluation_id='v1_row'").fetchone()
    assert saved == ("20°C", 0.65)


def test_entry_parallel_same_bucket_dedup_and_small_depth_taker_1b(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    # Depth on "20°C" is 8.0 shares @ 0.35 = $2.80 (< old $5.00 gate, >= new $1.50 gate!)
    conn, _ = _seed_store(
        tmp_path, mu_fut_c=20.0, sigma_fut_c=0.45, evidence_hour=11,
        depths={"20°C": 8.0},
    )
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "dedup_mode": "parallel_same_bucket",
    }

    # Case 1: obs_vs_fc_shift ALREADY holds "20°C" -> deduplicated!
    conn.execute(
        "INSERT INTO auto_trade_decisions(decision_id,cycle_id,plan_id,station_id,event_date,"
        "settlement_timezone,strategy_lane,decided_state,will_order,reason_codes_json,"
        "details_json,decision_sha256,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "obs_vs_fc_shift_decision_ZUUU_2026-12-01", "c_v9", "p_v9", "ZUUU", "2026-12-01",
            "Asia/Shanghai", "basket", "prepared", 0, "[]", "{}", "a" * 64, "2026-12-01T02:05:00Z",
        ),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,"
        "token_id,side,order_action,limit_price,requested_size,requested_notional_usdc,state,"
        "live_submit_authorized,idempotency_key,intent_json,intent_sha256,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "obsshift_existing_20c", "obs_vs_fc_shift_decision_ZUUU_2026-12-01", "c_v9", "20°C",
            "tok_ZUUU_2", "YES", "BUY", 0.30, 6.0, 1.80, "filled", 1, "obsshift_existing_20c",
            json.dumps({"lane": "obs_vs_fc_shift"}), "b" * 64, "2026-12-01T02:05:00Z",
        ),
    )
    sent: list = []
    rec1 = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T03:06:10Z",  # 11:06 Asia/Shanghai
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec1["filled"] == 0 and sent == []
    assert rec1["skipped"].get("parallel_same_bucket_held", 0) == 1

    # Case 2: Move obs_vs_fc_shift's fill to "21°C" -> Parallel TAKER_1B entry on "20°C" succeeds!
    conn.execute("UPDATE basket_target_order_intents SET bucket='21°C' WHERE order_intent_id='obsshift_existing_20c'")
    rec2 = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T03:06:20Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec2["submitted"] == 1 and rec2["filled"] == 1
    assert len(sent) == 1
    _path, payload = sent[0]
    assert payload["side"] == "BUY"
    assert payload["order_type"] == "FOK"
    assert payload["price"] == 0.35  # Pack B B3a: walk_only_when_needed=True stays at best_ask when depth suffices
    assert payload["fok_price_cap"] == 0.35
    assert payload["size"] >= 5.0

    # Case 3: Second pass same station-day -> already filled -> no duplicate entry!
    rec3 = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec3["filled"] == 0 and len(sent) == 1
    assert rec3["skipped"].get("already_filled_station_day", 0) == 1


def test_smart_evidence_clock_lag1_admitted_and_lag2_or_stale_age_or_sat_dropout_blocked(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {**strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS, "enabled": True, "live_ws_book": False}

    # 1) ev_hour=9 at local_hour=11 (lag=2 > max_evidence_lag_hours=1) -> skipped evidence_hour_stale
    conn, p0_sha = _seed_store(
        tmp_path, mu_fut_c=20.0, sigma_fut_c=0.45, evidence_hour=9,
        decision_at_utc="2026-12-01T01:05:00Z",
    )
    sent: list = []
    rec_lag2 = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T03:06:10Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_lag2["filled"] == 0 and rec_lag2["skipped"].get("evidence_hour_stale", 0) == 1

    # 2) Under new default max_evidence_lag_hours=0, ev_hour=10 at local_hour=11 (lag=1) is IMMEDIATELY blocked
    #    as evidence_hour_stale (eliminating top-of-hour :00-:08m stale orders like ZSQD 05:05:33Z)!
    _insert_p1_envelope(
        conn, checkpoint_id="p1_h10_old", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T02:20:00Z", fresh_until_utc="2026-12-01T05:05:00Z",
        evidence_hour=10, mu_fut_c=20.0, sigma_fut_c=0.45, p0_root_sha=p0_sha,
    )
    rec_default_lag0 = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T03:06:15Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_default_lag0["filled"] == 0 and rec_default_lag0["skipped"].get("evidence_hour_stale", 0) == 1

    # When opt-in max_evidence_lag_hours=1 is set, 45-min-old envelope (>1800s) is blocked by model_envelope_stale
    cfg_lag1 = {**cfg, "max_evidence_lag_hours": 1, "require_consistent_sat_mode": True}
    rec_old = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T03:06:15Z",
        live_submit_authorized=True, settings=cfg_lag1, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_old["filled"] == 0 and rec_old["skipped"].get("model_envelope_stale", 0) == 1

    # 3) Daytime METAR_ONLY_NO_SAT: blocked when require_consistent_sat_mode=True,
    #    ADMITTED under default require_consistent_sat_mode=False when high-latency satellite stations degrade to METAR_ONLY!
    _insert_p1_envelope(
        conn, checkpoint_id="p1_h11_dropout", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T03:05:30Z", fresh_until_utc="2026-12-01T05:06:00Z",
        evidence_hour=11, mu_fut_c=20.0, sigma_fut_c=0.45,
        evidence_mode="METAR_ONLY_NO_SAT", satellite_source_mode="NO_SATELLITE", p0_root_sha=p0_sha,
    )
    rec_drop = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T03:06:20Z",
        live_submit_authorized=True, settings=cfg_lag1, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_drop["filled"] == 0 and rec_drop["skipped"].get("sat_mode_degraded_dropout", 0) == 1

    # 4) Under default cfg (max_evidence_lag_hours=0, require_consistent_sat_mode=False),
    #    current-hour ev_hour=11 calibrated METAR_ONLY_NO_SAT envelope ADMITS & FILLS cleanly!
    rec_ok = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T03:06:25Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_ok["filled"] == 1 and len(sent) == 1


def test_taker_2b_independent_leg_shares_and_atomic_abort_on_thin_leg_miss(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    # Floor-locked at 20°C (<=18°C, 19°C dead), mu_fut=20.58 splits mass ~44%/46% across 20°C and 21°C!
    # Asks: 20°C=0.38, 21°C=0.41 (csum=0.79). Neither single leg clears TAKER_1B (~0.05-0.06 < req 0.070),
    # while 20°C+21°C combined P_exec ~ 0.90 vs csum=0.79 (edge +0.11 >= 0.08) triggers TAKER_2B!
    asks_2b = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.35, "21°C": 0.38, "22°C": 0.12, "23°C": 0.05, ">=24°C": 0.03}
    bids_2b = {b: max(0.01, round(v - 0.02, 2)) for b, v in asks_2b.items()}
    # Make 21°C thinner ($3.28 depth < 20°C $15.20 depth) so 21°C MUST be sent first!
    depths_2b = {"20°C": 40.0, "21°C": 8.0}
    conn, _ = _seed_store(
        tmp_path / "abort",
        mu_fut_c=20.58, sigma_fut_c=0.52, tau=0.80, cooling_from_peak_c=0.45,
        evidence_hour=13, decision_at_utc="2026-12-01T05:05:00Z",
        fresh_until_utc="2026-12-01T07:05:00Z", book_observed_at="2026-12-01T05:06:00Z",
        hard_excluded="<=18°C,19°C", excluded_indices=[0, 1],
        asks=asks_2b, bids=bids_2b, depths=depths_2b,
    )
    cfg = {**strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS, "enabled": True, "live_ws_book": False, "enable_2b_cover": True}

    # Case A: First (thinner) leg killed -> second leg MUST abort without hitting gateway!
    sent_abort: list = []
    rec_abort = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent_abort, fill=False),
        now_utc="2026-12-01T05:06:10Z",  # 13:06 local
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_abort["planned"] == 2
    assert rec_abort["submitted"] == 1 and rec_abort["filled"] == 0
    assert len(sent_abort) == 1
    assert sent_abort[0][1]["token_id"] == "tok_ZUUU_3"  # thinner 21°C sent first!
    aborted_rows = conn.execute(
        f"SELECT bucket, refusal FROM {L.EVALUATION_TABLE} WHERE refusal='pair_aborted_first_leg_unfilled'"
    ).fetchall()
    assert aborted_rows == [("20°C", "pair_aborted_first_leg_unfilled")]

    # Case B: Fresh store where both legs fill -> independent share counts & excluded from single-leg stop-loss!
    conn2, _ = _seed_store(
        tmp_path / "fill",
        mu_fut_c=20.58, sigma_fut_c=0.52, tau=0.80, cooling_from_peak_c=0.45,
        evidence_hour=13, decision_at_utc="2026-12-01T05:05:00Z",
        fresh_until_utc="2026-12-01T07:05:00Z", book_observed_at="2026-12-01T05:06:00Z",
        hard_excluded="<=18°C,19°C", excluded_indices=[0, 1],
        asks=asks_2b, bids=bids_2b, depths={"20°C": 40.0, "21°C": 40.0},
    )
    sent_ok: list = []
    rec_ok = L.execute_seb_edge_stop(
        conn2, transport=_fill_transport(sent_ok, fill=True),
        now_utc="2026-12-01T05:06:10Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_ok["planned"] == 2 and rec_ok["submitted"] == 2 and rec_ok["filled"] == 2
    assert all(r["execution_mode"] == L.MODE_TAKER_2B for r in rec_ok["receipts"])
    # 2B floor-locked pairs hold to settlement as an integrated cover (not single-leg stop-loss targets)
    assert L._open_own_positions(conn2, now_utc="2026-12-01T05:06:20Z", lookback_days=1) == []


def test_maker_1b_wide_spread_gtd_resting_and_fast_react_auto_cancel(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    # Dominant Mode 20°C (P_exec >= 0.65), wide spread book bid=0.36, ask=0.80 (spread=0.44 blocks Taker!)
    asks_mk = {"<=18°C": 0.02, "19°C": 0.06, "20°C": 0.80, "21°C": 0.18, "22°C": 0.06, "23°C": 0.03, ">=24°C": 0.02}
    bids_mk = {"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.36, "21°C": 0.12, "22°C": 0.03, "23°C": 0.01, ">=24°C": 0.01}
    conn, p0_sha = _seed_store(
        tmp_path, mu_fut_c=20.0, sigma_fut_c=0.36, tau=0.60, evidence_hour=12,
        decision_at_utc="2026-12-01T04:05:00Z", fresh_until_utc="2026-12-01T06:05:00Z",
        book_observed_at="2026-12-01T04:06:00Z", asks=asks_mk, bids=bids_mk,
    )
    cfg_default = {**strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS, "enabled": True, "live_ws_book": False}
    sent: list = []

    # Under 2026-12-09 Ruling 2, MAKER_1B is disabled by default (enable_maker_wide=False)
    rec_off = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent, fill=False, maker_rest=True),
        now_utc="2026-12-01T04:06:05Z",
        live_submit_authorized=True, settings=cfg_default, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_off["submitted"] == 0 and sent == []

    # Opt-in enable_maker_wide=True still exercises GTD resting lifecycle & Fast-React auto-cancel
    cfg = {**cfg_default, "enable_maker_wide": True, "enable_subint_quantization": False}
    rec_mk = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent, fill=False, maker_rest=True),
        now_utc="2026-12-01T04:06:10Z",  # 12:06 local
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_mk["submitted"] == 1 and rec_mk["filled"] == 0
    assert len(sent) == 1
    _p, mk_payload = sent[0]
    assert mk_payload["order_type"] == "GTD"
    assert mk_payload["post_only"] is True
    assert mk_payload["price"] == 0.37  # bid 0.36 + 1 tick
    assert L._open_resting_maker_scopes(conn) == {("ZUUU", "2026-12-01")}

    # Next pass while still valid -> skipped resting_maker_open_station_day (zero order spam!)
    rec_hold = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent, fill=False, maker_rest=True),
        now_utc="2026-12-01T04:06:20Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_hold["skipped"].get("resting_maker_open_station_day", 0) == 1
    assert len(sent) == 1

    # Temperature spikes -> 20°C becomes hard_excluded dead bucket -> Fast-React auto-cancels resting GTD!
    _insert_p1_envelope(
        conn, checkpoint_id="p1_h12_spike", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T04:15:00Z", fresh_until_utc="2026-12-01T06:15:00Z",
        evidence_hour=12, mu_fut_c=21.9, sigma_fut_c=0.42, tau=0.62,
        hard_excluded="<=18°C,19°C,20°C,21°C", excluded_indices=[0, 1, 2, 3], p0_root_sha=p0_sha,
    )

    class _MockCancelClient:
        def __init__(self) -> None:
            self.cancelled_ids: list[str] = []

        def cancel_order(self, body: dict[str, Any]) -> dict[str, Any]:
            self.cancelled_ids.append(str(body["order_id"]))
            return {"ok": True}

        def lookup_exchange_order(self, body: dict[str, Any]) -> dict[str, Any]:
            return {
                "ok": True,
                "status": "cancelled",
                "response": {"status": "CANCELED", "size_matched": "0"},
            }

    mock_cc = _MockCancelClient()
    rec_cancel = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent, fill=False),
        now_utc="2026-12-01T04:15:05Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, cancel_client=mock_cc,
    )
    assert len(rec_cancel["maker_cancelled"]) == 1
    assert rec_cancel["maker_cancelled"][0]["reason"] == "dead_bucket"
    assert mock_cc.cancelled_ids == ["0xrest1"]
    assert L._open_resting_maker_scopes(conn) == set()
    ref_after = conn.execute(
        f"SELECT refusal FROM {L.EVALUATION_TABLE} WHERE order_intent_id=?",
        (rec_mk["receipts"][0]["order_intent_id"],),
    ).fetchone()
    assert ref_after == ("maker_expired_or_cancelled",)


def test_stop_loss_lifecycle_dual_model_protection_and_isolation_from_v9(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    asks_11 = {"<=18°C": 0.05, "19°C": 0.14, "20°C": 0.39, "21°C": 0.42, "22°C": 0.12, "23°C": 0.06, ">=24°C": 0.04}
    bids_11 = {b: max(0.01, round(v - 0.03, 2)) for b, v in asks_11.items()}
    conn, p0_sha = _seed_store(
        tmp_path, mu_fut_c=20.0, sigma_fut_c=0.45, evidence_hour=11, asks=asks_11, bids=bids_11
    )
    # Seed a separate losing v9 position on "21°C" to prove seb_edge_stop NEVER touches v9!
    conn.execute(
        "INSERT INTO auto_trade_decisions(decision_id,cycle_id,plan_id,station_id,event_date,"
        "settlement_timezone,strategy_lane,decided_state,will_order,reason_codes_json,"
        "details_json,decision_sha256,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "obs_vs_fc_shift_decision_ZUUU_2026-12-01", "c_v9", "p_v9", "ZUUU", "2026-12-01",
            "Asia/Shanghai", "basket", "prepared", 0, "[]", "{}", "a" * 64, "2026-12-01T02:05:00Z",
        ),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,"
        "token_id,side,order_action,limit_price,requested_size,requested_notional_usdc,state,"
        "live_submit_authorized,idempotency_key,intent_json,intent_sha256,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "obsshift_v9_21c", "obs_vs_fc_shift_decision_ZUUU_2026-12-01", "c_v9", "21°C",
            "tok_ZUUU_3", "YES", "BUY", 0.42, 5.0, 2.10, "filled", 1, "obsshift_v9_21c",
            json.dumps({"lane": "obs_vs_fc_shift"}), "b" * 64, "2026-12-01T02:05:00Z",
        ),
    )

    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "dedup_mode": "parallel_same_bucket",
    }
    sent: list = []
    rec_buy = L.execute_seb_edge_stop(
        conn,
        transport=_fill_transport(sent),
        now_utc="2026-12-01T03:06:10Z",  # 11:06 local -> buys 5 shares @ 0.40 ($2.00)
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": 5.0},
    )
    assert rec_buy["filled"] == 1 and len(sent) == 1
    assert sent[0][1]["side"] == "BUY" and sent[0][1]["token_id"] == "tok_ZUUU_2"

    # At 12h: P_seb drops (~0.18 <= mid 0.295), BUT P1 stays 0.40 > mid 0.295 -> Dual-Model Stop HOLDS!
    p1_12_hold = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.40, "21°C": 0.40, "22°C": 0.10, "23°C": 0.03, ">=24°C": 0.02}
    _insert_p1_envelope(
        conn, checkpoint_id="p1_test_h12_hold", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T04:05:00Z", fresh_until_utc="2026-12-01T06:05:00Z",
        evidence_hour=12, mu_fut_c=20.9, sigma_fut_c=0.45, p1_probabilities=p1_12_hold, p0_root_sha=p0_sha,
    )
    asks_12 = {"<=18°C": 0.02, "19°C": 0.05, "20°C": 0.31, "21°C": 0.45, "22°C": 0.20, "23°C": 0.08, ">=24°C": 0.04}
    bids_12 = {"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.28, "21°C": 0.42, "22°C": 0.17, "23°C": 0.05, ">=24°C": 0.02}
    _insert_ws_snapshot(
        conn, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T04:06:00Z", asks=asks_12, bids=bids_12,
    )
    rec_hold = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T04:06:05Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": 5.0},
    )
    assert rec_hold["stop_loss"]["triggered"] == 0 and len(sent) == 1

    # At 13h: temp warms sharply (mu=21.8 -> BOTH P1 and P_seb on 20°C drop to ~0.01 <= mid 0.295!)
    _insert_p1_envelope(
        conn, checkpoint_id="p1_test_h13_stop", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T05:05:00Z", fresh_until_utc="2026-12-01T07:05:00Z",
        evidence_hour=13, mu_fut_c=21.8, sigma_fut_c=0.45, p0_root_sha=p0_sha,
    )
    _insert_ws_snapshot(
        conn, seq=3, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T05:06:00Z", asks=asks_12, bids=bids_12,
    )

    # Fail-closed when position_reader fails -> must NOT sell!
    rec_pos_fail = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T05:06:10Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": False, "error": "timeout"},
    )
    assert rec_pos_fail["stop_loss"]["triggered"] == 1
    assert rec_pos_fail["stop_loss"]["submitted"] == 0
    assert len(sent) == 1

    # Position reader returns 10.0 shares -> MUST cap FOK SELL to own 5.0 shares at 0.27!
    rec_stop = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T05:06:20Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": 10.0},
    )
    assert rec_stop["stop_loss"]["triggered"] == 1
    assert rec_stop["stop_loss"]["submitted"] == 1
    assert rec_stop["stop_loss"]["filled"] == 1
    assert len(sent) == 2
    _p2, sell_payload = sent[1]
    assert sell_payload["side"] == "SELL"
    assert sell_payload["token_id"] == "tok_ZUUU_2"
    assert sell_payload["order_type"] == "FAK"
    assert sell_payload["post_only"] is False
    assert sell_payload["price"] == 0.27
    assert sell_payload["fok_price_floor"] == 0.27
    assert sell_payload["size"] == 5.0
    assert all(p["token_id"] != "tok_ZUUU_3" for _, p in sent)

    # Next pass -> 0 remaining own shares -> zero duplicate sells!
    rec_after = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T05:06:30Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": 5.0},
    )
    assert rec_after["stop_loss"]["checked"] == 0
    assert len(sent) == 2


def test_live_config_carries_v2_hybrid_parameters() -> None:
    cfg = strategy_lanes.lane_settings(strategy_lanes.LANE_SEB_EDGE_STOP)
    assert cfg["enabled"] is True
    assert cfg["rule"] == L.RULE
    assert cfg["stake_usdc"] >= 3.0
    assert cfg["max_leg_notional_usdc"] >= 4.5
    assert cfg["pair_stake_usdc"] == 3.0
    assert cfg["max_spread"] == 0.10
    assert cfg["spread_penalty_k"] == 0.35
    assert cfg["min_ask_depth_usdc"] == 1.5
    assert cfg["max_ask"] == 0.85
    assert cfg["min_entry_tau"] == pytest.approx(0.25)
    assert cfg["max_evidence_lag_hours"] == 0
    assert cfg["stop_max_evidence_lag_hours"] == 1
    assert cfg["max_model_age_seconds"] == 1800.0
    assert cfg["max_observation_age_seconds"] == 2100.0
    assert cfg["disagree_penalty_k"] == 0.0
    assert cfg["brake_mode"] == "p1_entropy_brake"
    assert cfg["brake_entropy_c"] == pytest.approx(0.025)
    assert cfg["comode_max_gap"] == 0.0
    assert "open_peak_edge_floor" not in cfg
    assert cfg["steady_min_kelly_f"] == 0.28
    assert cfg["falling_knife_low_px_k"] == 0.35
    for retired_k in (
        "open_peak_edge_floor", "brake_lcb_lambda", "brake_var_c0", "brake_center_c1",
        "stale_prior_penalty_k", "shift_lead_penalty_k", "stale_p0_kelly_damp_k",
        "falling_knife_low_px_anchor", "knife_edge_penalty_k", "uncensored_sigma_penalty_k",
        "steady_ask_depth_wall_k", "prepeak_horizon_penalty_k", "tau_prepeak_penalty_k",
        "tau_prepeak_anchor", "edge_catalyst", "edge_surge", "edge_steady", "edge_late_lock",
        "f_afternoon_max_ask", "f_afternoon_min_tau", "late_lock_min_tau",
        "kelly_bankroll_usdc", "kelly_fraction", "kelly_min_stake_usdc", "kelly_max_leg_notional_usdc",
        "tp_overpriced_margin", "tp_dual_model_confirm_margin", "tp_min_net_gain", "tp_max_bid",
    ):
        assert retired_k not in cfg
    assert cfg["enable_subint_quantization"] is True
    assert cfg["max_stop_spread"] == 0.05
    assert cfg["enable_2b_cover"] is True
    assert cfg["enable_zero_magic_2b_v_bracket"] is True
    assert cfg["min_hour_2b"] == 0
    assert cfg["min_tau_2b"] == 0.45
    assert cfg["min_pair_share_ev_roi_2b"] == 0.0
    assert cfg["logit_market_prior_lambda_2b"] == 0.0
    assert cfg["min_pair_p_exec"] == 0.0
    assert cfg["min_leg_p_exec_2b"] == 0.0
    assert cfg["enable_maker_wide"] is False
    assert cfg["dedup_mode"] == "none"
    assert cfg["kelly_sizing_enabled"] is False
    assert cfg["enable_stop_loss"] is True
    assert cfg["stop_policy"] == "p1_bid_net"
    assert cfg["require_bayes_product_dominance_1b"] is True
    assert cfg["enable_overpriced_tp"] is False
    assert cfg["max_entries_per_station_day"] == 2
    assert cfg["entry_local_hours"] == [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]
    assert cfg["min_entry_tau"] == 0.25
    assert cfg["max_entry_hours_to_peak"] == 0.0
    assert cfg["enable_morning_solar_tau_gate"] is False
    assert cfg["stop_local_hours"] == [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22]
    assert cfg["require_consistent_sat_mode"] is False


def test_evaluate_overpriced_take_profit_gates() -> None:
    # 1) Bid 0.77 >= P_exec 0.68 + 0.05, sell_px 0.76 >= entry 0.36 + 0.04, P1/P_seb <= 0.74 -> TRIGGER
    ok = L.evaluate_overpriced_take_profit(
        entry_px=0.36, p_exec_bucket=0.68, p_seb_bucket=0.69, p1_bucket=0.71,
        best_bid=0.77, best_ask=0.80,
    )
    assert ok["trigger"] is True and ok["sell_price"] == 0.76
    assert ok["reason"] == "take_profit_overpriced_triggered"

    # 2) P1 still bullish (0.76 > 0.77 - 0.03) -> HOLD
    bull = L.evaluate_overpriced_take_profit(
        entry_px=0.36, p_exec_bucket=0.68, p_seb_bucket=0.65, p1_bucket=0.76,
        best_bid=0.77, best_ask=0.80,
    )
    assert bull["trigger"] is False and bull["reason"] == "tp_model_still_bullish"

    # 3) Near-certain winner (bid=0.98 > 0.96) -> HOLD for $1.00 / 0.999 recycle without paying spread
    cert = L.evaluate_overpriced_take_profit(
        entry_px=0.50, p_exec_bucket=0.90, p_seb_bucket=0.90, p1_bucket=0.90,
        best_bid=0.98, best_ask=0.99,
    )
    assert cert["trigger"] is False and cert["reason"] == "tp_near_certain_hold"

    # 4) Net gain after 1-tick walk < 0.04 -> HOLD
    small = L.evaluate_overpriced_take_profit(
        entry_px=0.55, p_exec_bucket=0.50, p_seb_bucket=0.50, p1_bucket=0.50,
        best_bid=0.59, best_ask=0.62,  # sell_px=0.58 -> net_gain=+0.03 < 0.04
    )
    assert small["trigger"] is False and small["reason"] == "tp_gain_below_min"


def test_overpriced_swing_take_profit_unlocks_round2_new_bucket_and_caps_at_2(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    conn, p0_sha = _seed_store(tmp_path, mu_fut_c=20.0, sigma_fut_c=0.45, evidence_hour=11)
    cfg = {**strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS, "enabled": True, "live_ws_book": False, "enable_overpriced_tp": True}
    sent: list = []

    # Round 1 (11h): TAKER_1B buys "20°C" @ 0.36 (5.5 shares)
    rec1 = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T03:06:10Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": 5.5},
    )
    assert rec1["filled"] == 1 and len(sent) == 1
    sh_r1 = float(sent[0][1]["size"])
    assert sent[0][1]["side"] == "BUY" and sent[0][1]["token_id"] == "tok_ZUUU_2"

    # Same hour whale sweep (11:25 local, ev_hour still 11!): book bid on "20°C" spikes to 0.80
    # while P_exec/P1/P_seb on "20°C" are ~0.70-0.74 -> SELL_TP locks profit immediately @ 0.79!
    asks_sweep = {"<=18°C": 0.02, "19°C": 0.05, "20°C": 0.83, "21°C": 0.40, "22°C": 0.12, "23°C": 0.05, ">=24°C": 0.03}
    bids_sweep = {"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.80, "21°C": 0.37, "22°C": 0.09, "23°C": 0.03, ">=24°C": 0.01}
    _insert_ws_snapshot(
        conn, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T03:25:00Z", asks=asks_sweep, bids=bids_sweep,
    )
    rec_tp = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T03:25:05Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": sh_r1},
    )
    assert rec_tp["stop_loss"]["tp_triggered"] == 1
    assert rec_tp["stop_loss"]["tp_filled"] == 1
    assert len(sent) == 2
    assert sent[1][1]["side"] == "SELL" and sent[1][1]["price"] == 0.79
    # Still at ev_hour=11 -> Round 2 waits for next evidence_hour (no same-hour churn!)
    assert rec_tp["filled"] == 0
    assert rec_tp["skipped"].get("reentry_wait_next_evidence_hour", 0) == 1

    # Round 2 (12h, ev_hour=12): boundary layer warms to mu=21.0 -> "21°C" becomes Mode (P_exec ~ 0.70 vs ask=0.38)!
    # Station-day is UNLOCKED by Round-1 SELL_TP, "20°C" is blocked, and Round 2 buys "21°C"!
    _insert_p1_envelope(
        conn, checkpoint_id="p1_h12_shift", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T04:05:00Z", fresh_until_utc="2026-12-01T06:05:00Z",
        evidence_hour=12, mu_fut_c=21.0, sigma_fut_c=0.45, p0_root_sha=p0_sha,
    )
    asks_12 = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.25, "21°C": 0.38, "22°C": 0.16, "23°C": 0.05, ">=24°C": 0.03}
    bids_12 = {b: max(0.01, round(v - 0.03, 2)) for b, v in asks_12.items()}
    _insert_ws_snapshot(
        conn, seq=3, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T04:06:00Z", asks=asks_12, bids=bids_12,
    )
    rec_r2 = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T04:06:05Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": 5.0},
    )
    assert rec_r2["filled"] == 1 and len(sent) == 3
    sh_r2 = float(sent[2][1]["size"])
    assert sent[2][1]["side"] == "BUY" and sent[2][1]["token_id"] == "tok_ZUUU_3"  # "21°C"

    # Even if Round 2 also hits SELL_TP at 13h, station-day is capped at max_entries_per_station_day=2!
    _insert_p1_envelope(
        conn, checkpoint_id="p1_h13_shift2", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T05:05:00Z", fresh_until_utc="2026-12-01T07:05:00Z",
        evidence_hour=13, mu_fut_c=21.1, sigma_fut_c=0.45, p0_root_sha=p0_sha,
    )
    asks_13 = {"<=18°C": 0.01, "19°C": 0.02, "20°C": 0.10, "21°C": 0.85, "22°C": 0.20, "23°C": 0.05, ">=24°C": 0.03}
    bids_13 = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.08, "21°C": 0.82, "22°C": 0.17, "23°C": 0.03, ">=24°C": 0.01}
    _insert_ws_snapshot(
        conn, seq=4, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T05:06:00Z", asks=asks_13, bids=bids_13,
    )
    rec_tp2 = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T05:06:05Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": sh_r2},
    )
    assert rec_tp2["stop_loss"]["tp_filled"] == 1 and len(sent) == 4

    # 14h: 2 entries already filled -> MUST cap at 2 rounds (already_filled_station_day)!
    _insert_p1_envelope(
        conn, checkpoint_id="p1_h14_cap", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T06:05:00Z", fresh_until_utc="2026-12-01T08:05:00Z",
        evidence_hour=14, mu_fut_c=22.0, sigma_fut_c=0.45, p0_root_sha=p0_sha,
    )
    _insert_ws_snapshot(
        conn, seq=5, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T06:06:00Z", asks=asks_13, bids=bids_13,
    )
    rec_cap = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T06:06:05Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": 0.0},
    )
    assert rec_cap["filled"] == 0 and len(sent) == 4
    assert rec_cap["skipped"].get("already_filled_station_day", 0) == 1


def test_fok_kill_short_retry_and_scoped_fast_path(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    conn, _ = _seed_store(tmp_path, mu_fut_c=20.0, sigma_fut_c=0.45, evidence_hour=11)
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "unsent_retry_seconds": 180.0,
        "fok_retry_seconds": 5.0,
    }
    sent: list = []

    def fok_kill_transport(path, payload):
        sent.append((path, payload))
        return {"ok": False, "error": "order couldn't be fully filled. FOK orders are fully filled or killed."}

    # Scoped miss: only_scopes={("OTHR", "2026-12-01")} -> 0 evaluated, 0 sent
    rec_miss = L.execute_seb_edge_stop(
        conn, transport=fok_kill_transport, now_utc="2026-12-01T03:06:10Z",
        live_submit_authorized=True, settings=cfg, admission=lambda s, c: {"admitted": True},
        pause_flag_path=None, only_scopes={("OTHR", "2026-12-01")},
    )
    assert rec_miss["evaluated"] == 0 and sent == []

    # Scoped hit: FOK killed at 03:06:10Z
    L.execute_seb_edge_stop(
        conn, transport=fok_kill_transport, now_utc="2026-12-01T03:06:10Z",
        live_submit_authorized=True, settings=cfg, admission=lambda s, c: {"admitted": True},
        pause_flag_path=None, only_scopes={("ZUUU", "2026-12-01")},
    )
    assert len(sent) == 1

    # 2s later -> within 5s fok_retry_seconds -> skipped!
    rec_wait = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T03:06:12Z",
        live_submit_authorized=True, settings=cfg, admission=lambda s, c: {"admitted": True},
        pause_flag_path=None, only_scopes={("ZUUU", "2026-12-01")},
    )
    assert rec_wait["skipped"].get("fok_retry_cooldown", 0) == 1 and len(sent) == 1

    # 7s later -> retries and fills!
    rec_ok = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T03:06:17Z",
        live_submit_authorized=True, settings=cfg, admission=lambda s, c: {"admitted": True},
        pause_flag_path=None, only_scopes={("ZUUU", "2026-12-01")},
    )
    assert rec_ok["filled"] == 1 and len(sent) == 2


def test_active_window_tags_for_scope_covers_all_49_stations_10_to_17h_and_18h_stop() -> None:
    from datetime import datetime, timezone
    from bayes_basket_target import lane_common as LC

    cfg_obs = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "entry_local_hours_a": [8, 9, 10, 11, 12, 13, 14, 15],
        "entry_local_hours_b": [12, 13, 14, 15, 16, 17, 18],
    }
    cfg_seb = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "entry_local_hours": [9, 10, 11, 12, 13, 14, 15, 16, 17, 18],
        "stop_local_hours": [10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21],
    }

    # Off-hours: KLGA at 05:40 EST (10:40Z) and ZGGG at 19:40 CST (11:40Z, no open pos) -> []
    dt_1040z = datetime(2026, 12, 6, 10, 40, tzinfo=timezone.utc)
    dt_1140z = datetime(2026, 12, 6, 11, 40, tzinfo=timezone.utc)
    assert LC.active_window_tags_for_scope(
        station_id="KLGA", event_date="2026-12-06", tz_name="America/New_York", unit="F",
        now_utc_dt=dt_1040z, cfg_obs=cfg_obs, cfg_seb=cfg_seb,
    ) == []
    # ZGGG at 18:40 CST is now inside OBS_B (12-18h) & SEB (9-18h) outer windows -> ["B", "RB"]
    assert LC.active_window_tags_for_scope(
        station_id="ZGGG", event_date="2026-12-06", tz_name="Asia/Shanghai", unit="C",
        now_utc_dt=dt_1040z, cfg_obs=cfg_obs, cfg_seb=cfg_seb, has_open_seb_position=False,
    ) == ["B", "RB"]
    assert LC.active_window_tags_for_scope(
        station_id="ZGGG", event_date="2026-12-06", tz_name="Asia/Shanghai", unit="C",
        now_utc_dt=dt_1140z, cfg_obs=cfg_obs, cfg_seb=cfg_seb, has_open_seb_position=False,
    ) == []
    # ZGGG at 19:40 CST WITH open Route B position or resting Maker -> ["STOP"]
    assert LC.active_window_tags_for_scope(
        station_id="ZGGG", event_date="2026-12-06", tz_name="Asia/Shanghai", unit="C",
        now_utc_dt=dt_1140z, cfg_obs=cfg_obs, cfg_seb=cfg_seb, has_open_seb_position=True,
    ) == ["STOP"]

    # US F station at 10:30 EST (15:30Z): now included in SEB-BSMxP1 v2 (10-17h) -> ["RB"]
    dt_1530z = datetime(2026, 12, 6, 15, 30, tzinfo=timezone.utc)
    assert LC.active_window_tags_for_scope(
        station_id="KLGA", event_date="2026-12-06", tz_name="America/New_York", unit="F",
        now_utc_dt=dt_1530z, cfg_obs=cfg_obs, cfg_seb=cfg_seb,
    ) == ["RB"]

    # Non-US C station at 10:40 GMT (EGLC at 10:40Z): ["A", "RB"]
    assert LC.active_window_tags_for_scope(
        station_id="EGLC", event_date="2026-12-06", tz_name="Europe/London", unit="C",
        now_utc_dt=dt_1040z, cfg_obs=cfg_obs, cfg_seb=cfg_seb,
    ) == ["A", "RB"]

    # 16:30 local (EGLC at 16:30Z): Sub-lane C retired -> ["B", "RB"]
    dt_1630_lon = datetime(2026, 12, 6, 16, 30, tzinfo=timezone.utc)
    assert LC.active_window_tags_for_scope(
        station_id="EGLC", event_date="2026-12-06", tz_name="Europe/London", unit="C",
        now_utc_dt=dt_1630_lon, cfg_obs=cfg_obs, cfg_seb=cfg_seb, has_open_seb_position=False,
    ) == ["B", "RB"]
    assert LC.active_window_tags_for_scope(
        station_id="EGLC", event_date="2026-12-06", tz_name="Europe/London", unit="C",
        now_utc_dt=dt_1630_lon,
        cfg_obs={**cfg_obs, "enable_sub_lane_c": True, "entry_local_hours_c": [14, 15, 16, 17]},
        cfg_seb=cfg_seb,
        has_open_seb_position=False,
    ) == ["B", "C", "RB"]


def test_maker_1b_rejects_best_bid_above_cap_and_subcent_walk_snaps_to_whole_cent() -> None:
    # 1) Regression for KHOU 0.901/0.995 & KSFO 0.850/0.940: best_bid > max_maker_bid (0.62)
    #    must NOT post a dead 0.620 bid 28c below the best bid!
    p1 = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.98, "21°C": 0.02, "22°C": 0.0, "23°C": 0.0, ">=24°C": 0.0}
    belief = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1, p_seb=p1,
        mu_fut_c=20.0, tau=0.85, hard_excluded_buckets=["<=18°C", "19°C"],
    )
    assert belief is not None
    asks_hi = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.995, "21°C": 0.05, "22°C": 0.02, "23°C": 0.01, ">=24°C": 0.01}
    bids_hi = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.901, "21°C": 0.01, "22°C": 0.01, "23°C": 0.01, ">=24°C": 0.01}
    rows_hi = _book_rows(ORDERED_C, asks_hi, bids_hi)
    sel = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=belief, book_buckets=rows_hi,
        hard_excluded_buckets=["<=18°C", "19°C"], local_hour=15,
    )
    assert sel["selected"] is None
    mk = L.size_dominant_maker_quote(rows_hi[2], 2.0, p_exec_val=0.98, tick_size=0.01)
    assert mk["limit_price"] is None and str(mk["refusal"]).startswith("maker_bid_above_cap:")

    # 2) Regression for KSEA 44-45F (best_ask=0.399, tick=0.001, 65 shares depth):
    #    walk_ticks=1 must snap to whole-cent 0.40 (not 0.409!) so 5.0 shares ($2.00) is cent-legal!
    subcent_row = {
        "bucket": "44-45°F",
        "best_ask": 0.399,
        "bid_price": 0.221,
        "ask_available": True,
        "bid_available": True,
        "ask_levels": [{"price": 0.399, "shares": 65.0}],
        "bid_levels": [{"price": 0.221, "shares": 40.0}],
        "price_tick_size": 0.001,
        "min_order_size": 5.0,
    }
    sized = L.small_stake_taker_take(
        subcent_row, 2.0, tick_size=0.001, min_shares=5.0, walk_ticks=1,
        min_ask_depth_usdc=1.50, max_leg_notional_usdc=3.20, max_price_cap=0.50,
    )
    assert sized["refusal"] is None
    assert sized["limit_price"] == 0.40
    assert sized["shares"] == 5.0
    assert sized["cost_usdc"] == 2.00


def test_classify_seb_bsm_regime_integer_metar_jitter_and_net_surge_guard() -> None:
    # 1) 1°C integer-METAR midday 1-degree jitter (tau=0.58, cool=1.0°C, neutral forcing)
    #    must NOT prematurely lock into LOCK_CAP!
    assert L.classify_seb_bsm_regime(
        tau=0.58, cooling_from_peak_c=1.0, rad_forcing_c=0.05, wind_forcing_c=0.0, is_integer_metar=True
    ) == L.REGIME_STEADY
    # Late afternoon tau=0.76 with cool=1.0°C OR deep 2°C drop at midday DOES lock into LOCK_CAP
    assert L.classify_seb_bsm_regime(
        tau=0.76, cooling_from_peak_c=1.0, is_integer_metar=True
    ) == L.REGIME_LOCK_CAP
    assert L.classify_seb_bsm_regime(
        tau=0.58, cooling_from_peak_c=2.0, is_integer_metar=True
    ) == L.REGIME_LOCK_CAP

    # 2) Strong net radiative/Foehn surge (rad=+0.42, ua=-0.21 -> net=+0.21 >= +0.18)
    #    must NOT be overridden into LOCK_CAP by a marginal single-channel negative operator!
    assert L.classify_seb_bsm_regime(
        tau=0.55, cooling_from_peak_c=0.0, rad_forcing_c=0.42, upper_air_forcing_c=-0.21, is_integer_metar=True
    ) == L.REGIME_SURGE_SWING


def test_regime_required_edge_separates_surge_swing_from_lock_cap() -> None:
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "edge_catalyst": 0.085,
        "edge_surge": 0.115,
        "edge_steady": 0.135,
        "edge_late_lock": 0.070,
    }
    assert L.regime_required_edge(seb_regime=L.REGIME_LOCK_CAP, local_hour=15, tau=0.80, cfg=cfg) == pytest.approx(0.070)
    assert L.regime_required_edge(seb_regime=L.REGIME_LOCK_CAP, local_hour=13, tau=0.60, cfg=cfg) == pytest.approx(0.085)
    assert L.regime_required_edge(seb_regime=L.REGIME_SURGE_SWING, local_hour=11, tau=0.40, cfg=cfg) == pytest.approx(0.115)
    assert L.regime_required_edge(seb_regime=L.REGIME_STEADY, local_hour=11, tau=0.40, cfg=cfg) == pytest.approx(0.135)
    # Backward compatibility when legacy cfg omits edge_surge -> falls back to edge_catalyst
    legacy_cfg = {"edge_catalyst": 0.085, "edge_steady": 0.135, "edge_late_lock": 0.070}
    assert L.regime_required_edge(seb_regime=L.REGIME_SURGE_SWING, local_hour=11, tau=0.40, cfg=legacy_cfg) == pytest.approx(0.085)


def test_disagree_penalty_k_reduces_haircut_and_propagates_via_normalize() -> None:
    p1 = {"<=18°C": 0.01, "19°C": 0.05, "20°C": 0.36, "21°C": 0.42, "22°C": 0.12, "23°C": 0.03, ">=24°C": 0.01}
    p_seb = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.56, "21°C": 0.28, "22°C": 0.08, "23°C": 0.02, ">=24°C": 0.01}
    b_strong = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1, p_seb=p_seb,
        mu_fut_c=20.1, tau=0.50, disagree_penalty_k=0.35,
    )
    b_std = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1, p_seb=p_seb,
        mu_fut_c=20.1, tau=0.50, disagree_penalty_k=0.25,
    )
    assert b_strong is not None and b_std is not None
    # P1-anchored Option-1 discount: on "20°C" (P1=0.36, |0.36 - 0.56| = 0.20) -> 0.36 - 0.25*0.20 = 0.310 vs 0.36 - 0.35*0.20 = 0.290
    assert b_std["p_exec"]["20°C"] == pytest.approx(0.310, abs=1e-6)
    assert b_strong["p_exec"]["20°C"] == pytest.approx(0.290, abs=1e-6)
    # On "21°C" (P1=0.42, |0.42 - 0.28| = 0.14) -> 0.42 - 0.25*0.14 = 0.385 vs 0.42 - 0.35*0.14 = 0.371
    assert b_std["p_exec"]["21°C"] == pytest.approx(0.385, abs=1e-6)
    assert b_strong["p_exec"]["21°C"] == pytest.approx(0.371, abs=1e-6)

    # _normalize_inputs_belief re-evaluates belief when cfg specifies different disagree_penalty_k
    inputs = {
        "ordered_buckets": ORDERED_C,
        "geometry": GEOM_C,
        "p1": p1,
        "p_seb": p_seb,
        "mu_fut_c": 20.1,
        "tau": 0.50,
        "belief": b_strong,
    }
    norm = L._normalize_inputs_belief(inputs, cfg={"disagree_penalty_k": 0.25})
    assert norm is not None
    assert norm["disagree_penalty_k"] == pytest.approx(0.25)
    assert norm["p_exec"]["21°C"] == pytest.approx(b_std["p_exec"]["21°C"], abs=1e-6)


def test_fix1_early_forcing_cap_blocks_klga_and_preserves_snow_and_frontal_inversion_exemptions() -> None:
    # P5 v14 alignment: outer forcing_cap magic thresholds pruned (-11 constants).
    # 1) Early morning KLGA or fog with p_peak_locked < 0.65 -> STEADY (no premature lock).
    assert L.classify_seb_bsm_regime(
        tau=0.095, cooling_from_peak_c=2.0, rad_forcing_c=0.0,
        wind_forcing_c=-0.231, upper_air_forcing_c=-0.165,
        is_integer_metar=False, p_peak_locked=0.35,
    ) == L.REGIME_STEADY
    assert L.classify_seb_bsm_regime(
        tau=0.35, cooling_from_peak_c=0.0, rad_forcing_c=-0.50,
        is_integer_metar=True, p_peak_locked=0.45,
    ) == L.REGIME_STEADY

    # 2) Directional SURGE_SWING:
    #    - Warm surge (net_f >= +0.15) discounts ONLY upward uncapped targets (> b0 & >= P0_base),
    #      NEVER un-cooled floor b0 cap bets or cold-shifted (< P0_base) bets!
    assert L.classify_seb_bsm_regime(
        tau=0.45, rad_forcing_c=0.35, p_peak_locked=0.20,
        is_floor_bucket=False, is_upward_vs_p0=True,
    ) == L.REGIME_SURGE_SWING
    assert L.classify_seb_bsm_regime(
        tau=0.45, rad_forcing_c=0.35, p_peak_locked=0.20,
        is_floor_bucket=True, is_upward_vs_p0=True,
    ) == L.REGIME_STEADY
    assert L.classify_seb_bsm_regime(
        tau=0.45, rad_forcing_c=0.35, p_peak_locked=0.20,
        is_floor_bucket=False, is_upward_vs_p0=False,
    ) == L.REGIME_STEADY

    #    - Symmetric cold-cap surge (net_f <= -0.15) discounts floor b0, NOT > b0!
    assert L.classify_seb_bsm_regime(
        tau=0.45, rad_forcing_c=-0.35, p_peak_locked=0.40,
        is_floor_bucket=True,
    ) == L.REGIME_SURGE_SWING
    assert L.classify_seb_bsm_regime(
        tau=0.45, rad_forcing_c=-0.35, p_peak_locked=0.40,
        is_floor_bucket=False,
    ) == L.REGIME_STEADY

    # 3) LOCK_CAP requires CAND-1 p_peak_locked >= 0.72 AND floor bucket b0 (never > b0!);
    #    shallow lock [0.65, 0.72) demotes cleanly to STEADY.
    assert L.classify_seb_bsm_regime(
        tau=0.60, p_peak_locked=0.70, is_floor_bucket=True,
    ) == L.REGIME_STEADY
    assert L.classify_seb_bsm_regime(
        tau=0.60, p_peak_locked=0.72, is_floor_bucket=True,
    ) == L.REGIME_LOCK_CAP
    assert L.classify_seb_bsm_regime(
        tau=0.60, p_peak_locked=0.72, is_floor_bucket=False,
    ) == L.REGIME_STEADY


def test_fix3_asos_non_integer_cool_lock_tightened() -> None:
    # Midday cloud-shadow 0.45°C dip at tau=0.55 on US ASOS (non-integer) must NOT lock!
    assert L.classify_seb_bsm_regime(
        tau=0.55, cooling_from_peak_c=0.45, is_integer_metar=False,
    ) == L.REGIME_STEADY
    # Deep cooling >= 0.85°C at tau=0.55 -> LOCK_CAP
    assert L.classify_seb_bsm_regime(
        tau=0.55, cooling_from_peak_c=0.85, is_integer_metar=False,
    ) == L.REGIME_LOCK_CAP
    # Late afternoon cooling >= 0.40°C at tau=0.72 -> LOCK_CAP
    assert L.classify_seb_bsm_regime(
        tau=0.72, cooling_from_peak_c=0.40, is_integer_metar=False,
    ) == L.REGIME_LOCK_CAP


def test_fix4_gate_shock_accelerates_regime_flip_on_breakup() -> None:
    from bayes_basket_target.seb_bsm.gates_regimes import ALL_REGIME_KEYS, bayesian_update_regime_weights
    from bayes_basket_target.seb_bsm.schemas import (
        GateStatus, HourlyForecast, ObservationFrame, SEBFluxState, TerrainArchetype,
    )
    from bayes_basket_target.seb_bsm.terrain_profiles import build_preset_profile

    terrain = build_preset_profile("ZUUU", TerrainArchetype.BASIN_VALLEY)
    fc = HourlyForecast(12.0, 35.0, 15.0, 420.0, 20.0, 65.0, 9.0, 0.0)
    obs = [
        ObservationFrame(local_hour=11.0, temp_obs_c=14.0, dewpoint_obs_c=11.0, rh_obs_pct=82.0, vis_m=2000.0, low_cloud_pct=85.0),
        ObservationFrame(local_hour=12.0, temp_obs_c=15.5, dewpoint_obs_c=10.0, rh_obs_pct=70.0, vis_m=8000.0, low_cloud_pct=20.0),
    ]
    seb = SEBFluxState(0.0, 0.35, 0.0, 0.0, 0.10, 0.5, 0.0, 0.0, 0.45)
    gates = GateStatus(gate2_cloud_breakup=True, gate2_triggered_at=12.0)
    prev = {k: 0.005 for k in ALL_REGIME_KEYS}
    prev["R1_COLD_POOL_LOCK"] = 0.85
    w_norm = bayesian_update_regime_weights(prev, terrain, fc, obs, seb, gates, gate_shock=False)
    w_shock = bayesian_update_regime_weights(prev, terrain, fc, obs, seb, gates, gate_shock=True)
    # On gate_shock=True (damping 0.80 vs 0.35), R4 rises much faster and R1 drops much faster
    assert w_shock["R4_CLEAN_BREAKUP_SURGE"] > w_norm["R4_CLEAN_BREAKUP_SURGE"] * 2.0
    assert w_shock["R1_COLD_POOL_LOCK"] < w_norm["R1_COLD_POOL_LOCK"] - 0.15


def test_fractional_sell_shares_full_exit_and_spread_capped_stop(tmp_path, monkeypatch) -> None:
    from bayes_basket_target.lane_common import _sendable_sell_shares, _sendable_shares

    # BUY prefers whole shares (5.0 @ 0.35 = $1.75), while SELL liquidates 2-decimal 6.39 shares in full!
    assert _sendable_shares(0.35, 2.0 / 0.35) == 5.0
    assert _sendable_sell_shares(0.08, 6.39) == pytest.approx(6.39)
    assert _sendable_sell_shares(0.27, 6.21) == pytest.approx(6.21)

    # Spread-capped stop-loss: dead ask 0.85 on bid 0.10 previously inflated mid to 0.475;
    # with max_stop_spread=0.05, eff_ask=0.15 -> eff_mid=0.125!
    st_wide_old = L.evaluate_stop_loss_mid(
        is_dead_bucket=False, entry_px=0.29, p_seb_bucket=0.18, p1_bucket=0.22,
        best_bid=0.10, best_ask=0.85, max_stop_spread=1.0,
    )
    st_wide_new = L.evaluate_stop_loss_mid(
        is_dead_bucket=False, entry_px=0.29, p_seb_bucket=0.18, p1_bucket=0.22,
        best_bid=0.10, best_ask=0.85, max_stop_spread=0.05,
    )
    assert st_wide_old["trigger"] is True and st_wide_old["mid"] == pytest.approx(0.475)
    assert st_wide_new["trigger"] is False and st_wide_new["mid"] == pytest.approx(0.125)
    st_wide_trig = L.evaluate_stop_loss_mid(
        is_dead_bucket=False, entry_px=0.29, p_seb_bucket=0.10, p1_bucket=0.12,
        best_bid=0.10, best_ask=0.85, max_stop_spread=0.05,
    )
    assert st_wide_trig["trigger"] is True and st_wide_trig["mid"] == pytest.approx(0.125)

    # End-to-end fractional stop-loss sells all 6.39 shares (zero 0.39 dust left behind),
    # and any legacy < 5.0 dust row is treated as closed by _open_own_positions!
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    asks_sl = {"<=18°C": 0.02, "19°C": 0.05, "20°C": 0.80, "21°C": 0.62, "22°C": 0.12, "23°C": 0.04, ">=24°C": 0.02}
    bids_sl = {"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.09, "21°C": 0.58, "22°C": 0.09, "23°C": 0.02, ">=24°C": 0.01}
    conn, _ = _seed_store(
        tmp_path / "frac_sl", mu_fut_c=21.2, sigma_fut_c=0.45, tau=0.70, evidence_hour=13,
        decision_at_utc="2026-12-01T05:05:00Z", fresh_until_utc="2026-12-01T07:05:00Z",
        book_observed_at="2026-12-01T05:06:00Z", asks=asks_sl, bids=bids_sl,
    )
    L.ensure_lane_schema(conn)
    conn.execute(
        "INSERT INTO auto_trade_decisions(decision_id,cycle_id,plan_id,station_id,event_date,"
        "settlement_timezone,strategy_lane,decided_state,will_order,reason_codes_json,"
        "details_json,decision_sha256,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "seb_edge_stop_decision_ZUUU_2026-12-01", "c_frac", "p_frac", "ZUUU", "2026-12-01",
            "Asia/Shanghai", "basket", "prepared", 0, "[]", "{}", "c" * 64, "2026-12-01T02:05:00Z",
        ),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,"
        "token_id,side,order_action,limit_price,requested_size,requested_notional_usdc,state,"
        "live_submit_authorized,idempotency_key,intent_json,intent_sha256,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "sebedge_frac_20c", "seb_edge_stop_decision_ZUUU_2026-12-01", "c_frac", "20°C",
            "tok_ZUUU_2", "YES", "BUY", 0.29, 6.39, 1.85, "filled", 1, "sebedge_frac_20c",
            json.dumps({"lane": L.LANE}), "d" * 64, "2026-12-01T03:06:00Z",
        ),
    )
    conn.execute(
        "INSERT INTO basket_target_order_intents(order_intent_id,decision_id,cycle_id,bucket,"
        "token_id,side,order_action,limit_price,requested_size,requested_notional_usdc,state,"
        "live_submit_authorized,idempotency_key,intent_json,intent_sha256,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "sebedge_dust_19c", "seb_edge_stop_decision_ZUUU_2026-12-01", "c_frac", "19°C",
            "tok_ZUUU_1", "YES", "BUY", 0.25, 0.39, 0.10, "filled", 1, "sebedge_dust_19c",
            json.dumps({"lane": L.LANE}), "e" * 64, "2026-12-01T02:06:00Z",
        ),
    )
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, settlement_timezone, price, shares, cost_usdc, sent, filled_shares, order_intent_id)"
        " VALUES('buy_frac_1', ?, 'BUY', 'ZUUU', '2026-12-01', '20°C', 'YES', '2026-12-01T03:06:00Z', 11, ?, 'Asia/Shanghai', 0.29, 6.39, 1.85, 1, 6.39, 'sebedge_frac_20c')",
        (L.LANE, L.RULE_VERSION),
    )
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, settlement_timezone, price, shares, cost_usdc, sent, filled_shares, order_intent_id)"
        " VALUES('buy_dust_1', ?, 'BUY', 'ZUUU', '2026-12-01', '19°C', 'YES', '2026-12-01T02:06:00Z', 10, ?, 'Asia/Shanghai', 0.25, 0.39, 0.10, 1, 0.39, 'sebedge_dust_19c')",
        (L.LANE, L.RULE_VERSION),
    )
    open_before = L._open_own_positions(conn, now_utc="2026-12-01T05:06:10Z", lookback_days=1)
    assert [p["bucket"] for p in open_before] == ["20°C"]
    sent_sl: list = []
    rec_sl = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent_sl, fill=True), now_utc="2026-12-01T05:06:10Z",
        live_submit_authorized=True,
        settings={**strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS, "enabled": True, "live_ws_book": False, "enable_2b_cover": False, "stop_policy": "p1_mid"},
        admission=lambda st, c: {"admitted": False, "reason": "entry_off"},
        pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": 6.39},
    )
    assert rec_sl["stop_loss"]["filled"] == 1
    assert float(sent_sl[0][1]["size"]) == pytest.approx(6.39)
    assert L._open_own_positions(conn, now_utc="2026-12-01T05:06:20Z", lookback_days=1) == []


def test_subint_quantization_and_canonical_observation_freshness_refusal() -> None:
    from bayes_basket_target.lane_common import canonical_observation_freshness_refusal

    # 1) Sub-integer convolution widens sharp late-afternoon sigma_fut=0.15°C via sqrt(sigma^2 + 1/12) >= 0.326°C
    pure = L.compute_pure_seb_probabilities(geometry=GEOM_C, mu_fut_c=20.42, sigma_fut_c=0.15, nu=8.0)
    sub = L.compute_subint_seb_probabilities(
        geometry=GEOM_C, mu_fut_c=20.42, sigma_fut_c=0.15, nu=8.0, tau=0.45, rad_forcing_c=0.25,
    )
    assert pure is not None and sub is not None
    # Near upper boundary 20.5°C with positive forcing, sub-integer quantization + pre-peak bias shifts more mass into 21°C
    assert sub[1]["21°C"] > pure[1]["21°C"] + 0.10

    # 2) Canonical freshness guard blocks stale envelope on AWC new report & handles US ASOS asos_1min cleanly
    arch = sqlite3.connect(":memory:")
    arch.execute(
        "CREATE TABLE reported_trajectory_canonical_station_day_bounds ("
        " station_id TEXT, event_date TEXT, max_observation_id TEXT, updated_at TEXT, selected_source_lane TEXT)"
    )
    arch.execute(
        "CREATE TABLE reported_trajectory_station_day_bounds ("
        " source_lane TEXT, station_id TEXT, event_date TEXT, max_observation_id TEXT, updated_at TEXT)"
    )
    arch.execute(
        "CREATE TABLE reported_trajectory_observations ("
        " source_lane TEXT, station_id TEXT, valid_at TEXT, canonical_committed_at TEXT)"
    )
    arch.execute(
        "INSERT INTO reported_trajectory_canonical_station_day_bounds VALUES('ZSQD','2026-12-09','obs_10','2026-12-09T02:06:00Z','awc')"
    )
    arch.execute(
        "INSERT INTO reported_trajectory_observations VALUES('awc','ZSQD','2026-12-09T03:00:00Z','2026-12-09T03:06:58Z')"
    )
    # Envelope minted at 03:03:30Z before 03:06:58Z commit -> blocked as behind canonical observation!
    assert canonical_observation_freshness_refusal(
        arch, station_id="ZSQD", event_date="2026-12-09",
        envelope_observation_id="obs_10", envelope_decision_at_utc="2026-12-09T03:03:30Z",
        now_utc="2026-12-09T03:07:05Z", max_observation_age_seconds=3420.0,
    ) == "envelope_behind_canonical_observation"
    # Envelope minted at 03:07:10Z after 03:06:58Z commit -> clean!
    assert canonical_observation_freshness_refusal(
        arch, station_id="ZSQD", event_date="2026-12-09",
        envelope_observation_id="obs_10", envelope_decision_at_utc="2026-12-09T03:07:10Z",
        now_utc="2026-12-09T03:07:15Z", max_observation_age_seconds=3420.0,
    ) is None
    # US ASOS station (selected_source_lane='asos_1min', awc max_observation_id='awc_14') -> NOT falsely blocked!
    arch.execute(
        "INSERT INTO reported_trajectory_canonical_station_day_bounds VALUES('KATL','2026-12-09','iem_99','2026-12-09T19:15:00Z','asos_1min')"
    )
    arch.execute(
        "INSERT INTO reported_trajectory_station_day_bounds VALUES('awc','KATL','2026-12-09','awc_14','2026-12-09T18:56:00Z')"
    )
    arch.execute(
        "INSERT INTO reported_trajectory_observations VALUES('awc','KATL','2026-12-09T18:53:00Z','2026-12-09T18:56:00Z')"
    )
    assert canonical_observation_freshness_refusal(
        arch, station_id="KATL", event_date="2026-12-09",
        envelope_observation_id="awc_14", envelope_decision_at_utc="2026-12-09T19:00:00Z",
        now_utc="2026-12-09T19:16:00Z", max_observation_age_seconds=3420.0,
    ) is None


def test_classify_seb_bsm_regime_deduplicates_shallow_inv_forcing_in_net_f() -> None:
    # rad_f = +0.10 (includes -0.25 shallow_inv), wind_f = +0.05, ua_f = -0.10 (includes -0.25 shallow_inv):
    # Naive sum = +0.05 (< 0.30 -> misses SURGE_SWING); true deduplicated net_f = +0.05 - (-0.25) = +0.30 -> SURGE_SWING!
    assert L.classify_seb_bsm_regime(
        tau=0.45, cooling_from_peak_c=0.0,
        rad_forcing_c=0.10, wind_forcing_c=0.05, upper_air_forcing_c=-0.10,
        shallow_inv_forcing_c=0.0, is_integer_metar=True,
    ) == L.REGIME_STEADY
    assert L.classify_seb_bsm_regime(
        tau=0.45, cooling_from_peak_c=0.0,
        rad_forcing_c=0.10, wind_forcing_c=0.05, upper_air_forcing_c=-0.10,
        shallow_inv_forcing_c=-0.25, is_integer_metar=True,
    ) == L.REGIME_SURGE_SWING

    # Conversely, when wind_f=-0.20 triggers raw_forcing_cap check `net_f < 0.15`,
    # strong positive surface+UA forcing (+0.20 net_f once -0.22 duplicate inversion removed) prevents false LOCK_CAP!
    assert L.classify_seb_bsm_regime(
        tau=0.62, cooling_from_peak_c=0.0,
        rad_forcing_c=0.08, wind_forcing_c=-0.20, upper_air_forcing_c=0.10,
        shallow_inv_forcing_c=-0.22, is_integer_metar=True,
    ) != L.REGIME_LOCK_CAP


def test_s2c4_us_f_afternoon_max_ask_086_and_notional_floor(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    # Default FINAL_ALL3 config uses uniform max_ask=0.76 across all 49 stations (no US °F 0.86 special-case)
    cfg_live = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "stake_usdc": 2.0,
        "live_ws_book": False,
    }
    assert L.effective_1b_caps(cfg=cfg_live, settlement_unit="F", local_hour=13, stake_usdc=2.0) == pytest.approx((0.76, 3.85))
    cfg = {
        **cfg_live,
        "f_afternoon_max_ask": 0.86,
        "f_afternoon_start_hour": 13,
        "f_afternoon_max_leg_notional_usdc": 4.50,
    }
    # 1) Direct helper check across C vs F and <13h vs >=13h at stake=2.0 and stake=5.0
    assert L.effective_1b_caps(cfg=cfg, settlement_unit="C", local_hour=14, stake_usdc=2.0) == pytest.approx((0.76, 3.85))
    assert L.effective_1b_caps(cfg=cfg, settlement_unit="F", local_hour=12, stake_usdc=2.0) == pytest.approx((0.76, 3.85))
    assert L.effective_1b_caps(cfg=cfg, settlement_unit="F", local_hour=13, stake_usdc=2.0) == pytest.approx((0.86, 4.50))
    assert L.effective_1b_caps(cfg=cfg, settlement_unit="F", local_hour=13, stake_usdc=5.0) == pytest.approx((0.86, 6.50))

    # 2) Selector & end-to-end execution check: high-conviction LOCK_CAP mode @ ask=0.79 (walk to 0.80 -> 5*0.80=4.00 USDC)
    #    - Blocked on non-US 'C' station at 14h (0.79 > 0.76)
    #    - Blocked on US 'F' station at 12h (0.79 > 0.76)
    #    - Filled on US 'F' station at 13h/14h (0.79 <= 0.86, cost 4.00 <= 4.50 notional floor!)
    p1_hi = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.940, "21°C": 0.050, "22°C": 0.006, "23°C": 0.002, ">=24°C": 0.002}
    ps_hi = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.935, "21°C": 0.055, "22°C": 0.006, "23°C": 0.002, ">=24°C": 0.002}
    belief_hi = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1_hi, p_seb=ps_hi,
        mu_fut_c=20.0, tau=0.82, cooling_from_peak_c=1.2, p_peak_locked=0.90,
        hard_excluded_buckets=["<=18°C", "19°C"],
    )
    assert belief_hi is not None and belief_hi["seb_regime"] == L.REGIME_LOCK_CAP
    asks_79 = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.79, "21°C": 0.06, "22°C": 0.02, "23°C": 0.01, ">=24°C": 0.01}
    bids_79 = {b: max(0.01, round(v - 0.02, 2)) for b, v in asks_79.items()}
    book_79 = _book_rows(ORDERED_C, asks_79, bids_79, depths={"20°C": 20.0})

    assert L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=belief_hi, book_buckets=book_79,
        local_hour=14, settlement_unit="C", cfg=cfg,
    )["selected"] is None
    assert L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=belief_hi, book_buckets=book_79,
        local_hour=12, settlement_unit="F", cfg=cfg,
    )["selected"] is None
    sel_f13 = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=belief_hi, book_buckets=book_79,
        local_hour=13, settlement_unit="F", cfg=cfg,
    )["selected"]
    assert sel_f13 is not None and sel_f13["bucket"] == "20°C"

    # 3) Also verify non-US 'C' station @ ask=0.74 (walk to 0.75 -> 5*0.75=3.75 USDC <= 3.85) fills at stake=2.0!
    conn_c, _ = _seed_store(
        tmp_path, mu_fut_c=20.0, sigma_fut_c=0.14, evidence_hour=14, tau=0.82,
        cooling_from_peak_c=1.2, p1_probabilities=p1_hi, asks={**asks_79, "20°C": 0.74},
        bids={**bids_79, "20°C": 0.72}, depths={"20°C": 20.0},
        hard_excluded="<=18°C,19°C", excluded_indices=[0, 1],
        decision_at_utc="2026-12-01T06:04:00Z", fresh_until_utc="2026-12-01T08:04:00Z",
        book_observed_at="2026-12-01T06:05:00Z",
    )
    sent_c: list = []
    rec_c = L.execute_seb_edge_stop(
        conn_c, transport=_fill_transport(sent_c), now_utc="2026-12-01T06:05:10Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=None,
    )
    assert rec_c["filled"] == 1 and sent_c[0][1]["price"] == pytest.approx(0.74)

    # 4) Flip registry settlement_unit to 'F' and ask=0.79 at 14h (with sub-integer 1C rounding off, as on 2F US buckets)
    #    -> blocked on 'C' (0.79 > 0.76), filled on 'F' at 0.80 (5*0.80=4.00 USDC <= 4.50)!
    from bayes_basket_target import obs_vs_fc_shift_lane as OBS_L
    OBS_L._STATION_UNIT_MEMO.clear()
    conn_f, _ = _seed_store(
        tmp_path / "us_f", mu_fut_c=20.0, sigma_fut_c=0.14, evidence_hour=14, tau=0.82,
        cooling_from_peak_c=1.2, p1_probabilities=p1_hi, asks=asks_79, bids=bids_79, depths={"20°C": 20.0},
        hard_excluded="<=18°C,19°C", excluded_indices=[0, 1],
        decision_at_utc="2026-12-01T06:04:00Z", fresh_until_utc="2026-12-01T08:04:00Z",
        book_observed_at="2026-12-01T06:05:00Z",
    )
    cfg_us = {**cfg, "enable_subint_quantization": False}
    sent_c79: list = []
    rec_c79 = L.execute_seb_edge_stop(
        conn_f, transport=_fill_transport(sent_c79), now_utc="2026-12-01T06:05:10Z",
        live_submit_authorized=True, settings=cfg_us,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=None,
    )
    assert rec_c79["filled"] == 0 and sent_c79 == []

    conn_f.execute("UPDATE basket_target_market_registry SET settlement_unit='F'")
    OBS_L._STATION_UNIT_MEMO.clear()
    sent_f: list = []
    rec_f = L.execute_seb_edge_stop(
        conn_f, transport=_fill_transport(sent_f), now_utc="2026-12-01T06:05:12Z",
        live_submit_authorized=True, settings=cfg_us,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=None,
    )
    assert rec_f["filled"] == 1 and sent_f[0][1]["price"] == pytest.approx(0.79)


def test_seb_same_bucket_resonance_kelly_sizing_and_stop_isolation(tmp_path, monkeypatch) -> None:
    """Verify seb_edge_stop Option 3:
    1) same_bucket_resonance blocks conflicting buckets held by obs_vs_fc_shift,
       while allowing resonance on the exact same bucket;
    2) 1/4 Kelly (bankroll=100U, cap=6U) scales stake proportionally and respects 6U hard cap;
    3) SELL_STOP only exits seb_edge_stop's own shares and NEVER sells Sub-lane A's shares.
    """
    from bayes_basket_target import obs_vs_fc_shift_lane as OBS_L

    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "stake_usdc": 6.0,
        "dedup_mode": "same_bucket_resonance",
        "kelly_sizing_enabled": True,
        "kelly_bankroll_usdc": 100.0,
        "kelly_fraction": 0.25,
        "kelly_min_stake_usdc": 2.5,
        "kelly_max_leg_notional_usdc": 6.0,
        "max_observation_age_seconds": None,
        "enable_2b_cover": False,
        "enable_maker_wide": False,
    }
    p1_hi = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.79, "21°C": 0.12, "22°C": 0.02, "23°C": 0.01, ">=24°C": 0.01}
    asks = {"<=18°C": 0.01, "19°C": 0.05, "20°C": 0.30, "21°C": 0.20, "22°C": 0.05, "23°C": 0.02, ">=24°C": 0.01}
    bids = {k: max(0.01, round(v - 0.02, 3)) for k, v in asks.items()}

    # 1) Conflict: obs_vs_fc_shift holds 21°C while seb wants 20°C -> blocked!
    conn_c, _ = _seed_store(
        tmp_path / "seb_conf", mu_fut_c=20.0, sigma_fut_c=0.35, evidence_hour=11, tau=0.45,
        p1_probabilities=p1_hi, asks=asks, bids=bids, depths={"20°C": 40.0, "21°C": 40.0},
        decision_at_utc="2026-12-01T03:04:00Z", fresh_until_utc="2026-12-01T05:04:00Z",
        book_observed_at="2026-12-01T03:05:00Z",
    )
    OBS_L.ensure_lane_schema(conn_c)
    conn_c.execute(
        f"INSERT INTO {OBS_L.EVALUATION_TABLE}(evaluation_id, lane, sub_lane, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, settlement_timezone, shadow_control, price, shares, cost_usdc, sent, filled_shares)"
        " VALUES('obs_c1', ?, 'A_morning_1b', 'ZUUU', '2026-12-01', '21°C', 'YES', '2026-12-01T02:10:00Z', 10, 'v13', 'Asia/Shanghai', 0, 0.20, 12.0, 2.40, 1, 12.0)",
        (OBS_L.LANE,),
    )
    sent_c: list = []
    rec_c = L.execute_seb_edge_stop(
        conn_c, transport=_fill_transport(sent_c), now_utc="2026-12-01T03:05:10Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=None,
    )
    assert rec_c["filled"] == 0 and sent_c == []

    # 2) Same-bucket resonance: obs_vs_fc_shift holds 20°C (10 shares) and seb also wants 20°C -> ALLOWED!
    conn_r, _ = _seed_store(
        tmp_path / "seb_res", mu_fut_c=20.0, sigma_fut_c=0.35, evidence_hour=11, tau=0.45,
        p1_probabilities=p1_hi, asks=asks, bids=bids, depths={"20°C": 40.0, "21°C": 40.0},
        decision_at_utc="2026-12-01T03:04:00Z", fresh_until_utc="2026-12-01T05:04:00Z",
        book_observed_at="2026-12-01T03:05:00Z",
    )
    OBS_L.ensure_lane_schema(conn_r)
    conn_r.execute(
        f"INSERT INTO {OBS_L.EVALUATION_TABLE}(evaluation_id, lane, sub_lane, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, settlement_timezone, shadow_control, price, shares, cost_usdc, sent, filled_shares)"
        " VALUES('obs_r1', ?, 'A_morning_1b', 'ZUUU', '2026-12-01', '20°C', 'YES', '2026-12-01T02:10:00Z', 10, 'v13', 'Asia/Shanghai', 0, 0.25, 10.0, 2.50, 1, 10.0)",
        (OBS_L.LANE,),
    )
    sent_r: list = []
    rec_r = L.execute_seb_edge_stop(
        conn_r, transport=_fill_transport(sent_r), now_utc="2026-12-01T03:05:10Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=None,
    )
    assert rec_r["filled"] == 1
    seb_shares = float(rec_r["receipts"][0]["shares"])
    seb_cost = float(rec_r["receipts"][0]["price"]) * seb_shares
    # Edge ~ 0.45 on 0.30 ask -> raw Kelly > 6.0 -> clamped strictly to <= 6.0U hard cap!
    assert 5.0 <= seb_cost <= 6.0 + 1e-6
    feat_json = conn_r.execute(f"SELECT features_json FROM {L.EVALUATION_TABLE} WHERE filled_shares > 0").fetchone()[0]
    feat = json.loads(feat_json)
    assert feat["cross_lane_resonance"] is True
    assert feat["kelly_sizing_enabled"] is True
    assert feat["kelly_max_leg_notional_usdc"] == 6.0

    # 3) Stop-loss isolation: venue holds seb_shares + 10.0 (Sub-lane A's shares),
    #    dual-model invalidation triggers SELL_STOP -> sells AT MOST seb_shares, never touching A's 10 shares!
    p1_bad = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.08, "21°C": 0.53, "22°C": 0.34, "23°C": 0.02, ">=24°C": 0.01}
    asks_stop = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.22, "21°C": 0.50, "22°C": 0.30, "23°C": 0.02, ">=24°C": 0.01}
    bids_stop = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.20, "21°C": 0.48, "22°C": 0.28, "23°C": 0.01, ">=24°C": 0.01}
    conn_stop, _ = _seed_store(
        tmp_path / "seb_stop_frame", mu_fut_c=21.8, sigma_fut_c=0.45, evidence_hour=13, tau=0.68,
        p1_probabilities=p1_bad, asks=asks_stop, bids=bids_stop, depths={"20°C": 40.0, "21°C": 40.0},
        decision_at_utc="2026-12-01T05:04:00Z", fresh_until_utc="2026-12-01T07:04:00Z",
        book_observed_at="2026-12-01T05:05:00Z",
    )
    # Copy seb BUY evaluation + ledger tables into the 13h store to simulate 13h stop-loss pass
    OBS_L.ensure_lane_schema(conn_stop)
    L.ensure_lane_schema(conn_stop)
    for tbl in (
        "auto_trade_decisions",
        "basket_target_order_intents",
        "basket_target_order_reconciliations",
        L.EVALUATION_TABLE,
        OBS_L.EVALUATION_TABLE,
    ):
        for row_cp in conn_r.execute(f"SELECT * FROM {tbl}").fetchall():
            qmarks = ",".join("?" * len(row_cp))
            conn_stop.execute(f"INSERT OR IGNORE INTO {tbl} VALUES({qmarks})", row_cp)
    sent_stop: list = []
    rec_stop = L.execute_seb_edge_stop(
        conn_stop, transport=_fill_transport(sent_stop), now_utc="2026-12-01T05:05:10Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=None,
        position_reader=lambda tok: {"ok": True, "shares": seb_shares + 10.0},
    )
    stop_recs = [rc for rc in rec_stop["stop_loss"]["receipts"] if rc["action"] == L.ACTION_SELL_STOP]
    assert len(stop_recs) == 1
    assert float(stop_recs[0]["shares"]) <= seb_shares + 1e-6
    assert float(stop_recs[0]["shares"]) == pytest.approx(seb_shares, abs=0.05)


def test_seb_lane_cost_today_uses_actual_notional_and_event_date_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FOK price improvement must not inflate daily spend, and event_date isolates cross-UTC-midnight days (NZWN)."""
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    conn = sqlite3.connect(":memory:")
    L.ensure_lane_schema(conn)
    # 1) KMIA FOK price-improved fill: limit_price=0.35, filled_shares=17.361517, actual matched_notional_usdc=5.95
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, price, shares, cost_usdc, fee_usdc_est, sent, filled_shares, send_json)"
        " VALUES('kmia_pi', ?, ?, 'KMIA', '2026-12-10', '84-85°F', 'YES', '2026-12-10T17:57:09Z', 12, 'v2', 0.35, 17.0, 5.95, 0.0, 1, 17.361517,"
        " '{\"event_type\":\"FILL\",\"matched_notional_usdc\":5.95}')",
        (L.LANE, L.ACTION_BUY),
    )
    # 2) Historical row without matched_notional_usdc (filled_shares * price = 2.40 > cost_usdc = 1.98) -> capped at cost_usdc
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, price, shares, cost_usdc, fee_usdc_est, sent, filled_shares, send_json)"
        " VALUES('hist_pi', ?, ?, 'ZSPD', '2026-12-10', '10°C', 'YES', '2026-12-10T02:29:39Z', 10, 'v2', 0.12, 16.5, 1.98, 0.0, 1, 20.0, '{}')",
        (L.LANE, L.ACTION_BUY),
    )
    # 3) Partial resting fill: filled_shares * price = 2.00 < cost_usdc = 5.00 -> 2.00
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, price, shares, cost_usdc, fee_usdc_est, sent, filled_shares, send_json)"
        " VALUES('part_mk', ?, ?, 'KLGA', '2026-12-10', '52-53°F', 'YES', '2026-12-10T15:02:34Z', 10, 'v2', 0.50, 10.0, 5.00, 0.0, 1, 4.0, '{}')",
        (L.LANE, L.ACTION_BUY),
    )
    # 4) NZWN on event_date=2026-12-11 placed at 2026-12-10T21:59:53Z (UTC 12-10, NZDT 12-11 10:59)
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, price, shares, cost_usdc, fee_usdc_est, sent, filled_shares, send_json)"
        " VALUES('nzwn_next', ?, ?, 'NZWN', '2026-12-11', '21°C', 'YES', '2026-12-10T21:59:53Z', 10, 'v2', 0.19, 28.0, 5.32, 0.0, 1, 29.555556,"
        " '{\"event_type\":\"FILL\",\"matched_notional_usdc\":5.32}')",
        (L.LANE, L.ACTION_BUY),
    )
    # 5) SELL_STOP on 2026-12-10 must not be counted in BUY budget
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, price, shares, cost_usdc, fee_usdc_est, sent, filled_shares, send_json)"
        " VALUES('klga_stop', ?, ?, 'KLGA', '2026-12-10', '52-53°F', 'YES', '2026-12-10T16:58:55Z', 11, 'v2', 0.31, 11.26, 3.49, 0.0, 1, 11.26, '{}')",
        (L.LANE, L.ACTION_SELL_STOP),
    )

    assert L.lane_cost_today(conn, now_utc="2026-12-10T22:00:00Z", event_date="2026-12-10") == pytest.approx(5.95 + 1.98 + 2.00)
    assert L.lane_cost_today(conn, now_utc="2026-12-10T22:00:00Z", event_date="2026-12-11") == pytest.approx(5.32)
    assert L.lane_cost_today(conn, now_utc="2026-12-10T22:00:00Z") == pytest.approx(5.95 + 1.98 + 2.00)

    # Also verify plan_seb_edge_stop uses per-event_date budget: 2099-12-01 exhausted does NOT block 2099-12-02 NZWN at 2099-12-01T21:59Z
    conn_plan, _ = _seed_store(
        tmp_path / "nzwn_iso",
        station="NZWN",
        day="2099-12-02",
        tz="Pacific/Auckland",
        mu_fut_c=21.0,
        sigma_fut_c=0.45,
        evidence_hour=10,
        tau=0.35,
        p1_probabilities={"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.25, "21°C": 0.50, "22°C": 0.16, "23°C": 0.03, ">=24°C": 0.01},
        asks={"<=18°C": 0.05, "19°C": 0.08, "20°C": 0.30, "21°C": 0.20, "22°C": 0.20, "23°C": 0.10, ">=24°C": 0.05},
        bids={"<=18°C": 0.02, "19°C": 0.05, "20°C": 0.26, "21°C": 0.18, "22°C": 0.16, "23°C": 0.06, ">=24°C": 0.02},
        depths={"21°C": 40.0},
        decision_at_utc="2099-12-01T21:55:00Z",
        fresh_until_utc="2099-12-01T23:55:00Z",
        book_observed_at="2099-12-01T21:59:40Z",
    )
    L.ensure_lane_schema(conn_plan)
    # Saturate 2099-12-01 budget to 60.0 USDC
    conn_plan.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, price, shares, cost_usdc, fee_usdc_est, sent, filled_shares, send_json)"
        " VALUES('prev_day_full', ?, ?, 'KMIA', '2099-12-01', '84-85°F', 'YES', '2099-12-01T17:57:09Z', 12, 'v2', 0.50, 120.0, 60.0, 0.0, 1, 120.0,"
        " '{\"event_type\":\"FILL\",\"matched_notional_usdc\":60.0}')",
        (L.LANE, L.ACTION_BUY),
    )
    cfg = {
        **L.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "max_daily_cost_usdc": 60.0,
        "stake_usdc": 5.0,
        "max_observation_age_seconds": None,
    }
    res = L.plan_seb_edge_stop(
        conn_plan,
        None,
        now_utc="2099-12-01T21:59:53Z",
        cfg=cfg,
        gate=lambda st, c: {"admitted": True},
        manifest_root=lambda: None,
    )
    assert len(res["plans"]) == 1, f"skipped={res['skipped']} evals={res['evaluations']}"
    assert res["plans"][0]["station_id"] == "NZWN"
    assert res["plans"][0]["event_date"] == "2099-12-02"
    assert res["plans"][0]["bucket"] == "21°C"


def test_fix1_us_asos_stale_awc_and_causal_transit_floor_deferral(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Fix 1:
    1) US ASOS stations with selected_source_lane='madis_hfmetar' / 'asos_1min' enforce
       max_observation_age_seconds on underlying AWC report age (KSFO 2026-12-08 59.6m bug);
    2) 30-min cadence airports defer when awc_age >= 28m (due_metar_report_in_transit, LTAC/RCSS);
    3) Active-climb floor bucket (buy == min_live_bucket & cool < 0.15) defers when awc_age >= 24m
       (active_floor_observation_stale, KLGA/VILK), while morning non-floor (buy > b0) and post-peak
       cooled floor (cool >= 0.40) at 25m on 60m airports are 100% preserved.
    """
    from bayes_basket_target.lane_common import (
        canonical_observation_freshness_refusal,
        observation_transit_or_stale_floor_refusal,
    )

    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    arch = sqlite3.connect(":memory:")
    arch.execute(
        "CREATE TABLE reported_trajectory_canonical_station_day_bounds ("
        " station_id TEXT, event_date TEXT, max_observation_id TEXT, updated_at TEXT, selected_source_lane TEXT)"
    )
    arch.execute(
        "CREATE TABLE reported_trajectory_station_day_bounds ("
        " source_lane TEXT, station_id TEXT, event_date TEXT, max_observation_id TEXT, updated_at TEXT)"
    )
    arch.execute(
        "CREATE TABLE reported_trajectory_observations ("
        " source_lane TEXT, station_id TEXT, valid_at TEXT, canonical_committed_at TEXT)"
    )
    # 1) KSFO US ASOS (madis_hfmetar selected) with 59.6m old AWC (> 3420s) -> must refuse!
    arch.execute(
        "INSERT INTO reported_trajectory_canonical_station_day_bounds VALUES('KSFO','2026-12-08','mad_21','2026-12-08T21:52:00Z','madis_hfmetar')"
    )
    arch.execute(
        "INSERT INTO reported_trajectory_station_day_bounds VALUES('awc','KSFO','2026-12-08','awc_20','2026-12-08T21:01:00Z')"
    )
    arch.execute(
        "INSERT INTO reported_trajectory_observations VALUES('awc','KSFO','2026-12-08T20:56:00Z','2026-12-08T21:01:00Z')"
    )
    assert canonical_observation_freshness_refusal(
        arch,
        station_id="KSFO",
        event_date="2026-12-08",
        envelope_observation_id="awc_20",
        envelope_decision_at_utc="2026-12-08T21:02:00Z",
        now_utc="2026-12-08T21:55:37Z",
        max_observation_age_seconds=3420.0,
    ) == "ground_observation_report_stale"

    # 2) 30-min airport (LTAC :20 / :50) at 28.5m age -> due_metar_report_in_transit; at 22m -> clean!
    for va, ca in [
        ("2026-12-07T08:20:00Z", "2026-12-07T08:23:00Z"),
        ("2026-12-07T08:50:00Z", "2026-12-07T08:53:00Z"),
        ("2026-12-07T09:20:00Z", "2026-12-07T09:23:00Z"),
    ]:
        arch.execute("INSERT INTO reported_trajectory_observations VALUES('awc','LTAC',?,?)", (va, ca))
    assert observation_transit_or_stale_floor_refusal(
        arch, station_id="LTAC", now_utc="2026-12-07T09:42:00Z", is_active_floor_bucket=False
    ) is None
    assert observation_transit_or_stale_floor_refusal(
        arch, station_id="LTAC", now_utc="2026-12-07T09:48:30Z", is_active_floor_bucket=False
    ) == "due_metar_report_in_transit"

    # 3) 60-min airport (ZSPD / KLGA) at 26m age:
    #    - non-floor or post-peak cooled -> allowed (None)!
    #    - active-climb floor (is_active_floor_bucket=True) -> active_floor_observation_stale!
    for va, ca in [
        ("2026-12-08T15:51:00Z", "2026-12-08T15:56:00Z"),
        ("2026-12-08T16:51:00Z", "2026-12-08T16:56:00Z"),
        ("2026-12-08T17:51:00Z", "2026-12-08T17:56:00Z"),
    ]:
        arch.execute("INSERT INTO reported_trajectory_observations VALUES('awc','KLGA',?,?)", (va, ca))
    assert observation_transit_or_stale_floor_refusal(
        arch, station_id="KLGA", now_utc="2026-12-08T18:17:00Z", is_active_floor_bucket=False
    ) is None
    assert observation_transit_or_stale_floor_refusal(
        arch, station_id="KLGA", now_utc="2026-12-08T18:17:00Z", is_active_floor_bucket=True
    ) == "active_floor_observation_stale"

    # 4) End-to-end plan_seb_edge_stop: active-climb floor bucket ('20°C' when '<=18°C' & '19°C' excluded, cool=0.0)
    #    is deferred at 26m age, while cooled floor (cool=0.5) or higher bucket ('21°C') is NOT deferred!
    conn_fl, _ = _seed_store(
        tmp_path / "klga_fl",
        station="KLGA",
        day="2026-12-08",
        tz="America/New_York",
        mu_fut_c=20.0,
        sigma_fut_c=0.35,
        evidence_hour=13,
        tau=0.60,
        cooling_from_peak_c=0.0,
        hard_excluded="<=18°C,19°C",
        excluded_indices=[0, 1],
        p1_probabilities={"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.65, "21°C": 0.25, "22°C": 0.07, "23°C": 0.02, ">=24°C": 0.01},
        asks={"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.35, "21°C": 0.25, "22°C": 0.10, "23°C": 0.05, ">=24°C": 0.02},
        bids={"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.33, "21°C": 0.22, "22°C": 0.08, "23°C": 0.03, ">=24°C": 0.01},
        depths={"20°C": 40.0, "21°C": 40.0},
        decision_at_utc="2026-12-08T17:58:00Z",
        fresh_until_utc="2026-12-08T19:58:00Z",
        book_observed_at="2026-12-08T18:17:00Z",
    )
    L.ensure_lane_schema(conn_fl)
    cfg = {**L.SEB_EDGE_STOP_DEFAULT_SETTINGS, "enabled": True, "live_ws_book": False, "max_observation_age_seconds": None}
    res_def = L.plan_seb_edge_stop(
        conn_fl, arch, now_utc="2026-12-08T18:17:05Z", cfg=cfg,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert res_def["plans"] == []
    assert res_def["skipped"].get("active_floor_observation_stale") == 1
    # Once fresh 18:51Z report commits -> enters cleanly!
    arch.execute("INSERT INTO reported_trajectory_observations VALUES('awc','KLGA','2026-12-08T18:15:00Z','2026-12-08T18:16:00Z')")
    res_ok = L.plan_seb_edge_stop(
        conn_fl, arch, now_utc="2026-12-08T18:17:05Z", cfg=cfg,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert len(res_ok["plans"]) == 1 and res_ok["plans"][0]["bucket"] == "20°C"


def test_combination1_seb2_frozen_morning_solar_tau_and_frost_gate(tmp_path: Path, monkeypatch) -> None:
    """Verify frozen Combination 1 (SEB_2) on seb_edge_stop across all 4 required scenarios:
    1) Normal station (tau >= 0.12 at 10h) -> allowed;
    2) Non-freezing dawn climb (tau = 0.096 >= 0.05, T_obs = 3.9°C > 3.0°C, e.g. KORD 12-08) -> allowed,
       while ultra-dawn (tau = 0.030 < 0.05, e.g. LEMD 12-08) -> blocked;
    3) Near-0°C frost / high-lat solstice late sunrise (T_obs <= 3.0°C & p0_mu - rmax > 1.2°C, tau < 0.12 at 10h & 11h,
       e.g. LEMD 12-10 tau=0.065 or EFHK 11h tau=0.09) -> blocked until tau >= 0.12;
    4) Overnight cold-front peak already locked exemption (cool >= 0.80°C & p0_mu - rmax <= 0.80°C) -> exempt even at tau = 0.03 & T_obs = 1.0°C.
    """
    from bayes_basket_target.lane_common import morning_solar_tau_refusal, morning_solar_tau_requirement

    # Scenario 1 & 2a: Normal / non-freezing morning above dawn floor (KORD 12-08: T_obs=3.9°C, tau=0.096 >= 0.05)
    assert morning_solar_tau_requirement(
        lane_kind="seb_edge_stop", tau=0.096, rmax_c=3.9, cooling_from_peak_c=0.0, p0_mu_c=7.3,
    ) == pytest.approx(0.05)
    assert morning_solar_tau_refusal(
        lane_kind="seb_edge_stop", local_hour=10, tau=0.096, rmax_c=3.9, cooling_from_peak_c=0.0, p0_mu_c=7.3,
    ) is None

    # Scenario 2b & 3: Near-0°C frost (LEMD 12-10 H=10: rmax=2.0, cool=1.0 -> T_obs=1.0°C <= 3.0°C, p0_mu=11.6, tau=0.065)
    # and high-lat solstice 11h frost (EFHK H=11: T_obs=-1.0°C, p0_mu=2.0°C, tau=0.09 < 0.12) -> both blocked!
    assert morning_solar_tau_refusal(
        lane_kind="seb_edge_stop", local_hour=10, tau=0.065, rmax_c=2.0, cooling_from_peak_c=1.0, p0_mu_c=11.6,
    ) == "morning_solar_tau_below_breakup"
    assert morning_solar_tau_refusal(
        lane_kind="seb_edge_stop", local_hour=11, tau=0.090, rmax_c=-1.0, cooling_from_peak_c=0.0, p0_mu_c=2.0,
    ) == "morning_solar_tau_below_breakup"
    assert morning_solar_tau_refusal(
        lane_kind="seb_edge_stop", local_hour=10, tau=0.080, rmax_c=0.0, cooling_from_peak_c=0.0, p0_mu_c=4.0,
    ) == "morning_solar_tau_below_breakup"

    # Scenario 4: Overnight cold-front peak already locked (rmax=2.5, cool=1.5 -> T_obs=1.0°C, p0_mu=3.0 -> rem=0.5 <= 0.8) -> EXEMPT!
    assert morning_solar_tau_requirement(
        lane_kind="seb_edge_stop", tau=0.030, rmax_c=2.5, cooling_from_peak_c=1.5, p0_mu_c=3.0,
    ) == -1.0
    assert morning_solar_tau_refusal(
        lane_kind="seb_edge_stop", local_hour=10, tau=0.030, rmax_c=2.5, cooling_from_peak_c=1.5, p0_mu_c=3.0,
    ) is None

    # End-to-end plan_seb_edge_stop: ultra-dawn tau=0.030 without overnight lock is skipped cleanly,
    # whereas non-freezing tau=0.096 (>= 0.05) passes morning gate cleanly!
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    conn_lemd, _ = _seed_store(
        tmp_path / "lemd_dawn_seb2",
        station="LEMD",
        day="2026-12-01",
        tz="Europe/Madrid",
        mu_fut_c=20.0,
        sigma_fut_c=0.35,
        evidence_hour=10,
        tau=0.030,
        p1_probabilities={"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.65, "21°C": 0.20, "22°C": 0.06, "23°C": 0.03, ">=24°C": 0.01},
        asks={"<=18°C": 0.01, "19°C": 0.05, "20°C": 0.30, "21°C": 0.25, "22°C": 0.10, "23°C": 0.05, ">=24°C": 0.02},
        bids={"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.28, "21°C": 0.22, "22°C": 0.08, "23°C": 0.03, ">=24°C": 0.01},
        depths={"20°C": 40.0},
        decision_at_utc="2026-12-01T09:05:00Z",
        fresh_until_utc="2026-12-01T11:05:00Z",
        book_observed_at="2026-12-01T09:06:00Z",
    )
    L.ensure_lane_schema(conn_lemd)
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "max_observation_age_seconds": None,
        "enable_morning_solar_tau_gate": True,
        "min_entry_tau": 0.0,
        "max_entry_hours_to_peak": None,
    }
    res = L.plan_seb_edge_stop(
        conn_lemd, None, now_utc="2026-12-01T09:06:30Z", cfg=cfg,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert res["plans"] == []
    assert res["skipped"].get("morning_solar_tau_below_breakup") == 1

    conn_ok, _ = _seed_store(
        tmp_path / "lemd_ok_seb2",
        station="LEMD",
        day="2026-12-01",
        tz="Europe/Madrid",
        mu_fut_c=20.0,
        sigma_fut_c=0.35,
        evidence_hour=10,
        tau=0.096,
        p1_probabilities={"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.65, "21°C": 0.20, "22°C": 0.06, "23°C": 0.03, ">=24°C": 0.01},
        asks={"<=18°C": 0.01, "19°C": 0.05, "20°C": 0.30, "21°C": 0.25, "22°C": 0.10, "23°C": 0.05, ">=24°C": 0.02},
        bids={"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.28, "21°C": 0.22, "22°C": 0.08, "23°C": 0.03, ">=24°C": 0.01},
        depths={"20°C": 40.0},
        decision_at_utc="2026-12-01T09:05:00Z",
        fresh_until_utc="2026-12-01T11:05:00Z",
        book_observed_at="2026-12-01T09:06:00Z",
    )
    L.ensure_lane_schema(conn_ok)
    res_ok = L.plan_seb_edge_stop(
        conn_ok, None, now_utc="2026-12-01T09:06:30Z", cfg=cfg,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert len(res_ok["plans"]) == 1 and res_ok["plans"][0]["bucket"] == "20°C"


def test_v12_lock_cap_replaces_standalone_tau80_and_guards_nocturnal_advection() -> None:
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "edge_catalyst": 0.085,
        "edge_surge": 0.115,
        "edge_steady": 0.135,
        "edge_late_lock": 0.070,
    }

    # 1) Standalone high tau >= 0.80 with zero cooling and p_peak_locked < 0.65 (e.g. 2026-12-11 RJTT 14h)
    #    must NOT trigger LOCK_CAP -> falls back to STEADY.
    assert L.classify_seb_bsm_regime(
        tau=0.861, cooling_from_peak_c=0.0, rad_forcing_c=0.01, wind_forcing_c=0.0,
        upper_air_forcing_c=0.0, is_integer_metar=True,
        p_peak_locked=0.641, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0,
    ) == L.REGIME_STEADY
    assert L.classify_seb_bsm_regime(
        tau=0.92, cooling_from_peak_c=0.0, is_integer_metar=False,
        p_peak_locked=None, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0,
    ) == L.REGIME_STEADY

    # 2) CAND-1 native p_peak_locked >= 0.72 triggers LOCK_CAP even when tau < 0.80 and cool == 0;
    #    shallow lock 0.65..0.71 demotes to STEADY.
    assert L.classify_seb_bsm_regime(
        tau=0.55, cooling_from_peak_c=0.0, is_integer_metar=True,
        p_peak_locked=0.65, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0,
    ) == L.REGIME_STEADY
    assert L.classify_seb_bsm_regime(
        tau=0.55, cooling_from_peak_c=0.0, is_integer_metar=True,
        p_peak_locked=0.72, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0,
    ) == L.REGIME_LOCK_CAP

    # 3) NOCTURNAL_WARM_ADV or post_pk_adv > 0.05 vetoes LOCK_CAP even with high tau / p_peak_locked / cool.
    assert L.classify_seb_bsm_regime(
        tau=0.88, cooling_from_peak_c=1.2, is_integer_metar=True,
        p_peak_locked=0.85, peak_regime="NOCTURNAL_WARM_ADV", post_pk_adv=0.0,
    ) == L.REGIME_STEADY
    assert L.classify_seb_bsm_regime(
        tau=0.88, cooling_from_peak_c=0.0, is_integer_metar=False,
        p_peak_locked=0.80, peak_regime="NORMAL_SOLAR", post_pk_adv=0.08,
    ) == L.REGIME_STEADY
    assert L.classify_seb_bsm_regime(
        tau=0.88, cooling_from_peak_c=0.0, is_integer_metar=False,
        p_peak_locked=0.80, peak_regime="NORMAL_SOLAR", post_pk_adv=0.05,
    ) == L.REGIME_LOCK_CAP

    # 4) P5 v14 alignment: p_peak_locked < 0.65 does NOT trigger LOCK_CAP from rad_forcing alone
    #    (maps to symmetric cold-cap SURGE_SWING on floor b0, or STEADY on > b0);
    #    p_peak_locked >= 0.65 on floor b0 triggers LOCK_CAP with late-lock 0.070 hurdle.
    p1 = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.50, "21°C": 0.30, "22°C": 0.12, "23°C": 0.06, ">=24°C": 0.02}
    ps = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.52, "21°C": 0.28, "22°C": 0.12, "23°C": 0.06, ">=24°C": 0.02}
    b_fc_only = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1, p_seb=ps,
        mu_fut_c=20.0, tau=0.80, cooling_from_peak_c=0.0, rad_forcing_c=-0.35,
        p_peak_locked=0.40, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0,
        hard_excluded_buckets=["<=18°C", "19°C"],
    )
    assert b_fc_only is not None
    assert b_fc_only["seb_regime"] == L.REGIME_SURGE_SWING
    assert b_fc_only["lock_late_confirmed"] is False
    assert L.regime_required_edge(
        seb_regime=b_fc_only["seb_regime"], local_hour=15, tau=0.80, cfg=cfg,
        lock_late_confirmed=b_fc_only["lock_late_confirmed"],
    ) == pytest.approx(0.115)

    b_plk = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1, p_seb=ps,
        mu_fut_c=20.0, tau=0.80, cooling_from_peak_c=0.0,
        p_peak_locked=0.72, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0,
        hard_excluded_buckets=["<=18°C", "19°C"],
    )
    assert b_plk is not None
    assert b_plk["seb_regime"] == L.REGIME_LOCK_CAP
    assert b_plk["lock_late_confirmed"] is True
    assert L.regime_required_edge(
        seb_regime=b_plk["seb_regime"], local_hour=15, tau=0.80, cfg=cfg,
        lock_late_confirmed=b_plk["lock_late_confirmed"],
    ) == pytest.approx(0.070)

    # 5) _normalize_inputs_belief propagates v12 lock fields on recompute.
    norm = L._normalize_inputs_belief(
        {
            "ordered_buckets": ORDERED_C,
            "geometry": GEOM_C,
            "p1": p1,
            "p_seb": ps,
            "mu_fut_c": 20.0,
            "tau": 0.85,
            "cooling_from_peak_c": 0.0,
            "p_peak_locked": 0.80,
            "peak_regime": "NOCTURNAL_WARM_ADV",
            "post_pk_adv": 0.30,
            "belief": b_plk,
        },
        cfg={"disagree_penalty_k": 0.10},
    )
    assert norm is not None
    assert norm["seb_regime"] == L.REGIME_STEADY
    assert norm["peak_regime"] == "NOCTURNAL_WARM_ADV"

    # 6) Symmetric net_f >= 0.15 guard on SURGE_SWING blocks single-channel positive
    #    forcing when opposing channels leave net_f < 0.15 (neutral or net cooling).
    assert L.classify_seb_bsm_regime(
        tau=0.45, cooling_from_peak_c=0.0,
        rad_forcing_c=-0.15, wind_forcing_c=-0.20, upper_air_forcing_c=0.26,
        is_integer_metar=True,
    ) == L.REGIME_STEADY
    assert L.classify_seb_bsm_regime(
        tau=0.45, cooling_from_peak_c=0.0,
        rad_forcing_c=0.0, wind_forcing_c=-0.12, upper_air_forcing_c=0.28,
        is_integer_metar=True,
    ) == L.REGIME_SURGE_SWING








def test_v14_alignment_p1_p3_p5_strict_mode_knife_edge_sigma_and_non_cannibalizing_fallback_2b() -> None:
    cfg = dict(strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS)
    cfg["steady_min_kelly_f"] = 0.0
    cfg["open_peak_edge_floor"] = 0.0
    cfg["uncensored_sigma_penalty_k"] = 0.06
    cfg["require_bayes_product_dominance_1b"] = False

    # 1) P1: comode_max_gap=0.0 blocks Rank-2 co-mode adverse selection even when Rank-2 is cheaper!
    p1_tie = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.44, "21°C": 0.42, "22°C": 0.10, "23°C": 0.03, ">=24°C": 0.01}
    ps_tie = dict(p1_tie)
    b_tie = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1_tie, p_seb=ps_tie,
        mu_fut_c=20.4, tau=0.60, p_peak_locked=0.40, sigma_fut_eff_c=0.55,
        hard_excluded_buckets=["<=18°C", "19°C"],
    )
    assert b_tie is not None and b_tie["mode_bucket"] == "20°C"
    # Rank-1 '20°C' has ask=0.38 (edge 0.06 < req), Rank-2 '21°C' has cheap ask=0.20 (edge 0.22 >= req)
    # With comode_max_gap=0.0, Rank-2 MUST NOT be bought as 1B; instead Fallback 2B covers {20°C, 21°C} (sum=0.86 vs ask_sum=0.58)!
    asks_tie = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.38, "21°C": 0.20, "22°C": 0.12, "23°C": 0.05, ">=24°C": 0.02}
    bids_tie = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_tie.items()}
    book_tie = _book_rows(ORDERED_C, asks_tie, bids_tie, depths={"20°C": 20.0, "21°C": 20.0})
    sel_tie = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=b_tie, book_buckets=book_tie,
        hard_excluded_buckets=["<=18°C", "19°C"], local_hour=13, cfg=cfg,
    )["selected"]
    assert sel_tie is not None and sel_tie["execution_mode"] == L.MODE_TAKER_2B
    assert sel_tie["buckets"] == ("20°C", "21°C")

    # 2) P3: Non-cannibalizing Fallback 2B — when TAKER_1B DOES qualify, 1B MUST win (never replaced by 2B!)
    asks_1b_ok = {**asks_tie, "20°C": 0.22, "21°C": 0.30}
    bids_1b_ok = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_1b_ok.items()}
    book_1b_ok = _book_rows(ORDERED_C, asks_1b_ok, bids_1b_ok, depths={"20°C": 20.0, "21°C": 20.0})
    sel_1b = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=b_tie, book_buckets=book_1b_ok,
        hard_excluded_buckets=["<=18°C", "19°C"], local_hour=13, cfg=cfg,
    )["selected"]
    assert sel_1b is not None and sel_1b["execution_mode"] == L.MODE_TAKER_1B
    assert sel_1b["bucket"] == "20°C"

    # 3) P5: Uncensored two-sided diffusion surcharge applies ONLY to idx > min_live_idx (NOT floor b0)
    p1_b0 = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.60, "21°C": 0.25, "22°C": 0.10, "23°C": 0.04, ">=24°C": 0.01}
    p1_gt = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.25, "21°C": 0.60, "22°C": 0.10, "23°C": 0.04, ">=24°C": 0.01}
    b_floor_wide = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1_b0, p_seb=p1_b0,
        mu_fut_c=20.0, tau=0.45, p_peak_locked=0.40, sigma_fut_eff_c=1.15,
        hard_excluded_buckets=["<=18°C", "19°C"],
    )
    b_uncens_wide = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1_gt, p_seb=p1_gt,
        mu_fut_c=21.0, tau=0.45, p_peak_locked=0.40, sigma_fut_eff_c=1.15,
        hard_excluded_buckets=["<=18°C", "19°C"],
    )
    assert b_floor_wide is not None and b_uncens_wide is not None
    r_floor = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=b_floor_wide, book_buckets=book_1b_ok,
        hard_excluded_buckets=["<=18°C", "19°C"], local_hour=11, cfg=cfg,
    )["best_raw"]["req_edge"]
    r_uncens = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=b_uncens_wide, book_buckets=book_1b_ok,
        hard_excluded_buckets=["<=18°C", "19°C"], local_hour=11, cfg=cfg,
    )["best_raw"]["req_edge"]
    # sigma_tilde = 1.15 -> uncensored adds 0.06 * (1.15 - 0.65) = +0.030; floor adds 0.0!
    assert r_uncens - r_floor == pytest.approx(0.030, abs=1e-5)


def test_v14_zero_param_same_mode_1b_gate_blocks_split_mode_and_allows_fallback_2b() -> None:
    """0-param dual-model same-mode gate: when argmax(P1) != argmax(P_seb), TAKER_1B is blocked
    even if both P1 and P_seb exceed cheap ask + 0.04 on P1's mode; Fallback TAKER_2B can still
    cover the concentrated bimodal pair when enabled.
    """
    cfg_no_2b = {**strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS, "enable_2b_cover": False}
    cfg_with_2b = dict(strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS)

    # P1 mode = '21°C' (0.50), P_seb mode = '20°C' (0.49, with '21°C' = 0.37); min(P1, P_seb) mode = '21°C' (0.37 > 0.36), pair sum = 0.73 >= 0.72
    p1_sp = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.36, "21°C": 0.50, "22°C": 0.08, "23°C": 0.04, ">=24°C": 0.02}
    ps_sp = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.49, "21°C": 0.37, "22°C": 0.08, "23°C": 0.04, ">=24°C": 0.02}
    b_sp = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1_sp, p_seb=ps_sp,
        mu_fut_c=20.4, tau=0.55, p_peak_locked=0.35, sigma_fut_eff_c=0.55,
        hard_excluded_buckets=["<=18°C", "19°C"],
    )
    assert b_sp is not None and b_sp["mode_bucket"] == "21°C"
    # Cheap ask=0.22 on '21°C': BOTH P1 (0.45) and P_seb (0.34) >= 0.26, yet modes disagree!
    asks_sp = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.34, "21°C": 0.22, "22°C": 0.15, "23°C": 0.05, ">=24°C": 0.02}
    bids_sp = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_sp.items()}
    book_sp = _book_rows(ORDERED_C, asks_sp, bids_sp, depths={"20°C": 20.0, "21°C": 20.0})

    res_no_2b = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=b_sp, book_buckets=book_sp,
        hard_excluded_buckets=["<=18°C", "19°C"], local_hour=13, cfg=cfg_no_2b,
    )
    assert res_no_2b["selected"] is None
    assert res_no_2b["refusal"] == "dual_model_mode_mismatch:21°C_vs_20°C"

    # With Fallback 2B enabled, concentrated pair {20°C, 21°C} (sum 0.80 vs cost 0.56) is cleanly covered!
    res_2b = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=b_sp, book_buckets=book_sp,
        hard_excluded_buckets=["<=18°C", "19°C"], local_hour=13, cfg=cfg_with_2b,
    )
    assert res_2b["selected"] is not None
    assert res_2b["selected"]["execution_mode"] == L.MODE_TAKER_2B
    assert res_2b["selected"]["buckets"] == ("20°C", "21°C")


def test_hours_to_peak_entry_refusal_and_fallback() -> None:
    """Verify seb_edge_stop dynamic thermal-peak entry gate (`hours_to_peak <= 6.0` in 9-18h)."""
    # 1) Winter/early-peak 09h with hours_to_peak <= 6.0 is unlocked!
    assert L.hours_to_peak_entry_refusal(
        local_hour=9, hours_to_peak=5.5, max_entry_hours_to_peak=6.0,
        p_peak_locked=0.10, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0,
    ) is None
    # 2) Early-morning / nocturnal-warm-adv with hours_to_peak > 6.0 is blocked!
    err_early = L.hours_to_peak_entry_refusal(
        local_hour=10, hours_to_peak=6.5, max_entry_hours_to_peak=6.0,
        p_peak_locked=0.10, peak_regime="NORMAL_SOLAR", post_pk_adv=0.0,
    )
    assert err_early == "hours_to_peak_too_early:6.50>6.00"
    # 3a) Pack B B1: model p_peak_locked >= 0.65 alone (without empirical overnight cooling) is NO LONGER exempt!
    assert L.hours_to_peak_entry_refusal(
        local_hour=9, hours_to_peak=8.0, max_entry_hours_to_peak=6.0,
        p_peak_locked=0.72, peak_regime="EARLY_COLD_FRONT", post_pk_adv=0.0,
    ) == "hours_to_peak_too_early:8.00>6.00"
    # 3b) Empirically confirmed overnight cold-front peak lock (rmax >= p0_mu & cool >= 0.8C & post_pk_adv <= 0.05) IS exempt!
    assert L.hours_to_peak_entry_refusal(
        local_hour=9, hours_to_peak=8.0, max_entry_hours_to_peak=6.0,
        p_peak_locked=0.72, peak_regime="EARLY_COLD_FRONT", post_pk_adv=0.0,
        rmax_c=22.0, cooling_from_peak_c=1.0, p0_mu_c=20.0,
    ) is None
    # 4) Nocturnal warm advection is NEVER exempted even if daytime lock looks high!
    err_noct = L.hours_to_peak_entry_refusal(
        local_hour=10, hours_to_peak=11.0, max_entry_hours_to_peak=6.0,
        p_peak_locked=0.80, peak_regime="NOCTURNAL_WARM_ADV", post_pk_adv=0.30,
    )
    assert err_noct == "hours_to_peak_too_early:11.00>6.00"
    # 5) Missing hours_to_peak safely falls back to civil 10-17h window!
    assert L.hours_to_peak_entry_refusal(
        local_hour=10, hours_to_peak=None, max_entry_hours_to_peak=6.0,
    ) is None
    assert L.hours_to_peak_entry_refusal(
        local_hour=9, hours_to_peak=None, max_entry_hours_to_peak=6.0,
    ) == "hours_to_peak_missing_outside_fallback_h9"
    assert L.hours_to_peak_entry_refusal(
        local_hour=18, hours_to_peak=None, max_entry_hours_to_peak=6.0,
    ) == "hours_to_peak_missing_outside_fallback_h18"


def test_kelly_hard_cap_bound_to_stake_dial() -> None:
    """Option A: frontend stake dial directly caps fractional Kelly target & hard_cap."""
    cfg_k = {
        "kelly_sizing_enabled": True,
        "kelly_bankroll_usdc": 100.0,
        "kelly_fraction": 0.25,
        "kelly_min_stake_usdc": 2.5,
        "kelly_max_leg_notional_usdc": 6.0,
    }
    # Moscow-like huge edge (+0.36 at 0.39 -> raw Kelly 14.86U): capped strictly by dial=3.0U!
    t3, cap3 = strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.36, price=0.39, cfg=cfg_k, fallback_stake=3.0, fallback_max_leg_notional=3.85,
    )
    assert (t3, cap3) == (3.0, 3.0)
    # Dial raised to 10.0U -> Kelly scales up to 10.0U (not stuck at 6.0U)!
    t10, cap10 = strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.36, price=0.39, cfg=cfg_k, fallback_stake=10.0, fallback_max_leg_notional=13.0,
    )
    assert (t10, cap10) == (10.0, 10.0)
    # Small edge (+0.08 at 0.30 -> raw 2.86U) with dial=10.0U stays proportional at 2.86U!
    t_mid, cap_mid = strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.08, price=0.30, cfg=cfg_k, fallback_stake=10.0, fallback_max_leg_notional=13.0,
    )
    assert t_mid == pytest.approx(2.86) and cap_mid == 10.0
    # Dial below kelly_min_stake_usdc (e.g. 2.0U < 2.5U) -> min_stake clamps down to 2.0U!
    t2, cap2 = strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.05, price=0.30, cfg=cfg_k, fallback_stake=2.0, fallback_max_leg_notional=2.75,
    )
    assert (t2, cap2) == (2.0, 2.0)


def test_stop_loss_fak_partial_fill_closes_cleanly_and_failed_retry_respects_cooldown(tmp_path, monkeypatch) -> None:
    """SELL_STOP uses price-floored FAK so thin bids fill partially without freezing the scope,
    and failed 0-fill attempts respect same-snapshot / retry cooldown instead of burning all 4
    attempts inside 60 seconds."""
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    asks_11 = {"<=18°C": 0.05, "19°C": 0.14, "20°C": 0.39, "21°C": 0.42, "22°C": 0.12, "23°C": 0.06, ">=24°C": 0.04}
    bids_11 = {b: max(0.01, round(v - 0.03, 2)) for b, v in asks_11.items()}
    conn, p0_sha = _seed_store(
        tmp_path, mu_fut_c=20.0, sigma_fut_c=0.45, evidence_hour=11, asks=asks_11, bids=bids_11,
    )
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "stake_usdc": 8.0,
        "max_leg_notional_usdc": 8.0,
        "kelly_sizing_enabled": False,
        "max_stop_attempts_per_leg": 4,
        "unsent_retry_seconds": 180.0,
        "fok_retry_seconds": 5.0,
        "live_ws_book": False,
        "send_book_fresh_seconds": 120.0,
        "enable_stop_loss": True,
        "enable_overpriced_tp": False,
        "stop_walk_ticks": 1,
        "stop_min_bid": 0.02,
    }
    sent: list[tuple[str, dict]] = []
    rec_buy = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T03:06:10Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_buy["filled"] == 1
    bought_shares = float(sent[0][1]["size"])
    assert bought_shares >= 15.0

    # Hour 13: temp warms sharply -> dual models invalidate 20°C -> SELL_STOP triggers.
    _insert_p1_envelope(
        conn, checkpoint_id="p1_test_h13_fak", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T05:05:00Z", fresh_until_utc="2026-12-01T07:05:00Z",
        evidence_hour=13, mu_fut_c=21.8, sigma_fut_c=0.45, p0_root_sha=p0_sha,
    )
    asks_13 = {"<=18°C": 0.02, "19°C": 0.05, "20°C": 0.31, "21°C": 0.45, "22°C": 0.20, "23°C": 0.08, ">=24°C": 0.04}
    bids_13 = {"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.28, "21°C": 0.42, "22°C": 0.17, "23°C": 0.05, ">=24°C": 0.02}
    _insert_ws_snapshot(
        conn, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T05:05:50Z", asks=asks_13, bids=bids_13,
    )

    # 1) First FAK attempt refused/unfilled -> recorded cleanly without blocking scope.
    def _refuse_transport(path, payload):
        sent.append((path, dict(payload)))
        return {"ok": False, "error": "no matching orders"}

    r1 = L.execute_seb_edge_stop(
        conn, transport=_refuse_transport, now_utc="2026-12-01T05:06:00Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": bought_shares},
    )
    assert r1["stop_loss"]["triggered"] == 1 and r1["stop_loss"]["filled"] == 0
    assert sent[-1][1]["order_type"] == "FAK"
    assert sent[-1][1]["fok_price_floor"] == 0.27

    # 2) 10s later on the SAME snapshot -> blocked by stop_same_snapshot_cooldown (no rapid-fire burn)!
    r2 = L.execute_seb_edge_stop(
        conn, transport=_refuse_transport, now_utc="2026-12-01T05:06:10Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": bought_shares},
    )
    assert r2["stop_loss"]["skipped"].get("stop_same_snapshot_cooldown") == 1
    assert len(sent) == 2

    # 3) New snapshot 15s later (< 30s retry cooldown) -> blocked by stop_retry_cooldown!
    _insert_ws_snapshot(
        conn, seq=3, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T05:06:12Z", asks=asks_13, bids={**bids_13, "20°C": 0.27},
    )
    r3 = L.execute_seb_edge_stop(
        conn, transport=_refuse_transport, now_utc="2026-12-01T05:06:15Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": bought_shares},
    )
    assert r3["stop_loss"]["skipped"].get("stop_retry_cooldown") == 1
    assert len(sent) == 2

    # 4) 36s later -> FAK partial fill (8.0 of bought_shares) closes cleanly as 'filled' (NOT reconcile_required)!
    partial_sz = 8.0
    def _partial_fak_transport(path, payload):
        sent.append((path, dict(payload)))
        return {
            "ok": True,
            "accepted": True,
            "exchange_post_started": True,
            "orderID": "ex_fak_part_1",
            "status": "matched",
            "size_matched": partial_sz,
            "matched_notional_usdc": round(partial_sz * float(payload["price"]), 6),
        }

    r4 = L.execute_seb_edge_stop(
        conn, transport=_partial_fak_transport, now_utc="2026-12-01T05:06:36Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": bought_shares},
    )
    assert r4["stop_loss"]["filled"] == 1
    row_intent = conn.execute(
        "SELECT state, requested_size FROM basket_target_order_intents WHERE order_intent_id=?",
        (sent[-1][1]["order_intent_id"],),
    ).fetchone()
    assert row_intent[0] == "filled"
    assert abs(float(row_intent[1]) - partial_sz) < 1e-6

    # 5) Remaining shares immediately exitable on next pass without counting partial fill against failure cap!
    rem = round(bought_shares - partial_sz, 2)
    r5 = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T05:06:46Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda tok: {"ok": True, "shares": rem},
    )
    assert r5["stop_loss"]["filled"] == 1
    assert abs(float(sent[-1][1]["size"]) - rem) < 1e-6


def test_stop_loss_cancels_resting_recycle998_offer_before_selling(tmp_path, monkeypatch) -> None:
    """Before sending SELL_STOP, seb_edge_stop must cancel any resting recycle998 0.999 GTC
    offer on the same token so exchange share locks never reject the stop-loss sell."""
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(exit_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    asks_11 = {"<=18°C": 0.05, "19°C": 0.14, "20°C": 0.39, "21°C": 0.42, "22°C": 0.12, "23°C": 0.06, ">=24°C": 0.04}
    bids_11 = {b: max(0.01, round(v - 0.03, 2)) for b, v in asks_11.items()}
    conn, p0_sha = _seed_store(
        tmp_path, mu_fut_c=20.0, sigma_fut_c=0.45, evidence_hour=11, asks=asks_11, bids=bids_11,
    )
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "enable_stop_loss": True,
        "enable_overpriced_tp": False,
    }
    sent: list[tuple[str, dict]] = []
    rec_buy = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent), now_utc="2026-12-01T03:06:10Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_buy["filled"] == 1
    tok = sent[0][1]["token_id"]
    bought_shares = float(sent[0][1]["size"])

    # Plant a resting recycle998 0.999 GTC sell locking those exact shares.
    exit_orders.send_exit_sell(
        conn, lane="recycle998", intent_id="recycle998_lock_test_1",
        station_id="ZUUU", event_date="2026-12-01", settlement_timezone="Asia/Shanghai",
        bucket="20°C", token_id=tok, price=0.999, shares=bought_shares,
        order_type="GTC", post_only=False, tick_size=0.001,
        intent_body={"rule": "certain_win_recycle_resting_0999_v6"},
        transport=lambda _p, _pl: {"ok": True, "orderID": "0xrec_lock_1", "status": "live"},
        live_submit_authorized=True,
    )

    # Hour 13: dual models invalidate 20°C -> SELL_STOP triggers.
    _insert_p1_envelope(
        conn, checkpoint_id="p1_test_h13_rec_cancel", station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        decision_at_utc="2026-12-01T05:05:00Z", fresh_until_utc="2026-12-01T07:05:00Z",
        evidence_hour=13, mu_fut_c=21.8, sigma_fut_c=0.45, p0_root_sha=p0_sha,
    )
    asks_13 = {"<=18°C": 0.02, "19°C": 0.05, "20°C": 0.08, "21°C": 0.45, "22°C": 0.20, "23°C": 0.08, ">=24°C": 0.04}
    bids_13 = {"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.06, "21°C": 0.42, "22°C": 0.17, "23°C": 0.05, ">=24°C": 0.02}
    _insert_ws_snapshot(
        conn, seq=2, station="ZUUU", day="2026-12-01", tz="Asia/Shanghai",
        observed_at="2026-12-01T05:05:50Z", asks=asks_13, bids=bids_13,
    )

    events_order: list[str] = []

    class _CancelClient:
        def cancel_order(self, payload):
            events_order.append(f"cancel:{payload['order_id']}")
            return {"ok": True}

        def lookup_exchange_order(self, payload):
            events_order.append(f"lookup:{payload['order_id']}")
            return {"ok": True, "status": "canceled", "response": {"id": payload["order_id"], "status": "canceled", "size_matched": 0}}

    def _recording_fill(path, payload):
        events_order.append(f"sell:{payload['order_type']}")
        return _fill_transport(sent)(path, payload)

    rec_stop = L.execute_seb_edge_stop(
        conn, transport=_recording_fill, now_utc="2026-12-01T05:06:00Z",
        live_submit_authorized=True, settings=cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None, position_reader=lambda t: {"ok": True, "shares": bought_shares},
        cancel_client=_CancelClient(),
    )
    assert rec_stop["stop_loss"]["filled"] == 1
    assert events_order == ["cancel:0xrec_lock_1", "lookup:0xrec_lock_1", "sell:FAK"]
    rec_state = conn.execute(
        "SELECT state FROM basket_target_order_intents WHERE order_intent_id='recycle998_lock_test_1'"
    ).fetchone()[0]
    assert rec_state == "cancelled"


def test_sw2_steady_ask_depth_wall_penalty_helper():
    """SW2: 1-DOF dimensionless seller-wall elasticity activates ONLY in STEADY above 5*stake."""
    # Thin book (<= 5 * 3.0 = 15.0) -> 0 penalty
    assert L.steady_ask_depth_wall_penalty(
        seb_regime=L.REGIME_STEADY, ask_depth_usdc=8.0, stake_usdc=3.0, wall_k=0.08
    ) == 0.0
    assert L.steady_ask_depth_wall_penalty(
        seb_regime=L.REGIME_STEADY, ask_depth_usdc=15.0, stake_usdc=3.0, wall_k=0.08
    ) == 0.0
    # Thick wall in STEADY -> smooth logarithmic elasticity
    pen_61 = L.steady_ask_depth_wall_penalty(
        seb_regime=L.REGIME_STEADY, ask_depth_usdc=61.4, stake_usdc=3.0, wall_k=0.08
    )
    assert abs(pen_61 - round(0.08 * math.log(61.4 / 15.0), 6)) < 1e-9
    assert 0.11 < pen_61 < 0.12
    # Dimensionless scaling: doubling stake doubles free-depth reference (15 -> 30)
    assert L.steady_ask_depth_wall_penalty(
        seb_regime=L.REGIME_STEADY, ask_depth_usdc=30.0, stake_usdc=6.0, wall_k=0.08
    ) == 0.0
    assert L.steady_ask_depth_wall_penalty(
        seb_regime=L.REGIME_STEADY, ask_depth_usdc=60.0, stake_usdc=6.0, wall_k=0.08
    ) == L.steady_ask_depth_wall_penalty(
        seb_regime=L.REGIME_STEADY, ask_depth_usdc=30.0, stake_usdc=3.0, wall_k=0.08
    )
    # Option-1: LOCK_CAP and SURGE_SWING are both exempt (SW2 seller-wall applies strictly to STEADY)
    assert L.steady_ask_depth_wall_penalty(
        seb_regime=L.REGIME_LOCK_CAP, ask_depth_usdc=200.0, stake_usdc=3.0, wall_k=0.08
    ) == 0.0
    assert L.steady_ask_depth_wall_penalty(
        seb_regime=L.REGIME_SURGE_SWING, ask_depth_usdc=61.4, stake_usdc=3.0, wall_k=0.08
    ) == 0.0
    # wall_k=0 disables cleanly
    assert L.steady_ask_depth_wall_penalty(
        seb_regime=L.REGIME_STEADY, ask_depth_usdc=200.0, stake_usdc=3.0, wall_k=0.0
    ) == 0.0


def test_sw2_select_action_blocks_thin_steady_wall_allows_huge_edge_and_exempts_surge():
    """End-to-end selector check for SW2: blocks thin STEADY wall sweeps, passes huge edge & SURGE."""
    ordered = ["<=17°C", "18°C", ">=19°C"]
    geom = finite_geometry(ordered, {"<=17°C": [None, 17.5], "18°C": [17.5, 18.5], ">=19°C": [18.5, None]})
    base_cfg = {
        "stake_usdc": 3.0,
        "open_peak_edge_floor": 0.0,
        "edge_catalyst": 0.085,
        "edge_surge": 0.115,
        "edge_steady": 0.135,
        "edge_late_lock": 0.070,
        "knife_edge_penalty_k": 0.0,
        "uncensored_sigma_penalty_k": 0.0,
        "steady_ask_depth_wall_k": 0.08,
        "steady_min_kelly_f": 0.0,
        "require_bayes_product_dominance_1b": False,
        "spread_penalty_k": 0.35,
        "spread_free_allowance": 0.04,
        "min_ask": 0.18,
        "max_ask": 0.76,
        "max_spread": 0.18,
        "min_p_exec_mode": 0.32,
        "comode_max_gap": 0.0,
        "min_model_confirm_edge": 0.04,
        "enable_2b_cover": False,
        "enable_maker_wide": False,
    }

    def _mk_book(ask: float, bid: float, ask_depth_usdc: float) -> list[dict]:
        shares = round(ask_depth_usdc / ask, 4)
        return [
            {"bucket": "<=17°C", "ask_levels": [{"price": 0.15, "shares": 20.0}], "bid_levels": [{"price": 0.12, "shares": 20.0}]},
            {"bucket": "18°C", "ask_levels": [{"price": ask, "shares": shares}], "bid_levels": [{"price": bid, "shares": 20.0}]},
            {"bucket": ">=19°C", "ask_levels": [{"price": 0.55, "shares": 20.0}], "bid_levels": [{"price": 0.50, "shares": 20.0}]},
        ]

    # Case 1: STEADY + thin book ($10) + adj_edge=0.19 -> PASS (0 wall penalty)
    belief_steady = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.15, "18°C": 0.48, ">=19°C": 0.37},
        p_seb={"<=17°C": 0.15, "18°C": 0.48, ">=19°C": 0.37},
        mu_fut_c=18.0, tau=0.35, rad_forcing_c=0.0, wind_forcing_c=0.0,
    )
    assert belief_steady is not None
    res_thin = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_steady,
        book_buckets=_mk_book(0.29, 0.25, 10.0), local_hour=10, cfg=base_cfg,
    )
    assert res_thin["selected"] is not None
    assert res_thin["selected"]["steady_wall_penalty"] == 0.0
    assert res_thin["selected"]["req_edge"] == 0.135

    # Case 2: Same STEADY + thick $61.4 wall (replicates Dec 13 LLBG H10) -> BLOCKED (0.19 < 0.135 + 0.1128)
    res_wall_block = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_steady,
        book_buckets=_mk_book(0.29, 0.25, 61.4), local_hour=10, cfg=base_cfg,
    )
    assert res_wall_block["selected"] is None
    assert str(res_wall_block["refusal"]).startswith("adj_edge_below_req:")
    assert res_wall_block["best_raw"]["steady_wall_penalty"] > 0.11
    assert res_wall_block["best_raw"]["req_edge"] > 0.245

    # Case 3: Continuous (NOT hard cut) -> huge edge (0.58 - 0.29 = 0.29 > 0.248) STILL PASSES through $61.4 wall
    belief_huge = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.12, "18°C": 0.58, ">=19°C": 0.30},
        p_seb={"<=17°C": 0.12, "18°C": 0.58, ">=19°C": 0.30},
        mu_fut_c=18.0, tau=0.35, rad_forcing_c=0.0, wind_forcing_c=0.0,
    )
    assert belief_huge is not None
    res_huge_pass = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_huge,
        book_buckets=_mk_book(0.29, 0.25, 61.4), local_hour=10, cfg=base_cfg,
    )
    assert res_huge_pass["selected"] is not None
    assert res_huge_pass["selected"]["steady_wall_penalty"] > 0.11

    # Case 4: SURGE_SWING with $100 wall -> exempt under Option-1 STEADY-only wall penalty (0 wall penalty, passes at 0.115 base req)
    belief_surge = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.15, "18°C": 0.48, ">=19°C": 0.37},
        p_seb={"<=17°C": 0.15, "18°C": 0.48, ">=19°C": 0.37},
        mu_fut_c=18.0, tau=0.35, rad_forcing_c=0.35, wind_forcing_c=0.10, p0_mu_c=17.5,
    )
    assert belief_surge is not None
    res_surge = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_surge,
        book_buckets=_mk_book(0.29, 0.25, 100.0), local_hour=10, cfg=base_cfg,
    )
    assert res_surge["selected"] is not None
    assert res_surge["selected"]["seb_regime"] == L.REGIME_SURGE_SWING
    assert res_surge["selected"]["steady_wall_penalty"] == 0.0
    assert res_surge["selected"]["req_edge"] == pytest.approx(0.115, abs=1e-6)

    # Case 5: LOCK_CAP with $100 wall -> remains EXEMPT (0 wall penalty, passes at 0.085 base req)
    belief_lock = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.55, "18°C": 0.30, ">=19°C": 0.15},
        p_seb={"<=17°C": 0.55, "18°C": 0.30, ">=19°C": 0.15},
        mu_fut_c=17.0, tau=0.65, p_peak_locked=0.80,
    )
    assert belief_lock is not None
    lock_book = [
        {"bucket": "<=17°C", "ask_levels": [{"price": 0.40, "shares": 250.0}], "bid_levels": [{"price": 0.36, "shares": 20.0}]},
        {"bucket": "18°C", "ask_levels": [{"price": 0.35, "shares": 20.0}], "bid_levels": [{"price": 0.31, "shares": 20.0}]},
        {"bucket": ">=19°C", "ask_levels": [{"price": 0.25, "shares": 20.0}], "bid_levels": [{"price": 0.21, "shares": 20.0}]},
    ]
    res_lock = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_lock,
        book_buckets=lock_book, local_hour=14, cfg=base_cfg,
    )
    assert res_lock["selected"] is not None
    assert res_lock["selected"]["seb_regime"] == L.REGIME_LOCK_CAP
    assert res_lock["selected"]["steady_wall_penalty"] == 0.0
    assert res_lock["selected"]["req_edge"] == 0.085


def test_t3_prepeak_horizon_penalty_formula_and_surge_exemption():
    """T3 1-DOF continuous pre-peak horizon elasticity: STEADY/LOCK_CAP only, h2p > 3.0h."""
    # At or below 3.0h anchor (including post-peak negative h2p): 0 penalty
    assert L.prepeak_horizon_penalty(
        seb_regime=L.REGIME_STEADY, hours_to_peak=3.0, horizon_k=0.025
    ) == 0.0
    assert L.prepeak_horizon_penalty(
        seb_regime=L.REGIME_LOCK_CAP, hours_to_peak=1.5, horizon_k=0.025
    ) == 0.0
    assert L.prepeak_horizon_penalty(
        seb_regime=L.REGIME_STEADY, hours_to_peak=-1.0, horizon_k=0.025
    ) == 0.0
    # Missing / non-finite h2p or k <= 0 disables cleanly
    assert L.prepeak_horizon_penalty(
        seb_regime=L.REGIME_STEADY, hours_to_peak=None, horizon_k=0.025
    ) == 0.0
    assert L.prepeak_horizon_penalty(
        seb_regime=L.REGIME_STEADY, hours_to_peak=5.0, horizon_k=0.0
    ) == 0.0
    # STEADY & LOCK_CAP above 3.0h: smooth linear 0.025 * (h2p - 3.0)
    assert L.prepeak_horizon_penalty(
        seb_regime=L.REGIME_STEADY, hours_to_peak=5.0, horizon_k=0.025
    ) == 0.05
    assert L.prepeak_horizon_penalty(
        seb_regime=L.REGIME_LOCK_CAP, hours_to_peak=5.44, horizon_k=0.025
    ) == round(0.025 * 2.44, 6)
    # CAND-1: SURGE_SWING is no longer exempt from T3 pre-peak horizon elasticity
    assert L.prepeak_horizon_penalty(
        seb_regime=L.REGIME_SURGE_SWING, hours_to_peak=5.8, horizon_k=0.025
    ) == round(0.025 * 2.8, 6)


def test_t3_select_action_defers_thin_early_non_surge_allows_midday_huge_edge_and_surge():
    """End-to-end selector check for T3: blocks thin early STEADY/LOCK_CAP, passes h2p<=3h, huge edge & SURGE."""
    ordered = ["<=17°C", "18°C", ">=19°C"]
    geom = finite_geometry(ordered, {"<=17°C": [None, 17.5], "18°C": [17.5, 18.5], ">=19°C": [18.5, None]})
    base_cfg = {
        "stake_usdc": 3.0,
        "open_peak_edge_floor": 0.0,
        "edge_catalyst": 0.085,
        "edge_surge": 0.115,
        "edge_steady": 0.135,
        "edge_late_lock": 0.070,
        "knife_edge_penalty_k": 0.0,
        "uncensored_sigma_penalty_k": 0.0,
        "steady_ask_depth_wall_k": 0.0,
        "prepeak_horizon_penalty_k": 0.025,
        "steady_min_kelly_f": 0.0,
        "require_bayes_product_dominance_1b": False,
        "spread_penalty_k": 0.35,
        "spread_free_allowance": 0.04,
        "min_ask": 0.18,
        "max_ask": 0.76,
        "max_spread": 0.18,
        "min_p_exec_mode": 0.32,
        "comode_max_gap": 0.0,
        "min_model_confirm_edge": 0.04,
        "enable_2b_cover": False,
        "enable_maker_wide": False,
    }
    book = [
        {"bucket": "<=17°C", "ask_levels": [{"price": 0.15, "shares": 20.0}], "bid_levels": [{"price": 0.12, "shares": 20.0}]},
        {"bucket": "18°C", "ask_levels": [{"price": 0.31, "shares": 30.0}], "bid_levels": [{"price": 0.27, "shares": 20.0}]},
        {"bucket": ">=19°C", "ask_levels": [{"price": 0.55, "shares": 20.0}], "bid_levels": [{"price": 0.50, "shares": 20.0}]},
    ]
    # adj_edge = 0.47 - 0.31 = 0.16 (passes 0.135 base, fails 0.135 + 0.05 = 0.185 at h2p=5.0)
    belief_steady = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.15, "18°C": 0.47, ">=19°C": 0.38},
        p_seb={"<=17°C": 0.15, "18°C": 0.47, ">=19°C": 0.38},
        mu_fut_c=18.0, tau=0.25, rad_forcing_c=0.0, wind_forcing_c=0.0,
    )
    assert belief_steady is not None

    # Case 1: Early STEADY (h2p=5.0) -> blocked (0.16 < 0.185)
    res_early_block = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_steady, book_buckets=book,
        local_hour=9, hours_to_peak=5.0, cfg=base_cfg,
    )
    assert res_early_block["selected"] is None
    assert str(res_early_block["refusal"]).startswith("adj_edge_below_req:")
    assert res_early_block["best_raw"]["prepeak_horizon_penalty"] == 0.05
    assert res_early_block["best_raw"]["req_edge"] == 0.185

    # Case 2: Same STEADY 2 hours later (h2p=3.0) -> PASSES with 0 penalty
    res_midday_pass = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_steady, book_buckets=book,
        local_hour=11, hours_to_peak=3.0, cfg=base_cfg,
    )
    assert res_midday_pass["selected"] is not None
    assert res_midday_pass["selected"]["prepeak_horizon_penalty"] == 0.0
    assert res_midday_pass["selected"]["req_edge"] == 0.135

    # Case 3: Early STEADY (h2p=5.0) with huge edge (0.55 - 0.31 = 0.24 >= 0.185) -> PASSES
    belief_huge = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.12, "18°C": 0.55, ">=19°C": 0.33},
        p_seb={"<=17°C": 0.12, "18°C": 0.55, ">=19°C": 0.33},
        mu_fut_c=18.0, tau=0.25, rad_forcing_c=0.0, wind_forcing_c=0.0,
    )
    assert belief_huge is not None
    res_huge_pass = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_huge, book_buckets=book,
        local_hour=9, hours_to_peak=5.0, cfg=base_cfg,
    )
    assert res_huge_pass["selected"] is not None
    assert res_huge_pass["selected"]["prepeak_horizon_penalty"] == 0.05
    assert res_huge_pass["selected"]["req_edge"] == 0.185

    # Case 4: Early SURGE_SWING (h2p=5.5) -> CAND-1 applies T3 (+0.0625 -> req 0.1775),
    #         blocking thin edge (0.16 < 0.1775), while strong SURGE edge (0.24 >= 0.1775) still passes!
    belief_surge = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.15, "18°C": 0.47, ">=19°C": 0.38},
        p_seb={"<=17°C": 0.15, "18°C": 0.47, ">=19°C": 0.38},
        mu_fut_c=18.0, tau=0.25, rad_forcing_c=0.35, wind_forcing_c=0.10, p0_mu_c=17.5,
    )
    assert belief_surge is not None
    res_surge_thin = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_surge, book_buckets=book,
        local_hour=9, hours_to_peak=5.5, cfg=base_cfg,
    )
    assert res_surge_thin["selected"] is None
    assert res_surge_thin["best_raw"]["seb_regime"] == L.REGIME_SURGE_SWING
    assert res_surge_thin["best_raw"]["prepeak_horizon_penalty"] == 0.0625
    assert res_surge_thin["best_raw"]["req_edge"] == 0.1775

    belief_surge_strong = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.12, "18°C": 0.55, ">=19°C": 0.33},
        p_seb={"<=17°C": 0.12, "18°C": 0.55, ">=19°C": 0.33},
        mu_fut_c=18.0, tau=0.25, rad_forcing_c=0.35, wind_forcing_c=0.10, p0_mu_c=17.5,
    )
    assert belief_surge_strong is not None
    res_surge_strong = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_surge_strong, book_buckets=book,
        local_hour=9, hours_to_peak=5.5, cfg=base_cfg,
    )
    assert res_surge_strong["selected"] is not None
    assert res_surge_strong["selected"]["seb_regime"] == L.REGIME_SURGE_SWING
    assert res_surge_strong["selected"]["prepeak_horizon_penalty"] == 0.0625
    assert res_surge_strong["selected"]["req_edge"] == 0.1775

    # Case 5: Early LOCK_CAP (b0 floor, h2p=5.0) -> penalized (0.085 + 0.05 = 0.135)
    book_b0 = [
        {"bucket": "<=17°C", "ask_levels": [{"price": 0.50, "shares": 20.0}], "bid_levels": [{"price": 0.46, "shares": 20.0}]},
        {"bucket": "18°C", "ask_levels": [{"price": 0.35, "shares": 20.0}], "bid_levels": [{"price": 0.31, "shares": 20.0}]},
        {"bucket": ">=19°C", "ask_levels": [{"price": 0.15, "shares": 20.0}], "bid_levels": [{"price": 0.12, "shares": 20.0}]},
    ]
    belief_lock = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.61, "18°C": 0.29, ">=19°C": 0.10},
        p_seb={"<=17°C": 0.61, "18°C": 0.29, ">=19°C": 0.10},
        mu_fut_c=17.0, tau=0.25, p_peak_locked=0.72,
    )
    assert belief_lock is not None
    # edge = 0.61 - 0.50 = 0.11 (< 0.085 + 0.05 = 0.135) -> blocked at h2p=5.0, passes at h2p=2.5
    res_lock_early = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_lock, book_buckets=book_b0,
        local_hour=9, hours_to_peak=5.0, cfg=base_cfg,
    )
    assert res_lock_early["selected"] is None
    assert res_lock_early["best_raw"]["seb_regime"] == L.REGIME_LOCK_CAP
    assert res_lock_early["best_raw"]["prepeak_horizon_penalty"] == 0.05
    assert res_lock_early["best_raw"]["req_edge"] == 0.135
    res_lock_later = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=belief_lock, book_buckets=book_b0,
        local_hour=12, hours_to_peak=2.5, cfg=base_cfg,
    )
    assert res_lock_later["selected"] is not None
    assert res_lock_later["selected"]["prepeak_horizon_penalty"] == 0.0
    assert res_lock_later["selected"]["req_edge"] == 0.085


def test_steady_min_kelly_edge_floor_formula_and_regime_exemptions():
    """1-DOF dimensionless binary Full-Kelly edge floor: STEADY only, k * (1 - ask)."""
    assert L.steady_min_kelly_edge_floor(
        seb_regime=L.REGIME_STEADY, best_ask=0.30, min_kelly_f=0.30
    ) == 0.21
    assert L.steady_min_kelly_edge_floor(
        seb_regime=L.REGIME_STEADY, best_ask=0.55, min_kelly_f=0.30
    ) == 0.135
    assert L.steady_min_kelly_edge_floor(
        seb_regime=L.REGIME_STEADY, best_ask=0.20, min_kelly_f=0.30
    ) == 0.24
    # All 3 regimes (STEADY / LOCK_CAP / SURGE_SWING) share the uniform binary Kelly floor (Plan A / G1)
    assert L.steady_min_kelly_edge_floor(
        seb_regime=L.REGIME_LOCK_CAP, best_ask=0.30, min_kelly_f=0.30
    ) == 0.21
    assert L.steady_min_kelly_edge_floor(
        seb_regime=L.REGIME_SURGE_SWING, best_ask=0.30, min_kelly_f=0.30
    ) == 0.21
    # Disabled or invalid ask cleanly returns 0.0
    assert L.steady_min_kelly_edge_floor(
        seb_regime=L.REGIME_STEADY, best_ask=0.30, min_kelly_f=0.0
    ) == 0.0
    assert L.steady_min_kelly_edge_floor(
        seb_regime=L.REGIME_STEADY, best_ask=None, min_kelly_f=0.30
    ) == 0.0


def test_steady_min_kelly_select_action_blocks_midprice_trap_keeps_high_ask_and_non_stacking():
    """End-to-end selector check for STEADY Kelly floor (k=0.30):
    1) Blocks mid-price low-conviction STEADY (ask=0.30, p_exec=0.49, adj_edge=0.19 < 0.21).
    2) Passes strong-edge STEADY at same ask (p_exec=0.52, adj_edge=0.22 >= 0.21).
    3) Zero extra burden at high ask >= 0.55 (0.30*(1-0.56)=0.132 < 0.135 -> req_edge stays 0.135).
    4) Non-stacking with SW2 wall: req_edge = max(base + wall, kelly_floor), never summed.
    5) SURGE_SWING / LOCK_CAP strictly exempt.
    """
    ordered = ["<=17°C", "18°C", ">=19°C"]
    geom = finite_geometry(ordered, {"<=17°C": [None, 17.5], "18°C": [17.5, 18.5], ">=19°C": [18.5, None]})
    base_cfg = {
        "stake_usdc": 3.0,
        "open_peak_edge_floor": 0.0,
        "edge_catalyst": 0.085,
        "edge_surge": 0.115,
        "edge_steady": 0.135,
        "edge_late_lock": 0.070,
        "knife_edge_penalty_k": 0.0,
        "uncensored_sigma_penalty_k": 0.0,
        "steady_ask_depth_wall_k": 0.08,
        "prepeak_horizon_penalty_k": 0.0,
        "steady_min_kelly_f": 0.30,
        "require_bayes_product_dominance_1b": False,
        "spread_penalty_k": 0.35,
        "spread_free_allowance": 0.04,
        "min_ask": 0.18,
        "max_ask": 0.76,
        "max_spread": 0.18,
        "min_p_exec_mode": 0.32,
        "comode_max_gap": 0.0,
        "min_model_confirm_edge": 0.04,
        "enable_2b_cover": False,
        "enable_maker_wide": False,
    }

    def _mk_book(ask: float, bid: float, depth_usd: float = 10.0) -> list[dict]:
        return [
            {"bucket": "<=17°C", "ask_levels": [{"price": 0.15, "shares": 20.0}], "bid_levels": [{"price": 0.12, "shares": 20.0}]},
            {"bucket": "18°C", "ask_levels": [{"price": ask, "shares": round(depth_usd / ask, 4)}], "bid_levels": [{"price": bid, "shares": 20.0}]},
            {"bucket": ">=19°C", "ask_levels": [{"price": 0.55, "shares": 20.0}], "bid_levels": [{"price": 0.50, "shares": 20.0}]},
        ]

    # 1) Mid-price low-conviction STEADY (ask=0.30, p_exec=0.49, adj_edge=0.19 < 0.21) -> BLOCKED
    b_trap = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.21, "18°C": 0.49, ">=19°C": 0.30},
        p_seb={"<=17°C": 0.21, "18°C": 0.49, ">=19°C": 0.30},
        mu_fut_c=18.0, tau=0.45, rad_forcing_c=0.0, wind_forcing_c=0.0,
    )
    assert b_trap is not None
    r_trap = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=b_trap, book_buckets=_mk_book(0.30, 0.26), local_hour=12, cfg=base_cfg,
    )
    assert r_trap["selected"] is None
    assert r_trap["best_raw"]["steady_kelly_floor"] == 0.21
    assert r_trap["best_raw"]["req_edge"] == 0.21

    # 2) Higher conviction at same ask=0.30 (p_exec=0.52, adj_edge=0.22 >= 0.21) -> PASSES
    b_ok = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.18, "18°C": 0.52, ">=19°C": 0.30},
        p_seb={"<=17°C": 0.18, "18°C": 0.52, ">=19°C": 0.30},
        mu_fut_c=18.0, tau=0.45, rad_forcing_c=0.0, wind_forcing_c=0.0,
    )
    assert b_ok is not None
    r_ok = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=b_ok, book_buckets=_mk_book(0.30, 0.26), local_hour=12, cfg=base_cfg,
    )
    assert r_ok["selected"] is not None
    assert r_ok["selected"]["steady_kelly_floor"] == 0.21
    assert r_ok["selected"]["req_edge"] == 0.21

    # 3) High-ask favorite (ask=0.56, p_exec=0.72, adj_edge=0.16): floor=0.132 < 0.135 -> req_edge stays 0.135
    b_fav = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.13, "18°C": 0.72, ">=19°C": 0.15},
        p_seb={"<=17°C": 0.13, "18°C": 0.72, ">=19°C": 0.15},
        mu_fut_c=18.0, tau=0.45, rad_forcing_c=0.0, wind_forcing_c=0.0,
    )
    assert b_fav is not None
    r_fav = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=b_fav, book_buckets=_mk_book(0.56, 0.52), local_hour=12, cfg=base_cfg,
    )
    assert r_fav["selected"] is not None
    assert r_fav["selected"]["steady_kelly_floor"] == 0.132
    assert r_fav["selected"]["req_edge"] == 0.135

    # 4) Non-stacking with SW2 wall ($61.4 wall -> base+wall=0.2478 > floor=0.21 -> req_edge=0.2478, NOT 0.2478+0.21)
    r_wall = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=b_ok, book_buckets=_mk_book(0.30, 0.26, depth_usd=61.4), local_hour=12, cfg=base_cfg,
    )
    assert r_wall["selected"] is None
    assert r_wall["best_raw"]["steady_kelly_floor"] == 0.21
    assert r_wall["best_raw"]["req_edge"] == pytest.approx(0.135 + r_wall["best_raw"]["steady_wall_penalty"], abs=1e-6)

    # 5) SURGE_SWING at ask=0.30 -> shares uniform Kelly floor (Plan A / G1):
    #    blocks thin-edge 0.19 < 0.21 trap, passes strong-edge 0.22 >= 0.21, and natively falls through to TAKER_2B!
    b_surge = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.21, "18°C": 0.49, ">=19°C": 0.30},
        p_seb={"<=17°C": 0.21, "18°C": 0.49, ">=19°C": 0.30},
        mu_fut_c=18.0, tau=0.45, rad_forcing_c=0.35, wind_forcing_c=0.10, p0_mu_c=17.5,
    )
    assert b_surge is not None
    r_surge = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=b_surge, book_buckets=_mk_book(0.30, 0.26), local_hour=12, cfg=base_cfg,
    )
    assert r_surge["selected"] is None
    assert r_surge["best_raw"]["seb_regime"] == L.REGIME_SURGE_SWING
    assert r_surge["best_raw"]["steady_kelly_floor"] == 0.21
    assert r_surge["best_raw"]["req_edge"] == 0.21

    b_surge_ok = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.18, "18°C": 0.52, ">=19°C": 0.30},
        p_seb={"<=17°C": 0.18, "18°C": 0.52, ">=19°C": 0.30},
        mu_fut_c=18.0, tau=0.45, rad_forcing_c=0.35, wind_forcing_c=0.10, p0_mu_c=17.5,
    )
    assert b_surge_ok is not None
    r_surge_ok = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=b_surge_ok, book_buckets=_mk_book(0.30, 0.26), local_hour=12, cfg=base_cfg,
    )
    assert r_surge_ok["selected"] is not None
    assert r_surge_ok["selected"]["seb_regime"] == L.REGIME_SURGE_SWING
    assert r_surge_ok["selected"]["req_edge"] == 0.21

    # Native TAKER_2B fallback when SURGE_SWING 1B is blocked by Kelly floor at tau>=0.45
    cfg_2b = {**base_cfg, "enable_2b_cover": True, "min_hour_2b": 0, "min_tau_2b": 0.45}
    book_2b_fb = [
        {"bucket": "<=17°C", "ask_levels": [{"price": 0.15, "shares": 20.0}], "bid_levels": [{"price": 0.12, "shares": 20.0}]},
        {"bucket": "18°C", "ask_levels": [{"price": 0.30, "shares": 20.0}], "bid_levels": [{"price": 0.26, "shares": 20.0}]},
        {"bucket": ">=19°C", "ask_levels": [{"price": 0.32, "shares": 20.0}], "bid_levels": [{"price": 0.28, "shares": 20.0}]},
    ]
    r_surge_2b = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=b_surge, book_buckets=book_2b_fb, local_hour=12, cfg=cfg_2b,
    )
    assert r_surge_2b["selected"] is not None
    assert r_surge_2b["selected"]["execution_mode"] == L.MODE_TAKER_2B
    assert set(r_surge_2b["selected"]["buckets"]) == {"18°C", ">=19°C"}

    # 6) LOCK_CAP shares binary Kelly floor (B1_LOCK_KELLY_028): blocks thin-edge mid-ask lock trap (0.09 < 0.159),
    #    while passing strong-conviction lock (0.20 >= 0.12)
    b_lock_trap = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.56, "18°C": 0.30, ">=19°C": 0.14},
        p_seb={"<=17°C": 0.56, "18°C": 0.30, ">=19°C": 0.14},
        mu_fut_c=17.0, tau=0.80, p_peak_locked=0.82,
    )
    assert b_lock_trap is not None
    lock_book_trap = [
        {"bucket": "<=17°C", "ask_levels": [{"price": 0.47, "shares": 20.0}], "bid_levels": [{"price": 0.43, "shares": 20.0}]},
        {"bucket": "18°C", "ask_levels": [{"price": 0.35, "shares": 20.0}], "bid_levels": [{"price": 0.31, "shares": 20.0}]},
        {"bucket": ">=19°C", "ask_levels": [{"price": 0.18, "shares": 20.0}], "bid_levels": [{"price": 0.14, "shares": 20.0}]},
    ]
    r_lock_trap = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=b_lock_trap, book_buckets=lock_book_trap, local_hour=15, cfg=base_cfg,
    )
    assert r_lock_trap["selected"] is None
    assert r_lock_trap["best_raw"]["seb_regime"] == L.REGIME_LOCK_CAP
    assert r_lock_trap["best_raw"]["steady_kelly_floor"] == pytest.approx(0.159, abs=1e-6)
    assert r_lock_trap["best_raw"]["req_edge"] == pytest.approx(0.159, abs=1e-6)

    b_lock_ok = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered, geometry=geom,
        p1_probabilities={"<=17°C": 0.80, "18°C": 0.15, ">=19°C": 0.05},
        p_seb={"<=17°C": 0.80, "18°C": 0.15, ">=19°C": 0.05},
        mu_fut_c=17.0, tau=0.80, p_peak_locked=0.82,
    )
    assert b_lock_ok is not None
    lock_book_ok = [
        {"bucket": "<=17°C", "ask_levels": [{"price": 0.60, "shares": 20.0}], "bid_levels": [{"price": 0.56, "shares": 20.0}]},
        {"bucket": "18°C", "ask_levels": [{"price": 0.25, "shares": 20.0}], "bid_levels": [{"price": 0.21, "shares": 20.0}]},
        {"bucket": ">=19°C", "ask_levels": [{"price": 0.15, "shares": 20.0}], "bid_levels": [{"price": 0.11, "shares": 20.0}]},
    ]
    r_lock_ok = L.select_seb_bsm_p1_action(
        ordered_buckets=ordered, belief=b_lock_ok, book_buckets=lock_book_ok, local_hour=15, cfg=base_cfg,
    )
    assert r_lock_ok["selected"] is not None
    assert r_lock_ok["selected"]["seb_regime"] == L.REGIME_LOCK_CAP
    assert r_lock_ok["selected"]["steady_kelly_floor"] == pytest.approx(0.12, abs=1e-6)
    assert r_lock_ok["selected"]["req_edge"] == pytest.approx(0.12, abs=1e-6)


def test_madis_soft_bucket_exceeded_refusal_since_awc_and_fail_soft() -> None:
    """A1: Soft-path MADIS 5m guard only triggers on fresh qc_eligible=1 rows strictly after latest AWC."""
    from bayes_basket_target.lane_common import madis_soft_bucket_exceeded_refusal

    conn = sqlite3.connect(":memory:")
    # 1) Fail-soft when tables do not exist
    assert madis_soft_bucket_exceeded_refusal(
        conn, station_id="KLGA", bucket_upper_c=10.8333, now_utc="2026-12-09T17:41:55Z"
    ) is None

    conn.execute(
        "CREATE TABLE reported_trajectory_observations ("
        " station_id TEXT, source_lane TEXT, valid_at TEXT, canonical_committed_at TEXT)"
    )
    conn.execute(
        "CREATE TABLE reported_trajectory_madis_hfmetar_observations ("
        " station_id TEXT, observed_at_utc TEXT, temperature_c REAL,"
        " qc_eligible INTEGER, canonical_committed_at_utc TEXT)"
    )
    # Latest AWC at 16:51Z
    conn.execute(
        "INSERT INTO reported_trajectory_observations VALUES (?,?,?,?)",
        ("KLGA", "awc", "2026-12-09T16:51:00.000Z", "2026-12-09T16:56:00.000Z"),
    )
    # 2) Pre-AWC MADIS spike (16:40Z, 12.0C) must NOT trigger (prevents whole-day round-up false kills)
    conn.execute(
        "INSERT INTO reported_trajectory_madis_hfmetar_observations VALUES (?,?,?,?,?)",
        ("KLGA", "2026-12-09T16:40:00.000Z", 12.0, 1, "2026-12-09T16:43:00.000Z"),
    )
    assert madis_soft_bucket_exceeded_refusal(
        conn, station_id="KLGA", bucket_upper_c=10.8333, now_utc="2026-12-09T17:41:55Z"
    ) is None

    # 3) Post-AWC MADIS row with qc_eligible=0 must NOT trigger
    conn.execute(
        "INSERT INTO reported_trajectory_madis_hfmetar_observations VALUES (?,?,?,?,?)",
        ("KLGA", "2026-12-09T17:40:00.000Z", 11.999994, 0, "2026-12-09T17:41:00.000Z"),
    )
    assert madis_soft_bucket_exceeded_refusal(
        conn, station_id="KLGA", bucket_upper_c=10.8333, now_utc="2026-12-09T17:41:55Z"
    ) is None

    # 4) Post-AWC fresh qc_eligible=1 MADIS row at 10.999994C (>= 50-51F upper 10.8333C) -> MUST trigger!
    conn.execute(
        "INSERT INTO reported_trajectory_madis_hfmetar_observations VALUES (?,?,?,?,?)",
        ("KLGA", "2026-12-09T17:40:00.000Z", 10.999994, 1, "2026-12-09T17:41:00.000Z"),
    )
    assert madis_soft_bucket_exceeded_refusal(
        conn, station_id="KLGA", bucket_upper_c=10.8333, now_utc="2026-12-09T17:41:55Z"
    ) == "madis_soft_bucket_exceeded"

    # 5) Open upper tail (bucket_upper_c=None) -> never refuses
    assert madis_soft_bucket_exceeded_refusal(
        conn, station_id="KLGA", bucket_upper_c=None, now_utc="2026-12-09T17:41:55Z"
    ) is None

    # 6) Stale MADIS (>20m old at 18:05Z) -> fails soft (returns None)
    assert madis_soft_bucket_exceeded_refusal(
        conn, station_id="KLGA", bucket_upper_c=10.8333, now_utc="2026-12-09T18:05:00Z"
    ) is None

    # 7) Strict as-of: before MADIS committed_at (17:40:30Z < 17:41:00Z) -> must NOT leak future row
    assert madis_soft_bucket_exceeded_refusal(
        conn, station_id="KLGA", bucket_upper_c=10.8333, now_utc="2026-12-09T17:40:30Z"
    ) is None

    # 8) Once newer formal AWC lands at 17:51Z, earlier 17:40Z MADIS is superseded -> returns None
    conn.execute(
        "INSERT INTO reported_trajectory_observations VALUES (?,?,?,?)",
        ("KLGA", "awc", "2026-12-09T17:51:00.000Z", "2026-12-09T17:55:00.000Z"),
    )
    assert madis_soft_bucket_exceeded_refusal(
        conn, station_id="KLGA", bucket_upper_c=10.8333, now_utc="2026-12-09T17:56:00Z"
    ) is None

    # 9) Non-US station with no MADIS rows -> fail-soft None
    assert madis_soft_bucket_exceeded_refusal(
        conn, station_id="LEMD", bucket_upper_c=10.5, now_utc="2026-12-09T17:41:55Z"
    ) is None

    # 10) Historical as-of call must still work when many later-day rows exist in the DB
    for day_off in range(10, 20):
        conn.execute(
            "INSERT INTO reported_trajectory_observations VALUES (?,?,?,?)",
            ("KLGA", "awc", f"2026-12-{day_off}T16:51:00.000Z", f"2026-12-{day_off}T16:55:00.000Z"),
        )
        conn.execute(
            "INSERT INTO reported_trajectory_madis_hfmetar_observations VALUES (?,?,?,?,?)",
            ("KLGA", f"2026-12-{day_off}T17:40:00.000Z", 5.0, 1, f"2026-12-{day_off}T17:41:00.000Z"),
        )
    assert madis_soft_bucket_exceeded_refusal(
        conn, station_id="KLGA", bucket_upper_c=10.8333, now_utc="2026-12-09T17:41:55Z"
    ) == "madis_soft_bucket_exceeded"
    conn.close()


def test_plan_a_bayes_product_dominance_1b_veto_fallthrough_and_stub_cap() -> None:
    """Plan A (0-DOF): solo TAKER_1B requires P1(k*)*q_mid_safe(k*) >= max_{j!=k*} P1(j)*q_mid_safe(j).
    When a rival dominates, TAKER_1B is vetoed and naturally falls through to TAKER_2B; empty-book
    wide stub asks on rivals are spread-capped and must never falsely veto TAKER_1B.
    """
    cfg = {
        **strategy_lanes.SEB_EDGE_STOP_DEFAULT_SETTINGS,
        "require_bayes_product_dominance_1b": True,
        "enable_2b_cover": True,
        "enable_maker_wide": False,
        "max_spread": 0.10,
    }
    # 1) Narrow P1 lead (0.46 vs 0.42) while market prefers 21°C (0.50 vs 0.25):
    #    rival odds ratio = (0.42/0.46) * (0.49/0.24) = 1.864 > 1.0 -> veto 1B, fall through to 2B!
    p1_flip = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.46, "21°C": 0.42, "22°C": 0.08, "23°C": 0.03, ">=24°C": 0.01}
    b_flip = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1_flip, p_seb=p1_flip,
        mu_fut_c=20.4, tau=0.55, p_peak_locked=0.35, sigma_fut_eff_c=0.55,
        hard_excluded_buckets=["<=18°C", "19°C"],
        brake_mode="p1_entropy_brake", brake_entropy_c=0.055,
    )
    assert b_flip is not None and b_flip["mode_bucket"] == "20°C"
    asks_flip = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.24, "21°C": 0.48, "22°C": 0.12, "23°C": 0.05, ">=24°C": 0.02}
    bids_flip = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_flip.items()}
    book_flip = _book_rows(ORDERED_C, asks_flip, bids_flip, depths={"20°C": 25.0, "21°C": 25.0})

    res_fb = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=b_flip, book_buckets=book_flip,
        hard_excluded_buckets=["<=18°C", "19°C"], local_hour=13, cfg=cfg,
    )
    assert res_fb["selected"] is not None
    assert res_fb["selected"]["execution_mode"] == L.MODE_TAKER_2B
    assert res_fb["selected"]["buckets"] == ("20°C", "21°C")
    assert res_fb["best_raw"]["bayes_product_rival_ratio"] > 1.0

    # With 2B disabled, explicit refusal explains the Bayes-product veto
    res_no2b = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=b_flip, book_buckets=book_flip,
        hard_excluded_buckets=["<=18°C", "19°C"], local_hour=13, cfg={**cfg, "enable_2b_cover": False},
    )
    assert res_no2b["selected"] is None
    assert str(res_no2b["refusal"]).startswith("mode_bayes_product_dominated:")

    # 2) Strong unimodal P1 lead (0.68 vs 0.18) with aligned/moderate rival -> ratio <= 1.0 -> TAKER_1B passes!
    p1_dom = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.68, "21°C": 0.18, "22°C": 0.09, "23°C": 0.03, ">=24°C": 0.02}
    b_dom = L.compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ORDERED_C, geometry=GEOM_C, p1_probabilities=p1_dom, p_seb=p1_dom,
        mu_fut_c=20.1, tau=0.55, p_peak_locked=0.50, sigma_fut_eff_c=0.45,
        hard_excluded_buckets=["<=18°C", "19°C"],
        brake_mode="p1_entropy_brake", brake_entropy_c=0.055,
    )
    assert b_dom is not None
    asks_dom = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.36, "21°C": 0.40, "22°C": 0.12, "23°C": 0.05, ">=24°C": 0.02}
    bids_dom = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_dom.items()}
    book_dom = _book_rows(ORDERED_C, asks_dom, bids_dom, depths={"20°C": 25.0, "21°C": 25.0})
    res_dom = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=b_dom, book_buckets=book_dom,
        hard_excluded_buckets=["<=18°C", "19°C"], local_hour=13, cfg=cfg,
    )
    assert res_dom["selected"] is not None
    assert res_dom["selected"]["execution_mode"] == L.MODE_TAKER_1B
    assert res_dom["selected"]["bucket"] == "20°C"
    assert res_dom["selected"]["bayes_product_rival_ratio"] <= 1.0

    # 3) Empty-book wide stub ask on rival (bid=0.01, ask=0.95): spread-capped at 0.01+0.10=0.11 -> q_mid_safe=0.06
    #    Must NEVER fabricate fake rival dominance against 20°C!
    asks_stub = {**asks_dom, "21°C": 0.95}
    bids_stub = {**bids_dom, "21°C": 0.01}
    book_stub = _book_rows(ORDERED_C, asks_stub, bids_stub, depths={"20°C": 25.0, "21°C": 25.0})
    res_stub = L.select_seb_bsm_p1_action(
        ordered_buckets=ORDERED_C, belief=b_dom, book_buckets=book_stub,
        hard_excluded_buckets=["<=18°C", "19°C"], local_hour=13, cfg=cfg,
    )
    assert res_stub["selected"] is not None
    assert res_stub["selected"]["execution_mode"] == L.MODE_TAKER_1B
    assert res_stub["selected"]["bayes_product_rival_ratio"] < 0.20


def test_plan_a_p1_bid_net_stop_policy_spread_aware_ev_and_dead_bucket() -> None:
    """Plan A (0-DOF): p1_bid_net stops ONLY when losing AND (dead bucket OR P1 < realizable FAK sell price)."""
    # Case 1: bid=0.22, ask=0.27 (mid=0.245, exec_sell_px=0.21), P1=0.24:
    #   Old p1_mid triggered (0.24 <= 0.245), burning spread; p1_bid_net HOLDS (0.24 >= 0.21)!
    ev_mid = L.evaluate_stop_loss_mid(
        entry_px=0.35, p_seb_bucket=0.24, p1_bucket=0.24,
        best_bid=0.22, best_ask=0.27, stop_policy="p1_mid",
    )
    ev_net = L.evaluate_stop_loss_mid(
        entry_px=0.35, p_seb_bucket=0.24, p1_bucket=0.24,
        best_bid=0.22, best_ask=0.27, stop_policy="p1_bid_net",
        stop_walk_ticks=1, tick_size=0.01,
    )
    assert ev_mid["trigger"] is True
    assert ev_net["trigger"] is False
    assert ev_net["exec_sell_px"] == pytest.approx(0.21)
    assert ev_net["edge_vs_exec_sell"] == pytest.approx(0.03)
    assert ev_net["reason"] == "edge_still_positive"

    # Case 2: P1=0.20 < exec_sell_px=0.21 (even on 0.001 tick -> stop_step=0.01) -> TRIGGERS!
    ev_trig = L.evaluate_stop_loss_mid(
        entry_px=0.35, p_seb_bucket=0.20, p1_bucket=0.20,
        best_bid=0.22, best_ask=0.27, stop_policy="p1_bid_net",
        stop_walk_ticks=1, tick_size=0.001,
    )
    assert ev_trig["trigger"] is True
    assert ev_trig["exec_sell_px"] == pytest.approx(0.21)
    assert ev_trig["reason"] == "stop_loss_bid_net_triggered"

    # Case 3: Physically dead bucket ALWAYS triggers when losing, even if stale P1 > exec_sell_px
    ev_dead = L.evaluate_stop_loss_mid(
        entry_px=0.35, p_seb_bucket=0.50, p1_bucket=0.50,
        best_bid=0.22, best_ask=0.27, is_dead_bucket=True,
        stop_policy="p1_bid_net", stop_walk_ticks=1, tick_size=0.01,
    )
    assert ev_dead["trigger"] is True
    assert ev_dead["reason"] == "stop_loss_dead_bucket"

    # Case 4: Low bid near stop_min_bid=0.02 floors exec_sell_px at 0.02
    ev_floor_hold = L.evaluate_stop_loss_mid(
        entry_px=0.35, p_seb_bucket=0.025, p1_bucket=0.025,
        best_bid=0.02, best_ask=0.04, stop_policy="p1_bid_net",
        stop_min_bid=0.02, stop_walk_ticks=1, tick_size=0.01,
    )
    assert ev_floor_hold["exec_sell_px"] == pytest.approx(0.02)
    assert ev_floor_hold["trigger"] is False
    ev_floor_trig = L.evaluate_stop_loss_mid(
        entry_px=0.35, p_seb_bucket=0.015, p1_bucket=0.015,
        best_bid=0.02, best_ask=0.04, stop_policy="p1_bid_net",
        stop_min_bid=0.02, stop_walk_ticks=1, tick_size=0.01,
    )
    assert ev_floor_trig["trigger"] is True
    assert ev_floor_trig["reason"] == "stop_loss_bid_net_triggered"


def test_scheme_p1_2b_blocks_epwa_penny_win_and_waterfills_balanced_pair(tmp_path, monkeypatch) -> None:
    """Scheme P1 end-to-end verification in `execute_seb_edge_stop`:
    1. Under active `strategy_lanes_v2.json` (`stake_usdc=4.0, pair_stake_usdc=3.0, max_pair_notional_usdc=4.5`),
       `EPWA`-style `0.79 + 0.08` (`5*0.79 + 13*0.08 = $4.99 > $4.50`) is refused with `pair_above_notional_cap`
       instead of leaking through the retired 2.25x ($9.00) inflation for a +$0.005 penny win.
    2. Even when `stake_usdc` is dialled to `9.0` (`dial_scale=2.0 -> max_pair=9.0`), a thin 5-share top-of-book
       on the `0.79` leg (`$3.95 + $1.04 = $4.99` for `min(q)=5.0` shares -> `$0.998/sh > $0.900/sh`) is still
       blocked by `post_round_2b_min_share_cost_high`!
    """
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    asks_epwa = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.08, "21°C": 0.79, "22°C": 0.06, "23°C": 0.02, ">=24°C": 0.01}
    bids_epwa = {"<=18°C": 0.005, "19°C": 0.005, "20°C": 0.05, "21°C": 0.75, "22°C": 0.04, "23°C": 0.01, ">=24°C": 0.005}
    # 21°C has only 6.25 shares raw depth -> usable 5.00 shares (pinning min(q) at 5.00 even at higher dial!)
    depths_epwa = {"20°C": 60.0, "21°C": 6.25}
    conn, _ = _seed_store(
        tmp_path / "epwa_4u",
        mu_fut_c=20.42, sigma_fut_c=0.45, tau=0.75, cooling_from_peak_c=0.35,
        evidence_hour=15, decision_at_utc="2026-12-01T07:05:00Z",
        fresh_until_utc="2026-12-01T09:05:00Z", book_observed_at="2026-12-01T07:06:00Z",
        hard_excluded="<=18°C,19°C", excluded_indices=[0, 1],
        asks=asks_epwa, bids=bids_epwa, depths=depths_epwa,
    )
    live_cfg = {
        **strategy_lanes.lane_settings(strategy_lanes.LANE_SEB_EDGE_STOP),
        "enabled": True,
        "live_ws_book": False,
        "max_observation_age_seconds": None,
    }
    sent_4u: list = []
    rec_4u = L.execute_seb_edge_stop(
        conn, transport=_fill_transport(sent_4u, fill=True),
        now_utc="2026-12-01T07:06:10Z",
        live_submit_authorized=True, settings=live_cfg, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_4u["planned"] == 0 and sent_4u == []
    refs_4u = [r[0] for r in conn.execute(f"SELECT refusal FROM {L.EVALUATION_TABLE} WHERE refusal IS NOT NULL").fetchall()]
    assert any(str(rf).startswith("pair_above_notional_cap:") for rf in refs_4u), refs_4u

    # Now dial stake_usdc to 9.0 (pair_cap=9.0), keeping 21°C depth-capped at 5.00 usable shares:
    # pair_above_notional_cap passes ($5.89 <= $9.00), and post_round_2b_min_share_cost_high blocks ($1.178 > $0.900)
    # (or min_leg_unprofitable if > $4.995)! Use 21°C @ 0.72 + 20°C @ 0.08 ($3.60 + $1.04 = $4.64 <= $4.995, $0.928/sh > $0.900/sh)!
    asks_zbaa = {**asks_epwa, "20°C": 0.08, "21°C": 0.72}
    bids_zbaa = {**bids_epwa, "20°C": 0.05, "21°C": 0.68}
    conn_9u, _ = _seed_store(
        tmp_path / "zbaa_9u",
        mu_fut_c=20.42, sigma_fut_c=0.45, tau=0.75, cooling_from_peak_c=0.35,
        evidence_hour=15, decision_at_utc="2026-12-01T07:05:00Z",
        fresh_until_utc="2026-12-01T09:05:00Z", book_observed_at="2026-12-01T07:06:00Z",
        hard_excluded="<=18°C,19°C", excluded_indices=[0, 1],
        asks=asks_zbaa, bids=bids_zbaa, depths=depths_epwa,
    )
    sent_9u: list = []
    rec_9u = L.execute_seb_edge_stop(
        conn_9u, transport=_fill_transport(sent_9u, fill=True),
        now_utc="2026-12-01T07:06:10Z",
        live_submit_authorized=True, settings={**live_cfg, "stake_usdc": 9.0}, admission=lambda st, c: {"admitted": True},
        pause_flag_path=None,
    )
    assert rec_9u["planned"] == 0 and sent_9u == []
    refs_9u = [r[0] for r in conn_9u.execute(f"SELECT refusal FROM {L.EVALUATION_TABLE} WHERE refusal IS NOT NULL").fetchall()]
    assert any(
        str(rf).startswith(("post_round_2b_min_share_cost_high:", "post_round_2b_min_leg_unprofitable:"))
        for rf in refs_9u
    ), refs_9u






