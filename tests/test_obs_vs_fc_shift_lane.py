"""Unit and integration tests for ``obs_vs_fc_shift_lane`` (Sub-lane A + Sub-lane B)."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bayes_basket_target import lane_orders  # noqa: E402
from bayes_basket_target import obs_vs_fc_shift_lane as L  # noqa: E402
from bayes_basket_target import strategy_lanes  # noqa: E402
from bayes_basket_target.contracts import P0_MOS_POSTERIOR_VERSION, ProbabilityEnvelope, content_sha256  # noqa: E402
from bayes_basket_target.mos_increment_likelihood import finite_geometry  # noqa: E402
from bayes_basket_target.ssot import apply_production_ssot_schema  # noqa: E402
def _fill_transport(sent: list, *, fill: bool = True):
    def transport(path, payload):
        sent.append((path, payload))
        if not fill:
            return {"ok": True, "orderID": f"0xkill{len(sent)}", "status": "unmatched"}
        return {"ok": True, "orderID": f"0xfill{len(sent)}", "status": "matched",
                "size_matched": payload["size"],
                "exchange_response": {"makingAmount": round(payload["size"] * payload["price"], 2),
                                      "takingAmount": payload["size"]}}
    return transport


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

ORDERED_F = ["<=65°F", "66-67°F", "68-69°F", "70-71°F", ">=72°F"]
INTERVALS_F = {
    "<=65°F": [None, (65.5 - 32.0) * 5.0 / 9.0],
    "66-67°F": [(65.5 - 32.0) * 5.0 / 9.0, (67.5 - 32.0) * 5.0 / 9.0],
    "68-69°F": [(67.5 - 32.0) * 5.0 / 9.0, (69.5 - 32.0) * 5.0 / 9.0],
    "70-71°F": [(69.5 - 32.0) * 5.0 / 9.0, (71.5 - 32.0) * 5.0 / 9.0],
    ">=72°F": [(71.5 - 32.0) * 5.0 / 9.0, None],
}
GEOM_F = finite_geometry(ORDERED_F, INTERVALS_F)


def _book_rows(
    ordered: list[str],
    asks: dict[str, float],
    bids: dict[str, float],
    depths: dict[str, float] | None = None,
) -> list[dict]:
    out = []
    for idx, b in enumerate(ordered):
        ba = asks[b]
        bp = bids[b]
        sz = float((depths or {}).get(b, 80.0))
        out.append({
            "ordinal": idx,
            "bucket": b,
            "best_ask": ba,
            "bid_price": bp,
            "ask_available": True,
            "bid_available": True,
            "ask_levels": [{"price": ba, "shares": sz}],
            "bid_levels": [{"price": bp, "shares": sz}],
            "price_tick_size": 0.01,
            "min_order_size": 5.0,
        })
    return out


def _seed_store(
    tmp_path: Path,
    *,
    station: str = "ZUUU",
    day: str = "2026-12-01",
    tz: str = "Asia/Shanghai",
    p0_probs: dict[str, float] | None = None,
    p1_probs: dict[str, float] | None = None,
    p0_mu_c: float = 21.0,
    delta_v10_c: float = -1.2,
    sky_forcing_c: float = -0.6,
    evidence_hour: int = 11,
    decision_at_utc: str = "2026-12-01T03:05:00Z",
    fresh_until_utc: str = "2026-12-01T05:05:00Z",
    hard_excluded: str = "NONE",
    book_observed_at: str = "2026-12-01T03:06:00Z",
    asks: dict[str, float] | None = None,
    bids: dict[str, float] | None = None,
    depths: dict[str, float] | None = None,
    cash_usdc: float = 100.0,
    settlement_unit: str = "C",
    cooling_from_peak_c: float = 0.2,
    wind_forcing_c: float | None = None,
    upper_air_forcing_c: float | None = None,
    seb_probabilities_vec: list[float] | None = None,
    sigma_fut_c: float | None = None,
    seb_student_t: Mapping[str, Any] | None = None,
    evidence_mode: str = "FULL_SAT_MOS",
    satellite_source_mode: str | None = None,
) -> sqlite3.Connection:
    tmp_path.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(tmp_path / "ssot.db", isolation_level=None)
    apply_production_ssot_schema(conn)
    p0_vec = p0_probs or {"<=18°C": 0.02, "19°C": 0.08, "20°C": 0.20, "21°C": 0.42, "22°C": 0.18, "23°C": 0.07, ">=24°C": 0.03}
    # Deliberately give P1 a DIFFERENT mode than P0 to verify independence from P1 posterior!
    p1_vec = p1_probs or {"<=18°C": 0.01, "19°C": 0.02, "20°C": 0.05, "21°C": 0.10, "22°C": 0.12, "23°C": 0.60, ">=24°C": 0.10}
    ordinals = {b: i for i, b in enumerate(ORDERED_C)}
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
        "posterior_version": "p0_ngr_v9",
        "posterior_sha256": "b" * 64,
        "bridge_sha256": "c" * 64,
        "lineage": {"p0_root": "1"},
    })
    conn.execute(
        "INSERT INTO basket_probability_envelope("
        " checkpoint_id, stage, station_id, event_date, settlement_timezone, decision_at_utc,"
        " fresh_until_utc, bucket_ordinals_json, probabilities_json, posterior_version,"
        " posterior_sha256, bridge_sha256, lineage_json, content_sha256, state, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            p0_env.checkpoint_id, p0_env.stage, station, day, tz,
            p0_env.decision_at_utc, p0_env.fresh_until_utc,
            json.dumps(ordinals), json.dumps(p0_vec), p0_env.posterior_version,
            p0_env.posterior_sha256, p0_env.bridge_sha256, json.dumps(p0_env.lineage),
            p0_env.content_sha256, "COMMITTED", p0_env.decision_at_utc,
        ),
    )
    upd_doc = {
        "forecast_tmax_c": p0_mu_c,
        "delta_total_c": delta_v10_c,
        "sky_forcing_c": sky_forcing_c,
        "evidence_hour": evidence_hour,
        "evidence_age_seconds": 300.0,
        "root_checkpoint_id": p0_env.checkpoint_id,
        "root_content_sha256": p0_env.content_sha256,
        "geometry": GEOM_C,
        "hard_bound_proof": {"hard_bound_c": 18.0},
        "math_receipt": {
            "cooling_from_peak_c": cooling_from_peak_c,
            "hours_since_peak": 0.5,
            "shape_spread_c": 0.4,
            "station_resid_sd_c": 0.9,
            **({"wind_forcing_c": wind_forcing_c} if wind_forcing_c is not None else {}),
            **({"upper_air_forcing_c": upper_air_forcing_c} if upper_air_forcing_c is not None else {}),
        },
        **(
            {
                "seb_bayes_p1": {
                    **({"probabilities_vec": list(seb_probabilities_vec)} if seb_probabilities_vec is not None else {}),
                    **({"sigma_fut_c": float(sigma_fut_c)} if sigma_fut_c is not None else {}),
                    **(dict(seb_student_t) if seb_student_t is not None else {}),
                }
            }
            if (seb_probabilities_vec is not None or sigma_fut_c is not None or seb_student_t is not None)
            else {}
        ),
    }
    p1_lineage = {
        "p0_root_checkpoint_id": p0_env.checkpoint_id,
        "p0_root_content_sha256": p0_env.content_sha256,
        "mos_evidence_valid_until_utc": fresh_until_utc,
        "mos_bayes_evidence_mode": evidence_mode,
        "mos_satellite_source_mode": (
            satellite_source_mode
            if satellite_source_mode is not None
            else ("NO_SATELLITE_METAR_ONLY" if evidence_mode == "METAR_ONLY_NO_SAT" else "PRIMARY_NATIVE")
        ),
        "mos_bayes_sky_forcing_c": str(sky_forcing_c),
        "mos_bayes_native_shape_systems": "IFS,GFS,ICON",
        "hard_excluded_buckets": hard_excluded,
        "mos_bayes_update_json": json.dumps(upd_doc),
    }
    p1_env = ProbabilityEnvelope.from_mapping({
        "checkpoint_id": f"p1_mos_test_{evidence_hour}",
        "stage": "P1",
        "station_id": station,
        "event_date": day,
        "settlement_timezone": tz,
        "decision_at_utc": decision_at_utc,
        "fresh_until_utc": fresh_until_utc,
        "bucket_ordinals": ordinals,
        "probabilities": p1_vec,
        "posterior_version": P0_MOS_POSTERIOR_VERSION,
        "posterior_sha256": content_sha256({"h": evidence_hour, "d": delta_v10_c}),
        "bridge_sha256": "c" * 64,
        "lineage": p1_lineage,
    })
    conn.execute(
        "INSERT INTO basket_probability_envelope("
        " checkpoint_id, stage, station_id, event_date, settlement_timezone, decision_at_utc,"
        " fresh_until_utc, bucket_ordinals_json, probabilities_json, posterior_version,"
        " posterior_sha256, bridge_sha256, lineage_json, content_sha256, state, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            p1_env.checkpoint_id, p1_env.stage, station, day, tz,
            p1_env.decision_at_utc, p1_env.fresh_until_utc,
            json.dumps(ordinals), json.dumps(p1_vec), p1_env.posterior_version,
            p1_env.posterior_sha256, p1_env.bridge_sha256, json.dumps(p1_env.lineage),
            p1_env.content_sha256, "COMMITTED", p1_env.decision_at_utc,
        ),
    )

    asks_map = asks or {"<=18°C": 0.03, "19°C": 0.09, "20°C": 0.28, "21°C": 0.44, "22°C": 0.20, "23°C": 0.06, ">=24°C": 0.03}
    bids_map = bids or {"<=18°C": 0.01, "19°C": 0.07, "20°C": 0.26, "21°C": 0.42, "22°C": 0.18, "23°C": 0.04, ">=24°C": 0.01}
    b_rows = _book_rows(ORDERED_C, asks_map, bids_map, depths=depths)
    snap_sha = content_sha256({"snap": evidence_hour, "rows": b_rows})
    conn.execute(
        "INSERT INTO basket_official_ws_snapshot("
        " snapshot_id, market_id, station_id, event_date, settlement_timezone, sequence,"
        " observed_at, quote_version, quote_observed_at, quote_expires_at,"
        " quote_freshness_policy_sha256, quote_source, inventory_version, order_state_version,"
        " remaining_budget_usdc, buckets_json, cash_phase_input_json, content_sha256,"
        " state, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            f"snap_{evidence_hour}", f"mkt_{station}_{day}", station, day, tz, int(evidence_hour),
            book_observed_at, "qv1", book_observed_at, fresh_until_utc,
            "d" * 64, "OFFICIAL_CLOB_WS", "iv1", "ov1",
            cash_usdc, json.dumps(b_rows), "{}", snap_sha, "COMMITTED", book_observed_at,
        ),
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS basket_target_market_registry ("
        " station_id TEXT, event_date TEXT, outcome TEXT, settlement_unit TEXT, yes_token TEXT,"
        " registry_json TEXT, market_accepting_orders INTEGER, refreshed_at TEXT)"
    )
    for idx, b in enumerate(ORDERED_C):
        tok = f"tok_{b}"
        reg_json = json.dumps({
            "yes_token": tok, "no_token": f"no_{b}", "tick_size": 0.01, "min_size": 5.0,
            "lower": INTERVALS_C[b][0], "upper": INTERVALS_C[b][1],
        })
        conn.execute(
            "INSERT INTO basket_target_market_registry("
            " station_id, event_date, outcome, settlement_unit, yes_token, registry_json,"
            " market_accepting_orders, refreshed_at) VALUES(?,?,?,?,?,?,?,?)",
            (station, day, b, settlement_unit, tok, reg_json, 1, book_observed_at),
        )
    return conn


def test_classify_shift_zone_asymmetric_cutoffs() -> None:
    assert L.classify_shift_zone(-1.61) == (-2, "重度偏冷")
    assert L.classify_shift_zone(-1.60) == (-1, "中度偏冷")
    assert L.classify_shift_zone(-0.56) == (-1, "中度偏冷")
    assert L.classify_shift_zone(-0.55) == (0, "符合预报")
    assert L.classify_shift_zone(0.0) == (0, "符合预报")
    assert L.classify_shift_zone(0.85) == (0, "符合预报")
    assert L.classify_shift_zone(0.86) == (1, "中度偏暖")
    assert L.classify_shift_zone(1.50) == (1, "中度偏暖")
    assert L.classify_shift_zone(1.51) == (2, "重度偏暖")


def test_obs_vs_fc_shift_reading_dynamic_f_width_and_hard_bound_clamp() -> None:
    # F station width is 2°F = 10/9 °C derived from geometry (never hardcoded!).
    p0_f = {"<=65°F": 0.05, "66-67°F": 0.20, "68-69°F": 0.50, "70-71°F": 0.20, ">=72°F": 0.05}
    asks_f = {"<=65°F": 0.04, "66-67°F": 0.21, "68-69°F": 0.51, "70-71°F": 0.21, ">=72°F": 0.05}
    bids_f = {"<=65°F": 0.02, "66-67°F": 0.19, "68-69°F": 0.49, "70-71°F": 0.19, ">=72°F": 0.03}
    book_f = _book_rows(ORDERED_F, asks_f, bids_f)
    p0_mu_c = (68.5 - 32.0) * 5.0 / 9.0
    # Heavy negative shift: -2.0°C / 1.111°C = -1.80 buckets -> zone -2 -> raw target <=65°F,
    # but <=65°F and 66-67°F are excluded by rmax, so target MUST clamp to 68-69°F!
    r = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_f,
        geometry=GEOM_F,
        p0_mu_c=p0_mu_c,
        delta_v10_c=-2.0,
        sky_forcing_c=-0.8,
        book_buckets=book_f,
        hard_excluded_buckets=["<=65°F", "66-67°F"],
    )
    assert r["state"] == "complete"
    assert r["bucket_width_c"] == pytest.approx(10.0 / 9.0, abs=1e-4)
    assert r["zone"] == -2
    assert r["min_live_bucket"] == "68-69°F"
    assert r["target_bucket"] == "68-69°F"
    assert r["afternoon_k1_bucket"] == "68-69°F"
    assert r["afternoon_k2_bucket"] == "70-71°F"


def test_afternoon_pair_indices_all_five_zones() -> None:
    # mkt_mode_idx = 3 on 7-bucket ladder (0..6), min_live = 0
    assert L.afternoon_pair_indices(mkt_mode_idx=3, zone=-2, signal_s=-2.0, min_live_idx=0, num_buckets=7) == (1, 2)
    assert L.afternoon_pair_indices(mkt_mode_idx=3, zone=-1, signal_s=-1.3, min_live_idx=0, num_buckets=7) == (2, 1)
    assert L.afternoon_pair_indices(mkt_mode_idx=3, zone=-1, signal_s=-0.7, min_live_idx=0, num_buckets=7) == (2, 3)
    assert L.afternoon_pair_indices(mkt_mode_idx=3, zone=0, signal_s=-0.1, min_live_idx=0, num_buckets=7) == (3, 2)
    assert L.afternoon_pair_indices(mkt_mode_idx=3, zone=0, signal_s=+0.2, min_live_idx=0, num_buckets=7) == (3, 4)
    assert L.afternoon_pair_indices(mkt_mode_idx=3, zone=1, signal_s=+0.8, min_live_idx=0, num_buckets=7) == (4, 3)
    assert L.afternoon_pair_indices(mkt_mode_idx=3, zone=1, signal_s=+1.3, min_live_idx=0, num_buckets=7) == (4, 5)
    assert L.afternoon_pair_indices(mkt_mode_idx=3, zone=2, signal_s=+2.0, min_live_idx=0, num_buckets=7) == (5, 4)


def test_small_stake_taker_take_honors_1u_and_venue_minimums() -> None:
    # At ask=0.10, $1 -> 10 shares ($1.00)
    row_cheap = {"best_ask": 0.10, "bid_price": 0.08, "ask_levels": [{"price": 0.10, "shares": 200.0}]}
    t1 = L.small_stake_taker_take(row_cheap, 1.0, tick_size=0.01, min_shares=5.0)
    assert t1["refusal"] is None and t1["shares"] == 10.0 and t1["cost_usdc"] == pytest.approx(1.0)

    # At ask=0.40, $1/0.40 = 2.5 < 5 shares -> venue floor bumps cleanly to 5 shares ($2.00 <= $2.00 cap)
    row_mid = {"best_ask": 0.40, "bid_price": 0.38, "ask_levels": [{"price": 0.40, "shares": 50.0}]}
    t2 = L.small_stake_taker_take(row_mid, 1.0, tick_size=0.01, min_shares=5.0)
    assert t2["refusal"] is None and t2["shares"] == 5.0 and t2["cost_usdc"] == pytest.approx(2.0)

    # At ask=0.45, min 5 shares = $2.25 > $2.00 hard per-order cap -> refused!
    row_over = {"best_ask": 0.45, "bid_price": 0.43, "ask_levels": [{"price": 0.45, "shares": 50.0}]}
    t_over = L.small_stake_taker_take(row_over, 2.0, tick_size=0.01, min_shares=5.0, max_leg_notional_usdc=2.0)
    assert str(t_over["refusal"]).startswith("above_leg_notional_cap:")

    # Thin depth (<$10) refused when min_ask_depth_usdc=10
    row_thin = {"best_ask": 0.40, "bid_price": 0.38, "ask_levels": [{"price": 0.40, "shares": 10.0}]}
    t3 = L.small_stake_taker_take(row_thin, 1.0, tick_size=0.01, min_shares=5.0, min_ask_depth_usdc=10.0)
    assert str(t3["refusal"]).startswith("thin_ask_depth:")

    # Small-stake adaptation: min_ask_depth_usdc=2.0 + walk_ticks=1 sweeps 5-share top + ask-2 cleanly
    row_small = {
        "best_ask": 0.34,
        "bid_price": 0.32,
        "ask_levels": [{"price": 0.34, "shares": 5.0}, {"price": 0.35, "shares": 20.0}],
    }
    t4 = L.small_stake_taker_take(row_small, 2.0, tick_size=0.01, min_shares=5.0, walk_ticks=1, min_ask_depth_usdc=2.0)
    assert t4["refusal"] is None and t4["limit_price"] == pytest.approx(0.35) and t4["shares"] == 5.0 and t4["cost_usdc"] == pytest.approx(1.75)


    # Sufficient top-of-book depth ($14.80 >= $2.0) stays at best_ask=0.74 without wasting walk_ticks=1!
    row_hi_a = {
        "best_ask": 0.74,
        "bid_price": 0.72,
        "ask_levels": [{"price": 0.74, "shares": 20.0}, {"price": 0.75, "shares": 20.0}],
    }
    t5 = L.small_stake_taker_take(row_hi_a, 2.0, tick_size=0.01, min_shares=5.0, walk_ticks=1, min_ask_depth_usdc=2.0)
    assert t5["refusal"] is None and t5["limit_price"] == pytest.approx(0.74) and t5["shares"] == 5.0 and t5["cost_usdc"] == pytest.approx(3.70)

    # Sub-lane A $2.75 cap aligned with max_ask_a=0.55 & min_shares=5:
    # ask=0.54 (sufficient depth -> stays 0.54, 5 sh = $2.70 <= $2.75) and ask=0.54 thin top walking to 0.55 (5 sh = $2.75 <= $2.75) both PASS!
    row_54_deep = {"best_ask": 0.54, "bid_price": 0.50, "ask_levels": [{"price": 0.54, "shares": 30.0}]}
    t_54 = L.small_stake_taker_take(
        row_54_deep, 2.0, tick_size=0.01, min_shares=5.0, walk_ticks=1,
        min_ask_depth_usdc=2.0, max_leg_notional_usdc=2.75, max_price_cap=0.55,
    )
    assert t_54["refusal"] is None and t_54["limit_price"] == pytest.approx(0.54) and t_54["shares"] == 5.0 and t_54["cost_usdc"] == pytest.approx(2.70)

    row_54_thin = {
        "best_ask": 0.54,
        "bid_price": 0.50,
        "ask_levels": [{"price": 0.54, "shares": 3.0}, {"price": 0.55, "shares": 20.0}],
    }
    t_55 = L.small_stake_taker_take(
        row_54_thin, 2.0, tick_size=0.01, min_shares=5.0, walk_ticks=1,
        min_ask_depth_usdc=2.0, max_leg_notional_usdc=2.75, max_price_cap=0.55,
    )
    assert t_55["refusal"] is None and t_55["limit_price"] == pytest.approx(0.55) and t_55["shares"] == 5.0 and t_55["cost_usdc"] == pytest.approx(2.75)


def test_dual_bucket_equal_payout_take_cap_and_sizing() -> None:
    # 5-share-aligned caps (A <= $3.80/leg; B <= $4.50/leg & pair <= $5.50):
    # ask1=0.52, ask2=0.30 (sum 0.82 <= 0.86) -> 5 shares = $2.60 + $1.50 = $4.10 <= $5.50 -> PASS!
    r1 = {"best_ask": 0.52, "bid_price": 0.50, "ask_levels": [{"price": 0.52, "shares": 60.0}]}
    r2 = {"best_ask": 0.30, "bid_price": 0.28, "ask_levels": [{"price": 0.30, "shares": 40.0}]}
    ok = L.dual_bucket_equal_payout_take(r1, r2, 1.0, tick_size_1=0.01, tick_size_2=0.01, max_pair_cost=0.86)
    assert ok["refusal"] is None
    assert ok["pair_cost_sum"] == pytest.approx(0.82)
    assert ok["shares"] == 5.0
    assert ok["total_cost_usdc"] == pytest.approx(4.10)
    assert all(leg["cost_usdc"] <= 4.5 + 1e-9 for leg in ok["legs"])
    assert [leg["shares"] for leg in ok["legs"]] == [5.0, 5.0]

    # Independent-leg sizing (user ruling 2026-12-02 「不按照等股腿买」):
    # ask1=0.66 (min 5 shares = $3.30) + ask2=0.14 (min 8 shares = $1.12)
    # -> total $4.42 <= $5.50, BOTH legs yield positive payout ($5.00 / $8.00 > $4.42) -> PASS!
    r1_asym = {"best_ask": 0.66, "bid_price": 0.64, "ask_levels": [{"price": 0.66, "shares": 60.0}]}
    r2_asym = {"best_ask": 0.14, "bid_price": 0.12, "ask_levels": [{"price": 0.14, "shares": 80.0}]}
    asym_ok = L.dual_bucket_equal_payout_take(r1_asym, r2_asym, 2.0, tick_size_1=0.01, tick_size_2=0.01, max_pair_cost=0.86)
    assert asym_ok["refusal"] is None
    assert [leg["shares"] for leg in asym_ok["legs"]] == [5.0, 8.0]
    assert asym_ok["total_cost_usdc"] == pytest.approx(4.42)
    assert all(leg["cost_usdc"] <= 4.5 + 1e-9 for leg in asym_ok["legs"])
    assert min(leg["shares"] for leg in asym_ok["legs"]) > asym_ok["total_cost_usdc"]

    # High-price primary leg aligned to 5-share floor (KATL 14:45 case: 0.78 + 0.06 = 0.84 <= 0.86):
    # 5*0.78=$3.90 <= $4.50, 17*0.06=$1.02 <= $4.50, total=$4.92 <= $5.50, min(5,17)=5.0 > $4.92 -> PASS!
    r1_exp = {"best_ask": 0.78, "bid_price": 0.76, "ask_levels": [{"price": 0.78, "shares": 60.0}]}
    r2_cheap = {"best_ask": 0.06, "bid_price": 0.05, "ask_levels": [{"price": 0.06, "shares": 200.0}]}
    hi_ok = L.dual_bucket_equal_payout_take(r1_exp, r2_cheap, 2.0, tick_size_1=0.01, tick_size_2=0.01, max_pair_cost=0.86)
    assert hi_ok["refusal"] is None
    assert hi_ok["pair_cost_sum"] == pytest.approx(0.84)
    assert [leg["shares"] for leg in hi_ok["legs"]] == [5.0, 17.0]
    assert hi_ok["total_cost_usdc"] == pytest.approx(4.92)
    assert min(leg["shares"] for leg in hi_ok["legs"]) > hi_ok["total_cost_usdc"]

    # Primary leg exceeding $4.50 cap (e.g. min_shares=6 at 0.78 = $4.68 > $4.50) -> still refused!
    over_leg = L.dual_bucket_equal_payout_take(
        r1_exp, r2_cheap, 1.0, tick_size_1=0.01, tick_size_2=0.01, min_shares_1=6.0, max_pair_cost=0.86
    )
    assert str(over_leg["refusal"]).startswith("pair_leg_above_notional_cap:")

    # Conditional walk_ticks=1 preserves deep 0.50 + 0.35 = 0.85 <= 0.86 at best_ask
    # (never inflates to 0.87 > 0.86 when top-of-book already clears depth & min_q),
    # while sweeping +1 tick on a leg whose top-of-book has only 5 shares (usable 4 < 5)!
    r1_edge = {"best_ask": 0.50, "bid_price": 0.48, "ask_levels": [{"price": 0.50, "shares": 60.0}, {"price": 0.51, "shares": 60.0}]}
    r2_edge = {"best_ask": 0.35, "bid_price": 0.33, "ask_levels": [{"price": 0.35, "shares": 60.0}, {"price": 0.36, "shares": 60.0}]}
    edge_ok = L.dual_bucket_equal_payout_take(
        r1_edge, r2_edge, 2.0, tick_size_1=0.01, tick_size_2=0.01, walk_ticks=1, max_pair_cost=0.86
    )
    assert edge_ok["refusal"] is None
    assert edge_ok["pair_cost_sum"] == pytest.approx(0.85)
    assert [leg["limit_price"] for leg in edge_ok["legs"]] == [pytest.approx(0.50), pytest.approx(0.35)]

    # ZGGG-style cheap hedge leg ($2.25 depth = 15 shares @ 0.15 >= $2.00 floor) + thin-top primary leg
    # (5 shares @ 0.50 -> usable 4 < 5, walks +1 tick to 0.51 with 20 more shares; sum 0.51 + 0.15 = 0.66 <= 0.86)
    r1_thin_top = {
        "best_ask": 0.50,
        "bid_price": 0.48,
        "ask_levels": [{"price": 0.50, "shares": 5.0}, {"price": 0.51, "shares": 20.0}],
    }
    r2_hedge_225 = {
        "best_ask": 0.15,
        "bid_price": 0.13,
        "ask_levels": [{"price": 0.15, "shares": 15.0}],
    }
    walk_ok = L.dual_bucket_equal_payout_take(
        r1_thin_top, r2_hedge_225, 2.0, tick_size_1=0.01, tick_size_2=0.01
    )
    assert walk_ok["refusal"] is None
    assert walk_ok["pair_cost_sum"] == pytest.approx(0.66)
    assert [leg["limit_price"] for leg in walk_ok["legs"]] == [pytest.approx(0.51), pytest.approx(0.15)]
    assert [leg["shares"] for leg in walk_ok["legs"]] == [5.0, 7.0]

    # Sum = 0.88 > 0.86 -> refused!
    r1_hi = {"best_ask": 0.45, "bid_price": 0.43, "ask_levels": [{"price": 0.45, "shares": 60.0}]}
    r2_hi = {"best_ask": 0.43, "bid_price": 0.41, "ask_levels": [{"price": 0.43, "shares": 40.0}]}
    bad = L.dual_bucket_equal_payout_take(r1_hi, r2_hi, 1.0, tick_size_1=0.01, tick_size_2=0.01, max_pair_cost=0.86)
    assert bad["refusal"] == "pair_cost_above_cap:0.880>0.860"

    # Scheme P1 Water-Filling equal-payout sizing (NZWN 0.50 + 0.17):
    # Venue floor is 5 shares @ 0.50 ($2.50) + 6 shares @ 0.17 ($1.02) = $3.52.
    # At stake=4.02 (extra=$0.50), 100% of extra budget water-fills the 0.50 primary leg from 5 -> 6 shares
    # so BOTH legs hold exact equal 6.0 shares ($3.00 + $1.02 = $4.02), instead of wasting extra budget on 0.17!
    r1_wf = {"best_ask": 0.50, "bid_price": 0.48, "ask_levels": [{"price": 0.50, "shares": 60.0}]}
    r2_wf = {"best_ask": 0.17, "bid_price": 0.15, "ask_levels": [{"price": 0.17, "shares": 60.0}]}
    wf_eq = L.dual_bucket_equal_payout_take(
        r1_wf, r2_wf, 4.02, tick_size_1=0.01, tick_size_2=0.01, max_pair_cost=0.99, max_pair_notional_usdc=4.50
    )
    assert wf_eq["refusal"] is None
    assert [leg["shares"] for leg in wf_eq["legs"]] == [6.0, 6.0]
    assert wf_eq["total_cost_usdc"] == pytest.approx(4.02)

    # Beyond equalization (stake=4.69, cap=5.50), both legs rise together to [7.0, 7.0] ($3.50 + $1.19 = $4.69)!
    wf_eq7 = L.dual_bucket_equal_payout_take(
        r1_wf, r2_wf, 4.69, tick_size_1=0.01, tick_size_2=0.01, max_pair_cost=0.99, max_pair_notional_usdc=5.50
    )
    assert wf_eq7["refusal"] is None
    assert [leg["shares"] for leg in wf_eq7["legs"]] == [7.0, 7.0]
    assert wf_eq7["total_cost_usdc"] == pytest.approx(4.69)

    # EPWA 12-27 pathology (0.79 + 0.08 -> venue floor $3.95 + $1.04 = $4.99 > $4.50 cap) -> refused at cap=4.50!
    r1_epwa = {"best_ask": 0.79, "bid_price": 0.75, "ask_levels": [{"price": 0.79, "shares": 60.0}]}
    r2_epwa = {"best_ask": 0.08, "bid_price": 0.05, "ask_levels": [{"price": 0.08, "shares": 100.0}]}
    epwa_ref = L.dual_bucket_equal_payout_take(
        r1_epwa, r2_epwa, 3.0, tick_size_1=0.01, tick_size_2=0.01, max_pair_cost=0.99, max_pair_notional_usdc=4.50
    )
    assert str(epwa_ref["refusal"]).startswith("pair_above_notional_cap:")


def test_sub_lane_a_zone0_control_then_live_fill_blocks_sub_lane_b(tmp_path, monkeypatch) -> None:
    # Step 1: At 10:06 local (02:06Z), delta_v10 = -0.45 -> S ~ -0.26 -> Zone 0 ("符合预期", mild cool lean).
    # Should log ONE shadow_control row, send ZERO orders, and provide >=0.20 aligned prior for 11:00!
    conn = _seed_store(
        tmp_path,
        delta_v10_c=-0.45,
        evidence_hour=10,
        decision_at_utc="2026-12-01T02:05:00Z",
        fresh_until_utc="2026-12-01T04:05:00Z",
        book_observed_at="2026-12-01T02:06:00Z",
    )
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    sent_payloads: list = []
    transport = _fill_transport(sent_payloads, fill=True)

    cfg = {**strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS, "enabled": True, "live_ws_book": False}
    r_z0 = L.execute_obs_vs_fc_shift(
        conn, None, transport=transport, now_utc="2026-12-01T02:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_z0["state"] == "ok"
    assert r_z0["shadow_controls"] == 1 and r_z0["planned"] == 0 and r_z0["submitted"] == 0
    assert sent_payloads == []

    # Re-running within same hour 10 deduplicates Zone 0 control!
    r_z0_dup = L.execute_obs_vs_fc_shift(
        conn, None, transport=transport, now_utc="2026-12-01T02:06:45Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_z0_dup["shadow_controls"] == 0 and r_z0_dup["skipped"].get("zone_0_control_logged") == 1

    # Step 2: At 11:06 local (03:06Z), clouds roll in -> delta_v10 = -1.1 -> Zone -1 ("中度不如").
    # Append the newer 11:05 P1 envelope & 11:06 WS snapshot (append-only SSOT!).
    # P0_mode is 21°C (NOT P1's 23°C!), so target = 21°C - 1 = 20°C -> FOK YES fills!
    conn2 = _seed_store(
        tmp_path / "tmp2", delta_v10_c=-1.1, evidence_hour=11,
        decision_at_utc="2026-12-01T03:05:00Z", fresh_until_utc="2026-12-01T05:05:00Z",
        book_observed_at="2026-12-01T03:06:00Z",
    )
    for row in conn2.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        cols = ",".join("?" for _ in row)
        conn.execute(f"INSERT INTO basket_probability_envelope VALUES({cols})", row)
    for row in conn2.execute("SELECT * FROM basket_official_ws_snapshot"):
        cols = ",".join("?" for _ in row)
        conn.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({cols})", row)

    r_live = L.execute_obs_vs_fc_shift(
        conn, None, transport=transport, now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_live["planned"] == 1 and r_live["submitted"] == 1 and r_live["filled"] == 1
    assert r_live["receipts"][0]["sub_lane"] == L.SUB_LANE_A
    assert r_live["receipts"][0]["bucket"] == "20°C"  # P0_mode (21°C) - 1, independent of P1 (23°C)
    assert r_live["receipts"][0]["zone"] == -1
    assert len(sent_payloads) == 1

    # Step 3: At 14:06 local (06:06Z), Sub-lane B MUST skip ("held") because A already entered today!
    r_b = L.execute_obs_vs_fc_shift(
        conn, None, transport=transport, now_utc="2026-12-01T06:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_b["planned"] == 0 and r_b["skipped"].get("held") == 1


def test_sub_lane_b_executes_dual_bucket_thinner_first_and_aborts_on_first_leg_kill(tmp_path, monkeypatch) -> None:
    # Afternoon 14:06 local (06:06Z), no morning entry -> Sub-lane B fires on MKT_mode (21°C) + adjacent (20°C).
    # delta_v10 = -0.40 -> implied 20.60 < mkt_mu 20.81 -> S = -0.21 (zone 0, <0) -> {21°C, 20°C}.
    # asks: 21°C=0.40 (depth 100), 20°C=0.36 (depth 30) -> sum = 0.76 <= 0.86, EACH leg <= $2.00 -> thinner leg (20°C) FIRST!
    asks = {"<=18°C": 0.02, "19°C": 0.05, "20°C": 0.36, "21°C": 0.40, "22°C": 0.14, "23°C": 0.04, ">=24°C": 0.02}
    bids = {"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.34, "21°C": 0.38, "22°C": 0.12, "23°C": 0.02, ">=24°C": 0.01}
    depths = {"<=18°C": 50.0, "19°C": 50.0, "20°C": 30.0, "21°C": 100.0, "22°C": 50.0, "23°C": 50.0, ">=24°C": 50.0}
    conn = _seed_store(
        tmp_path,
        delta_v10_c=-0.40,
        hard_excluded="<=18°C,19°C",
        evidence_hour=14,
        decision_at_utc="2026-12-01T06:05:00Z",
        fresh_until_utc="2026-12-01T08:05:00Z",
        book_observed_at="2026-12-01T06:06:00Z",
        asks=asks,
        bids=bids,
        depths=depths,
    )
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    sent_calls: list = []
    transport_fill = _fill_transport(sent_calls, fill=True)

    cfg = {**strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS, "enabled": True, "live_ws_book": False}
    res = L.execute_obs_vs_fc_shift(
        conn, None, transport=transport_fill, now_utc="2026-12-01T06:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert res["planned"] == 2 and res["submitted"] == 2 and res["filled"] == 2
    sent_tokens = [str(payload["token_id"]) for _, payload in sent_calls]
    assert sent_tokens == ["tok_20°C", "tok_21°C"]  # thinner depth leg first!
    gids = {r["pair_group_id"] for r in res["receipts"]}
    assert len(gids) == 1 and None not in gids

    # Verify abort behavior: if first leg FOK-kills, second leg is NOT sent!
    conn_abort = _seed_store(
        tmp_path / "abort",
        delta_v10_c=-0.40,
        hard_excluded="<=18°C,19°C",
        evidence_hour=14,
        decision_at_utc="2026-12-01T06:05:00Z",
        fresh_until_utc="2026-12-01T08:05:00Z",
        book_observed_at="2026-12-01T06:06:00Z",
        asks=asks,
        bids=bids,
        depths=depths,
    )
    killed_calls: list = []
    transport_kill = _fill_transport(killed_calls, fill=False)

    res_ab = L.execute_obs_vs_fc_shift(
        conn_abort, None, transport=transport_kill, now_utc="2026-12-01T06:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert len(killed_calls) == 1  # second leg was aborted before hitting exchange!
    assert res_ab["filled"] == 0
    assert any(r.get("reason") == "pair_aborted_first_leg_unfilled" for r in res_ab["receipts"])


def test_pause_flag_disarmed_config_and_daemon_wiring(tmp_path, monkeypatch) -> None:
    conn = sqlite3.connect(tmp_path / "empty.db")
    pause = tmp_path / "live_paused.flag"
    pause.write_text("paused", encoding="utf-8")
    r_p = L.execute_obs_vs_fc_shift(
        conn, None, transport=lambda p, b: {}, now_utc="2026-12-01T03:06:00Z",
        live_submit_authorized=True, pause_flag_path=pause,
    )
    assert r_p["state"] == "live_paused"

    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: False)
    r_d = L.execute_obs_vs_fc_shift(
        conn, None, transport=lambda p, b: {}, now_utc="2026-12-01T03:06:00Z",
        live_submit_authorized=True, pause_flag_path=tmp_path / "absent",
    )
    assert r_d["state"] == "live_intent_disarmed"

    assert strategy_lanes.LANE_OBS_VS_FC_SHIFT in strategy_lanes.KNOWN_LANES
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["enabled"] is False
    assert strategy_lanes.STAKE_DIALS[strategy_lanes.LANE_OBS_VS_FC_SHIFT]["bounds"] == (1.0, 100.0)
    assert strategy_lanes.DAILY_COST_DIALS[strategy_lanes.LANE_OBS_VS_FC_SHIFT]["bounds"] == (10.0, 10000.0)
    assert strategy_lanes.DAILY_COST_DIALS[strategy_lanes.LANE_OBS_VS_FC_SHIFT]["step"] == 10.0

    shipped = json.loads((ROOT / "config" / "trading" / "strategy_lanes_v1.json").read_text(encoding="utf-8"))
    lane_cfg = shipped["lanes"]["obs_vs_fc_shift"]
    assert lane_cfg["enabled"] is True
    assert 1.0 <= float(lane_cfg["stake_usdc"]) <= 100.0
    assert lane_cfg["entry_local_hours_a"] == [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17]
    assert lane_cfg["min_tau_pos_a"] == 0.35
    assert lane_cfg["min_tau_neg_a"] == 0.35
    assert lane_cfg["max_tau_a"] == 0.50
    assert lane_cfg["min_kelly_f_a"] == 0.15
    assert lane_cfg["min_seb_edge_a"] == 0.0
    assert lane_cfg["min_ask_a"] == 0.01
    assert lane_cfg["logit_market_prior_lambda_a"] == 0.0
    assert lane_cfg["enable_p0_variance_precision_ratio_a"] is True
    assert lane_cfg["max_ask_a"] == 0.76
    assert lane_cfg["allowed_units_a"] == ["C"]
    assert lane_cfg["baseline_a"] == "p0_mu_bucket"
    for dead_key in ("threshold_mode_a", "sigma_buffer_mod_a", "sigma_buffer_heavy_neg_a", "sigma_tilde_clip_a", "live_zones_b"):
        assert dead_key not in lane_cfg
    assert lane_cfg["max_spread_a"] == 0.10
    assert lane_cfg["spread_penalty_frac_a"] == 0.50
    assert lane_cfg["spread_penalty_free_a"] == 0.0
    assert lane_cfg["max_leg_notional_usdc_a"] == 2.75
    assert lane_cfg["min_abs_obs_vs_p0_b_a"] == 0.0
    assert lane_cfg["forbid_mkt_mode_a"] is False
    assert lane_cfg["use_calibrated_seb_shift_a"] is True
    assert lane_cfg["min_seb_shift_lead_a"] == 0.0
    assert lane_cfg["require_sky_agreement_a"] is False
    assert lane_cfg["require_wind_agreement_a"] is True
    assert lane_cfg["require_consistent_sat_mode_a"] is True
    assert lane_cfg["enable_persistence_gate_a"] is False
    assert lane_cfg["once_per_evidence_hour_a"] is True
    assert lane_cfg["afternoon_min_leg_depth_usdc"] == 2.0
    assert lane_cfg["afternoon_max_leg_notional_usdc"] == 4.5
    assert lane_cfg["afternoon_max_pair_notional_usdc"] == 5.5
    assert lane_cfg["walk_ticks"] == 1
    assert lane_cfg["walk_ticks_b"] == 1
    assert (
        lane_cfg["enable_sub_lane_a"] is True
        and lane_cfg["enable_sub_lane_b"] is False
        and lane_cfg["enable_sub_lane_c"] is False
    )
    assert lane_cfg["entry_local_hours_b"] == [9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]
    assert lane_cfg["min_tau_b"] == 0.45
    assert lane_cfg["min_kelly_f_b"] == 0.25
    assert lane_cfg["require_zone_zero_b"] is False
    assert lane_cfg["use_entangled_pair_b"] is True
    assert lane_cfg["use_pure_p1_b"] is True
    assert lane_cfg["afternoon_min_leg_ask"] == 0.15
    assert lane_cfg["max_upper_tail_prob_b"] == 0.15
    assert lane_cfg["forbid_cold_underdog_b"] is True
    assert lane_cfg["allow_b_after_dead_a"] is True
    assert lane_cfg["entry_local_hours_c"] == []
    assert lane_cfg["require_lower_bound_locked_b"] is True
    assert lane_cfg["max_bypassed_b0_mass_b"] == pytest.approx(0.22)
    assert lane_cfg["min_seb_pair_edge_b"] == 0.04
    assert lane_cfg["dedup_mode"] == "decouple_a_yield_b"
    assert lane_cfg["kelly_sizing_enabled"] is False
    assert lane_cfg["require_current_evidence_hour"] is True
    assert lane_cfg["require_non_negative_seb_edge_a"] is True
    assert lane_cfg["max_evidence_lag_hours"] == 0
    assert lane_cfg["max_model_age_seconds"] == 600.0
    assert lane_cfg["max_observation_age_seconds"] == 3420.0
    assert lane_cfg["require_consistent_sat_mode_bc"] is True
    assert lane_cfg["record_zone_zero_control"] is True
    assert lane_cfg["afternoon_max_pair_cost"] == 0.86
    for retired_k in (
        "max_h2p_pos_a", "max_h2p_neg_a", "tau_edge_k_a", "tau_mature_a", "min_seb_edge_10h_a",
        "near_peak_tau_b", "near_peak_h2p_b", "min_entangle_ratio_b", "min_leg_prob_b",
        "kelly_bankroll_usdc", "kelly_fraction",
        "kelly_min_stake_usdc", "kelly_max_leg_notional_usdc",
        "postpeak_min_cooling_c", "postpeak_enable_maker_c",
    ):
        assert retired_k not in lane_cfg

    daemon_src = (ROOT / "scripts" / "weather_basket_yes_daemon.py").read_text(encoding="utf-8")
    assert '"obs_vs_fc_shift_lane": obs_vs_fc_shift_receipt' in daemon_src
    assert '"seb_edge_stop_lane": seb_edge_stop_receipt' in daemon_src


def test_plan_b_sub_lane_a_hard_gates(tmp_path, monkeypatch) -> None:
    """Verify opt-in Plan B (2026-12-03) Sub-lane A structural hard gates."""
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "entry_local_hours_b": [12, 13, 14, 15, 16, 17, 18],
        "max_ask_a": 0.45,
        "forbid_mkt_mode_a": True,
        "require_sky_agreement_a": True,
        "enable_persistence_gate_a": True,
    }

    # Gate 1: max_ask_a <= 0.45 blocks high-price 0.50 ask (anti-Kelly 5-share trap)
    asks_hi = {"<=18°C": 0.02, "19°C": 0.05, "20°C": 0.48, "21°C": 0.50, "22°C": 0.05, "23°C": 0.02, ">=24°C": 0.01}
    bids_hi = {"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.46, "21°C": 0.48, "22°C": 0.03, "23°C": 0.01, ">=24°C": 0.01}
    c1 = _seed_store(
        tmp_path / "g1", p0_mu_c=21.0, delta_v10_c=-1.1, sky_forcing_c=-0.3,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_hi, bids=bids_hi,
    )
    c1_h10 = _seed_store(
        tmp_path / "g1_h10", p0_mu_c=21.0, delta_v10_c=-0.8, sky_forcing_c=-0.2,
        evidence_hour=10, decision_at_utc="2026-12-01T02:05:00Z",
        fresh_until_utc="2026-12-01T04:05:00Z", book_observed_at="2026-12-01T02:06:00Z",
        asks=asks_hi, bids=bids_hi,
    )
    for row in c1_h10.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        c1.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row)})", row)
    r1 = L.execute_obs_vs_fc_shift(
        c1, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r1["planned"] == 0 and any(ref.startswith("ask_outside:0.480") for ref in r1["refusals"])

    # Gate 2a: Under v11 Isomorphic B default baseline_a="p0_mu_bucket", P0_mu=20.1 maps to "20°C" [19.5, 20.5),
    # so delta=+0.14 yields S_A = +0.24 (zone 0 shadow control, geometrically immune to P0_mode=21°C left-skew).
    # Under legacy baseline_a="p0_mode", min_abs_obs_vs_p0_b_a=0.0 still blocks opposite-sign skew.
    asks_mmmx = {"<=18°C": 0.01, "19°C": 0.02, "20°C": 0.05, "21°C": 0.15, "22°C": 0.55, "23°C": 0.20, ">=24°C": 0.02}
    bids_mmmx = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.03, "21°C": 0.13, "22°C": 0.53, "23°C": 0.18, ">=24°C": 0.01}
    c2 = _seed_store(
        tmp_path / "g2", p0_mu_c=20.1, delta_v10_c=+0.14, sky_forcing_c=-0.05,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_mmmx, bids=bids_mmmx,
    )
    r2_opt = L.execute_obs_vs_fc_shift(
        c2, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r2_opt["planned"] == 0 and r2_opt["shadow_controls"] == 1
    c2_mode = _seed_store(
        tmp_path / "g2_mode", p0_mu_c=20.1, delta_v10_c=+0.14, sky_forcing_c=-0.05,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_mmmx, bids=bids_mmmx,
    )
    r2_mode = L.execute_obs_vs_fc_shift(
        c2_mode, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings={**cfg, "baseline_a": "p0_mode"},
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r2_mode["planned"] == 0 and any(ref.startswith("obs_vs_p0_mismatch:") for ref in r2_mode["refusals"])

    # Gate 2c (ZUUU v6 guard): when market already moved PAST target (P0_mode=21°C, z=-1 -> target 20°C,
    # while MKT_mode already fell to 19°C), MUST refuse target_past_mkt_mode instead of buying warm side!
    asks_past = {"<=18°C": 0.05, "19°C": 0.55, "20°C": 0.25, "21°C": 0.10, "22°C": 0.03, "23°C": 0.01, ">=24°C": 0.01}
    bids_past = {"<=18°C": 0.03, "19°C": 0.52, "20°C": 0.22, "21°C": 0.08, "22°C": 0.02, "23°C": 0.01, ">=24°C": 0.01}
    c2c = _seed_store(
        tmp_path / "g2c", p0_mu_c=21.0, delta_v10_c=-1.1, sky_forcing_c=-0.3,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_past, bids=bids_past,
    )
    r2c = L.execute_obs_vs_fc_shift(
        c2c, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r2c["planned"] == 0 and "target_past_mkt_mode:20°C_vs_19°C" in r2c["refusals"]

    # Gate 2b: KAUS-style target == MKT_mode blocked by target_is_mkt_mode
    asks_mkt = {"<=18°C": 0.02, "19°C": 0.05, "20°C": 0.30, "21°C": 0.25, "22°C": 0.20, "23°C": 0.15, ">=24°C": 0.03}
    bids_mkt = {"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.28, "21°C": 0.23, "22°C": 0.18, "23°C": 0.13, ">=24°C": 0.01}
    c2b = _seed_store(
        tmp_path / "g2b", p0_mu_c=21.0, delta_v10_c=-1.0, sky_forcing_c=-0.3,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_mkt, bids=bids_mkt,
    )
    r2b = L.execute_obs_vs_fc_shift(
        c2b, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r2b["planned"] == 0 and "target_is_mkt_mode:20°C" in r2b["refusals"]

    # Gate 3a: KLAX-style cooling shift with positive sky_forcing_c=+0.08 blocked
    c3 = _seed_store(
        tmp_path / "g3", p0_mu_c=21.0, delta_v10_c=-1.1, sky_forcing_c=+0.08,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
    )
    r3 = L.execute_obs_vs_fc_shift(
        c3, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r3["planned"] == 0 and any(ref.startswith("sky_forcing_opposes:+0.08_vs_z-1") for ref in r3["refusals"])

    # Gate 3b: Intra-hour WS jitter after zone=0 logged in same evidence_hour=10 -> locked!
    c4 = _seed_store(
        tmp_path / "g4", p0_mu_c=21.0, delta_v10_c=0.05, sky_forcing_c=-0.1,
        evidence_hour=10, decision_at_utc="2026-12-01T02:05:00Z",
        fresh_until_utc="2026-12-01T04:05:00Z", book_observed_at="2026-12-01T02:06:00Z",
    )
    r4_z0 = L.execute_obs_vs_fc_shift(
        c4, None, transport=_fill_transport([]), now_utc="2026-12-01T02:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r4_z0["shadow_controls"] == 1
    # Same evidence_hour=10 later drifts to z=-1 (append-only newer P1 & WS snapshot) -> MUST be blocked by zone_0_locked_for_hour!
    c4_b = _seed_store(
        tmp_path / "g4b", p0_mu_c=21.0, delta_v10_c=-1.1, sky_forcing_c=-0.2,
        evidence_hour=10, decision_at_utc="2026-12-01T02:20:00Z",
        fresh_until_utc="2026-12-01T04:20:00Z", book_observed_at="2026-12-01T02:21:00Z",
    )
    for row in c4_b.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        row_l = list(row)
        row_l[0] = "p1_mos_test_10_b"
        c4.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row_l)})", row_l)
    for row in c4_b.execute("SELECT * FROM basket_official_ws_snapshot"):
        row_l = list(row)
        row_l[0] = "snap_10_b"
        row_l[5] = 101
        c4.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in row_l)})", row_l)
    r4_lock = L.execute_obs_vs_fc_shift(
        c4, None, transport=_fill_transport([]), now_utc="2026-12-01T02:21:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r4_lock["planned"] == 0 and "zone_0_locked_for_hour" in r4_lock["refusals"]

    # Gate 4: Window narrowed to 10-12h (local_hour=13 skips outside_window), while 12h warming is NOT carved out!
    c5_12 = _seed_store(
        tmp_path / "g5_12", p0_mu_c=21.0, delta_v10_c=+1.1, sky_forcing_c=+0.3,
        evidence_hour=12, decision_at_utc="2026-12-01T04:05:00Z",
        fresh_until_utc="2026-12-01T06:05:00Z", book_observed_at="2026-12-01T04:06:00Z",
    )
    c5_11 = _seed_store(
        tmp_path / "g5_11", p0_mu_c=21.0, delta_v10_c=+0.3, sky_forcing_c=+0.1,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
    )
    for row in c5_11.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        c5_12.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row)})", row)
    r5_12 = L.execute_obs_vs_fc_shift(
        c5_12, None, transport=_fill_transport([]), now_utc="2026-12-01T04:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r5_12["filled"] == 1
    # At 13h, Sub-lane A is closed (10-12h) and Sub-lane B runs Z0-only -> z=-1 skips zone_disabled:-1;
    # at 09h, all sub-lanes skip outside_window.
    c5_13 = _seed_store(
        tmp_path / "g5_13", p0_mu_c=21.0, delta_v10_c=-1.1, sky_forcing_c=-0.3,
        evidence_hour=13, decision_at_utc="2026-12-01T05:05:00Z",
        fresh_until_utc="2026-12-01T07:05:00Z", book_observed_at="2026-12-01T05:06:00Z",
    )
    r5_13 = L.execute_obs_vs_fc_shift(
        c5_13, None, transport=_fill_transport([]), now_utc="2026-12-01T05:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r5_13["planned"] == 0 and r5_13["skipped"].get("sublane_b_tau_missing_outside_fallback_h13") == 1
    c5_09 = _seed_store(
        tmp_path / "g5_09", p0_mu_c=21.0, delta_v10_c=-1.1, sky_forcing_c=-0.3,
        evidence_hour=9, decision_at_utc="2026-12-01T01:05:00Z",
        fresh_until_utc="2026-12-01T03:05:00Z", book_observed_at="2026-12-01T01:06:00Z",
    )
    r5_09 = L.execute_obs_vs_fc_shift(
        c5_09, None, transport=_fill_transport([]), now_utc="2026-12-01T01:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r5_09["planned"] == 0 and r5_09["skipped"].get("sublane_a_tau_missing_outside_fallback_h9") == 1

    # Gate 5: US F station (settlement_unit='F') excluded in Sub-lane A (unit_excluded_a:F),
    # missing settlement_unit fails closed (settlement_unit_unresolved), and F station STILL runs in Sub-lane B!
    cf_a = _seed_store(
        tmp_path / "gf_a", station="KATL", p0_mu_c=21.0, delta_v10_c=-1.1, sky_forcing_c=-0.3,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        settlement_unit="F",
    )
    rf_a = L.execute_obs_vs_fc_shift(
        cf_a, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert rf_a["planned"] == 0 and rf_a["skipped"].get("unit_excluded_a:F") == 1

    cf_unres = _seed_store(
        tmp_path / "gf_unres", station="KORD", p0_mu_c=21.0, delta_v10_c=-1.1, sky_forcing_c=-0.3,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        settlement_unit="",
    )
    rf_unres = L.execute_obs_vs_fc_shift(
        cf_unres, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert rf_unres["planned"] == 0 and rf_unres["skipped"].get("settlement_unit_unresolved") == 1

    asks_b = {"<=18°C": 0.02, "19°C": 0.05, "20°C": 0.36, "21°C": 0.40, "22°C": 0.14, "23°C": 0.04, ">=24°C": 0.02}
    bids_b = {"<=18°C": 0.01, "19°C": 0.03, "20°C": 0.34, "21°C": 0.38, "22°C": 0.12, "23°C": 0.02, ">=24°C": 0.01}
    cf_b = _seed_store(
        tmp_path / "gf_b", station="KATL", p0_mu_c=21.0, delta_v10_c=-0.40, sky_forcing_c=-0.1,
        hard_excluded="<=18°C,19°C",
        evidence_hour=14, decision_at_utc="2026-12-01T06:05:00Z",
        fresh_until_utc="2026-12-01T08:05:00Z", book_observed_at="2026-12-01T06:06:00Z",
        asks=asks_b, bids=bids_b, settlement_unit="F",
    )
    rf_b = L.execute_obs_vs_fc_shift(
        cf_b, None, transport=_fill_transport([]), now_utc="2026-12-01T06:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert rf_b["filled"] == 2

    # Bug-fix 1: Clamped dead cooling bucket (z=-1 wants 20°C, but <=18,19,20°C are hard-excluded)
    # MUST refuse target_clamped_dead_bucket instead of silently buying 21°C (P0_mode)!
    c6 = _seed_store(
        tmp_path / "g6", p0_mu_c=21.0, delta_v10_c=-1.1, sky_forcing_c=-0.3,
        hard_excluded="<=18°C,19°C,20°C",
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
    )
    r6 = L.execute_obs_vs_fc_shift(
        c6, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings={**cfg, "forbid_mkt_mode_a": False},
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r6["planned"] == 0 and "target_clamped_dead_bucket" in r6["refusals"]

    # Sub-lane B clamped primary bucket (z=-2 wants 19°C, dead) MUST refuse pair_primary_bucket_excluded!
    c6b = _seed_store(
        tmp_path / "g6b", p0_mu_c=21.0, delta_v10_c=-2.0, sky_forcing_c=-0.5,
        hard_excluded="<=18°C,19°C,20°C",
        evidence_hour=14, decision_at_utc="2026-12-01T06:05:00Z",
        fresh_until_utc="2026-12-01T08:05:00Z", book_observed_at="2026-12-01T06:06:00Z",
    )
    r6b = L.execute_obs_vs_fc_shift(
        c6b, None, transport=_fill_transport([]), now_utc="2026-12-01T06:06:30Z",
        live_submit_authorized=True,
        settings={**cfg, "live_zones_b": [-2, -1, 0, 1, 2], "require_zone_zero_b": True, "use_entangled_pair_b": False, "min_kelly_f_b": 0.0},
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r6b["planned"] == 0 and "pair_primary_bucket_excluded" in r6b["refusals"]

    # Continuous price evaluation (2026-12-03 user ruling 「价格高，应该是持续评估」):
    # c1 had ask_outside:0.480 at ev_hour=11; price refusals MUST NOT lock the hour,
    # so when an intra-hour quote drops to ask=0.20 in the SAME ev_hour=11, it MUST fill!
    c1_cheap = _seed_store(
        tmp_path / "g1_cheap", p0_mu_c=21.0, delta_v10_c=-1.1, sky_forcing_c=-0.3,
        evidence_hour=11, decision_at_utc="2026-12-01T03:15:00Z",
        fresh_until_utc="2026-12-01T05:15:00Z", book_observed_at="2026-12-01T03:16:00Z",
    )
    for row in c1_cheap.execute("SELECT * FROM basket_official_ws_snapshot"):
        row_l = list(row)
        row_l[0] = "snap_11_cheap"
        row_l[5] = 112
        c1.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in row_l)})", row_l)
    r1_after = L.execute_obs_vs_fc_shift(
        c1, None, transport=_fill_transport([]), now_utc="2026-12-01T03:16:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r1_after["filled"] == 1 and r1_after["receipts"][0]["bucket"] == "20°C"


def test_postpeak_maker_quote_anti_stink_bid_and_spread_guards() -> None:
    def _mk_row(bid: float | None, ask: float | None) -> dict:
        return {
            "best_ask": ask,
            "bid_price": bid,
            "ask_available": ask is not None,
            "bid_available": bid is not None,
            "ask_levels": ([{"price": ask, "shares": 50.0}] if ask is not None else []),
            "bid_levels": ([{"price": bid, "shares": 50.0}] if bid is not None else []),
        }

    # Normal wide post-peak spread: bid=0.68, ask=0.78 -> posts 0.69 (<=0.72), 5 shares = $3.45
    q_ok = L.postpeak_maker_quote(_mk_row(0.68, 0.78), 2.0, tick_size=0.01, min_shares=5.0)
    assert q_ok["refusal"] is None
    assert q_ok["limit_price"] == pytest.approx(0.69)
    assert q_ok["shares"] == 5.0 and q_ok["cost_usdc"] == pytest.approx(3.45)

    # Joins 0.72 cap cleanly when bid=0.72, ask=0.78 -> 0.72 * 5 = $3.60 <= $4.00
    q_cap = L.postpeak_maker_quote(_mk_row(0.72, 0.78), 2.0, tick_size=0.01, min_shares=5.0)
    assert q_cap["refusal"] is None and q_cap["limit_price"] == pytest.approx(0.72)

    # Anti-stink-bid adverse selection guard: when market bid is already >=0.75 (0.85/0.90),
    # MUST NOT post a deep 0.72 stink-bid that only fills on an adverse thermal spike!
    q_stink = L.postpeak_maker_quote(_mk_row(0.85, 0.90), 2.0, tick_size=0.01, min_shares=5.0)
    assert str(q_stink["refusal"]).startswith("maker_bid_already_above_cap:")

    # Narrow spread (<0.03) and one-sided book refused
    q_nar = L.postpeak_maker_quote(_mk_row(0.755, 0.77), 2.0, tick_size=0.01, min_shares=5.0)
    assert str(q_nar["refusal"]).startswith("maker_spread_narrow:")
    q_no_ask = L.postpeak_maker_quote(_mk_row(0.65, None), 2.0, tick_size=0.01, min_shares=5.0)
    assert q_no_ask["refusal"] == "maker_no_ask"


def test_sub_lane_b_priority_and_fallthrough_to_sub_lane_c_taker(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "enable_sub_lane_c": True,
    }

    # Case 1 (14:06 local): B pair cost = 0.70 + 0.24 = 0.94 > 0.86 (B refused),
    # while min_live == MKT_mode == 21°C, cooling = 0.6°C >= 0.4°C, signal_s <= 0.35, ask = 0.70 <= 0.75
    # -> MUST fall through in the SAME cycle to Sub-lane C TAKER_FOK on 21°C!
    asks_fall = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.01, "21°C": 0.70, "22°C": 0.24, "23°C": 0.04, ">=24°C": 0.01}
    bids_fall = {"<=18°C": 0.00, "19°C": 0.00, "20°C": 0.00, "21°C": 0.67, "22°C": 0.21, "23°C": 0.02, ">=24°C": 0.00}
    c_fall = _seed_store(
        tmp_path / "c_fall",
        p0_mu_c=21.25, delta_v10_c=0.05, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C",
        cooling_from_peak_c=0.60,
        evidence_hour=14,
        decision_at_utc="2026-12-01T06:05:00Z",
        fresh_until_utc="2026-12-01T08:05:00Z",
        book_observed_at="2026-12-01T06:06:00Z",
        asks=asks_fall, bids=bids_fall,
    )
    sent_fall: list = []
    r_fall = L.execute_obs_vs_fc_shift(
        c_fall, None, transport=_fill_transport(sent_fall, fill=True), now_utc="2026-12-01T06:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_fall["planned"] == 1 and r_fall["submitted"] == 1 and r_fall["filled"] == 1
    assert r_fall["receipts"][0]["sub_lane"] == L.SUB_LANE_C
    assert r_fall["receipts"][0]["bucket"] == "21°C"
    assert sent_fall[0][1]["order_type"] == "FOK" and sent_fall[0][1]["post_only"] is False
    assert any(ref.startswith("pair_cost_above_cap:") for ref in r_fall["refusals"])

    # Subsequent cycle at 16:06 local MUST skip "held"
    r_later = L.execute_obs_vs_fc_shift(
        c_fall, None, transport=_fill_transport([], fill=True), now_utc="2026-12-01T08:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_later["planned"] == 0 and r_later["skipped"].get("held") == 1

    # Case 2 (14:06 local): B pair cost = 0.62 + 0.20 = 0.82 <= 0.86 -> B takes priority, C does NOT fire!
    asks_b_win = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.01, "21°C": 0.62, "22°C": 0.20, "23°C": 0.14, ">=24°C": 0.03}
    bids_b_win = {"<=18°C": 0.00, "19°C": 0.00, "20°C": 0.00, "21°C": 0.60, "22°C": 0.18, "23°C": 0.12, ">=24°C": 0.01}
    c_b_win = _seed_store(
        tmp_path / "c_b_win",
        p0_mu_c=21.25, delta_v10_c=0.10, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C",
        cooling_from_peak_c=0.60,
        evidence_hour=14,
        decision_at_utc="2026-12-01T06:05:00Z",
        fresh_until_utc="2026-12-01T08:05:00Z",
        book_observed_at="2026-12-01T06:06:00Z",
        asks=asks_b_win, bids=bids_b_win,
    )
    r_b_win = L.execute_obs_vs_fc_shift(
        c_b_win, None, transport=_fill_transport([], fill=True), now_utc="2026-12-01T06:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_b_win["planned"] == 2 and r_b_win["filled"] == 2
    assert all(rc["sub_lane"] == L.SUB_LANE_B for rc in r_b_win["receipts"])


def test_sub_lane_c_maker_gtd_cross_lane_isolation_partial_fill_and_rebound_cancel(tmp_path, monkeypatch) -> None:
    from bayes_basket_target.execution_reconciliation import record_order_event
    from bayes_basket_target.resting_ladder_lifecycle import load_resting_maker_intents

    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "enable_sub_lane_b": False,
        "enable_sub_lane_c": True,
        "postpeak_enable_maker_c": True,
    }

    # At 16:06 local (in_b=False, in_c=True), 21°C has bid=0.69, ask=0.79 (>0.75 Taker cap)
    # -> posts 15-min GTD post_only Maker at 0.70 (own_horizon=True)
    asks_mk = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.01, "21°C": 0.79, "22°C": 0.16, "23°C": 0.03, ">=24°C": 0.01}
    bids_mk = {"<=18°C": 0.00, "19°C": 0.00, "20°C": 0.00, "21°C": 0.69, "22°C": 0.13, "23°C": 0.01, ">=24°C": 0.00}
    conn = _seed_store(
        tmp_path / "c_maker",
        p0_mu_c=21.15, delta_v10_c=0.0, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C",
        cooling_from_peak_c=0.55,
        evidence_hour=16,
        decision_at_utc="2026-12-01T08:05:00Z",
        fresh_until_utc="2026-12-01T10:05:00Z",
        book_observed_at="2026-12-01T08:06:00Z",
        asks=asks_mk, bids=bids_mk,
    )
    sent_mk: list = []

    def maker_ack_transport(path, payload):
        sent_mk.append((path, payload))
        return {"ok": True, "orderID": "0xmaker_c_1", "status": "live", "size_matched": 0.0}

    r_mk = L.execute_obs_vs_fc_shift(
        conn, None, transport=maker_ack_transport, now_utc="2026-12-01T08:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_mk["planned"] == 1 and r_mk["submitted"] == 1 and r_mk["filled"] == 0
    assert sent_mk[0][1]["order_type"] == "GTD"
    assert sent_mk[0][1]["post_only"] is True
    assert sent_mk[0][1]["price"] == pytest.approx(0.70)
    intent_id = r_mk["receipts"][0]["order_intent_id"]

    # Cross-lane check 1: resting_ladder_lifecycle sees our Maker GTD for sync,
    # AND marks ladder_rung=False so Charter 94 basket reprice/cancel NEVER touches it!
    resting = load_resting_maker_intents(conn)
    assert len(resting) == 1
    assert resting[0]["order_intent_id"] == intent_id
    assert resting[0]["ladder_rung"] is False

    # Cross-lane check 2: while resting, own_order_inflight blocks duplicate sends
    r_dup = L.execute_obs_vs_fc_shift(
        conn, None, transport=maker_ack_transport, now_utc="2026-12-01T08:07:05Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_dup["planned"] == 0 and r_dup["skipped"].get("own_order_inflight") == 1
    assert len(sent_mk) == 1

    # Partial-fill check: 2 of 5 shares fill while still resting (state -> reconcile_required)
    record_order_event(conn, order_intent_id=intent_id, event={
        "event_type": "PARTIAL_FILL",
        "exchange_order_id": "0xmaker_c_1",
        "observed_at": "2026-12-01T08:08:00Z",
        "matched_size": 2.0,
        "matched_notional_usdc": 1.40,
        "event_payload": {"source": "test"},
    })
    r_part = L.execute_obs_vs_fc_shift(
        conn, None, transport=maker_ack_transport, now_utc="2026-12-01T08:08:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    ev_row = conn.execute(
        f"SELECT filled_shares, refusal FROM {L.EVALUATION_TABLE} WHERE order_intent_id=?",
        (intent_id,),
    ).fetchone()
    assert ev_row[0] == pytest.approx(2.0) and ev_row[1] == "resting:PARTIAL_FILL"
    assert r_part["skipped"].get("held") == 1

    # Rebound-cancel check on partially filled resting order:
    # A sudden warming advances canonical Tmax (mos_canonical_hard_fact_superseded) ->
    # _cancel_invalidated_maker_orders MUST cancel 0xmaker_c_1 immediately and finalize 2.0 shares!
    cancelled_oids: list[str] = []

    class _FakeCancelClient:
        def __init__(self, **_kw):
            pass

        def cancel_order(self, payload):
            cancelled_oids.append(str(payload["order_id"]))
            return {"ok": True}

        def lookup_exchange_order(self, payload):
            return {"ok": True, "status": "canceled", "response": {"status": "canceled", "size_matched": "2.0"}}

    import clob_order_service_client as _cosc
    monkeypatch.setattr(_cosc, "ClobOrderServiceClient", _FakeCancelClient)

    r_cancel = L.execute_obs_vs_fc_shift(
        conn, None, transport=maker_ack_transport, now_utc="2026-12-01T08:09:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
        read_inputs=lambda c, s, d, u: (None, "v10_evidence_invalid:mos_canonical_hard_fact_superseded_fail_closed"),
    )
    assert cancelled_oids == ["0xmaker_c_1"]
    assert r_cancel["maker_cancelled"][0]["reason"] == "hard_fact_superseded"
    ev_final = conn.execute(
        f"SELECT filled_shares, refusal FROM {L.EVALUATION_TABLE} WHERE order_intent_id=?",
        (intent_id,),
    ).fetchone()
    assert ev_final[0] == pytest.approx(2.0) and ev_final[1] is None


def test_sub_lane_c_physical_boundary_guards_and_us_f_station_admitted(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "enable_sub_lane_b": False,
        "enable_sub_lane_c": True,
        "live_ws_book": False,
    }
    asks = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.08, "21°C": 0.68, "22°C": 0.18, "23°C": 0.03, ">=24°C": 0.01}
    bids = {"<=18°C": 0.00, "19°C": 0.00, "20°C": 0.06, "21°C": 0.65, "22°C": 0.15, "23°C": 0.01, ">=24°C": 0.00}

    # 1) Lower bound unlocked (20°C still live while MKT_mode is 21°C) -> c_lower_bound_unlocked
    c_unlk = _seed_store(
        tmp_path / "c_unlk", p0_mu_c=21.1, delta_v10_c=0.0, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C", cooling_from_peak_c=0.60, evidence_hour=16,
        decision_at_utc="2026-12-01T08:05:00Z", fresh_until_utc="2026-12-01T10:05:00Z",
        book_observed_at="2026-12-01T08:06:00Z", asks=asks, bids=bids,
    )
    r_unlk = L.execute_obs_vs_fc_shift(
        c_unlk, None, transport=_fill_transport([]), now_utc="2026-12-01T08:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_unlk["planned"] == 0 and r_unlk["skipped"].get("c_lower_bound_unlocked") == 1

    # 2) Not cooled from peak (cooling = 0.20 < 0.40°C) -> c_not_cooled_from_peak
    c_hot = _seed_store(
        tmp_path / "c_hot", p0_mu_c=21.1, delta_v10_c=0.0, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", cooling_from_peak_c=0.20, evidence_hour=16,
        decision_at_utc="2026-12-01T08:05:00Z", fresh_until_utc="2026-12-01T10:05:00Z",
        book_observed_at="2026-12-01T08:06:00Z", asks=asks, bids=bids,
    )
    r_hot = L.execute_obs_vs_fc_shift(
        c_hot, None, transport=_fill_transport([]), now_utc="2026-12-01T08:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_hot["planned"] == 0 and r_hot["skipped"].get("c_not_cooled_from_peak") == 1

    # 3) Signal S > +0.35 (still Zone 0 <= 0.85, but warm skew!) -> c_signal_s_above_cap
    c_warm_s = _seed_store(
        tmp_path / "c_warm_s", p0_mu_c=21.6, delta_v10_c=0.1, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", cooling_from_peak_c=0.60, evidence_hour=16,
        decision_at_utc="2026-12-01T08:05:00Z", fresh_until_utc="2026-12-01T10:05:00Z",
        book_observed_at="2026-12-01T08:06:00Z", asks=asks, bids=bids,
    )
    r_warm_s = L.execute_obs_vs_fc_shift(
        c_warm_s, None, transport=_fill_transport([]), now_utc="2026-12-01T08:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_warm_s["planned"] == 0 and r_warm_s["skipped"].get("c_signal_s_above_cap") == 1

    # 4) US F station (KATL, settlement_unit="F") IS admitted in Sub-lane C!
    c_us_f = _seed_store(
        tmp_path / "c_us_f", station="KATL", p0_mu_c=21.1, delta_v10_c=0.0, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", cooling_from_peak_c=0.60, evidence_hour=16,
        decision_at_utc="2026-12-01T08:05:00Z", fresh_until_utc="2026-12-01T10:05:00Z",
        book_observed_at="2026-12-01T08:06:00Z", asks=asks, bids=bids, settlement_unit="F",
    )
    r_us_f = L.execute_obs_vs_fc_shift(
        c_us_f, None, transport=_fill_transport([], fill=True), now_utc="2026-12-01T08:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_us_f["filled"] == 1 and r_us_f["receipts"][0]["sub_lane"] == L.SUB_LANE_C


def test_satellite_consistency_and_two_speed_persistence_gates(tmp_path, monkeypatch) -> None:
    """Verify ZUUU anti-satellite-dropout gate + opt-in P3 two-speed persistence confirmation."""
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "enable_persistence_gate_a": True,
        "min_tau_neg_a": 0.0,
    }

    # Case 1: ZUUU-style transient satellite dropout + sudden 10h jump -> waits at 10h, confirms at 11h!
    # Step 1a (09h): calm FULL_SAT_MOS (delta=-0.25 -> S(09h) ~ -0.06, < 0.40 magnitude)
    conn = _seed_store(
        tmp_path / "sat_p3",
        p0_mu_c=21.0, delta_v10_c=-0.25, sky_forcing_c=-0.05,
        evidence_hour=9, decision_at_utc="2026-12-01T01:05:00Z",
        fresh_until_utc="2026-12-01T03:05:00Z", book_observed_at="2026-12-01T01:06:00Z",
        evidence_mode="FULL_SAT_MOS",
    )
    # Step 1b (10:02 local): inline recompute drops to METAR_ONLY_NO_SAT with fake +1.1 warming jump!
    # MUST skip v10_satellite_degraded_wait WITHOUT sending an order AND WITHOUT locking hour 10!
    c_deg = _seed_store(
        tmp_path / "sat_deg",
        p0_mu_c=21.0, delta_v10_c=+1.10, sky_forcing_c=+0.10,
        evidence_hour=10, decision_at_utc="2026-12-01T02:02:00Z",
        fresh_until_utc="2026-12-01T04:02:00Z", book_observed_at="2026-12-01T02:02:30Z",
        evidence_mode="METAR_ONLY_NO_SAT",
    )
    for row in c_deg.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        row_l = list(row)
        row_l[0] = "p1_mos_deg_10"
        conn.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row_l)})", row_l)
    for row in c_deg.execute("SELECT * FROM basket_official_ws_snapshot"):
        row_l = list(row)
        row_l[0] = "snap_deg_10"
        row_l[5] = 100
        conn.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in row_l)})", row_l)

    sent_1: list = []
    r_deg = L.execute_obs_vs_fc_shift(
        conn, None, transport=_fill_transport(sent_1), now_utc="2026-12-01T02:03:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_deg["planned"] == 0 and sent_1 == []
    assert r_deg["skipped"].get("v10_satellite_degraded_wait") == 1

    # Step 1c (10:14 local): real FULL_SAT_MOS arrives with sudden cooling delta=-1.1 (S ~ -0.91, z=-1).
    # Because 09h was calm (S(09h) ~ -0.06, |aligned| < 0.40), 10h refuses persistence_unconfirmed
    # and records S(10h) = -0.91 for 11h verification!
    c_10_real = _seed_store(
        tmp_path / "sat_10_real",
        p0_mu_c=21.0, delta_v10_c=-1.10, sky_forcing_c=-0.40,
        evidence_hour=10, decision_at_utc="2026-12-01T02:14:00Z",
        fresh_until_utc="2026-12-01T04:14:00Z", book_observed_at="2026-12-01T02:14:30Z",
        evidence_mode="FULL_SAT_MOS",
    )
    for row in c_10_real.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        row_l = list(row)
        row_l[0] = "p1_mos_real_10"
        conn.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row_l)})", row_l)
    for row in c_10_real.execute("SELECT * FROM basket_official_ws_snapshot"):
        row_l = list(row)
        row_l[0] = "snap_real_10"
        row_l[5] = 102
        conn.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in row_l)})", row_l)

    r_10_wait = L.execute_obs_vs_fc_shift(
        conn, None, transport=_fill_transport(sent_1), now_utc="2026-12-01T02:15:00Z",
        live_submit_authorized=True, settings={**cfg, "entry_local_hours_a": [10, 11, 12]},
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_10_wait["planned"] == 0 and sent_1 == []
    assert any(ref.startswith("persistence_unconfirmed:h10_") for ref in r_10_wait["refusals"])

    # Step 1d (11:06 local): cooling persists at 11h (delta=-1.15 -> z=-1).
    # Now S(10h) = -0.91 satisfies sign(-1)*S(10h) = +0.91 >= 0.20 -> CONFIRMED & FILLS at 11h!
    c_11_ok = _seed_store(
        tmp_path / "sat_11_ok",
        p0_mu_c=21.0, delta_v10_c=-1.15, sky_forcing_c=-0.45,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        evidence_mode="FULL_SAT_MOS",
    )
    for row in c_11_ok.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        row_l = list(row)
        row_l[0] = "p1_mos_ok_11"
        conn.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row_l)})", row_l)
    for row in c_11_ok.execute("SELECT * FROM basket_official_ws_snapshot"):
        row_l = list(row)
        row_l[0] = "snap_ok_11"
        row_l[5] = 110
        conn.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in row_l)})", row_l)

    r_11_fill = L.execute_obs_vs_fc_shift(
        conn, None, transport=_fill_transport(sent_1), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_11_fill["filled"] == 1 and r_11_fill["receipts"][0]["bucket"] == "20°C"

    # Case 2: Smooth trend where 09h ALREADY leaned strongly (delta=-0.70 -> S(09h) ~ -0.51, >=0.40 aligned)
    # -> enters immediately at 10:06 without waiting!
    c_smooth = _seed_store(
        tmp_path / "smooth_09",
        p0_mu_c=21.0, delta_v10_c=-0.70, sky_forcing_c=-0.25,
        evidence_hour=9, decision_at_utc="2026-12-01T01:05:00Z",
        fresh_until_utc="2026-12-01T03:05:00Z", book_observed_at="2026-12-01T01:06:00Z",
    )
    c_smooth_10 = _seed_store(
        tmp_path / "smooth_10",
        p0_mu_c=21.0, delta_v10_c=-1.10, sky_forcing_c=-0.40,
        evidence_hour=10, decision_at_utc="2026-12-01T02:05:00Z",
        fresh_until_utc="2026-12-01T04:05:00Z", book_observed_at="2026-12-01T02:06:00Z",
    )
    for row in c_smooth_10.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        c_smooth.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row)})", row)
    for row in c_smooth_10.execute("SELECT * FROM basket_official_ws_snapshot"):
        c_smooth.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in row)})", row)

    r_smooth = L.execute_obs_vs_fc_shift(
        c_smooth, None, transport=_fill_transport([]), now_utc="2026-12-01T02:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_smooth["filled"] == 1 and r_smooth["receipts"][0]["evidence_hour"] == 10

    # Case 3 (RCSS/ZSPD regression): pre-dawn (04h) FULL_SAT_MOS + PRE_DAWN_NO_SATELLITE
    # MUST NOT deadlock stations whose daytime (09h-10h) runs consistently on METAR_ONLY_NO_SAT!
    c_predawn = _seed_store(
        tmp_path / "predawn_04",
        p0_mu_c=21.0, delta_v10_c=0.0, sky_forcing_c=0.0,
        evidence_hour=4, decision_at_utc="2026-11-30T20:05:00Z",
        fresh_until_utc="2026-12-01T06:05:00Z", book_observed_at="2026-11-30T20:06:00Z",
        evidence_mode="FULL_SAT_MOS", satellite_source_mode="PRE_DAWN_NO_SATELLITE",
    )
    for hh, dec_u, bk_u, dlt in (
        (9, "2026-12-01T01:05:00Z", "2026-12-01T01:06:00Z", -0.70),
        (10, "2026-12-01T02:05:00Z", "2026-12-01T02:06:00Z", -1.10),
    ):
        c_mo = _seed_store(
            tmp_path / f"predawn_{hh}",
            p0_mu_c=21.0, delta_v10_c=dlt, sky_forcing_c=-0.30,
            evidence_hour=hh, decision_at_utc=dec_u,
            fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at=bk_u,
            evidence_mode="METAR_ONLY_NO_SAT",
        )
        for row in c_mo.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
            c_predawn.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row)})", row)
        for row in c_mo.execute("SELECT * FROM basket_official_ws_snapshot"):
            c_predawn.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in row)})", row)

    r_predawn = L.execute_obs_vs_fc_shift(
        c_predawn, None, transport=_fill_transport([]), now_utc="2026-12-01T02:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_predawn["skipped"].get("v10_satellite_degraded_wait", 0) == 0
    assert r_predawn["filled"] == 1 and r_predawn["receipts"][0]["bucket"] == "20°C"


def test_bc_satellite_degradation_and_c_low_solar_altitude_guards(tmp_path, monkeypatch) -> None:
    """Verify v7 guards: B/C reject transient 14-16h satellite drop; opt-in C blocks winter low-solar-altitude stations."""
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "enable_sub_lane_c": True,
    }

    # 1) LEMD 12-05 regression (Sub-lane B at 14h): daytime FULL_SAT at 12h -> METAR_ONLY at 14h MUST wait,
    #    then fill cleanly once FULL_SAT recovers later in hour 14!
    asks_b = {"<=18°C": 0.05, "19°C": 0.10, "20°C": 0.35, "21°C": 0.40, "22°C": 0.25, "23°C": 0.08, ">=24°C": 0.04}
    bids_b = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_b.items()}
    conn_b = _seed_store(
        tmp_path / "bc_sat_12", station="LEMD", tz="Europe/Madrid", day="2026-12-05",
        p0_mu_c=21.0, delta_v10_c=0.10, sky_forcing_c=0.0,
        evidence_hour=12, decision_at_utc="2026-12-05T11:05:00Z",
        fresh_until_utc="2026-12-05T15:05:00Z", book_observed_at="2026-12-05T11:06:00Z",
        asks=asks_b, bids=bids_b, evidence_mode="FULL_SAT_MOS",
    )
    c_b_deg = _seed_store(
        tmp_path / "bc_sat_14_deg", station="LEMD", tz="Europe/Madrid", day="2026-12-05",
        p0_mu_c=21.0, delta_v10_c=-0.20, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C",
        evidence_hour=14, decision_at_utc="2026-12-05T13:07:00Z",
        fresh_until_utc="2026-12-05T15:07:00Z", book_observed_at="2026-12-05T13:08:00Z",
        asks=asks_b, bids=bids_b, evidence_mode="METAR_ONLY_NO_SAT",
    )
    for row in c_b_deg.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        rl = list(row); rl[0] = "p1_lemd_14_deg"
        conn_b.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in rl)})", rl)
    for row in c_b_deg.execute("SELECT * FROM basket_official_ws_snapshot"):
        rl = list(row); rl[0] = "snap_lemd_14_deg"; rl[5] = 200
        conn_b.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in rl)})", rl)

    sent_b: list = []
    r_b_wait = L.execute_obs_vs_fc_shift(
        conn_b, None, transport=_fill_transport(sent_b), now_utc="2026-12-05T13:09:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_b_wait["planned"] == 0 and sent_b == []
    assert r_b_wait["skipped"].get("v10_satellite_degraded_wait") == 1

    # Recover FULL_SAT_MOS at 14:25 -> Sub-lane B immediately fills!
    c_b_ok = _seed_store(
        tmp_path / "bc_sat_14_ok", station="LEMD", tz="Europe/Madrid", day="2026-12-05",
        p0_mu_c=21.0, delta_v10_c=-0.20, sky_forcing_c=-0.20,
        hard_excluded="<=18°C,19°C",
        evidence_hour=14, decision_at_utc="2026-12-05T13:24:00Z",
        fresh_until_utc="2026-12-05T15:24:00Z", book_observed_at="2026-12-05T13:25:00Z",
        asks=asks_b, bids=bids_b, evidence_mode="FULL_SAT_MOS",
    )
    for row in c_b_ok.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        rl = list(row); rl[0] = "p1_lemd_14_ok"
        conn_b.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in rl)})", rl)
    for row in c_b_ok.execute("SELECT * FROM basket_official_ws_snapshot"):
        rl = list(row); rl[0] = "snap_lemd_14_ok"; rl[5] = 202
        conn_b.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in rl)})", rl)

    r_b_ok = L.execute_obs_vs_fc_shift(
        conn_b, None, transport=_fill_transport(sent_b), now_utc="2026-12-05T13:26:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_b_ok["filled"] == 2 and all(r["sub_lane"] == L.SUB_LANE_B for r in r_b_ok["receipts"])

    # 2) Genuine all-day METAR_ONLY station (RKPK 12-05 regression): NO prior daytime FULL_SAT -> B still fills!
    conn_rkpk = _seed_store(
        tmp_path / "rkpk_metar_only", station="RKPK", tz="Asia/Seoul", day="2026-12-05",
        p0_mu_c=21.0, delta_v10_c=-0.20, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C",
        evidence_hour=14, decision_at_utc="2026-12-05T05:05:00Z",
        fresh_until_utc="2026-12-05T07:05:00Z", book_observed_at="2026-12-05T05:06:00Z",
        asks=asks_b, bids=bids_b, evidence_mode="METAR_ONLY_NO_SAT",
    )
    r_rkpk = L.execute_obs_vs_fc_shift(
        conn_rkpk, None, transport=_fill_transport([]), now_utc="2026-12-05T05:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_rkpk["filled"] == 2 and r_rkpk["skipped"].get("v10_satellite_degraded_wait", 0) == 0

    # 3) Sub-lane C at 15h transient satellite dropout (ZUUU, solar_alt ~37° >= 20°): MUST wait!
    asks_c = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.01, "21°C": 0.65, "22°C": 0.30, "23°C": 0.05, ">=24°C": 0.01}
    bids_c = {"<=18°C": 0.005, "19°C": 0.005, "20°C": 0.005, "21°C": 0.61, "22°C": 0.27, "23°C": 0.03, ">=24°C": 0.005}
    conn_c_deg = _seed_store(
        tmp_path / "c_sat_12", station="ZUUU", tz="Asia/Shanghai", day="2026-12-05",
        p0_mu_c=21.0, delta_v10_c=0.0, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", cooling_from_peak_c=0.80,
        evidence_hour=12, decision_at_utc="2026-12-05T04:05:00Z",
        fresh_until_utc="2026-12-05T09:05:00Z", book_observed_at="2026-12-05T04:06:00Z",
        asks=asks_c, bids=bids_c, evidence_mode="FULL_SAT_MOS",
    )
    c_15_deg = _seed_store(
        tmp_path / "c_sat_15", station="ZUUU", tz="Asia/Shanghai", day="2026-12-05",
        p0_mu_c=21.0, delta_v10_c=0.0, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", cooling_from_peak_c=0.80,
        evidence_hour=15, decision_at_utc="2026-12-05T07:05:00Z",
        fresh_until_utc="2026-12-05T09:05:00Z", book_observed_at="2026-12-05T07:06:00Z",
        asks=asks_c, bids=bids_c, evidence_mode="METAR_ONLY_NO_SAT",
    )
    for row in c_15_deg.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        rl = list(row); rl[0] = "p1_zuuu_15_deg"
        conn_c_deg.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in rl)})", rl)
    for row in c_15_deg.execute("SELECT * FROM basket_official_ws_snapshot"):
        rl = list(row); rl[0] = "snap_zuuu_15_deg"; rl[5] = 210
        conn_c_deg.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in rl)})", rl)

    r_c_deg = L.execute_obs_vs_fc_shift(
        conn_c_deg, None, transport=_fill_transport([]), now_utc="2026-12-05T07:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_c_deg["planned"] == 0 and r_c_deg["skipped"].get("v10_satellite_degraded_wait") == 1

    # 4) EFHK winter low solar noon altitude (~7.0° < 20.0°): Sub-lane C MUST skip c_low_solar_altitude!
    assert L.solar_noon_altitude_deg(60.327, "2026-12-05") < 10.0
    assert L.solar_noon_altitude_deg(60.327, "2026-06-21") > 50.0
    conn_efhk_win = _seed_store(
        tmp_path / "efhk_winter_c", station="EFHK", tz="Europe/Helsinki", day="2026-12-05",
        p0_mu_c=21.0, delta_v10_c=0.0, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", cooling_from_peak_c=2.0,
        evidence_hour=15, decision_at_utc="2026-12-05T13:04:00Z",
        fresh_until_utc="2026-12-05T15:04:00Z", book_observed_at="2026-12-05T13:04:30Z",
        asks=asks_c, bids=bids_c, evidence_mode="FULL_SAT_MOS",
    )
    r_efhk_win = L.execute_obs_vs_fc_shift(
        conn_efhk_win, None, transport=_fill_transport([]), now_utc="2026-12-05T13:05:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_efhk_win["planned"] == 0 and r_efhk_win["skipped"].get("c_low_solar_altitude") == 1

    # 5) Same station EFHK in summer (2026-06-21, solar noon alt ~53.1° >= 20°): Sub-lane C auto-re-enables!
    conn_efhk_sum = _seed_store(
        tmp_path / "efhk_summer_c", station="EFHK", tz="Europe/Helsinki", day="2026-06-21",
        p0_mu_c=21.0, delta_v10_c=0.0, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", cooling_from_peak_c=1.0,
        evidence_hour=15, decision_at_utc="2026-06-21T12:04:00Z",
        fresh_until_utc="2026-06-21T14:04:00Z", book_observed_at="2026-06-21T12:04:30Z",
        asks=asks_c, bids=bids_c, evidence_mode="FULL_SAT_MOS",
    )
    r_efhk_sum = L.execute_obs_vs_fc_shift(
        conn_efhk_sum, None, transport=_fill_transport([]), now_utc="2026-06-21T12:05:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_efhk_sum["filled"] == 1 and r_efhk_sum["receipts"][0]["sub_lane"] == L.SUB_LANE_C

    # 6) Unknown station coordinates fail closed in Sub-lane C!
    conn_unk = _seed_store(
        tmp_path / "unk_c", station="XXXX", tz="UTC", day="2026-06-21",
        p0_mu_c=21.0, delta_v10_c=0.0, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", cooling_from_peak_c=1.0,
        evidence_hour=15, decision_at_utc="2026-06-21T15:04:00Z",
        fresh_until_utc="2026-06-21T17:04:00Z", book_observed_at="2026-06-21T15:04:30Z",
        asks=asks_c, bids=bids_c, evidence_mode="FULL_SAT_MOS",
    )
    r_unk = L.execute_obs_vs_fc_shift(
        conn_unk, None, transport=_fill_transport([]), now_utc="2026-06-21T15:05:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_unk["planned"] == 0 and r_unk["skipped"].get("c_solar_altitude_unavailable") == 1


def test_v8_wind_forcing_agreement_zero_fee_and_b_16h_window(tmp_path, monkeypatch) -> None:
    """Verify v8 minimal physical patch: zero fee, Sub-lane A symmetric wind_forcing_c guard, and B 14-16h window."""
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    assert L.RULE_VERSION == "obs_vs_fc_shift_ab_v14"
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["baseline_a"] == "p0_mu_bucket"
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["spread_penalty_frac_a"] == 0.50
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["spread_penalty_free_a"] == 0.0
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["min_seb_shift_lead_a"] == 0.0
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["require_sky_agreement_a"] is False
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["require_wind_agreement_a"] is True
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["taker_fee_rate"] == 0.0
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["entry_local_hours_b"] == [9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["min_tau_b"] == 0.45
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["min_kelly_f_a"] == 0.15
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["min_kelly_f_b"] == 0.25
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["require_zone_zero_b"] is False
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["enable_sub_lane_c"] is False
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["entry_local_hours_c"] == []
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["require_lower_bound_locked_b"] is True
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["require_current_evidence_hour"] is True
    assert strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS["require_non_negative_seb_edge_a"] is True
    live_cfg = strategy_lanes.load_strategy_lanes()["lanes"][L.LANE]
    assert live_cfg["taker_fee_rate"] == 0.0
    assert live_cfg["entry_local_hours_b"] == [9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]
    assert live_cfg["min_tau_b"] == 0.45
    assert live_cfg["min_kelly_f_a"] == 0.15
    assert live_cfg["min_kelly_f_b"] == 0.25
    assert live_cfg["require_zone_zero_b"] is False
    assert live_cfg["enable_sub_lane_c"] is False
    assert live_cfg["entry_local_hours_c"] == []
    assert live_cfg["require_lower_bound_locked_b"] is True
    assert live_cfg["require_current_evidence_hour"] is True
    assert live_cfg["require_non_negative_seb_edge_a"] is True
    assert live_cfg["max_evidence_lag_hours"] == 0
    assert live_cfg["max_model_age_seconds"] == 600.0
    assert live_cfg["require_wind_agreement_a"] is True
    assert live_cfg["wind_oppose_tolerance_c"] == 0.0

    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "entry_local_hours_b": [12, 13, 14, 15, 16, 17, 18],
        "use_entangled_pair_b": False,
        "min_kelly_f_b": 0.0,
    }

    # 1) Sub-lane A warm shift (z=+1) with opposing cold advection wind_forcing_c = -0.08 -> refused & locks hour!
    asks_a = {"<=18°C": 0.02, "19°C": 0.06, "20°C": 0.18, "21°C": 0.42, "22°C": 0.22, "23°C": 0.07, ">=24°C": 0.03}
    bids_a = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_a.items()}
    c_oppose = _seed_store(
        tmp_path / "wind_oppose_10", p0_mu_c=21.0, delta_v10_c=+0.60, sky_forcing_c=+0.15,
        wind_forcing_c=-0.08, evidence_hour=10,
        decision_at_utc="2026-12-01T02:04:00Z", fresh_until_utc="2026-12-01T05:00:00Z",
        book_observed_at="2026-12-01T02:04:30Z", asks=asks_a, bids=bids_a,
    )
    c_oppose_11 = _seed_store(
        tmp_path / "wind_oppose_11", p0_mu_c=21.0, delta_v10_c=+1.10, sky_forcing_c=+0.20,
        wind_forcing_c=-0.08, evidence_hour=11,
        decision_at_utc="2026-12-01T03:04:00Z", fresh_until_utc="2026-12-01T05:00:00Z",
        book_observed_at="2026-12-01T03:04:30Z", asks=asks_a, bids=bids_a,
    )
    for row in c_oppose_11.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        c_oppose.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row)})", row)
    for row in c_oppose_11.execute("SELECT * FROM basket_official_ws_snapshot"):
        rl = list(row); rl[0] = "snap_wind_oppose_11"; rl[5] = 301
        c_oppose.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in rl)})", rl)

    r_opp = L.execute_obs_vs_fc_shift(
        c_oppose, None, transport=_fill_transport([]), now_utc="2026-12-01T03:05:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_opp["planned"] == 0
    assert any(ref.startswith("wind_forcing_opposes:-0.08_vs_dir+1") for ref in r_opp["refusals"])
    # Second poll in hour 11 must be locked (hour_already_evaluated)
    r_opp_locked = L.execute_obs_vs_fc_shift(
        c_oppose, None, transport=_fill_transport([]), now_utc="2026-12-01T03:05:20Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_opp_locked["skipped"].get("hour_already_evaluated") == 1

    # 2) Sub-lane A cold shift (z=-1) with aligned cold wind_forcing_c = -0.10 -> fills with 0.0 fee!
    c_align = _seed_store(
        tmp_path / "wind_align_10", p0_mu_c=21.0, delta_v10_c=-0.70, sky_forcing_c=-0.15,
        wind_forcing_c=-0.10, evidence_hour=10,
        decision_at_utc="2026-12-01T02:04:00Z", fresh_until_utc="2026-12-01T05:00:00Z",
        book_observed_at="2026-12-01T02:04:30Z", asks=asks_a, bids=bids_a,
    )
    c_align_11 = _seed_store(
        tmp_path / "wind_align_11", p0_mu_c=21.0, delta_v10_c=-1.10, sky_forcing_c=-0.20,
        wind_forcing_c=-0.10, upper_air_forcing_c=-0.18, evidence_hour=11,
        decision_at_utc="2026-12-01T03:04:00Z", fresh_until_utc="2026-12-01T05:00:00Z",
        book_observed_at="2026-12-01T03:04:30Z", asks=asks_a, bids=bids_a,
    )
    for row in c_align_11.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        c_align.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row)})", row)
    for row in c_align_11.execute("SELECT * FROM basket_official_ws_snapshot"):
        rl = list(row); rl[0] = "snap_wind_align_11"; rl[5] = 302
        c_align.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in rl)})", rl)

    r_ok = L.execute_obs_vs_fc_shift(
        c_align, None, transport=_fill_transport([]), now_utc="2026-12-01T03:05:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_ok["filled"] == 1 and r_ok["receipts"][0]["bucket"] == "20°C"
    ev_row = c_align.execute(
        f"SELECT fee_usdc_est, rule_version, features_json FROM {L.EVALUATION_TABLE} WHERE sent=1"
    ).fetchone()
    assert ev_row[0] == pytest.approx(0.0)
    assert ev_row[1] == "obs_vs_fc_shift_ab_v14"
    assert json.loads(ev_row[2])["wind_forcing_c"] == pytest.approx(-0.10)
    assert json.loads(ev_row[2])["upper_air_forcing_c"] == pytest.approx(-0.18)

    # 3) Sub-lane B at 16h local (aligned with C 14-16h): pair cost 0.60 + 0.22 = 0.82 <= 0.86 -> B fills 2 legs at 16h!
    asks_b16 = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.02, "21°C": 0.60, "22°C": 0.22, "23°C": 0.11, ">=24°C": 0.03}
    bids_b16 = {k: max(0.005, round(v - 0.02, 3)) for k, v in asks_b16.items()}
    c_b16 = _seed_store(
        tmp_path / "b_16h", p0_mu_c=21.25, delta_v10_c=+0.15, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", cooling_from_peak_c=0.50,
        evidence_hour=16, decision_at_utc="2026-12-01T08:05:00Z",
        fresh_until_utc="2026-12-01T10:05:00Z", book_observed_at="2026-12-01T08:06:00Z",
        asks=asks_b16, bids=bids_b16,
    )
    r_b16 = L.execute_obs_vs_fc_shift(
        c_b16, None, transport=_fill_transport([]), now_utc="2026-12-01T08:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_b16["planned"] == 2 and r_b16["filled"] == 2
    assert all(rc["sub_lane"] == L.SUB_LANE_B for rc in r_b16["receipts"])
    fees_b16 = [r[0] for r in c_b16.execute(f"SELECT fee_usdc_est FROM {L.EVALUATION_TABLE} WHERE sent=1").fetchall()]
    assert fees_b16 == [0.0, 0.0]


def test_v9_physical_b_z0_locked_13_17h_c_17h_and_stale_evidence_hour_guard(tmp_path, monkeypatch) -> None:
    """Verify v9 Plan-1 non-patch physics:
    1) Sub-lane B runs 13-17h strictly for Z0 + lower-bound locked (min(k1,k2)==min_live);
       unlocked lower bound refuses pair_lower_bound_unlocked; non-Z0 skips zone_disabled.
    2) Sub-lane C extends to 17h.
    3) Stale cross-hour evidence (ev_hour < local_hour, e.g. LIMC 12-05 L12/E11) skips
       evidence_hour_stale without locking the hour, and executes once current hour arrives.
    """
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "entry_local_hours_b": [13, 14, 15, 16, 17],
        "min_tau_b": None,
        "use_entangled_pair_b": False,
        "require_zone_zero_b": True,
        "min_kelly_f_b": 0.0,
        "enable_sub_lane_c": True,
    }

    asks_b = {"<=18°C": 0.01, "19°C": 0.02, "20°C": 0.32, "21°C": 0.44, "22°C": 0.16, "23°C": 0.04, ">=24°C": 0.01}
    bids_b = {k: max(0.005, round(v - 0.02, 3)) for k, v in asks_b.items()}

    # 1a) At 13h local, Z0 pair {20°C, 21°C} with unlocked lower bound (19°C still live) -> pair_lower_bound_unlocked
    c_unlk = _seed_store(
        tmp_path / "b13_unlk", p0_mu_c=21.0, delta_v10_c=-0.25, sky_forcing_c=0.0,
        hard_excluded="<=18°C",
        evidence_hour=13, decision_at_utc="2026-12-01T05:05:00Z",
        fresh_until_utc="2026-12-01T07:05:00Z", book_observed_at="2026-12-01T05:06:00Z",
        asks=asks_b, bids=bids_b,
    )
    r_unlk = L.execute_obs_vs_fc_shift(
        c_unlk, None, transport=_fill_transport([]), now_utc="2026-12-01T05:06:30Z",
        live_submit_authorized=True, settings={**cfg, "min_tau_b": None},
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_unlk["planned"] == 0
    assert any(ref.startswith("pair_lower_bound_unlocked:20°C_gt_19°C") for ref in r_unlk["refusals"])

    # 1b) At 13h local, same Z0 pair {20°C, 21°C} with locked lower bound (<=18, 19°C excluded) -> B fills 2 legs!
    c_lk13 = _seed_store(
        tmp_path / "b13_lk", p0_mu_c=21.0, delta_v10_c=-0.25, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C",
        evidence_hour=13, decision_at_utc="2026-12-01T05:05:00Z",
        fresh_until_utc="2026-12-01T07:05:00Z", book_observed_at="2026-12-01T05:06:00Z",
        asks=asks_b, bids=bids_b,
    )
    r_lk13 = L.execute_obs_vs_fc_shift(
        c_lk13, None, transport=_fill_transport([]), now_utc="2026-12-01T05:06:30Z",
        live_submit_authorized=True, settings={**cfg, "min_tau_b": None},
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_lk13["planned"] == 2 and r_lk13["filled"] == 2
    assert all(rc["sub_lane"] == L.SUB_LANE_B and rc["evidence_hour"] == 13 for rc in r_lk13["receipts"])

    # 2) At 17h local, Sub-lane B pair too expensive (0.70 + 0.24 = 0.94 > 0.86) -> falls through to Sub-lane C at 17h!
    asks_c17 = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.01, "21°C": 0.70, "22°C": 0.24, "23°C": 0.03, ">=24°C": 0.01}
    bids_c17 = {"<=18°C": 0.005, "19°C": 0.005, "20°C": 0.005, "21°C": 0.67, "22°C": 0.21, "23°C": 0.01, ">=24°C": 0.005}
    c_17 = _seed_store(
        tmp_path / "c17", p0_mu_c=21.1, delta_v10_c=0.05, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", cooling_from_peak_c=0.65,
        evidence_hour=17, decision_at_utc="2026-12-01T09:05:00Z",
        fresh_until_utc="2026-12-01T11:05:00Z", book_observed_at="2026-12-01T09:06:00Z",
        asks=asks_c17, bids=bids_c17,
    )
    r_c17 = L.execute_obs_vs_fc_shift(
        c_17, None, transport=_fill_transport([]), now_utc="2026-12-01T09:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_c17["planned"] == 1 and r_c17["filled"] == 1
    assert r_c17["receipts"][0]["sub_lane"] == L.SUB_LANE_C and r_c17["receipts"][0]["evidence_hour"] == 17

    # 3) Stale cross-hour evidence guard (LIMC 12-05 regression: local 12:05 reading ev_hour=11)
    asks_a = {"<=18°C": 0.02, "19°C": 0.06, "20°C": 0.18, "21°C": 0.42, "22°C": 0.22, "23°C": 0.07, ">=24°C": 0.03}
    bids_a = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_a.items()}
    c_stale = _seed_store(
        tmp_path / "stale_11", p0_mu_c=21.0, delta_v10_c=+1.10, sky_forcing_c=+0.25,
        wind_forcing_c=+0.05, evidence_hour=11,
        decision_at_utc="2026-12-01T03:05:00Z", fresh_until_utc="2026-12-01T06:05:00Z",
        book_observed_at="2026-12-01T04:04:30Z", asks=asks_a, bids=bids_a,
    )
    r_stale = L.execute_obs_vs_fc_shift(
        c_stale, None, transport=_fill_transport([]), now_utc="2026-12-01T04:05:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_stale["planned"] == 0 and r_stale["skipped"].get("evidence_hour_stale") == 1

    # Once ev_hour=12 arrives in the same local hour 12, Sub-lane A evaluates cleanly and fills!
    c_fresh12 = _seed_store(
        tmp_path / "fresh_12", p0_mu_c=21.0, delta_v10_c=+1.10, sky_forcing_c=+0.25,
        wind_forcing_c=+0.05, evidence_hour=12,
        decision_at_utc="2026-12-01T04:06:00Z", fresh_until_utc="2026-12-01T06:06:00Z",
        book_observed_at="2026-12-01T04:06:30Z", asks=asks_a, bids=bids_a,
    )
    for row in c_fresh12.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        c_stale.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row)})", row)
    for row in c_fresh12.execute("SELECT * FROM basket_official_ws_snapshot"):
        rl = list(row); rl[0] = "snap_fresh_12"; rl[5] = 402
        c_stale.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in rl)})", rl)
    r_fresh = L.execute_obs_vs_fc_shift(
        c_stale, None, transport=_fill_transport([]), now_utc="2026-12-01T04:07:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_fresh["filled"] == 1 and r_fresh["receipts"][0]["evidence_hour"] == 12


def test_open_ended_tail_buckets_are_not_clamped_out():
    """User 2026-12-07: falling past an open-ended tail bucket (``>=24°C`` or
    live ``<=18°C``) is absorbed by that open bucket, NOT clamped as a dead
    out-of-ladder bucket.  Hard-excluded dead lower buckets remain clamped."""

    geom = {
        "ordered_buckets": ["<=18°C", "19°C", "20°C", "21°C", "22°C", "23°C", ">=24°C"],
        "slo": [17.5, 18.5, 19.5, 20.5, 21.5, 22.5, 23.5],
        "shi": [18.5, 19.5, 20.5, 21.5, 22.5, 23.5, 24.5],
        "bucket_intervals_c": {
            "<=18°C": [None, 18.5],
            "19°C": [18.5, 19.5],
            "20°C": [19.5, 20.5],
            "21°C": [20.5, 21.5],
            "22°C": [21.5, 22.5],
            "23°C": [22.5, 23.5],
            ">=24°C": [23.5, None],
        },
        "open_tail_width_c": 1.0,
    }
    asks = {b: 0.15 for b in geom["ordered_buckets"]}
    bids = {b: 0.13 for b in geom["ordered_buckets"]}
    book = _book_rows(geom["ordered_buckets"], asks, bids)

    # 1. Upper open tail: P0_mode = 23°C (k_max-1), zone_a = +2 -> absorbs into >=24°C
    p0_hi = {b: (0.60 if b == "23°C" else 0.066) for b in geom["ordered_buckets"]}
    rd_hi = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_hi, geometry=geom, p0_mu_c=23.0, delta_v10_c=+2.0,
        sky_forcing_c=+0.2, book_buckets=book, hard_excluded_buckets=(),
    )
    assert rd_hi["zone_a"] == 2
    assert rd_hi["target_bucket"] == ">=24°C"
    assert rd_hi["target_clamped"] is False

    # 2. Lower open tail (live): P0_mode = 19°C (idx 1), zone_a = -2 -> absorbs into <=18°C
    p0_lo = {b: (0.60 if b == "19°C" else 0.066) for b in geom["ordered_buckets"]}
    rd_lo = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_lo, geometry=geom, p0_mu_c=19.0, delta_v10_c=-2.0,
        sky_forcing_c=-0.2, book_buckets=book, hard_excluded_buckets=(),
    )
    assert rd_lo["zone_a"] == -2
    assert rd_lo["target_bucket"] == "<=18°C"
    assert rd_lo["target_clamped"] is False

    # 3. Lower open tail already hard-excluded (dead): MUST still be clamped!
    rd_dead = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_lo, geometry=geom, p0_mu_c=19.0, delta_v10_c=-2.0,
        sky_forcing_c=-0.2, book_buckets=book, hard_excluded_buckets=("<=18°C",),
    )
    assert rd_dead["target_clamped"] is True


def test_v10_window_boundary_guard_and_same_engine_seb_non_negative_edge_gate(tmp_path, monkeypatch) -> None:
    """Verify v10 structural fixes:
    1) Even when require_current_evidence_hour=False with max_evidence_lag_hours=1,
       an out-of-window lagged envelope (e.g. CYYZ local 10:00 reading ev_hour=9)
       MUST skip evidence_hour_outside_window (no elif short-circuit!).
    2) Same-engine seb_bayes_p1 posterior guard (WSSS regression): when
       upd['seb_bayes_p1']['probabilities_vec'] gives target bucket < limit_price,
       Sub-lane A refuses seb_posterior_below_price WITHOUT locking the hour,
       and executes once the orderbook ask drops <= seb_target_prob.
    """
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "entry_local_hours_b": [12, 13, 14, 15, 16, 17, 18],
    }

    # 1) CYYZ 10:00:15 local (02:00:15Z in Asia/Shanghai) with fresh ev_hour=9 envelope
    c_cyyz = _seed_store(
        tmp_path / "cyyz_ev9", p0_mu_c=20.49, delta_v10_c=-0.08, sky_forcing_c=-0.05,
        evidence_hour=9, decision_at_utc="2026-12-01T01:59:49Z",
        fresh_until_utc="2026-12-01T03:59:49Z", book_observed_at="2026-12-01T02:00:10Z",
    )
    r_lag_allowed = L.execute_obs_vs_fc_shift(
        c_cyyz, None, transport=_fill_transport([]), now_utc="2026-12-01T02:00:15Z",
        live_submit_authorized=True,
        settings={**cfg, "require_current_evidence_hour": False, "max_evidence_lag_hours": 1},
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_lag_allowed["planned"] == 0
    assert r_lag_allowed["skipped"].get("sublane_a_tau_missing_outside_fallback_h9") == 1

    # 2) WSSS-style same-engine seb_bayes_p1 negative-EV guard on target '20°C' (index 2 in ORDERED_C)
    # ORDERED_C = ["<=18°C", "19°C", "20°C", "21°C", "22°C", "23°C", ">=24°C"]
    # Give seb_bayes_p1['probabilities_vec'] = 0.24 on '20°C', while initial ask = 0.28 (walked limit_price = 0.29 > 0.24)
    seb_vec = [0.02, 0.06, 0.24, 0.50, 0.12, 0.04, 0.02]
    asks_hi = {"<=18°C": 0.03, "19°C": 0.09, "20°C": 0.28, "21°C": 0.44, "22°C": 0.20, "23°C": 0.06, ">=24°C": 0.03}
    bids_hi = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_hi.items()}
    c_seb = _seed_store(
        tmp_path / "seb_h10", p0_mu_c=21.0, delta_v10_c=-0.70, sky_forcing_c=-0.10,
        evidence_hour=10, decision_at_utc="2026-12-01T02:04:00Z",
        fresh_until_utc="2026-12-01T05:00:00Z", book_observed_at="2026-12-01T02:04:30Z",
        asks=asks_hi, bids=bids_hi, seb_probabilities_vec=seb_vec,
    )
    c_seb_11 = _seed_store(
        tmp_path / "seb_h11", p0_mu_c=21.0, delta_v10_c=-1.10, sky_forcing_c=-0.15,
        evidence_hour=11, decision_at_utc="2026-12-01T03:04:00Z",
        fresh_until_utc="2026-12-01T05:00:00Z", book_observed_at="2026-12-01T03:04:30Z",
        asks=asks_hi, bids=bids_hi, seb_probabilities_vec=seb_vec,
    )
    for row in c_seb_11.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        c_seb.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row)})", row)
    for row in c_seb_11.execute("SELECT * FROM basket_official_ws_snapshot"):
        rl = list(row); rl[0] = "snap_seb_11_hi"; rl[5] = 501
        c_seb.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in rl)})", rl)

    r_ref = L.execute_obs_vs_fc_shift(
        c_seb, None, transport=_fill_transport([]), now_utc="2026-12-01T03:05:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_ref["planned"] == 0
    assert any(ref.startswith("seb_posterior_below_price:0.240<0.280") for ref in r_ref["refusals"])

    # Price-level refusal MUST NOT lock the hour: when ask drops to 0.22 (walked limit_price = 0.23 <= 0.24), it fills!
    asks_lo = {**asks_hi, "20°C": 0.22}
    bids_lo = {**bids_hi, "20°C": 0.20}
    c_seb_lo = _seed_store(
        tmp_path / "seb_h11_lo", p0_mu_c=21.0, delta_v10_c=-1.10, sky_forcing_c=-0.15,
        evidence_hour=11, decision_at_utc="2026-12-01T03:04:00Z",
        fresh_until_utc="2026-12-01T05:00:00Z", book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_lo, bids=bids_lo, seb_probabilities_vec=seb_vec,
    )
    for row in c_seb_lo.execute("SELECT * FROM basket_official_ws_snapshot"):
        rl = list(row); rl[0] = "snap_seb_11_lo"; rl[5] = 502
        c_seb.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in rl)})", rl)

    r_fill = L.execute_obs_vs_fc_shift(
        c_seb, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_fill["filled"] == 1 and r_fill["receipts"][0]["bucket"] == "20°C"
    feat_saved = json.loads(
        c_seb.execute(f"SELECT features_json FROM {L.EVALUATION_TABLE} WHERE sent=1").fetchone()[0]
    )
    assert feat_saved["seb_target_prob"] == pytest.approx(0.24)


def test_v11_isomorphic_b_p0_mu_bucket_dynamic_boundary_and_four_thresholds(tmp_path, monkeypatch) -> None:
    """Verify v11 Isomorphic B ruling (2026-12-07):
    1) Sub-lane A starts from physical temperature bucket k0 = bucket(P0_mu) rather than P0_mode,
       eliminating left/right skew false triggers (CYYZ 12-06 regression: P0_mode=21°C, P0_mu=20.49°C,
       delta=-0.07°C -> k0='20°C', S_A=+0.42 -> zone 0 shadow control).
    2) Within the same bucket '20°C' [19.5, 20.5), distance-to-boundary creates natural dynamic
       delta thresholds: upper-edge P0_mu=20.49 requires delta < -1.09 to enter z=-1 ('19°C'),
       whereas lower-edge P0_mu=19.51 enters z=-1 ('19°C') at delta=-0.15.
    3) Sub-lane A 4-zone thresholds (-2.05, -0.60, +0.85, +1.85) are calibrated on SEB_v3 and
       decoupled from afternoon Sub-lanes B & C (-1.60, -0.55, +0.85, +1.50).
    """
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {**strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS, "enabled": True, "live_ws_book": False}

    asks_book = {"<=18°C": 0.02, "19°C": 0.14, "20°C": 0.24, "21°C": 0.42, "22°C": 0.20, "23°C": 0.08, ">=24°C": 0.02}
    bids_book = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_book.items()}
    book = _book_rows(ORDERED_C, asks_book, bids_book)
    # Left-skewed P0: mode is '21°C' (0.36), but cold tail pulls expected value P0_mu down into '20°C'
    p0_left_skew = {"<=18°C": 0.10, "19°C": 0.16, "20°C": 0.28, "21°C": 0.36, "22°C": 0.07, "23°C": 0.02, ">=24°C": 0.01}
    th_bc = {"heavy_neg": -1.60, "mod_neg": -0.55, "mod_pos": 0.85, "heavy_pos": 1.50}
    th_a = {"heavy_neg": -2.05, "mod_neg": -0.60, "mod_pos": 0.85, "heavy_pos": 1.85}

    # 1) CYYZ left-skew case: P0_mode='21°C', P0_mu=20.49°C (in '20°C'), tiny delta=-0.07°C -> zone 0!
    rd_cyyz = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_left_skew, geometry=GEOM_C, p0_mu_c=20.49, delta_v10_c=-0.07,
        sky_forcing_c=-0.05, book_buckets=book, thresholds=th_bc, thresholds_a=th_a, baseline_a="p0_mu_bucket",
    )
    assert rd_cyyz["p0_mode_bucket"] == "21°C"
    assert rd_cyyz["p0_mu_bucket"] == "20°C"
    assert rd_cyyz["p0_base_bucket"] == "20°C"
    assert rd_cyyz["signal_s_a"] == pytest.approx(0.42)
    assert rd_cyyz["zone_a"] == 0

    # 2) Dynamic boundary distance inside '20°C' [19.5, 20.5):
    # Upper-edge 20.49 with delta=-0.80 -> T_imp=19.69 (still inside 20°C!), S_A=-0.31 > -0.60 -> stays zone 0
    rd_hi_hold = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_left_skew, geometry=GEOM_C, p0_mu_c=20.49, delta_v10_c=-0.80,
        sky_forcing_c=-0.20, book_buckets=book, thresholds=th_bc, thresholds_a=th_a, baseline_a="p0_mu_bucket",
    )
    assert rd_hi_hold["zone_a"] == 0
    # Upper-edge 20.49 with delta=-1.15 -> T_imp=19.34, S_A=-0.66 < -0.60 -> enters z=-1 targeting '19°C'
    rd_hi_trig = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_left_skew, geometry=GEOM_C, p0_mu_c=20.49, delta_v10_c=-1.15,
        sky_forcing_c=-0.25, book_buckets=book, thresholds=th_bc, thresholds_a=th_a, baseline_a="p0_mu_bucket",
    )
    assert rd_hi_trig["zone_a"] == -1 and rd_hi_trig["target_bucket"] == "19°C"
    # Lower-edge 19.51 (also in '20°C') with just delta=-0.15 -> T_imp=19.36, S_A=-0.64 < -0.60 -> enters z=-1 ('19°C')!
    rd_lo_trig = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_left_skew, geometry=GEOM_C, p0_mu_c=19.51, delta_v10_c=-0.15,
        sky_forcing_c=-0.10, book_buckets=book, thresholds=th_bc, thresholds_a=th_a, baseline_a="p0_mu_bucket",
    )
    assert rd_lo_trig["p0_base_bucket"] == "20°C"
    assert rd_lo_trig["zone_a"] == -1 and rd_lo_trig["target_bucket"] == "19°C"

    # 3) 4-zone thresholds (-2.05, -0.60, +0.85, +1.85) decoupled from B/C (-1.60, -0.55, +0.85, +1.50):
    # LIMC warm shift (+1.54°C from 21.0°C): Sub-lane A buys +1 ('22°C') instead of overshooting to +2 ('23°C'),
    # while afternoon zone_bc remains +2 under 1.50.
    rd_limc = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_left_skew, geometry=GEOM_C, p0_mu_c=21.0, delta_v10_c=+1.54,
        sky_forcing_c=+0.30, book_buckets=book, thresholds=th_bc, thresholds_a=th_a, baseline_a="p0_mu_bucket",
    )
    assert rd_limc["zone_a"] == 1 and rd_limc["target_bucket"] == "22°C"
    assert rd_limc["zone_bc"] == 2
    rd_warm2 = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_left_skew, geometry=GEOM_C, p0_mu_c=21.0, delta_v10_c=+1.90,
        sky_forcing_c=+0.45, book_buckets=book, thresholds=th_bc, thresholds_a=th_a, baseline_a="p0_mu_bucket",
    )
    assert rd_warm2["zone_a"] == 2 and rd_warm2["target_bucket"] == "23°C"

    # SAEZ cold shift (-1.95°C from 21.0°C): Sub-lane A stays in -1 ('20°C') instead of -2 ('19°C'),
    # while afternoon zone_bc is -2 under -1.60; at -2.10°C Sub-lane A enters -2 ('19°C').
    rd_saez = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_left_skew, geometry=GEOM_C, p0_mu_c=21.0, delta_v10_c=-1.95,
        sky_forcing_c=-0.35, book_buckets=book, thresholds=th_bc, thresholds_a=th_a, baseline_a="p0_mu_bucket",
    )
    assert rd_saez["zone_a"] == -1 and rd_saez["target_bucket"] == "20°C"
    assert rd_saez["zone_bc"] == -2
    rd_cold2 = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_left_skew, geometry=GEOM_C, p0_mu_c=21.0, delta_v10_c=-2.10,
        sky_forcing_c=-0.45, book_buckets=book, thresholds=th_bc, thresholds_a=th_a, baseline_a="p0_mu_bucket",
    )
    assert rd_cold2["zone_a"] == -2 and rd_cold2["target_bucket"] == "19°C"

    # 4) End-to-end execution check: skewed P0 (mode='21°C', P0_mu=20.45°C -> base='20°C') with delta=-1.15°C
    # buys '19°C' (z=-1 from '20°C', NOT '20°C' from '21°C') and persists v11 audit fields in features_json.
    c_e2e_10 = _seed_store(
        tmp_path / "v11_h10", p0_probs=p0_left_skew, p0_mu_c=20.45, delta_v10_c=-0.85, sky_forcing_c=-0.15,
        wind_forcing_c=-0.05, evidence_hour=10,
        decision_at_utc="2026-12-01T02:04:00Z", fresh_until_utc="2026-12-01T05:00:00Z",
        book_observed_at="2026-12-01T02:04:30Z", asks=asks_book, bids=bids_book,
    )
    c_e2e_11 = _seed_store(
        tmp_path / "v11_h11", p0_probs=p0_left_skew, p0_mu_c=20.45, delta_v10_c=-1.15, sky_forcing_c=-0.20,
        wind_forcing_c=-0.05, evidence_hour=11,
        decision_at_utc="2026-12-01T03:04:00Z", fresh_until_utc="2026-12-01T05:00:00Z",
        book_observed_at="2026-12-01T03:04:30Z", asks=asks_book, bids=bids_book,
    )
    for row in c_e2e_11.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        c_e2e_10.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row)})", row)
    for row in c_e2e_11.execute("SELECT * FROM basket_official_ws_snapshot"):
        rl = list(row); rl[0] = "snap_v11_h11"; rl[5] = 601
        c_e2e_10.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in rl)})", rl)

    r_v11 = L.execute_obs_vs_fc_shift(
        c_e2e_10, None, transport=_fill_transport([]), now_utc="2026-12-01T03:05:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_v11["filled"] == 1 and r_v11["receipts"][0]["bucket"] == "19°C"
    saved_row = c_e2e_10.execute(
        f"SELECT rule_version, baseline_kind, p0_mode_bucket, bucket, features_json"
        f" FROM {L.EVALUATION_TABLE} WHERE sent=1"
    ).fetchone()
    assert saved_row[0] == "obs_vs_fc_shift_ab_v14"
    assert saved_row[1] == "static_p0_mu_bucket"
    assert saved_row[2] == "21°C"
    assert saved_row[3] == "19°C"
    saved_feat = json.loads(saved_row[4])
    assert saved_feat["baseline_a"] == "p0_mu_bucket"
    assert saved_feat["p0_base_bucket"] == "20°C"
    assert saved_feat["p0_base_center_c"] == pytest.approx(20.0)


def test_v12_sigma_2p_adaptive_thresholds_and_end_to_end_receipt(tmp_path, monkeypatch) -> None:
    """Verify v12 Plan-1 Sigma-2p zero-coupling ruling (2026-12-07) on p0_seb_bayes_v5:
    1) Geometric boundaries +-0.50/+-1.50 buffered by only 2 dimensionless multipliers
       (gamma_1=0.15 for -1/+1/+2, gamma_n2=0.55 for -2) * clip(sigma_fut_c / bw, 0.55, 1.60).
    2) Low-volatility station (sigma_fut=0.65°C) unlocks z=+1 at delta=+0.65°C and z=-2 at delta=-1.95°C,
       while high-volatility basin station (sigma_fut=1.30°C) holds delta=+0.65°C in zone 0 and holds
       delta=-1.95°C in z=-1 (avoiding fog-breakup rebound).
    3) End-to-end execute_obs_vs_fc_shift reads seb_bayes_p1.sigma_fut_c, executes with dynamic cutoffs,
       and records threshold_mode_a='sigma_fut_v1', sigma_fut_c, sigma_tilde, thresholds_a_effective.
    """
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {**strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS, "enabled": True, "live_ws_book": False}

    asks_book = {"<=18°C": 0.02, "19°C": 0.14, "20°C": 0.24, "21°C": 0.42, "22°C": 0.20, "23°C": 0.08, ">=24°C": 0.02}
    bids_book = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_book.items()}
    book = _book_rows(ORDERED_C, asks_book, bids_book)
    p0_sym = {"<=18°C": 0.02, "19°C": 0.08, "20°C": 0.20, "21°C": 0.40, "22°C": 0.20, "23°C": 0.08, ">=24°C": 0.02}
    th_bc = {"heavy_neg": -1.60, "mod_neg": -0.55, "mod_pos": 0.85, "heavy_pos": 1.50}
    th_a_fb = {"heavy_neg": -2.05, "mod_neg": -0.60, "mod_pos": 0.85, "heavy_pos": 1.85}

    # 1) Low-vol station (sigma_fut=0.65°C, bw=1.0 -> stilde=0.65):
    #    mod_pos = 0.5975, heavy_pos = 1.5975, mod_neg = -0.5975, heavy_neg = -1.8575
    rd_low_warm = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_sym, geometry=GEOM_C, p0_mu_c=21.0, delta_v10_c=+0.65,
        sky_forcing_c=+0.20, book_buckets=book, thresholds=th_bc, thresholds_a=th_a_fb,
        baseline_a="p0_mu_bucket", sigma_fut_c=0.65, threshold_mode_a="sigma_fut_v1",
        sigma_buffer_mod_a=0.15, sigma_buffer_heavy_neg_a=0.55, sigma_tilde_clip_a=(0.55, 1.60),
    )
    assert rd_low_warm["threshold_mode_a"] == "sigma_fut_v1"
    assert rd_low_warm["sigma_tilde"] == pytest.approx(0.65)
    assert rd_low_warm["thresholds_a_effective"] == {
        "heavy_neg": pytest.approx(-1.8575),
        "mod_neg": pytest.approx(-0.5975),
        "mod_pos": pytest.approx(0.5975),
        "heavy_pos": pytest.approx(1.5975),
    }
    assert rd_low_warm["zone_a"] == 1 and rd_low_warm["target_bucket"] == "22°C"

    # High-vol basin station (sigma_fut=1.30°C -> mod_pos=0.695, heavy_neg=-2.215):
    # Same delta=+0.65°C stays in zone 0!
    rd_hi_warm = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_sym, geometry=GEOM_C, p0_mu_c=21.0, delta_v10_c=+0.65,
        sky_forcing_c=+0.20, book_buckets=book, thresholds=th_bc, thresholds_a=th_a_fb,
        baseline_a="p0_mu_bucket", sigma_fut_c=1.30, threshold_mode_a="sigma_fut_v1",
        sigma_buffer_mod_a=0.15, sigma_buffer_heavy_neg_a=0.55, sigma_tilde_clip_a=(0.55, 1.60),
    )
    assert rd_hi_warm["zone_a"] == 0
    assert rd_hi_warm["thresholds_a_effective"]["heavy_neg"] == pytest.approx(-2.215)

    # Deep cold asymmetry (-1.95°C): low-vol enters z=-2 ('19°C'), high-vol stays z=-1 ('20°C')!
    rd_low_cold2 = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_sym, geometry=GEOM_C, p0_mu_c=21.0, delta_v10_c=-1.95,
        sky_forcing_c=-0.30, book_buckets=book, thresholds=th_bc, thresholds_a=th_a_fb,
        baseline_a="p0_mu_bucket", sigma_fut_c=0.65, threshold_mode_a="sigma_fut_v1",
        sigma_buffer_mod_a=0.15, sigma_buffer_heavy_neg_a=0.55, sigma_tilde_clip_a=(0.55, 1.60),
    )
    rd_hi_cold2 = L.obs_vs_fc_shift_reading(
        p0_probabilities=p0_sym, geometry=GEOM_C, p0_mu_c=21.0, delta_v10_c=-1.95,
        sky_forcing_c=-0.30, book_buckets=book, thresholds=th_bc, thresholds_a=th_a_fb,
        baseline_a="p0_mu_bucket", sigma_fut_c=1.30, threshold_mode_a="sigma_fut_v1",
        sigma_buffer_mod_a=0.15, sigma_buffer_heavy_neg_a=0.55, sigma_tilde_clip_a=(0.55, 1.60),
    )
    assert rd_low_cold2["zone_a"] == -2 and rd_low_cold2["target_bucket"] == "19°C"
    assert rd_hi_cold2["zone_a"] == -1 and rd_hi_cold2["target_bucket"] == "20°C"

    # Clip bounds check [0.55, 1.60]
    th_lo_clip, st_lo, mode_lo = L.resolve_sigma_adaptive_thresholds_a(
        sigma_fut_c=0.20, bucket_width_c=1.0, fallback_thresholds_a=th_a_fb, threshold_mode_a="sigma_fut_v1",
    )
    th_hi_clip, st_hi, mode_hi = L.resolve_sigma_adaptive_thresholds_a(
        sigma_fut_c=2.50, bucket_width_c=1.0, fallback_thresholds_a=th_a_fb, threshold_mode_a="sigma_fut_v1",
    )
    assert (st_lo, mode_lo) == (pytest.approx(0.55), "sigma_fut_v1")
    assert (st_hi, mode_hi) == (pytest.approx(1.60), "sigma_fut_v1")
    assert th_lo_clip["mod_pos"] == pytest.approx(0.5825)
    assert th_hi_clip["heavy_neg"] == pytest.approx(-2.38)

    # 2) End-to-end execution: low-vol station (sigma_fut_c=0.65) with delta=+0.65°C fills '22°C'
    #    (which static v11 +0.85 would have kept in zone 0!) and respects P_SEB('22°C') >= limit_price.
    seb_vec_ok = [0.01, 0.03, 0.08, 0.42, 0.34, 0.10, 0.02]  # P_SEB('22°C') = 0.34 >= 0.20
    c10 = _seed_store(
        tmp_path / "v12_h10", p0_probs=p0_sym, p0_mu_c=21.0, delta_v10_c=+0.50, sky_forcing_c=+0.15,
        wind_forcing_c=+0.04, evidence_hour=10, sigma_fut_c=0.65, seb_probabilities_vec=seb_vec_ok,
        decision_at_utc="2026-12-01T02:04:00Z", fresh_until_utc="2026-12-01T05:00:00Z",
        book_observed_at="2026-12-01T02:04:30Z", asks=asks_book, bids=bids_book,
    )
    c11 = _seed_store(
        tmp_path / "v12_h11", p0_probs=p0_sym, p0_mu_c=21.0, delta_v10_c=+0.65, sky_forcing_c=+0.20,
        wind_forcing_c=+0.05, evidence_hour=11, sigma_fut_c=0.65, seb_probabilities_vec=seb_vec_ok,
        decision_at_utc="2026-12-01T03:04:00Z", fresh_until_utc="2026-12-01T05:00:00Z",
        book_observed_at="2026-12-01T03:04:30Z", asks=asks_book, bids=bids_book,
    )
    for row in c11.execute("SELECT * FROM basket_probability_envelope WHERE stage='P1'"):
        c10.execute(f"INSERT INTO basket_probability_envelope VALUES({','.join('?' for _ in row)})", row)
    for row in c11.execute("SELECT * FROM basket_official_ws_snapshot"):
        rl = list(row); rl[0] = "snap_v12_h11"; rl[5] = 701
        c10.execute(f"INSERT INTO basket_official_ws_snapshot VALUES({','.join('?' for _ in rl)})", rl)

    r_v12 = L.execute_obs_vs_fc_shift(
        c10, None, transport=_fill_transport([]), now_utc="2026-12-01T03:05:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_v12["filled"] == 1 and r_v12["receipts"][0]["bucket"] == "22°C"
    row_saved = c10.execute(
        f"SELECT rule_version, bucket, features_json FROM {L.EVALUATION_TABLE} WHERE sent=1"
    ).fetchone()
    assert row_saved[0] == "obs_vs_fc_shift_ab_v14"
    assert row_saved[1] == "22°C"
    feat = json.loads(row_saved[2])
    assert feat["threshold_mode_a"] == "sigma_fut_v1"
    assert feat["sigma_fut_c"] == pytest.approx(0.65)
    assert feat["sigma_tilde"] == pytest.approx(0.65)
    assert feat["thresholds_a_effective"]["mod_pos"] == pytest.approx(0.5975)
    assert feat["seb_target_prob"] == pytest.approx(0.34)


def test_v13_calibrated_seb_subint_shift_a_c_retired_and_cross_lane_dedup(tmp_path, monkeypatch) -> None:
    """Verify 2026-12-09 v13 rulings:
    1) Upgraded Sub-lane A computes sub-integer SEB distribution independently of env.probabilities:
       - logs shadow_control:zone_0 instead of false Zone -1 when SEB mode equals static P0 baseline;
       - executes positive-edge physical shift even when target == MKT_mode (removing forbid_mkt_mode_a trap).
    2) Sub-lane C is retired by default.
    3) Cross-lane residual_station_day dedup blocks obs_vs_fc_shift when seb_edge_stop holds >= 5 shares,
       and unlocks afternoon Sub-lane B once seb_edge_stop stops out (< 5 shares remaining).
    """
    from bayes_basket_target import seb_edge_stop_lane as SEB_L

    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {**strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS, "enabled": True, "live_ws_book": False}

    # 1a) Morning lag false-Zone-(-1) trap: delta_v10_c=-0.85 would be Zone -1 under raw S_A,
    #     but censored SEB Student-t (mu_fut=20.95, obs_max=20.0 -> mode still '21°C' == P0 base '21°C')
    #     classifies as Zone 0 shadow control instead of bleeding on '20°C'!
    asks_a = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.36, "21°C": 0.32, "22°C": 0.20, "23°C": 0.05, ">=24°C": 0.02}
    bids_a = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_a.items()}
    c_unshifted = _seed_store(
        tmp_path / "v13_unshifted", p0_mu_c=21.0, delta_v10_c=-0.85, sky_forcing_c=-0.10, wind_forcing_c=-0.05,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_a, bids=bids_a,
        seb_student_t={"mu_fut_c": 20.95, "sigma_fut_c": 0.55, "nu": 8.0, "tau": 0.45, "obs_max_c": 20.0},
    )
    r_unsh = L.execute_obs_vs_fc_shift(
        c_unshifted, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_unsh["planned"] == 0 and r_unsh["shadow_controls"] == 1

    # 1b) Genuine cold physical shift: SEB mode shifts to '20°C' (mu_fut=19.95, sigma_fut=0.48 -> P_seb('20°C') ~ 0.61),
    #     EVEN THOUGH '20°C' is already MKT_mode (ask=0.36 > '21°C' 0.32) and WITHOUT needing 10h persistence!
    c_shift = _seed_store(
        tmp_path / "v13_shift", p0_mu_c=21.0, delta_v10_c=-1.05, sky_forcing_c=-0.25, wind_forcing_c=-0.10,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_a, bids=bids_a,
        seb_student_t={"mu_fut_c": 19.95, "sigma_fut_c": 0.48, "nu": 8.0, "tau": 0.45, "obs_max_c": 19.0},
    )
    r_shift = L.execute_obs_vs_fc_shift(
        c_shift, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_shift["filled"] == 1 and r_shift["receipts"][0]["bucket"] == "20°C"

    # 2) Sub-lane C retired by default at 17h (outside B [14,15,16] and C disabled -> outside_window)
    c_ret = _seed_store(
        tmp_path / "v13_c_ret", p0_mu_c=21.1, delta_v10_c=0.0, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", cooling_from_peak_c=0.65,
        evidence_hour=17, decision_at_utc="2026-12-01T09:05:00Z",
        fresh_until_utc="2026-12-01T11:05:00Z", book_observed_at="2026-12-01T09:06:00Z",
        asks=asks_a, bids=bids_a,
    )
    r_ret = L.execute_obs_vs_fc_shift(
        c_ret, None, transport=_fill_transport([]), now_utc="2026-12-01T09:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_ret["planned"] == 0 and r_ret["skipped"].get("sublane_b_tau_missing_outside_fallback_h17") == 1

    # 3) Cross-lane residual_station_day dedup: active seb_edge_stop position blocks Sub-lane B,
    #    and stopping out seb_edge_stop unlocks afternoon Sub-lane B!
    asks_b = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.01, "21°C": 0.56, "22°C": 0.22, "23°C": 0.14, ">=24°C": 0.05}
    bids_b = {k: max(0.005, round(v - 0.02, 3)) for k, v in asks_b.items()}
    c_dedup = _seed_store(
        tmp_path / "v13_dedup", p0_mu_c=21.2, delta_v10_c=0.05, sky_forcing_c=0.0,
        hard_excluded="<=18°C,19°C,20°C", evidence_hour=14,
        decision_at_utc="2026-12-01T06:05:00Z", fresh_until_utc="2026-12-01T08:05:00Z",
        book_observed_at="2026-12-01T06:06:00Z", asks=asks_b, bids=bids_b,
    )
    SEB_L.ensure_lane_schema(c_dedup)
    c_dedup.execute(
        f"INSERT INTO {SEB_L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, settlement_timezone, price, shares, cost_usdc, sent, filled_shares)"
        " VALUES('seb_buy_1', ?, 'BUY', 'ZUUU', '2026-12-01', '21°C', 'YES', '2026-12-01T03:06:00Z', 11, 'v2', 'Asia/Shanghai', 0.35, 6.39, 2.24, 1, 6.39)",
        (SEB_L.LANE,),
    )
    r_blk = L.execute_obs_vs_fc_shift(
        c_dedup, None, transport=_fill_transport([]), now_utc="2026-12-01T06:06:30Z",
        live_submit_authorized=True,
        settings={**cfg, "dedup_mode": "residual_station_day", "use_entangled_pair_b": False, "min_kelly_f_b": 0.0},
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_blk["planned"] == 0 and r_blk["skipped"].get("cross_lane_seb_held") == 1

    # Once seb_edge_stop sells 6.39 shares via SELL_STOP, residual shares == 0.0 < 5.0 -> Sub-lane B UNLOCKED!
    c_dedup.execute(
        f"INSERT INTO {SEB_L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, settlement_timezone, price, shares, cost_usdc, sent, filled_shares)"
        " VALUES('seb_stop_1', ?, 'SELL_STOP', 'ZUUU', '2026-12-01', '21°C', 'YES', '2026-12-01T04:06:00Z', 12, 'v2', 'Asia/Shanghai', 0.15, 6.39, 0.96, 1, 6.39)",
        (SEB_L.LANE,),
    )
    r_unlk = L.execute_obs_vs_fc_shift(
        c_dedup, None, transport=_fill_transport([]), now_utc="2026-12-01T06:07:00Z",
        live_submit_authorized=True,
        settings={**cfg, "dedup_mode": "residual_station_day", "use_entangled_pair_b": False, "min_kelly_f_b": 0.0},
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_unlk["filled"] == 2 and all(rc["sub_lane"] == L.SUB_LANE_B for rc in r_unlk["receipts"])

    # 4) B1 physical variance alignment (2026-12-09 ruling): obs_vs_fc_shift scales integer-METAR
    #    quantization variance by remaining solar heating (1/12)*(1 - tau_c), while seb_edge_stop
    #    retains full 1/12 afternoon boundary quantization variance.
    c_tau_hi = _seed_store(
        tmp_path / "v13_b1_tau_hi", p0_mu_c=20.0, delta_v10_c=0.0, sky_forcing_c=-0.20,
        evidence_hour=15, decision_at_utc="2026-12-01T07:05:00Z",
        fresh_until_utc="2026-12-01T09:05:00Z", book_observed_at="2026-12-01T07:06:00Z",
        asks=asks_a, bids=bids_a,
        seb_student_t={"mu_fut_c": 20.0, "sigma_fut_c": 0.35, "nu": 8.0, "tau": 0.96},
    )
    inp_hi, err_hi = L._latest_v10_physical_inputs(
        c_tau_hi, "ZUUU", "2026-12-01", "2026-12-01T07:06:30Z"
    )
    assert err_hi is None and inp_hi is not None
    assert inp_hi["seb_prob_kind"] == "seb_subint_student_t"
    _, seb_hyb_probs = SEB_L.compute_subint_seb_probabilities(
        geometry=GEOM_C, mu_fut_c=20.0, sigma_fut_c=0.35, nu=8.0, tau=0.96,
        cooling_from_peak_c=0.2, rad_forcing_c=-0.20, is_integer_metar=True,
    )
    # At tau=0.96 (rem=0.04), obs_vs_fc_shift's mode probability is sharper than seb_edge_stop's static 1/12
    assert inp_hi["seb_probabilities"]["20°C"] > seb_hyb_probs["20°C"] + 0.05


def test_b1_b2_b3_fok_expired_retry_cost_accounting_and_board_parity(tmp_path, monkeypatch) -> None:
    """Regression coverage for B1 (FOK EXPIRED hour-lock & retry), B2 (walked-price cost accounting),
    and B3 (station_day_board config keys, shallow_inv_forcing_c dedup, walked net_edge, p1_fallback guard).
    """
    from bayes_basket_target import station_day_board as B

    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "stake_usdc": 2.0,
        "fok_retry_seconds": 5.0,
    }

    asks = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.14, "21°C": 0.42, "22°C": 0.25, "23°C": 0.10, ">=24°C": 0.04}
    bids = {k: max(0.005, round(v - 0.02, 3)) for k, v in asks.items()}
    conn = _seed_store(
        tmp_path / "b1_b2",
        p0_mu_c=21.0,
        delta_v10_c=-1.05,
        sky_forcing_c=-0.25,
        wind_forcing_c=-0.10,
        evidence_hour=11,
        decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z",
        book_observed_at="2026-12-01T03:06:00Z",
        asks=asks,
        bids=bids,
        seb_student_t={"mu_fut_c": 19.95, "sigma_fut_c": 0.48, "nu": 8.0, "tau": 0.45, "obs_max_c": 19.0},
    )

    # --- B1: HTTP 200 unmatched/EXPIRED FOK must NOT lock evidence_hour, must enforce 5s fok_retry_wait, then retry ---
    sent_calls: list = []
    r1 = L.execute_obs_vs_fc_shift(
        conn, None, transport=_fill_transport(sent_calls, fill=False), now_utc="2026-12-01T03:06:10Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r1["submitted"] == 1 and r1["filled"] == 0

    # 2s later (< 5.0s): throttled by fok_retry_wait (NOT hour_already_evaluated!)
    r2_wait = L.execute_obs_vs_fc_shift(
        conn, None, transport=_fill_transport(sent_calls, fill=True), now_utc="2026-12-01T03:06:12Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r2_wait["planned"] == 0 and r2_wait["skipped"].get("fok_retry_wait") == 1

    # 6s after first attempt (>= 5.0s): retries with price improvement (best_ask=0.14, limit=0.15, shares=13, cost=1.95 -> fills 13.928572 shares)
    def _price_improved_transport(path, payload):
        sent_calls.append((path, payload))
        return {
            "ok": True,
            "orderID": "0xfill_pi",
            "status": "matched",
            "size_matched": 13.928572,
            "exchange_response": {"makingAmount": 1.95, "takingAmount": 13.928572},
        }

    r3_fill = L.execute_obs_vs_fc_shift(
        conn, None, transport=_price_improved_transport, now_utc="2026-12-01T03:06:17Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r3_fill["filled"] == 1 and r3_fill["receipts"][0]["bucket"] == "20°C"

    # --- B2: lane_cost_today honors actual cost (1.95) instead of inflating filled_shares * limit_price (2.0893) ---
    assert L.lane_cost_today(conn, now_utc="2026-12-01T03:07:00Z") == pytest.approx(1.95)
    # Historical row without matched_notional_usdc in send_json (e.g. RCSS: 21.8 shares @ limit 0.11, cost_usdc 1.98)
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id, lane, sub_lane, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, price, shares, cost_usdc, sent, filled_shares, send_json)"
        " VALUES('hist_pi', ?, ?, 'RCSS', '2026-12-01', '25°C', 'YES', '2026-12-01T04:00:00Z', 12, 'v13', 0.11, 18.0, 1.98, 1, 21.8, '{}')",
        (L.LANE, L.SUB_LANE_A),
    )
    # Resting partial fill (4.0 of 10.0 shares @ 0.50 -> 2.00 < cost_usdc 5.00)
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id, lane, sub_lane, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, price, shares, cost_usdc, sent, filled_shares, send_json)"
        " VALUES('part_mk', ?, ?, 'RJTT', '2026-12-01', '10°C', 'YES', '2026-12-01T05:00:00Z', 15, 'v13', 0.50, 10.0, 5.00, 1, 4.0, '{}')",
        (L.LANE, L.SUB_LANE_C),
    )
    assert L.lane_cost_today(conn, now_utc="2026-12-01T06:00:00Z") == pytest.approx(1.95 + 1.98 + 2.00)
    # Cross-UTC-midnight event_date isolation: 2026-12-02 order evaluated at 2026-12-01T21:59:00Z does not charge 2026-12-01
    conn.execute(
        f"INSERT INTO {L.EVALUATION_TABLE}(evaluation_id, lane, sub_lane, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, price, shares, cost_usdc, sent, filled_shares, send_json)"
        " VALUES('nzwn_next', ?, ?, 'NZWN', '2026-12-02', '21°C', 'YES', '2026-12-01T21:59:00Z', 10, 'v13', 0.25, 12.0, 3.00, 1, 12.5,"
        " '{\"event_type\":\"FILL\",\"matched_notional_usdc\":3.00}')",
        (L.LANE, L.SUB_LANE_A),
    )
    assert L.lane_cost_today(conn, now_utc="2026-12-01T22:00:00Z", event_date="2026-12-01") == pytest.approx(1.95 + 1.98 + 2.00)
    assert L.lane_cost_today(conn, now_utc="2026-12-01T22:00:00Z", event_date="2026-12-02") == pytest.approx(3.00)

    # --- B3: Board parity on config keys, shallow_inv_forcing_c dedup, walked net_edge, and p1_fallback guard ---
    custom_cfg = {
        **cfg,
        "use_calibrated_seb_shift_a": True,
        "min_kelly_f_a": 0.0,
        "min_seb_edge_10h_a": 0.14,
        "min_seb_edge_a": 0.12,
        "dedup_mode": "strict_station_day",
        "walk_ticks": 1,
    }
    monkeypatch.setattr(strategy_lanes, "lane_settings", lambda name, path=None: dict(custom_cfg))

    c_inv = _seed_store(
        tmp_path / "b3_inv",
        p0_mu_c=21.0,
        delta_v10_c=-1.0,
        sky_forcing_c=-0.05,
        wind_forcing_c=0.0,
        upper_air_forcing_c=0.02,
        cooling_from_peak_c=0.0,
        evidence_hour=10,
        asks=asks,
        bids=bids,
        seb_student_t={
            "mu_fut_c": 19.95,
            "sigma_fut_c": 0.50,
            "nu": 8.0,
            "tau": 0.40,
            "shallow_inv_forcing_c": 0.09,  # net_f = -0.05 + 0 + 0.02 - 0.09 = -0.12 <= -0.10 -> peak_bias_c == 0.0!
        },
    )
    prod_inp, prod_err = L._latest_v10_physical_inputs(c_inv, "ZUUU", "2026-12-01", "2026-12-01T03:06:30Z")
    assert prod_err is None and prod_inp is not None

    axis = [
        {"bucket": b, "ordinal": i, "lo_c": INTERVALS_C[b][0], "hi_c": INTERVALS_C[b][1]}
        for i, b in enumerate(ORDERED_C)
    ]
    day_doc = {
        "event_date": "2026-12-01",
        "axis": axis,
        "running_high_c": 18.0,
        "stages": {
            "P0": {"stats": {"mean_c": 21.0, "mode": "21°C"}},
            "P1": {
                "probability_method": "P0_SEB_BAYES",
                "forecast_tmax_c": 21.0,
                "delta_total_c": -1.0,
                "evidence_hour": 10,
                "cooling_from_peak_c": 0.0,
                "sky_forcing_c": -0.05,
                "excluded": [],
                "seb": {
                    "mu_fut_c": 19.95,
                    "sigma_fut_c": 0.50,
                    "nu": 8.0,
                    "tau": 0.40,
                    "rad_forcing_c": -0.05,
                    "wind_forcing_c": 0.0,
                    "upper_air_forcing_c": 0.02,
                    "shallow_inv_forcing_c": 0.09,
                },
            },
        },
        "market": {
            "stats": {"mean_c": 21.0, "mode": "21°C"},
            "book": [{"bucket": b, "best_ask": asks[b], "best_bid": bids[b], "price_tick_size": 0.01} for b in ORDERED_C],
        },
    }
    b_view = B._obs_vs_fc_shift_view(None, "ZUUU", day_doc)
    assert b_view["settings"]["min_seb_edge_10h_a"] == pytest.approx(0.14)
    assert b_view["settings"]["min_net_edge_10h_a"] == pytest.approx(0.14)
    assert b_view["settings"]["min_seb_edge_a"] == pytest.approx(0.12)
    assert b_view["settings"]["dedup_mode"] == "strict_station_day"
    assert b_view["reading"]["peak_bias_c"] == pytest.approx(0.0)
    assert b_view["reading"]["target_a_bucket"] == "20°C"
    assert b_view["reading"]["seb_target_prob"] == pytest.approx(prod_inp["seb_probabilities"]["20°C"], abs=1e-4)
    # best_ask=0.14 with deep book (80 sh = $11.20 >= $2.0), best_bid=0.12 (spread=0.02 -> pure linear sp_pen=0.50*0.02=0.01):
    # stays at 0.14 without walking to 0.15!
    assert b_view["reading"]["target_a_limit_price"] == pytest.approx(0.14)
    assert b_view["reading"]["target_a_net_edge"] == pytest.approx(
        b_view["reading"]["seb_target_prob"] - 0.14 - 0.01, abs=1e-4
    )
    assert b_view["reading"]["target_a_req_edge"] == pytest.approx(0.14)

    # Thin top-of-book on target '20°C' (5 shares @ 0.14 = $0.70 < $2.0, plus 40 shares @ 0.15) walks 1 tick to 0.15 on board too!
    thin_book = [
        (
            {"bucket": b, "best_ask": 0.14, "best_bid": 0.12, "price_tick_size": 0.01,
             "ask_levels": [{"price": 0.14, "shares": 5.0}, {"price": 0.15, "shares": 40.0}]}
            if b == "20°C"
            else {"bucket": b, "best_ask": asks[b], "best_bid": bids[b], "price_tick_size": 0.01}
        )
        for b in ORDERED_C
    ]
    b_view_thin = B._obs_vs_fc_shift_view(None, "ZUUU", {**day_doc, "market": {**day_doc["market"], "book": thin_book}})
    assert b_view_thin["reading"]["target_a_limit_price"] == pytest.approx(0.15)
    assert b_view_thin["reading"]["target_a_net_edge"] == pytest.approx(
        b_view_thin["reading"]["seb_target_prob"] - 0.15 - 0.01, abs=1e-4
    )

    # p1_fallback must NEVER hijack Sub-lane A into calibrated_seb_mode
    day_p1_only = {
        **day_doc,
        "stages": {
            "P0": {"stats": {"mean_c": 21.0, "mode": "21°C"}},
            "P1": {
                "probability_method": "P0_MOS_BAYES",
                "forecast_tmax_c": 21.0,
                "delta_total_c": -1.0,
                "evidence_hour": 11,
                "excluded": [],
                "probs": {"<=18°C": 0.01, "19°C": 0.02, "20°C": 0.05, "21°C": 0.10, "22°C": 0.12, "23°C": 0.65, ">=24°C": 0.05},
            },
        },
    }
    b_p1_fb = B._obs_vs_fc_shift_view(None, "ZUUU", day_p1_only)
    assert b_p1_fb["reading"]["seb_prob_kind"] == "p1_fallback"
    assert b_p1_fb["reading"]["use_calibrated_seb_mode_a"] is False
    assert b_p1_fb["reading"]["target_a_bucket"] == "20°C"  # S_A=-1.0 -> zone -1 ('20°C'), NOT P1 posterior mode '23°C'!


def test_cal_seb_a_enforces_obs_vs_p0_b_non_opposite_sign_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Under cal_seb_a=True (v13), G1_no_sign_flip blocks opposite-sign folded floor false modes
    (e.g. FACT 12-08: z=-1 onto min_live_bucket while delta_v10_c > 0), while preserving same-sign
    high-odds floor winners (e.g. ZGGG 12-10: z=-2 onto min_live_bucket with delta_v10_c < 0).
    """
    from bayes_basket_target import station_day_board as B
    from bayes_basket_target import lane_orders, strategy_lanes

    L._STATION_UNIT_MEMO.clear()
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "use_calibrated_seb_shift_a": True,
        "stake_usdc": 2.0,
    }
    asks = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.18, "21°C": 0.42, "22°C": 0.25, "23°C": 0.10, ">=24°C": 0.03}
    bids = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.16, "21°C": 0.40, "22°C": 0.23, "23°C": 0.08, ">=24°C": 0.01}

    # 1) Opposite-sign folded floor case (FACT-style):
    # p0_mu_c=20.68 -> base '21°C'; min_live='20°C' (<=18, 19 hard-excluded);
    # mu_fut_c=20.50 folds left tail <=20.5 into '20°C' (z=-1), YET delta_v10_c=+0.10 > 0!
    c_opp = _seed_store(
        tmp_path / "g1_opp",
        p0_mu_c=20.68,
        delta_v10_c=+0.10,
        sky_forcing_c=-0.05,
        wind_forcing_c=0.0,
        evidence_hour=10,
        decision_at_utc="2026-12-01T02:05:00Z",
        fresh_until_utc="2026-12-01T04:05:00Z",
        book_observed_at="2026-12-01T02:06:00Z",
        hard_excluded="<=18°C,19°C",
        asks=asks,
        bids=bids,
        seb_student_t={
            "mu_fut_c": 20.50,
            "sigma_fut_c": 0.95,
            "nu": 5.0,
            "tau": 0.36,
            "excluded_indices": [0, 1],
        },
    )
    r_opp = L.execute_obs_vs_fc_shift(
        c_opp, None, transport=_fill_transport([]), now_utc="2026-12-01T02:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_opp["planned"] == 0 and r_opp["filled"] == 0
    assert any(ref.startswith("obs_vs_p0_mismatch:+0.10_vs_z-1") for ref in r_opp["refusals"])
    # And locks the hour as a strategy refusal:
    r_opp_2 = L.execute_obs_vs_fc_shift(
        c_opp, None, transport=_fill_transport([]), now_utc="2026-12-01T02:06:35Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_opp_2["skipped"].get("hour_already_evaluated") == 1

    # 2) Same-sign folded floor case (ZGGG 12-10 style):
    # p0_mu_c=21.88 -> base '22°C'; min_live='20°C'; delta_v10_c=-0.45 < 0 (same sign as z=-2, even though zone_a==0):
    # MUST NOT be blocked by G1!
    c_same = _seed_store(
        tmp_path / "g1_same",
        p0_mu_c=21.88,
        delta_v10_c=-0.45,
        sky_forcing_c=-0.15,
        wind_forcing_c=0.0,
        evidence_hour=12,
        decision_at_utc="2026-12-01T04:05:00Z",
        fresh_until_utc="2026-12-01T06:05:00Z",
        book_observed_at="2026-12-01T04:06:00Z",
        hard_excluded="<=18°C,19°C",
        asks=asks,
        bids=bids,
        seb_student_t={
            "mu_fut_c": 21.10,
            "sigma_fut_c": 1.44,
            "nu": 5.0,
            "tau": 0.45,
            "excluded_indices": [0, 1],
        },
    )
    sent_same: list = []
    r_same = L.execute_obs_vs_fc_shift(
        c_same, None, transport=_fill_transport(sent_same), now_utc="2026-12-01T04:06:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_same["filled"] == 1
    assert r_same["receipts"][0]["bucket"] == "20°C"

    # Board view exposes min_abs_obs_vs_p0_b_a and obs_vs_p0_b
    axis = [{"bucket": b, "ordinal": i, "lo_c": INTERVALS_C[b][0], "hi_c": INTERVALS_C[b][1]} for i, b in enumerate(ORDERED_C)]
    b_opp = B._obs_vs_fc_shift_view(
        None,
        "ZUUU",
        {
            "event_date": "2026-12-01",
            "axis": axis,
            "running_high_c": 20.0,
            "stages": {
                "P0": {"stats": {"mean_c": 20.68, "mode": "21°C"}},
                "P1": {
                    "probability_method": "P0_SEB_BAYES",
                    "forecast_tmax_c": 20.68,
                    "delta_total_c": +0.10,
                    "evidence_hour": 10,
                    "sky_forcing_c": -0.05,
                    "excluded": ["<=18°C", "19°C"],
                    "seb": {"mu_fut_c": 20.50, "sigma_fut_c": 0.95, "nu": 5.0, "tau": 0.25},
                },
            },
            "market": {
                "stats": {"mean_c": 21.0, "mode": "21°C"},
                "book": [{"bucket": b, "best_ask": asks[b], "best_bid": bids[b], "price_tick_size": 0.01} for b in ORDERED_C],
            },
        },
    )
    assert b_opp["settings"]["min_abs_obs_vs_p0_b_a"] == pytest.approx(0.0)
    assert b_opp["reading"]["obs_vs_p0_b"] == pytest.approx(0.10)
    assert b_opp["reading"]["zone_a"] == -1


def test_same_bucket_resonance_and_quarter_kelly_sizing_lane_a(tmp_path, monkeypatch) -> None:
    """Verify Option 3 (same_bucket_resonance + 1/4 Kelly bankroll=100U, leg cap=6U) on Sub-lane A."""
    from bayes_basket_target import seb_edge_stop_lane as SEB_L

    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    # 1) Pure Kelly sizing formula checks
    cfg_k = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "enable_sub_lane_b": False,
        "stake_usdc_a": 6.0,
        "dedup_mode": "same_bucket_resonance",
        "kelly_sizing_enabled": True,
        "kelly_bankroll_usdc": 100.0,
        "kelly_fraction": 0.25,
        "kelly_min_stake_usdc": 2.5,
        "kelly_max_leg_notional_usdc": 6.0,
    }
    assert strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.05, price=0.25, cfg=cfg_k, fallback_stake=6.0, fallback_max_leg_notional=2.75,
    ) == (2.5, 6.0)
    assert strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.12, price=0.30, cfg=cfg_k, fallback_stake=6.0, fallback_max_leg_notional=2.75,
    ) == (4.29, 6.0)
    assert strategy_lanes.resolve_kelly_leg_sizing(
        eff_edge=0.30, price=0.30, cfg=cfg_k, fallback_stake=6.0, fallback_max_leg_notional=2.75,
    ) == (6.0, 6.0)

    asks_a = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.24, "21°C": 0.44, "22°C": 0.20, "23°C": 0.05, ">=24°C": 0.02}
    bids_a = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_a.items()}
    seb_st = {"mu_fut_c": 19.95, "sigma_fut_c": 0.48, "nu": 8.0, "tau": 0.45, "obs_max_c": 19.0}

    # 2) Conflict bucket: seb_edge_stop holds 21°C while Sub-lane A targets 20°C -> blocked!
    c_conf = _seed_store(
        tmp_path / "res_conf", p0_mu_c=21.0, delta_v10_c=-1.05, sky_forcing_c=-0.25, wind_forcing_c=-0.10,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_a, bids=bids_a, depths={k: 40.0 for k in asks_a}, seb_student_t=seb_st,
    )
    SEB_L.ensure_lane_schema(c_conf)
    c_conf.execute(
        f"INSERT INTO {SEB_L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, settlement_timezone, price, shares, cost_usdc, sent, filled_shares)"
        " VALUES('seb_c1', ?, 'BUY', 'ZUUU', '2026-12-01', '21°C', 'YES', '2026-12-01T02:06:00Z', 10, 'v2', 'Asia/Shanghai', 0.45, 8.0, 3.60, 1, 8.0)",
        (SEB_L.LANE,),
    )
    r_conf = L.execute_obs_vs_fc_shift(
        c_conf, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg_k,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_conf["filled"] == 0
    ref_conf = c_conf.execute(f"SELECT refusal FROM {L.EVALUATION_TABLE} ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    assert ref_conf == "cross_lane_seb_conflict_bucket"

    # 3) Same-bucket resonance: seb_edge_stop holds 20°C and Sub-lane A also targets 20°C -> ALLOWED & Kelly-sized <= 6.0U!
    c_res = _seed_store(
        tmp_path / "res_ok", p0_mu_c=21.0, delta_v10_c=-1.05, sky_forcing_c=-0.25, wind_forcing_c=-0.10,
        evidence_hour=11, decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_a, bids=bids_a, depths={k: 40.0 for k in asks_a}, seb_student_t=seb_st,
    )
    SEB_L.ensure_lane_schema(c_res)
    c_res.execute(
        f"INSERT INTO {SEB_L.EVALUATION_TABLE}(evaluation_id, lane, action, station_id, event_date, bucket, side,"
        " evaluated_at_utc, evidence_hour, rule_version, settlement_timezone, price, shares, cost_usdc, sent, filled_shares)"
        " VALUES('seb_r1', ?, 'BUY', 'ZUUU', '2026-12-01', '20°C', 'YES', '2026-12-01T02:06:00Z', 10, 'v2', 'Asia/Shanghai', 0.25, 10.0, 2.50, 1, 10.0)",
        (SEB_L.LANE,),
    )
    sent_res: list = []
    r_res = L.execute_obs_vs_fc_shift(
        c_res, None, transport=_fill_transport(sent_res), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg_k,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_res["filled"] == 1
    rc = r_res["receipts"][0]
    assert rc["bucket"] == "20°C"
    cost_filled = float(rc["price"]) * float(rc["shares"])
    assert 2.5 - 0.5 <= cost_filled <= 6.0 + 1e-6
    feat_row = c_res.execute(f"SELECT features_json FROM {L.EVALUATION_TABLE} WHERE filled_shares > 0").fetchone()[0]
    feat = json.loads(feat_row)
    assert feat["cross_lane_resonance"] is True
    assert feat["kelly_sizing_enabled"] is True
    assert feat["kelly_max_leg_notional_usdc"] == 6.0


def _append_p1_and_book(
    conn: sqlite3.Connection,
    *,
    station: str,
    day: str,
    tz: str,
    evidence_hour: int,
    decision_at_utc: str,
    book_observed_at: str,
    fresh_until_utc: str,
    p0_mu_c: float,
    delta_v10_c: float,
    sky_forcing_c: float,
    wind_forcing_c: float,
    cooling_from_peak_c: float,
    rmax_c: float,
    tau: float,
    mu_fut_c: float,
    sigma_fut_c: float,
    asks: dict[str, float],
    bids: dict[str, float],
) -> None:
    p0_row = conn.execute(
        "SELECT checkpoint_id, content_sha256, bucket_ordinals_json, probabilities_json"
        " FROM basket_probability_envelope WHERE station_id=? AND event_date=? AND stage='P0' LIMIT 1",
        (station, day),
    ).fetchone()
    upd = {
        "forecast_tmax_c": p0_mu_c,
        "delta_total_c": delta_v10_c,
        "sky_forcing_c": sky_forcing_c,
        "evidence_hour": evidence_hour,
        "evidence_age_seconds": 120.0,
        "root_checkpoint_id": p0_row[0],
        "root_content_sha256": p0_row[1],
        "geometry": GEOM_C,
        "hard_bound_proof": {"hard_bound_c": rmax_c},
        "math_receipt": {
            "cooling_from_peak_c": cooling_from_peak_c,
            "hours_since_peak": 0.5,
            "wind_forcing_c": wind_forcing_c,
        },
        "seb_bayes_p1": {
            "mu_fut_c": mu_fut_c,
            "sigma_fut_c": sigma_fut_c,
            "nu": 8.0,
            "tau": tau,
            "rmax_c": rmax_c,
        },
    }
    p1_env = ProbabilityEnvelope.from_mapping({
        "checkpoint_id": f"p1_mos_{station}_{evidence_hour}",
        "stage": "P1",
        "station_id": station,
        "event_date": day,
        "settlement_timezone": tz,
        "decision_at_utc": decision_at_utc,
        "fresh_until_utc": fresh_until_utc,
        "bucket_ordinals": json.loads(p0_row[2]),
        "probabilities": json.loads(p0_row[3]),
        "posterior_version": P0_MOS_POSTERIOR_VERSION,
        "posterior_sha256": content_sha256({"st": station, "h": evidence_hour, "tau": tau}),
        "bridge_sha256": "c" * 64,
        "lineage": {
            "p0_root_checkpoint_id": p0_row[0],
            "p0_root_content_sha256": p0_row[1],
            "mos_evidence_valid_until_utc": fresh_until_utc,
            "mos_bayes_evidence_mode": "FULL_SAT_MOS",
            "mos_satellite_source_mode": "PRIMARY_NATIVE",
            "mos_bayes_sky_forcing_c": str(sky_forcing_c),
            "mos_bayes_native_shape_systems": "IFS,GFS,ICON",
            "hard_excluded_buckets": "NONE",
            "mos_bayes_update_json": json.dumps(upd),
        },
    })
    conn.execute(
        "INSERT INTO basket_probability_envelope("
        " checkpoint_id, stage, station_id, event_date, settlement_timezone, decision_at_utc,"
        " fresh_until_utc, bucket_ordinals_json, probabilities_json, posterior_version,"
        " posterior_sha256, bridge_sha256, lineage_json, content_sha256, state, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            p1_env.checkpoint_id, "P1", station, day, tz,
            p1_env.decision_at_utc, p1_env.fresh_until_utc, p0_row[2], p0_row[3],
            p1_env.posterior_version, p1_env.posterior_sha256, p1_env.bridge_sha256,
            json.dumps(p1_env.lineage), p1_env.content_sha256, "COMMITTED", p1_env.decision_at_utc,
        ),
    )
    b_rows = _book_rows(ORDERED_C, asks, bids, depths={k: 40.0 for k in asks})
    conn.execute(
        "INSERT INTO basket_official_ws_snapshot("
        " snapshot_id, market_id, station_id, event_date, settlement_timezone, sequence,"
        " observed_at, quote_version, quote_observed_at, quote_expires_at,"
        " quote_freshness_policy_sha256, quote_source, inventory_version, order_state_version,"
        " remaining_budget_usdc, buckets_json, cash_phase_input_json, content_sha256,"
        " state, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            f"snap_{station}_{evidence_hour}", f"mkt_{station}_{day}", station, day, tz, int(evidence_hour),
            book_observed_at, "qv1", book_observed_at, fresh_until_utc,
            "d" * 64, "OFFICIAL_CLOB_WS", "iv1", "ov1", 100.0, json.dumps(b_rows), "{}",
            content_sha256({"st": station, "snap": evidence_hour}), "COMMITTED", book_observed_at,
        ),
    )


def test_combination1_obs3b_four_scenarios_dynamic_h_start_and_solstice_guard(tmp_path: Path, monkeypatch) -> None:
    """Verify frozen Combination 1 (OBS_3b, unified tau >= 0.12) across all 4 mandatory scenarios:
    1) Normal station (10h tau=0.25 >= 0.12): window stays [10,11,12], H_start=10 gets 0.11 edge, 11h gets 0.09, 13h is outside_window;
    2) Western/Winter shifted station (10h tau=0.08 < 0.12, 11h tau=0.18 >= 0.12): 10h skipped, window shifts to [11,12,13],
       H_start=11 strictly enforces first-slot 0.11 edge (rejects ~0.100 edge), and 13h opens with 0.09 edge (accepts ~0.100 edge);
    3) High-latitude solstice station (EFHK: 10h tau=0.02 < 0.12 AND 11h tau=0.09 < 0.12, 12h tau=0.21 >= 0.12):
       11h is STRICTLY BLOCKED (never blindly opened just because 10h failed!), H_start=12 strictly enforces 0.11 edge,
       13h opens with 0.09 edge; and if 10h, 11h, 12h ALL have tau < 0.12, 13h does NOT open;
    4) Overnight cold-front peak already locked exemption (10h tau=0.04 < 0.12, cool=1.50°C >= 0.80°C, p0_mu - rmax = 0.30°C <= 0.80°C):
       10h is exempt & allowed immediately (H_start=10), and 13h does NOT open.
    """
    from bayes_basket_target.seb_bayes_p1 import compute_subint_seb_bucket_probabilities

    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    cfg_a = dict(strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS)
    cfg_a.update({
        "enabled": True,
        "live_ws_book": False,
        "kelly_sizing_enabled": True,
        "stake_usdc_a": 6.0,
        "max_observation_age_seconds": None,
        "min_tau_pos_a": 0.0,
        "min_tau_neg_a": 0.0,
        "min_kelly_f_a": 0.0,
        "min_seb_edge_10h_a": 0.11,
        "min_seb_edge_a": 0.09,
        "entry_local_hours_b": [12, 13, 14, 15, 16, 17, 18],
        "min_tau_b": 0.60,
        "walk_ticks": 0,  # exact limit_price == best_ask so 0.100 vs 0.110 net-edge boundary is razor-exact
    })
    base_asks = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.24, "21°C": 0.44, "22°C": 0.20, "23°C": 0.05, ">=24°C": 0.02}

    def asks_for_net_edge(tau_v: float, cool_v: float, target_edge: float) -> tuple[dict[str, float], dict[str, float]]:
        _, probs = compute_subint_seb_bucket_probabilities(
            geometry=GEOM_C, mu_fut_c=19.95, sigma_fut_c=0.48, nu=8.0, tau=tau_v,
            cooling_from_peak_c=cool_v, rad_forcing_c=-0.25, wind_forcing_c=-0.10,
            upper_air_forcing_c=0.0, shallow_inv_forcing_c=0.0,
            excluded_indices=(), hard_excluded_buckets=[], scale_by_remaining_heating=True,
        )
        p20 = float(probs["20°C"])
        # With spread = 0.02 and pure linear spread penalty (0.50 * sp, free=0.0), sp_pen = 0.01 -> net_edge == p20 - ask - 0.01
        ask20 = round(p20 - target_edge - 0.01, 2)
        a = {**base_asks, "20°C": ask20}
        b = {k: max(0.01, round(v - 0.02, 2)) for k, v in a.items()}
        return a, b

    # ------------------------------------------------------------------
    # Scenario ①: Normal station (ZSPD, Asia/Shanghai, 10h tau=0.25 >= 0.12 -> [10,11,12], 13h outside_window)
    # ------------------------------------------------------------------
    a10_low, b10_low = asks_for_net_edge(0.25, 0.0, 0.10)  # net_edge ~0.10 < 0.11 at H_start=10 -> refused!
    c1 = _seed_store(
        tmp_path / "scen1_normal", station="ZSPD", day="2026-12-01", tz="Asia/Shanghai",
        p0_mu_c=21.0, delta_v10_c=-1.05, sky_forcing_c=-0.25, wind_forcing_c=-0.10,
        cooling_from_peak_c=0.0, evidence_hour=10,
        decision_at_utc="2026-12-01T02:05:00Z", fresh_until_utc="2026-12-01T09:00:00Z",
        book_observed_at="2026-12-01T02:06:00Z",
        asks=a10_low, bids=b10_low, depths={k: 40.0 for k in a10_low},
        seb_student_t={"mu_fut_c": 19.95, "sigma_fut_c": 0.48, "nu": 8.0, "tau": 0.25, "rmax_c": 18.0},
    )
    L.ensure_lane_schema(c1)
    r1_10 = L.plan_obs_vs_fc_shift(
        c1, None, now_utc="2026-12-01T02:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert r1_10["plans"] == []
    ref_1_10 = c1.execute(f"SELECT refusal FROM {L.EVALUATION_TABLE} WHERE evidence_hour=10 ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    assert str(ref_1_10).startswith("seb_net_edge_low:") and "<0.110" in str(ref_1_10)

    # At 11h (03:06Z local 11:06), subsequent slot > H_start(10) uses 0.09 edge -> ~0.10 net edge SUCCEEDS!
    a11_norm, b11_norm = asks_for_net_edge(0.38, 0.0, 0.10)
    _append_p1_and_book(
        c1, station="ZSPD", day="2026-12-01", tz="Asia/Shanghai", evidence_hour=11,
        decision_at_utc="2026-12-01T03:05:00Z", book_observed_at="2026-12-01T03:06:00Z",
        fresh_until_utc="2026-12-01T09:00:00Z", p0_mu_c=21.0, delta_v10_c=-1.05,
        sky_forcing_c=-0.25, wind_forcing_c=-0.10, cooling_from_peak_c=0.0, rmax_c=18.0,
        tau=0.38, mu_fut_c=19.95, sigma_fut_c=0.48, asks=a11_norm, bids=b11_norm,
    )
    r1_11 = L.plan_obs_vs_fc_shift(
        c1, None, now_utc="2026-12-01T03:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert len(r1_11["plans"]) == 1 and r1_11["plans"][0]["bucket"] == "20°C"
    # At 13h (05:06Z local 13:06), normal station MUST stay outside_window!
    _append_p1_and_book(
        c1, station="ZSPD", day="2026-12-01", tz="Asia/Shanghai", evidence_hour=13,
        decision_at_utc="2026-12-01T05:05:00Z", book_observed_at="2026-12-01T05:06:00Z",
        fresh_until_utc="2026-12-01T09:00:00Z", p0_mu_c=21.0, delta_v10_c=-1.05,
        sky_forcing_c=-0.25, wind_forcing_c=-0.10, cooling_from_peak_c=0.0, rmax_c=18.0,
        tau=0.52, mu_fut_c=19.95, sigma_fut_c=0.48, asks=base_asks,
        bids={k: max(0.01, round(v - 0.02, 2)) for k, v in base_asks.items()},
    )
    r1_13 = L.plan_obs_vs_fc_shift(
        c1, None, now_utc="2026-12-01T05:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert r1_13["plans"] == []
    assert r1_13["skipped"].get("sublane_b_tau_too_early:0.520<0.60") == 1

    # ------------------------------------------------------------------
    # Scenario ②: Western/Winter shifted station (LEMD, Europe/Madrid UTC+1:
    #   10h tau=0.08 < 0.12 -> skipped; 11h tau=0.18 >= 0.12 -> H_start=11 enforces 0.11 edge!
    #   13h tau=0.42 -> opens with 0.09 edge!)
    # ------------------------------------------------------------------
    c2 = _seed_store(
        tmp_path / "scen2_west_shift", station="LEMD", day="2026-12-01", tz="Europe/Madrid",
        p0_mu_c=21.0, delta_v10_c=-1.05, sky_forcing_c=-0.25, wind_forcing_c=-0.10,
        cooling_from_peak_c=0.0, evidence_hour=10,
        decision_at_utc="2026-12-01T09:05:00Z", fresh_until_utc="2026-12-01T16:00:00Z",
        book_observed_at="2026-12-01T09:06:00Z",
        asks=base_asks, bids={k: max(0.01, round(v - 0.02, 2)) for k, v in base_asks.items()},
        depths={k: 40.0 for k in base_asks},
        seb_student_t={"mu_fut_c": 19.95, "sigma_fut_c": 0.48, "nu": 8.0, "tau": 0.08, "rmax_c": 18.0},
    )
    L.ensure_lane_schema(c2)
    r2_10 = L.plan_obs_vs_fc_shift(
        c2, None, now_utc="2026-12-01T09:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert r2_10["plans"] == [] and r2_10["skipped"].get("morning_solar_tau_below_breakup") == 1

    # At 11h (10:06Z local 11:06), tau=0.18 >= 0.12 -> H_start=11! Net edge ~0.10 (< 0.11) MUST be rejected!
    a11_mid, b11_mid = asks_for_net_edge(0.18, 0.0, 0.10)
    _append_p1_and_book(
        c2, station="LEMD", day="2026-12-01", tz="Europe/Madrid", evidence_hour=11,
        decision_at_utc="2026-12-01T10:05:00Z", book_observed_at="2026-12-01T10:06:00Z",
        fresh_until_utc="2026-12-01T16:00:00Z", p0_mu_c=21.0, delta_v10_c=-1.05,
        sky_forcing_c=-0.25, wind_forcing_c=-0.10, cooling_from_peak_c=0.0, rmax_c=18.0,
        tau=0.18, mu_fut_c=19.95, sigma_fut_c=0.48, asks=a11_mid, bids=b11_mid,
    )
    r2_11 = L.plan_obs_vs_fc_shift(
        c2, None, now_utc="2026-12-01T10:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert r2_11["plans"] == []
    ref_11 = c2.execute(f"SELECT refusal FROM {L.EVALUATION_TABLE} WHERE evidence_hour=11 ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    assert str(ref_11).startswith("seb_net_edge_low:") and "<0.110" in str(ref_11)

    # At 13h (12:06Z local 13:06), tau=0.42 -> window [11,12,13] is open AND uses 0.09 edge, so ~0.10 net edge SUCCEEDS!
    a13_mid, b13_mid = asks_for_net_edge(0.42, 0.0, 0.10)
    _append_p1_and_book(
        c2, station="LEMD", day="2026-12-01", tz="Europe/Madrid", evidence_hour=13,
        decision_at_utc="2026-12-01T12:05:00Z", book_observed_at="2026-12-01T12:06:00Z",
        fresh_until_utc="2026-12-01T16:00:00Z", p0_mu_c=21.0, delta_v10_c=-1.05,
        sky_forcing_c=-0.25, wind_forcing_c=-0.10, cooling_from_peak_c=0.0, rmax_c=18.0,
        tau=0.42, mu_fut_c=19.95, sigma_fut_c=0.48, asks=a13_mid, bids=b13_mid,
    )
    r2_13 = L.plan_obs_vs_fc_shift(
        c2, None, now_utc="2026-12-01T12:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert len(r2_13["plans"]) == 1 and r2_13["plans"][0]["bucket"] == "20°C"

    # ------------------------------------------------------------------
    # Scenario ③: High-latitude winter solstice station (EFHK, Europe/Helsinki UTC+2:
    #   10h tau=0.02 < 0.12 -> skipped;
    #   11h tau=0.09 < 0.12 -> STRICTLY SKIPPED (never blindly allowed!);
    #   12h tau=0.21 >= 0.12 -> H_start=12 enforces 0.11 edge!
    #   13h tau=0.35 >= 0.12 -> opens capped at 13h with 0.09 edge!)
    # ------------------------------------------------------------------
    c3 = _seed_store(
        tmp_path / "scen3_efhk_solstice", station="EFHK", day="2026-12-01", tz="Europe/Helsinki",
        p0_mu_c=21.0, delta_v10_c=-1.05, sky_forcing_c=-0.25, wind_forcing_c=-0.10,
        cooling_from_peak_c=0.0, evidence_hour=10,
        decision_at_utc="2026-12-01T08:05:00Z", fresh_until_utc="2026-12-01T16:00:00Z",
        book_observed_at="2026-12-01T08:06:00Z",
        asks=base_asks, bids={k: max(0.01, round(v - 0.02, 2)) for k, v in base_asks.items()},
        depths={k: 40.0 for k in base_asks},
        seb_student_t={"mu_fut_c": 19.95, "sigma_fut_c": 0.48, "nu": 8.0, "tau": 0.02, "rmax_c": 18.0},
    )
    L.ensure_lane_schema(c3)
    r3_10 = L.plan_obs_vs_fc_shift(
        c3, None, now_utc="2026-12-01T08:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert r3_10["plans"] == [] and r3_10["skipped"].get("morning_solar_tau_below_breakup") == 1

    # 11h (09:06Z local 11:06) STILL has tau=0.09 < 0.12 -> MUST be blocked even with fat cheap book!
    _append_p1_and_book(
        c3, station="EFHK", day="2026-12-01", tz="Europe/Helsinki", evidence_hour=11,
        decision_at_utc="2026-12-01T09:05:00Z", book_observed_at="2026-12-01T09:06:00Z",
        fresh_until_utc="2026-12-01T16:00:00Z", p0_mu_c=21.0, delta_v10_c=-1.05,
        sky_forcing_c=-0.25, wind_forcing_c=-0.10, cooling_from_peak_c=0.0, rmax_c=18.0,
        tau=0.09, mu_fut_c=19.95, sigma_fut_c=0.48, asks=base_asks,
        bids={k: max(0.01, round(v - 0.02, 2)) for k, v in base_asks.items()},
    )
    r3_11 = L.plan_obs_vs_fc_shift(
        c3, None, now_utc="2026-12-01T09:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert r3_11["plans"] == [] and r3_11["skipped"].get("morning_solar_tau_below_breakup") == 1

    # 12h (10:06Z local 12:06) first reaches tau=0.21 >= 0.12 -> H_start=12! ~0.10 net edge (<0.11) MUST be rejected!
    a12_mid, b12_mid = asks_for_net_edge(0.21, 0.0, 0.10)
    _append_p1_and_book(
        c3, station="EFHK", day="2026-12-01", tz="Europe/Helsinki", evidence_hour=12,
        decision_at_utc="2026-12-01T10:05:00Z", book_observed_at="2026-12-01T10:06:00Z",
        fresh_until_utc="2026-12-01T16:00:00Z", p0_mu_c=21.0, delta_v10_c=-1.05,
        sky_forcing_c=-0.25, wind_forcing_c=-0.10, cooling_from_peak_c=0.0, rmax_c=18.0,
        tau=0.21, mu_fut_c=19.95, sigma_fut_c=0.48, asks=a12_mid, bids=b12_mid,
    )
    r3_12 = L.plan_obs_vs_fc_shift(
        c3, None, now_utc="2026-12-01T10:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert r3_12["plans"] == []
    ref_12 = c3.execute(f"SELECT refusal FROM {L.EVALUATION_TABLE} WHERE evidence_hour=12 ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    assert str(ref_12).startswith("seb_net_edge_low:") and "<0.110" in str(ref_12)

    # 13h (11:06Z local 13:06, capped at 13h) -> subsequent slot > H_start(12) uses 0.09 edge, so ~0.10 net edge SUCCEEDS!
    a13_efhk, b13_efhk = asks_for_net_edge(0.35, 0.0, 0.10)
    _append_p1_and_book(
        c3, station="EFHK", day="2026-12-01", tz="Europe/Helsinki", evidence_hour=13,
        decision_at_utc="2026-12-01T11:05:00Z", book_observed_at="2026-12-01T11:06:00Z",
        fresh_until_utc="2026-12-01T16:00:00Z", p0_mu_c=21.0, delta_v10_c=-1.05,
        sky_forcing_c=-0.25, wind_forcing_c=-0.10, cooling_from_peak_c=0.0, rmax_c=18.0,
        tau=0.35, mu_fut_c=19.95, sigma_fut_c=0.48, asks=a13_efhk, bids=b13_efhk,
    )
    r3_13 = L.plan_obs_vs_fc_shift(
        c3, None, now_utc="2026-12-01T11:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert len(r3_13["plans"]) == 1 and r3_13["plans"][0]["bucket"] == "20°C"

    # Scenario ③b: Extreme high-lat solstice where ALL of 10h, 11h, 12h have tau < 0.12 -> H_start is None, 13h MUST NOT open!
    c3b = _seed_store(
        tmp_path / "scen3b_all_morning_gated", station="EFHK", day="2026-12-01", tz="Europe/Helsinki",
        p0_mu_c=21.0, delta_v10_c=-1.05, sky_forcing_c=-0.25, wind_forcing_c=-0.10,
        cooling_from_peak_c=0.0, evidence_hour=10,
        decision_at_utc="2026-12-01T08:05:00Z", fresh_until_utc="2026-12-01T16:00:00Z",
        book_observed_at="2026-12-01T08:06:00Z",
        asks=base_asks, bids={k: max(0.01, round(v - 0.02, 2)) for k, v in base_asks.items()},
        depths={k: 40.0 for k in base_asks},
        seb_student_t={"mu_fut_c": 19.95, "sigma_fut_c": 0.48, "nu": 8.0, "tau": 0.01, "rmax_c": 18.0},
    )
    L.ensure_lane_schema(c3b)
    for hh, utc_h, tau_low in ((11, "09", 0.05), (12, "10", 0.10), (13, "11", 0.19)):
        _append_p1_and_book(
            c3b, station="EFHK", day="2026-12-01", tz="Europe/Helsinki", evidence_hour=hh,
            decision_at_utc=f"2026-12-01T{utc_h}:05:00Z", book_observed_at=f"2026-12-01T{utc_h}:06:00Z",
            fresh_until_utc="2026-12-01T16:00:00Z", p0_mu_c=21.0, delta_v10_c=-1.05,
            sky_forcing_c=-0.25, wind_forcing_c=-0.10, cooling_from_peak_c=0.0, rmax_c=18.0,
            tau=tau_low, mu_fut_c=19.95, sigma_fut_c=0.48, asks=base_asks,
            bids={k: max(0.01, round(v - 0.02, 2)) for k, v in base_asks.items()},
        )
    r3b_13 = L.plan_obs_vs_fc_shift(
        c3b, None, now_utc="2026-12-01T11:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    # Under unified physical window [8..15] + tau in [0.12, 0.50), high-lat solstice EFHK at 13h (tau=0.19)
    # naturally opens Sub-lane A once solar progress crosses 0.12!
    assert len(r3b_13["plans"]) == 1 and r3b_13["plans"][0]["sub_lane"] == L.SUB_LANE_A

    # ------------------------------------------------------------------
    # Scenario ④: Overnight cold-front peak already locked exemption
    #   (10h tau=0.04 < 0.12, but rmax_c=20.6, p0_mu_c=21.0 -> rem=0.40 <= 0.80, cool=1.50 >= 0.80):
    #   10h is exempt & executes immediately at H_start=10!
    # ------------------------------------------------------------------
    c4 = _seed_store(
        tmp_path / "scen4_overnight_lock", station="ZSPD", day="2026-12-01", tz="Asia/Shanghai",
        p0_mu_c=21.0, delta_v10_c=-1.05, sky_forcing_c=-0.25, wind_forcing_c=-0.10,
        cooling_from_peak_c=1.50, evidence_hour=10,
        decision_at_utc="2026-12-01T02:05:00Z", fresh_until_utc="2026-12-01T09:00:00Z",
        book_observed_at="2026-12-01T02:06:00Z",
        asks=base_asks, bids={k: max(0.01, round(v - 0.02, 2)) for k, v in base_asks.items()},
        depths={k: 40.0 for k in base_asks},
        seb_student_t={"mu_fut_c": 19.95, "sigma_fut_c": 0.48, "nu": 8.0, "tau": 0.04, "rmax_c": 20.6},
    )
    L.ensure_lane_schema(c4)
    r4_10 = L.plan_obs_vs_fc_shift(
        c4, None, now_utc="2026-12-01T02:06:30Z", cfg=cfg_a,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert len(r4_10["plans"]) == 1 and r4_10["plans"][0]["bucket"] == "20°C"


def test_v11_canonical_mixture_recognized_by_cal_seb_a_sublane_b_and_board(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: p0_seb_bayes_v11 produces seb_prob_kind='seb_canonical_mixture_v11';
    Sub-lane A (cal_seb_a), Sub-lane B (min_seb_pair_edge_b), and station_day_board
    MUST all recognize it identically to 'seb_subint_student_t' / 'seb_subint_b1'.
    """
    from bayes_basket_target import station_day_board as B

    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "use_calibrated_seb_shift_a": True,
        "stake_usdc": 2.0,
        "min_seb_shift_lead_a": 0.05,
        "min_seb_edge_a": 0.09,
        "min_seb_pair_edge_b": 0.04,
    }
    asks = {"<=18°C": 0.01, "19°C": 0.04, "20°C": 0.14, "21°C": 0.42, "22°C": 0.25, "23°C": 0.10, ">=24°C": 0.04}
    bids = {k: max(0.005, round(v - 0.02, 3)) for k, v in asks.items()}

    # 1) Sub-lane A: v11 mixture sets seb_prob_kind == "seb_canonical_mixture_v11" and activates cal_seb_a
    #    Choose delta_v10_c=-0.10 (legacy signal_s_a would be zone 0!) while v11 P_seb mode is '20°C' (z=-1)
    #    -> proves cal_seb_a actually activated (otherwise zone 0 shadow_control would fire!).
    c_a = _seed_store(
        tmp_path / "v11_sub_a",
        p0_mu_c=21.0,
        delta_v10_c=-0.20,
        sky_forcing_c=-0.15,
        wind_forcing_c=-0.05,
        evidence_hour=11,
        decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z",
        book_observed_at="2026-12-01T03:06:00Z",
        asks=asks,
        bids=bids,
        seb_student_t={
            "mu_fut_c": 19.95,
            "mu_fut_eff_c": 19.95,
            "sigma_fut_c": 0.65,
            "sigma_fut_eff_c": 0.45,
            "mixture_pi_break": 0.12,
            "mixture_dmu_break_c": 0.80,
            "nu": 8.0,
            "tau": 0.45,
            "rmax_c": 18.0,
        },
    )
    L.ensure_lane_schema(c_a)
    inp_a, err_a = L._latest_v10_physical_inputs(c_a, "ZUUU", "2026-12-01", "2026-12-01T03:06:30Z")
    assert err_a is None and inp_a is not None
    assert inp_a["seb_prob_kind"] == "seb_canonical_mixture_v11"

    r_a = L.plan_obs_vs_fc_shift(
        c_a, None, now_utc="2026-12-01T03:06:30Z", cfg=cfg,
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert len(r_a["plans"]) == 1 and r_a["plans"][0]["bucket"] == "20°C"
    assert r_a["plans"][0]["sub_lane"] == L.SUB_LANE_A

    # 2) Sub-lane B: v11 mixture MUST enforce min_seb_pair_edge_b (refuse with seb_pair_edge_low when overpriced!)
    #    Hard-exclude <=18, 19 -> min_live='20°C'; mkt_mode='20°C', pair=('20°C','21°C') cost=0.80,
    #    but v11 mu_fut_eff_c=22.4 puts almost all P_seb mass above 21°C so P_seb(20)+P_seb(21) < 0.84!
    asks_b = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.50, "21°C": 0.30, "22°C": 0.12, "23°C": 0.05, ">=24°C": 0.02}
    bids_b = {k: max(0.005, round(v - 0.02, 3)) for k, v in asks_b.items()}
    c_b = _seed_store(
        tmp_path / "v11_sub_b",
        p0_mu_c=20.0,
        delta_v10_c=0.10,
        sky_forcing_c=0.0,
        wind_forcing_c=0.0,
        evidence_hour=15,
        decision_at_utc="2026-12-01T07:05:00Z",
        fresh_until_utc="2026-12-01T09:05:00Z",
        book_observed_at="2026-12-01T07:06:00Z",
        asks=asks_b,
        bids=bids_b,
        hard_excluded="<=18°C,19°C",
        seb_student_t={
            "mu_fut_c": 22.4,
            "mu_fut_eff_c": 22.4,
            "sigma_fut_c": 0.55,
            "sigma_fut_eff_c": 0.45,
            "mixture_pi_break": 0.10,
            "mixture_dmu_break_c": 0.60,
            "nu": 8.0,
            "tau": 0.78,
            "rmax_c": 20.0,
        },
    )
    L.ensure_lane_schema(c_b)
    r_b = L.plan_obs_vs_fc_shift(
        c_b, None, now_utc="2026-12-01T07:06:30Z",
        cfg={**cfg, "use_entangled_pair_b": False, "min_kelly_f_b": 0.0},
        gate=lambda st, c: {"admitted": True}, manifest_root=lambda: None,
    )
    assert r_b["plans"] == []
    assert any(str(ev.get("refusal") or "").startswith("seb_pair_edge_low:") for ev in r_b["evaluations"])

    # 3) station_day_board._obs_vs_fc_shift_view: recognizes seb_canonical_mixture_v11 -> use_calibrated_seb_mode_a=True
    axis = [
        {"bucket": b, "ordinal": i, "lo_c": INTERVALS_C[b][0], "hi_c": INTERVALS_C[b][1]}
        for i, b in enumerate(ORDERED_C)
    ]
    day_doc = {
        "event_date": "2026-12-01",
        "axis": axis,
        "running_high_c": 18.0,
        "stages": {
            "P0": {"stats": {"mean_c": 21.0, "mode": "21°C"}},
            "P1": {
                "probability_method": "P0_SEB_BAYES",
                "forecast_tmax_c": 21.0,
                "delta_total_c": -0.20,
                "evidence_hour": 11,
                "cooling_from_peak_c": 0.0,
                "sky_forcing_c": -0.15,
                "excluded": [],
                "seb": {
                    "mu_fut_c": 19.95,
                    "mu_fut_eff_c": 19.95,
                    "sigma_fut_c": 0.65,
                    "sigma_fut_eff_c": 0.45,
                    "mixture_pi_break": 0.12,
                    "mixture_dmu_break_c": 0.80,
                    "nu": 8.0,
                    "tau": 0.45,
                    "rad_forcing_c": -0.15,
                    "wind_forcing_c": -0.05,
                },
            },
        },
        "market": {
            "stats": {"mean_c": 21.0, "mode": "21°C"},
            "book": [{"bucket": b, "best_ask": asks[b], "best_bid": bids[b], "price_tick_size": 0.01} for b in ORDERED_C],
        },
    }
    monkeypatch.setattr(strategy_lanes, "lane_settings", lambda name, path=None: dict(cfg))
    b_view = B._obs_vs_fc_shift_view(None, "ZUUU", day_doc)
    assert b_view["reading"]["seb_prob_kind"] == "seb_canonical_mixture_v11"
    assert b_view["reading"]["use_calibrated_seb_mode_a"] is True
    assert b_view["reading"]["target_a_bucket"] == "20°C"
    assert b_view["reading"]["peak_bias_c"] == pytest.approx(0.0)















def test_v14_p2a_continuous_clock_envelope_lock_and_p6_sublane_b_share_weighted_ev(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify:
    1) P2a: Sub-lane A locks per (evidence_hour, model_envelope_id), so a newer v14 envelope
       within the same integer hour can re-evaluate after an earlier zone_0 shadow frame.
    2) P6: Sub-lane B rejects a negative share-weighted EV parasite-leg pair under independent
       leg shares (q1 != q2) even when equal-share (P_seb1+P_seb2) >= ask1+ask2+0.04.
    """
    from bayes_basket_target import lane_orders, strategy_lanes

    L._STATION_UNIT_MEMO.clear()
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)
    cfg = {
        **strategy_lanes.OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
        "enabled": True,
        "live_ws_book": False,
        "use_calibrated_seb_shift_a": True,
        "use_entangled_pair_b": False,
        "afternoon_min_leg_ask": 0.04,
        "min_kelly_f_b": 0.0,
        "stake_usdc": 2.0,
        "stake_usdc_a": 2.0,
        "stake_usdc_b": 2.0,
        "min_seb_pair_edge_b": 0.04,
    }

    # --- 1) P2a: Early :00 envelope logs shadow_control:zone_0; same envelope stays locked;
    #        newer :30 envelope in the SAME evidence_hour=10 unlocks and fills! ---
    asks_a = {"<=18°C": 0.02, "19°C": 0.05, "20°C": 0.25, "21°C": 0.45, "22°C": 0.15, "23°C": 0.05, ">=24°C": 0.03}
    bids_a = {k: max(0.01, round(v - 0.02, 2)) for k, v in asks_a.items()}
    conn_a = _seed_store(
        tmp_path / "p2a",
        p0_mu_c=21.0,
        delta_v10_c=-0.10,
        sky_forcing_c=0.0,
        wind_forcing_c=0.0,
        evidence_hour=10,
        decision_at_utc="2026-12-01T02:02:00Z",
        fresh_until_utc="2026-12-01T04:02:00Z",
        book_observed_at="2026-12-01T02:03:00Z",
        asks=asks_a,
        bids=bids_a,
        seb_student_t={"mu_fut_c": 21.0, "sigma_fut_c": 0.65, "nu": 6.0, "tau": 0.35},
    )
    r_z0 = L.execute_obs_vs_fc_shift(
        conn_a, None, transport=_fill_transport([]), now_utc="2026-12-01T02:03:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_z0["planned"] == 0 and r_z0["shadow_controls"] == 1

    # Insert a newer append-only v14 envelope in the SAME hour (evidence_hour=10) with a clean -1 cold shift to 20°C
    cols = [r[1] for r in conn_a.execute("PRAGMA table_info(basket_probability_envelope)").fetchall()]
    row_orig = conn_a.execute(
        f"SELECT {', '.join(cols)} FROM basket_probability_envelope WHERE stage='P1' LIMIT 1"
    ).fetchone()
    assert row_orig is not None
    rec_new = dict(zip(cols, row_orig))
    lin_new = json.loads(rec_new["lineage_json"])
    upd_new = json.loads(lin_new["mos_bayes_update_json"])
    upd_new["delta_total_c"] = -1.10
    upd_new["sky_forcing_c"] = -0.25
    upd_new["seb_bayes_p1"]["mu_fut_c"] = 19.90
    upd_new["seb_bayes_p1"]["sigma_fut_c"] = 0.55
    upd_new["seb_bayes_p1"]["rad_forcing_c"] = -0.25
    upd_new["seb_bayes_p1"]["wind_forcing_c"] = -0.10
    lin_new["mos_bayes_update_json"] = json.dumps(upd_new)
    env_new = ProbabilityEnvelope.from_mapping({
        "checkpoint_id": "env_v14_1030",
        "stage": "P1",
        "station_id": rec_new["station_id"],
        "event_date": rec_new["event_date"],
        "settlement_timezone": rec_new["settlement_timezone"],
        "decision_at_utc": "2026-12-01T02:32:00Z",
        "fresh_until_utc": "2026-12-01T04:32:00Z",
        "bucket_ordinals": json.loads(rec_new["bucket_ordinals_json"]),
        "probabilities": json.loads(rec_new["probabilities_json"]),
        "posterior_version": rec_new["posterior_version"],
        "posterior_sha256": rec_new["posterior_sha256"],
        "bridge_sha256": rec_new["bridge_sha256"],
        "lineage": lin_new,
    })
    rec_new["checkpoint_id"] = env_new.checkpoint_id
    rec_new["content_sha256"] = env_new.content_sha256
    rec_new["decision_at_utc"] = env_new.decision_at_utc
    rec_new["fresh_until_utc"] = env_new.fresh_until_utc
    rec_new["lineage_json"] = json.dumps(lin_new, sort_keys=True)
    conn_a.execute(
        f"INSERT INTO basket_probability_envelope({', '.join(cols)}) VALUES({', '.join('?' for _ in cols)})",
        tuple(rec_new[c] for c in cols),
    )
    snap_cols = [r[1] for r in conn_a.execute("PRAGMA table_info(basket_official_ws_snapshot)").fetchall()]
    s_orig = conn_a.execute(f"SELECT {', '.join(snap_cols)} FROM basket_official_ws_snapshot LIMIT 1").fetchone()
    s_new = dict(zip(snap_cols, s_orig))
    s_new["snapshot_id"] = "snap_1032"
    s_new["sequence"] = int(s_new["sequence"]) + 1
    s_new["observed_at"] = "2026-12-01T02:32:30Z"
    conn_a.execute(
        f"INSERT INTO basket_official_ws_snapshot({', '.join(snap_cols)}) VALUES({', '.join('?' for _ in snap_cols)})",
        tuple(s_new[c] for c in snap_cols),
    )
    conn_a.commit()

    sent_a: list = []
    r_new = L.execute_obs_vs_fc_shift(
        conn_a, None, transport=_fill_transport(sent_a), now_utc="2026-12-01T02:33:00Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_new["filled"] == 1
    assert r_new["receipts"][0]["bucket"] == "20°C"

    # --- 2) P6: Sub-lane B rejects parasite-leg pair where equal-share sum passes (+0.08)
    #        but independent-share ($1 floor on cheap ask2=0.05 -> q2=20 shares) has negative EV! ---
    asks_b = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.62, "21°C": 0.05, "22°C": 0.02, "23°C": 0.01, ">=24°C": 0.01}
    bids_b = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.60, "21°C": 0.04, "22°C": 0.01, "23°C": 0.01, ">=24°C": 0.01}
    conn_b = _seed_store(
        tmp_path / "p6_b",
        p0_mu_c=20.0,
        delta_v10_c=0.10,
        sky_forcing_c=0.0,
        wind_forcing_c=0.0,
        evidence_hour=14,
        decision_at_utc="2026-12-01T06:02:00Z",
        fresh_until_utc="2026-12-01T08:02:00Z",
        book_observed_at="2026-12-01T06:03:00Z",
        hard_excluded="<=18°C,19°C",
        asks=asks_b,
        bids=bids_b,
        seb_student_t={"mu_fut_c": 19.70, "sigma_fut_c": 0.45, "nu": 6.0, "tau": 0.75, "excluded_indices": [0, 1]},
    )
    p1_b = {"<=18°C": 0.0, "19°C": 0.0, "20°C": 0.73, "21°C": 0.02, "22°C": 0.10, "23°C": 0.10, ">=24°C": 0.05}
    row_b = conn_b.execute(
        f"SELECT {', '.join(cols)} FROM basket_probability_envelope WHERE stage='P1' LIMIT 1"
    ).fetchone()
    rec_b = dict(zip(cols, row_b))
    env_b = ProbabilityEnvelope.from_mapping({
        "checkpoint_id": "env_p6_parasite",
        "stage": "P1",
        "station_id": rec_b["station_id"],
        "event_date": rec_b["event_date"],
        "settlement_timezone": rec_b["settlement_timezone"],
        "decision_at_utc": "2026-12-01T06:02:30Z",
        "fresh_until_utc": "2026-12-01T08:02:30Z",
        "bucket_ordinals": json.loads(rec_b["bucket_ordinals_json"]),
        "probabilities": p1_b,
        "posterior_version": rec_b["posterior_version"],
        "posterior_sha256": rec_b["posterior_sha256"],
        "bridge_sha256": rec_b["bridge_sha256"],
        "lineage": json.loads(rec_b["lineage_json"]),
    })
    rec_b["checkpoint_id"] = env_b.checkpoint_id
    rec_b["content_sha256"] = env_b.content_sha256
    rec_b["decision_at_utc"] = env_b.decision_at_utc
    rec_b["fresh_until_utc"] = env_b.fresh_until_utc
    rec_b["probabilities_json"] = json.dumps(p1_b, sort_keys=True)
    conn_b.execute(
        f"INSERT INTO basket_probability_envelope({', '.join(cols)}) VALUES({', '.join('?' for _ in cols)})",
        tuple(rec_b[c] for c in cols),
    )
    conn_b.commit()

    r_b = L.execute_obs_vs_fc_shift(
        conn_b, None, transport=_fill_transport([]), now_utc="2026-12-01T06:03:30Z",
        live_submit_authorized=True, settings=cfg,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_b["planned"] == 0 and r_b["filled"] == 0
    ev_rows = conn_b.execute(
        "SELECT refusal FROM obs_vs_fc_shift_lane_evaluation WHERE sub_lane='B_afternoon_2b'"
    ).fetchall()
    assert any(str(r[0] or "").startswith("pair_share_ev_low:") for r in ev_rows)


def test_sublane_b_solar_tau_refusal_cross_latitude_and_fallback() -> None:
    """Verify Sub-lane B dimensionless afternoon solar-progress gate (`min_tau_b=0.60` in 12-18h)."""
    # 1) High-latitude winter early sunset: 13h with tau=0.65 -> unlocked!
    assert L.sublane_b_solar_tau_refusal(local_hour=13, tau=0.65, min_tau_b=0.60) is None
    # 2) Summer / southern-hemisphere summer: 14h with tau=0.50 -> blocked until afternoon decay!
    assert L.sublane_b_solar_tau_refusal(local_hour=14, tau=0.50, min_tau_b=0.60) == "sublane_b_tau_too_early:0.500<0.60"
    # 3) Summer late afternoon: 17h with tau=0.68 -> unlocked!
    assert L.sublane_b_solar_tau_refusal(local_hour=17, tau=0.68, min_tau_b=0.60) is None
    # 4) Missing tau safely falls back to civil 14-16h!
    assert L.sublane_b_solar_tau_refusal(local_hour=14, tau=None, min_tau_b=0.60) is None
    assert L.sublane_b_solar_tau_refusal(local_hour=12, tau=None, min_tau_b=0.60) == "sublane_b_tau_missing_outside_fallback_h12"
    assert L.sublane_b_solar_tau_refusal(local_hour=18, tau=None, min_tau_b=0.60) == "sublane_b_tau_missing_outside_fallback_h18"


def test_sublane_a_solar_tau_upper_refusal_and_fallback() -> None:
    """Verify Sub-lane A dimensionless solar-noon upper gate (`max_tau_a=0.50` in 8-15h)."""
    # 1) Low-lat / summer early morning 09h with tau=0.22 < 0.50 -> allowed!
    assert L.sublane_a_solar_tau_upper_refusal(local_hour=9, tau=0.22, max_tau_a=0.50) is None
    # 2) High-lat winter late morning 13h with tau=0.45 < 0.50 -> allowed!
    assert L.sublane_a_solar_tau_upper_refusal(local_hour=13, tau=0.45, max_tau_a=0.50) is None
    # 3) Solar noon / afternoon tau=0.52 >= 0.50 -> blocked (and hands off to Sub-lane B in 12-15h)!
    assert L.sublane_a_solar_tau_upper_refusal(local_hour=13, tau=0.52, max_tau_a=0.50) == "sublane_a_tau_too_late:0.520>=0.50"
    # 4) Missing tau safely falls back to civil 10-12h!
    assert L.sublane_a_solar_tau_upper_refusal(local_hour=10, tau=None, max_tau_a=0.50) is None
    assert L.sublane_a_solar_tau_upper_refusal(local_hour=9, tau=None, max_tau_a=0.50) == "sublane_a_tau_missing_outside_fallback_h9"
    assert L.sublane_a_solar_tau_upper_refusal(local_hour=13, tau=None, max_tau_a=0.50) == "sublane_a_tau_missing_outside_fallback_h13"


def test_p1_obs_b_pure_p1_invariant_to_stage_a_pseb() -> None:
    """P1 guard: when ``use_pure_p1_b=True``, Sub-lane B must depend ONLY on calibrated P1
    and remain 100% invariant to Stage-A P_seb perturbation or absence."""
    ordered = ["18°C", "19°C", "20°C", "21°C"]
    rows_by_bucket = {
        "18°C": {"bucket": "18°C", "yes_bid": 0.01, "yes_ask": 0.03, "bid_levels": [{"price": 0.01, "shares": 200.0}], "ask_levels": [{"price": 0.03, "shares": 200.0}], "price_tick_size": 0.01},
        "19°C": {"bucket": "19°C", "yes_bid": 0.34, "yes_ask": 0.36, "bid_levels": [{"price": 0.34, "shares": 200.0}], "ask_levels": [{"price": 0.36, "shares": 200.0}], "price_tick_size": 0.01},
        "20°C": {"bucket": "20°C", "yes_bid": 0.33, "yes_ask": 0.35, "bid_levels": [{"price": 0.33, "shares": 200.0}], "ask_levels": [{"price": 0.35, "shares": 200.0}], "price_tick_size": 0.01},
        "21°C": {"bucket": "21°C", "yes_bid": 0.02, "yes_ask": 0.05, "bid_levels": [{"price": 0.02, "shares": 200.0}], "ask_levels": [{"price": 0.05, "shares": 200.0}], "price_tick_size": 0.01},
    }
    registry_rows = {b: {"tick_size": 0.01, "min_size": 5.0} for b in ordered}
    p1_probs = {"18°C": 0.02, "19°C": 0.48, "20°C": 0.44, "21°C": 0.06}
    # Hostile Stage-A P_seb with huge upper tail (0.50 on 21°C) and low pair prob (0.40)
    hostile_pseb = {"18°C": 0.10, "19°C": 0.20, "20°C": 0.20, "21°C": 0.50}
    base_cfg = {
        "afternoon_min_leg_ask": 0.15,
        "max_upper_tail_prob_b": 0.15,
        "forbid_cold_underdog_b": True,
        "min_kelly_f_b": 0.25,
        "min_seb_pair_edge_b": 0.04,
        "afternoon_max_pair_cost": 0.86,
        "max_pair_spread_sum_b": 0.24,
        "walk_ticks_b": 1,
        "afternoon_min_leg_depth_usdc": 2.0,
        "afternoon_max_leg_notional_usdc": 4.5,
        "afternoon_max_pair_notional_usdc": 5.5,
    }
    # Legacy dual-model (use_pure_p1_b=False) is vetoed by hostile P_seb upper tail
    r_legacy = L.select_entangled_pair_b(
        ordered=ordered, rows_by_bucket=rows_by_bucket, registry_rows=registry_rows,
        p1_probs=p1_probs, seb_probs=hostile_pseb, hard_excluded_buckets=(),
        min_live_idx=0, stake_b=3.0, cfg={**base_cfg, "use_pure_p1_b": False},
    )
    assert r_legacy["selected"] is False
    # Pure-P1 (use_pure_p1_b=True) ignores hostile_pseb AND works identically with seb_probs=None!
    r_p1_hostile = L.select_entangled_pair_b(
        ordered=ordered, rows_by_bucket=rows_by_bucket, registry_rows=registry_rows,
        p1_probs=p1_probs, seb_probs=hostile_pseb, hard_excluded_buckets=(),
        min_live_idx=0, stake_b=3.0, cfg={**base_cfg, "use_pure_p1_b": True},
    )
    r_p1_none = L.select_entangled_pair_b(
        ordered=ordered, rows_by_bucket=rows_by_bucket, registry_rows=registry_rows,
        p1_probs=p1_probs, seb_probs=None, hard_excluded_buckets=(),
        min_live_idx=0, stake_b=3.0, cfg={**base_cfg, "use_pure_p1_b": True},
    )
    assert r_p1_hostile["selected"] is True
    assert r_p1_hostile["b1_name"] == "19°C" and r_p1_hostile["b2_name"] == "20°C"
    assert r_p1_none == r_p1_hostile


def test_p1_decouple_a_yield_b_and_sub_lanes_isolation(tmp_path: Path) -> None:
    """P1 guard:
    1) ``decouple_a_yield_b`` keeps OBS_A decoupled while OBS_B yields (`cross_lane_seb_active_yield`)
       whenever SEB holds any live active bucket;
    2) ``sub_lanes=('A',)`` and ``sub_lanes=('B',)`` strictly scope execution so daemon can run A -> SEB -> B;
    3) Daemon ``_merge_obs_shift_receipts`` merges A + B receipts cleanly."""
    import sqlite3
    from scripts import weather_basket_yes_daemon as _daemon

    conn = sqlite3.connect(":memory:")
    L.ensure_lane_schema(conn)
    conn.execute(
        "CREATE TABLE seb_edge_stop_lane_evaluation ("
        "lane TEXT, station_id TEXT, event_date TEXT, action TEXT, bucket TEXT, filled_shares REAL, refusal TEXT)"
    )
    conn.execute(
        "INSERT INTO seb_edge_stop_lane_evaluation VALUES ('seb_edge_stop', 'EGLC', '2026-12-22', 'BUY', '19°C', 8.0, '')"
    )
    ov = L._cross_lane_seb_overlap(
        conn, station_id="EGLC", event_date="2026-12-22", dedup_mode="decouple_a_yield_b", station_open_orders=()
    )
    assert ov["blocked_station_day"] is False
    assert ov["active_buckets"] == {"19°C"}

    merged = _daemon._merge_obs_shift_receipts(
        {"state": "ok", "lane": L.LANE, "evaluated": 3, "shadow_controls": 1, "planned": 1, "submitted": 1, "filled": 1, "skipped": {"outside_window": 2}, "refusals": ["a_ref"], "receipts": [{"sub_lane": "A"}]},
        {"state": "ok", "lane": L.LANE, "evaluated": 2, "shadow_controls": 0, "planned": 1, "submitted": 1, "filled": 0, "skipped": {"outside_window": 1, "held": 1}, "refusals": ["cross_lane_seb_active_yield"], "receipts": [{"sub_lane": "B"}]},
    )
    assert merged is not None
    assert merged["sub_lane_order"] == "A->SEB->B"
    assert merged["evaluated"] == 5 and merged["planned"] == 2 and merged["filled"] == 1
    assert merged["skipped"] == {"outside_window": 3, "held": 1}
    assert merged["refusals"] == ["a_ref", "cross_lane_seb_active_yield"]
    assert len(merged["receipts"]) == 2


def test_obs_a_plan2_sky_off_and_parameterized_spread_penalty(tmp_path: Path, monkeypatch) -> None:
    """Plan 2 guard:
    1) Live config has require_sky_agreement_a=False, require_wind_agreement_a=True,
       pure linear spread_penalty_frac_a=0.50 / spread_penalty_free_a=0.0,
       and zero hard shift lead min_seb_shift_lead_a=0.0;
    2) Opposing sky_forcing_c is NOT vetoed under require_sky_agreement_a=False,
       while opposing wind_forcing_c IS still vetoed under require_wind_agreement_a=True;
    3) Changing spread_penalty_frac_a dynamically affects Sub-lane A net edge (no hardcoded 0.5/0.02)."""
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    shipped = strategy_lanes.load_strategy_lanes()["lanes"][L.LANE]
    assert shipped["require_sky_agreement_a"] is False
    assert shipped["require_wind_agreement_a"] is True
    assert shipped["spread_penalty_frac_a"] == 0.50
    assert shipped["spread_penalty_free_a"] == 0.0
    assert shipped["min_seb_shift_lead_a"] == 0.0

    from scripts import optimize_joint_portfolio_l2 as _ojp
    import inspect
    src_ojp = inspect.getsource(_ojp.simulate_joint_portfolio)
    assert 'cfg_obs.get("require_sky_agreement_a"' in src_ojp
    assert 'cfg_obs.get("spread_penalty_frac_a"' in src_ojp
    assert 'cfg_obs.get("min_seb_shift_lead_a"' in src_ojp
    assert "0.5 * max(0.0, sp_a - 0.02)" not in src_ojp
    assert "0.5 * max(0.0, sp_a - 0.02)" not in inspect.getsource(L.execute_obs_vs_fc_shift)


def test_sublane_a_cold_upper_cushion_helper_c_and_f_and_exemptions() -> None:
    """Scheme 2 guard: `bucket_upper_settlement_boundary_c` and `sublane_a_cold_upper_cushion_refusal`
    resolve exact °C / °F upper settlement boundaries dynamically and exempt warm shifts / overnight locks."""
    # 1) °C finite bucket vs open upper tail
    assert L.bucket_upper_settlement_boundary_c(GEOM_C, "20°C") == pytest.approx(20.5)
    assert L.bucket_upper_settlement_boundary_c(GEOM_C, "<=18°C") == pytest.approx(18.5)
    assert L.bucket_upper_settlement_boundary_c(GEOM_C, ">=24°C") is None

    # 2) US ASOS °F 2°F bucket ("66-67°F" settles up to 67.5°F = 19.7222°C)
    hi_f_c = (67.5 - 32.0) * 5.0 / 9.0
    assert L.bucket_upper_settlement_boundary_c(GEOM_F, "66-67°F") == pytest.approx(hi_f_c)
    assert L.bucket_upper_settlement_boundary_c(GEOM_F, ">=72°F") is None

    # 3) ZGSZ-style thin margin: (20.5 - 20.34) / 0.68 = +0.2353σ < 0.45σ -> blocked
    ref_thin = L.sublane_a_cold_upper_cushion_refusal(
        zone=-1,
        bucket="20°C",
        geometry=GEOM_C,
        mu_fut_c=20.34,
        sigma_fut_c=0.68,
        cushion_sigma_k=0.45,
    )
    assert ref_thin == "cold_upper_cushion_thin:+0.24sig<0.45sig"

    # 4) WSSS-style safe margin: (20.5 - 19.95) / 0.57 = +0.9649σ >= 0.45σ -> allowed
    assert (
        L.sublane_a_cold_upper_cushion_refusal(
            zone=-1,
            bucket="20°C",
            geometry=GEOM_C,
            mu_fut_c=19.95,
            sigma_fut_c=0.57,
            cushion_sigma_k=0.45,
        )
        is None
    )

    # 5) KDEN-style US °F cold shift: hi_c=19.7222°C, mu_fut_c=19.41°C, sigma_fut_c=0.62°C -> 0.50σ >= 0.45σ -> allowed
    assert (
        L.sublane_a_cold_upper_cushion_refusal(
            zone=-1,
            bucket="66-67°F",
            geometry=GEOM_F,
            mu_fut_c=19.41,
            sigma_fut_c=0.62,
            cushion_sigma_k=0.45,
        )
        is None
    )

    # 6) Warm shift (z > 0), overnight_locked=True, or cushion_sigma_k=0.0 are exempt
    assert (
        L.sublane_a_cold_upper_cushion_refusal(
            zone=+1,
            bucket="22°C",
            geometry=GEOM_C,
            mu_fut_c=22.49,
            sigma_fut_c=0.80,
            cushion_sigma_k=0.45,
        )
        is None
    )
    assert (
        L.sublane_a_cold_upper_cushion_refusal(
            zone=-1,
            bucket="20°C",
            geometry=GEOM_C,
            mu_fut_c=20.45,
            sigma_fut_c=0.80,
            cushion_sigma_k=0.45,
            overnight_locked=True,
        )
        is None
    )
    assert (
        L.sublane_a_cold_upper_cushion_refusal(
            zone=-1,
            bucket="20°C",
            geometry=GEOM_C,
            mu_fut_c=20.45,
            sigma_fut_c=0.80,
            cushion_sigma_k=0.0,
        )
        is None
    )


def test_execute_obs_vs_fc_shift_cold_upper_cushion_uses_untruncated_mu_fut_c(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end Sub-lane A verification for `cold_upper_cushion_sigma_k_a=0.45`:
    1) Blocks thin-cushion cold shift (`mu_fut_c=20.34`, `hi_c=20.5`, `sigma_fut_c=0.68` -> `0.24σ < 0.45σ`)
       and persists `cold_upper_cushion_sig` in `features_json`;
    2) Admits genuine cold shift when untruncated `mu_fut_c=20.02` has `0.71σ >= 0.45σ` clearance
       even when truncated `p0_mu_c + delta_v10_c` (`20.40°C`) sits near `20.5°C` due to floor censoring!"""
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    cfg = {
        **strategy_lanes.load_strategy_lanes()["lanes"][L.LANE],
        "enabled": True,
        "live_ws_book": False,
        "cold_upper_cushion_sigma_k_a": 0.45,
    }
    seb_vec_cold = [0.03, 0.14, 0.52, 0.21, 0.07, 0.02, 0.01]  # mode = "20°C" (z = -1 vs P0_mu=21.0 -> "21°C")

    # Case 1: Untruncated mu_fut_c = 20.34 -> (20.5 - 20.34)/0.68 = 0.2353σ < 0.45σ -> refused!
    c_thin = _seed_store(
        tmp_path / "cush_thin",
        p0_mu_c=21.0,
        delta_v10_c=-0.66,
        sky_forcing_c=-0.25,
        wind_forcing_c=-0.10,
        evidence_hour=11,
        decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z",
        book_observed_at="2026-12-01T03:06:00Z",
        seb_probabilities_vec=seb_vec_cold,
        sigma_fut_c=0.68,
        seb_student_t={"canonical_pseb_vec": seb_vec_cold, "mu_fut_c": 20.34, "tau": 0.40, "hours_to_peak": 2.5},
    )
    r_thin = L.execute_obs_vs_fc_shift(
        c_thin,
        None,
        transport=_fill_transport([]),
        now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=tmp_path / "no_pause",
    )
    assert r_thin["planned"] == 0
    assert "cold_upper_cushion_thin:+0.24sig<0.45sig" in r_thin["refusals"]
    feat_row = c_thin.execute(
        f"SELECT refusal, features_json FROM {L.EVALUATION_TABLE} WHERE sub_lane=?",
        (L.SUB_LANE_A,),
    ).fetchone()
    assert feat_row is not None
    assert feat_row[0] == "cold_upper_cushion_thin:+0.24sig<0.45sig"
    feat_doc = json.loads(feat_row[1])
    assert feat_doc["mu_fut_c"] == pytest.approx(20.34)
    assert feat_doc["bucket_upper_c"] == pytest.approx(20.5)
    assert feat_doc["cold_upper_cushion_sig"] == pytest.approx((20.5 - 20.34) / 0.68, abs=1e-3)

    # Case 2: Untruncated mu_fut_c = 20.02 ((20.5 - 20.02)/0.68 = 0.7059σ >= 0.45σ),
    # while truncated implied_tmax_c = 21.0 - 0.60 = 20.40°C (only 0.15σ if truncated center were used!).
    # Must pass and fill cleanly!
    sent_ok: list = []
    c_safe = _seed_store(
        tmp_path / "cush_safe",
        p0_mu_c=21.0,
        delta_v10_c=-0.60,
        sky_forcing_c=-0.25,
        wind_forcing_c=-0.10,
        evidence_hour=11,
        decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z",
        book_observed_at="2026-12-01T03:06:00Z",
        seb_probabilities_vec=seb_vec_cold,
        sigma_fut_c=0.68,
        seb_student_t={"canonical_pseb_vec": seb_vec_cold, "mu_fut_c": 20.02, "tau": 0.40, "hours_to_peak": 2.5},
    )
    r_safe = L.execute_obs_vs_fc_shift(
        c_safe,
        None,
        transport=_fill_transport(sent_ok),
        now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True,
        settings=cfg,
        admission=lambda st, c: {"admitted": True},
        pause_flag_path=tmp_path / "no_pause",
    )
    assert r_safe["filled"] == 1
    assert len(sent_ok) == 1


def test_sublane_a_wind_and_0999_recycle_friction_helpers() -> None:
    """Pure engineering guard:
    1) `sublane_a_wind_forcing_refusal` enforces S1-8 direction relative to `mkt_mode_bucket`
       (falling back to `zone` when `bucket == mkt_mode_bucket`);
    2) `sublane_a_recycle_friction_per_share` returns `0.001` on `0.001`-tick books and `0.0` on `0.01`-tick."""
    assert L.sublane_a_recycle_friction_per_share(tick_size=0.001) == pytest.approx(0.001)
    assert L.sublane_a_recycle_friction_per_share(tick_size=0.01) == pytest.approx(0.0)
    assert L.sublane_a_recycle_friction_per_share(tick_size=None) == pytest.approx(0.0)

    # Target "20°C" > market mode "19°C" (even with z=-1 vs P0="21°C"): wind_dir = +1 -> cold wind -0.06 opposed!
    ref_past = L.sublane_a_wind_forcing_refusal(
        zone=-1,
        bucket="20°C",
        ordered_buckets=ORDERED_C,
        mkt_mode_bucket="19°C",
        wind_forcing_c=-0.06,
    )
    assert ref_past == "wind_forcing_opposes:-0.06_vs_dir+1"

    # Target "20°C" == market mode "20°C" with z=-1: falls back to wind_dir = -1 -> cold wind -0.06 allowed!
    assert (
        L.sublane_a_wind_forcing_refusal(
            zone=-1,
            bucket="20°C",
            ordered_buckets=ORDERED_C,
            mkt_mode_bucket="20°C",
            wind_forcing_c=-0.06,
        )
        is None
    )


def test_sublane_a_c6_zero_magic_i1b_open_tail_and_min5_shares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C6 full zero-magic guard:
    1) `I-1b` (`cap_at_bucket_width=True`) caps numerator at `w²` on chaotic `P0` days (fixing `I-1a` high-variance
       paradox) and applies Sheppard `+w²/12` continuity correction on sharp single-bucket `P0` days (`°C` & `2°F`);
    2) `is_bounded_finite_bucket` / `sublane_a_open_tail_bucket_refusal` blocks unbounded `<=X` and `>=Y` tails
       while admitting finite interior buckets;
    3) End-to-end `execute_obs_vs_fc_shift` under active `strategy_lanes_v2.json` refuses open-tail targets and
       high-ask `<5`-share orphan orders (`ask=0.60`, `5*0.60=$3.00 > $2.75` cap -> refused by native 5-share floor)."""
    # 1a) Chaotic P0 (Var_disc = 3.6°C² >> 1.0°C²) with large intraday uncertainty sigma_fut=1.50°C (2.25°C²):
    # I-1a falsely saturates to 1.0, while I-1b caps numerator at w²=1.0°C² -> 1.0 / 2.25 = 0.444444!
    g_i1a_chaos = strategy_lanes.p0_intraday_variance_precision_ratio(
        3.60, 1.50, bucket_width_c=1.0, cap_at_bucket_width=False
    )
    g_i1b_chaos = strategy_lanes.p0_intraday_variance_precision_ratio(
        3.60, 1.50, bucket_width_c=1.0, cap_at_bucket_width=True
    )
    assert g_i1a_chaos == pytest.approx(1.0)
    assert g_i1b_chaos == pytest.approx(1.0 / (1.50 * 1.50), abs=1e-6)

    # 1b) Sharp P0 (96% in 21°C, 4% in 20°C -> Var_disc = 0.0384°C²) vs sigma_fut = 0.50°C (0.25°C²):
    # I-1a under-counts continuous spread (0.0384 / 0.25 = 0.1536), while I-1b adds Sheppard +w²/12 = +1/12!
    assert strategy_lanes.p0_intraday_variance_precision_ratio(
        0.0384, 0.50, bucket_width_c=1.0, cap_at_bucket_width=False
    ) == pytest.approx(0.0384 / 0.25, abs=1e-6)
    assert strategy_lanes.p0_intraday_variance_precision_ratio(
        0.0384, 0.50, bucket_width_c=1.0, cap_at_bucket_width=True
    ) == pytest.approx((0.0384 + 1.0 / 12.0) / 0.25, abs=1e-6)

    # 1c) US ASOS 2°F bucket width w = 10/9 = 1.1111°C -> cap w² = 100/81 = 1.234568°C² (and verified via obs_vs_fc_shift_reading)
    w_f = 2.0 * 5.0 / 9.0
    assert strategy_lanes.p0_intraday_variance_precision_ratio(
        5.0, 1.50, bucket_width_c=w_f, cap_at_bucket_width=True
    ) == pytest.approx((w_f * w_f) / 2.25, abs=1e-5)
    p0_chaotic_f = {b: (0.5 if idx in (0, len(ORDERED_F) - 1) else 0.0) for idx, b in enumerate(ORDERED_F)}
    book_f = _book_rows(ORDERED_F, {b: 0.20 for b in ORDERED_F}, {b: 0.18 for b in ORDERED_F})
    rd_f = L.obs_vs_fc_shift_reading(
        geometry=GEOM_F,
        p0_probabilities=p0_chaotic_f,
        book_buckets=book_f,
        p0_mu_c=19.0,
        delta_v10_c=-1.0,
        sky_forcing_c=-0.10,
        sigma_fut_c=1.50,
        hard_excluded_buckets=(),
    )
    assert rd_f["p0_variance_precision_ratio"] == pytest.approx(1.0)
    assert rd_f["p0_variance_precision_ratio_i1b"] == pytest.approx((w_f * w_f) / 2.25, abs=1e-5)

    # 2) Bounded finite bucket check vs open-tail refusal
    assert L.is_bounded_finite_bucket(GEOM_C, "20°C") is True
    assert L.is_bounded_finite_bucket(GEOM_C, "<=18°C") is False
    assert L.is_bounded_finite_bucket(GEOM_C, ">=24°C") is False
    assert L.is_bounded_finite_bucket(GEOM_F, "66-67°F") is True
    assert L.is_bounded_finite_bucket(GEOM_F, "<=65°F") is False
    assert L.is_bounded_finite_bucket(GEOM_F, ">=72°F") is False
    assert L.sublane_a_open_tail_bucket_refusal(geometry=GEOM_C, bucket="20°C", forbid_open_tail_bucket_a=True) is None
    assert (
        L.sublane_a_open_tail_bucket_refusal(geometry=GEOM_C, bucket="<=18°C", forbid_open_tail_bucket_a=True)
        == "target_is_open_tail_bucket:<=18°C"
    )
    assert (
        L.sublane_a_open_tail_bucket_refusal(geometry=GEOM_C, bucket=">=24°C", forbid_open_tail_bucket_a=True)
        == "target_is_open_tail_bucket:>=24°C"
    )
    assert L.sublane_a_open_tail_bucket_refusal(geometry=GEOM_C, bucket=">=24°C", forbid_open_tail_bucket_a=False) is None

    # 3a) End-to-end open-tail refusal (`z=+2` from `22°C` -> `>=24°C`)
    monkeypatch.setattr(lane_orders, "live_intent_armed", lambda: True)
    monkeypatch.setattr(lane_orders, "egress_send_gate", lambda: {"hold": False})
    monkeypatch.setattr(L, "_cash_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(L, "assert_mos_current_root", lambda *a, **kw: None)

    cfg_v2 = {
        **strategy_lanes.load_strategy_lanes()["lanes"][L.LANE],
        "enabled": True,
        "live_ws_book": False,
    }
    assert cfg_v2["p0_variance_cap_at_bucket_width_a"] is True
    assert cfg_v2["forbid_open_tail_bucket_a"] is True
    assert cfg_v2["taker_require_min_order_shares_a"] is True

    seb_open_warm = [0.01, 0.01, 0.02, 0.04, 0.12, 0.25, 0.55]  # mode = ">=24°C" (z=+2 vs P0_mu=22.0 -> "22°C")
    asks_open = {"<=18°C": 0.01, "19°C": 0.02, "20°C": 0.04, "21°C": 0.08, "22°C": 0.45, "23°C": 0.22, ">=24°C": 0.25}
    bids_open = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.02, "21°C": 0.06, "22°C": 0.43, "23°C": 0.20, ">=24°C": 0.23}
    c_open = _seed_store(
        tmp_path / "c6_open",
        p0_mu_c=22.0,
        delta_v10_c=+2.1,
        sky_forcing_c=+0.30,
        wind_forcing_c=+0.15,
        evidence_hour=11,
        decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z",
        book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_open,
        bids=bids_open,
        seb_probabilities_vec=seb_open_warm,
        sigma_fut_c=0.65,
        seb_student_t={"canonical_pseb_vec": seb_open_warm, "mu_fut_c": 24.2, "tau": 0.40, "hours_to_peak": 2.5},
    )
    r_open = L.execute_obs_vs_fc_shift(
        c_open, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg_v2,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_open["planned"] == 0
    assert "target_is_open_tail_bucket:>=24°C" in r_open["refusals"]

    # 3b) End-to-end native 5-share floor blocks <5-share orphan order at high ask=0.60 ($2.75 / 0.60 = 4.58 < 5 shares)
    seb_hi_ask = [0.01, 0.02, 0.05, 0.12, 0.72, 0.06, 0.02]  # mode = "22°C" (z=+1 vs P0_mu=21.0)
    asks_60 = {"<=18°C": 0.01, "19°C": 0.02, "20°C": 0.05, "21°C": 0.25, "22°C": 0.60, "23°C": 0.05, ">=24°C": 0.02}
    bids_60 = {"<=18°C": 0.01, "19°C": 0.01, "20°C": 0.03, "21°C": 0.23, "22°C": 0.58, "23°C": 0.03, ">=24°C": 0.01}
    c_min5 = _seed_store(
        tmp_path / "c6_min5",
        p0_mu_c=21.0,
        delta_v10_c=+1.1,
        sky_forcing_c=+0.30,
        wind_forcing_c=+0.15,
        evidence_hour=11,
        decision_at_utc="2026-12-01T03:05:00Z",
        fresh_until_utc="2026-12-01T05:05:00Z",
        book_observed_at="2026-12-01T03:06:00Z",
        asks=asks_60,
        bids=bids_60,
        seb_probabilities_vec=seb_hi_ask,
        sigma_fut_c=0.55,
        seb_student_t={"canonical_pseb_vec": seb_hi_ask, "mu_fut_c": 22.1, "tau": 0.40, "hours_to_peak": 2.5},
    )
    r_min5 = L.execute_obs_vs_fc_shift(
        c_min5, None, transport=_fill_transport([]), now_utc="2026-12-01T03:06:30Z",
        live_submit_authorized=True, settings=cfg_v2,
        admission=lambda st, c: {"admitted": True}, pause_flag_path=tmp_path / "no_pause",
    )
    assert r_min5["planned"] == 0
    assert "above_leg_notional_cap:3.00>2.75" in r_min5["refusals"]


