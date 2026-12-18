"""Regression guards for A2_PLUS_H2P (`phi[27]` vs risk-control label permanent decoupling)
and A3_PSEB_DISC (Axiom-5 SSOT discrete bucket expectation `E_disc(P_seb)`)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import obs_vs_fc_shift_lane as obs_lane
from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_edge_stop_lane as seb_lane
from bayes_basket_target.mos_increment_likelihood import finite_geometry

ROOT = Path(__file__).resolve().parents[1]
V28_ART_PATH = ROOT / "config/artifacts/p0_seb_bayes_v28.json"


def _load_v28() -> dict:
    return seb_p1.validate_artifact(
        json.loads(V28_ART_PATH.read_text(encoding="utf-8")),
        strict_dual_mode_stage_a=True,
    )


def _celsius_ladder():
    ordered = ["<=18°C", "19°C", "20°C", "21°C", "22°C", ">=23°C"]
    ivs = {
        "<=18°C": [None, 18.5],
        "19°C": [18.5, 19.5],
        "20°C": [19.5, 20.5],
        "21°C": [20.5, 21.5],
        "22°C": [21.5, 22.5],
        ">=23°C": [22.5, None],
    }
    p0 = [0.05, 0.15, 0.35, 0.25, 0.15, 0.05]
    return ordered, ivs, p0


def _fahrenheit_ladder():
    f_edges = [69.5, 71.5, 73.5, 75.5, 77.5]
    c_edges = [(f - 32.0) * 5.0 / 9.0 for f in f_edges]
    ordered = ["<=69°F", "70-71°F", "72-73°F", "74-75°F", "76-77°F", ">=78°F"]
    ivs = {
        ordered[0]: [None, c_edges[0]],
        ordered[1]: [c_edges[0], c_edges[1]],
        ordered[2]: [c_edges[1], c_edges[2]],
        ordered[3]: [c_edges[2], c_edges[3]],
        ordered[4]: [c_edges[3], c_edges[4]],
        ordered[5]: [c_edges[4], None],
    }
    p0 = [0.04, 0.16, 0.36, 0.26, 0.13, 0.05]
    return ordered, ivs, p0


def test_a2_true_risk_labels_eliminate_midday_false_nocturnal_trigger_and_catch_real_advection():
    # 1. Normal daytime solar curve peaking at 14h (25.0C), cooling smoothly after peak
    # At 12h (c_h=22.5C), u_start=15h has c[15]=24.4C > c_h (so old formula c[15]-c_h = +1.9C falsely fires!)
    # True formula compares c[15] against c_pk_day=25.0C -> sec_gain_true = 0.0!
    c_solar = np.array([
        15.0, 14.5, 14.0, 13.8, 13.5, 13.5, 14.0, 15.5, 17.5, 19.5, 21.0, 22.0,
        22.5, 24.2, 25.0, 24.4, 23.0, 21.2, 19.5, 18.0, 17.0, 16.5, 16.0, 15.5,
    ])
    _, _, _, old_padv, _ = seb_p1.compute_p7_peak_hour_features(
        c_solar, hour=12.5, t_sunrise=6.5, t_sunset=18.0, tau_orig=0.52, elev_deg=42.0,
    )
    padv_true, reg_true, h2p_true = seb_p1.compute_true_post_peak_risk_labels(
        c_solar, hour=12.5, t_sunrise=6.5, t_sunset=18.0,
    )
    assert old_padv > 0.15  # confirms legacy feature bug fired on midday solar curve
    assert padv_true == 0.0
    assert reg_true == "NORMAL_SOLAR"
    assert h2p_true is not None and 1.0 <= h2p_true <= 2.2

    # 2. Genuine nocturnal warm advection (22h/23h reaches 27.5C > daytime peak 24.0C)
    c_noct = np.array([
        18.0, 17.8, 17.5, 17.2, 17.0, 17.0, 17.5, 18.5, 20.0, 21.5, 22.8, 23.5,
        24.0, 23.8, 23.4, 23.0, 22.8, 23.2, 24.2, 25.2, 26.2, 27.0, 27.5, 27.2,
    ])
    padv_n, reg_n, h2p_n = seb_p1.compute_true_post_peak_risk_labels(
        c_noct, hour=14.0, t_sunrise=6.5, t_sunset=17.5,
    )
    assert padv_n > 1.5
    assert reg_n == "NOCTURNAL_WARM_ADV"
    assert h2p_n is not None and h2p_n > 6.0


def test_a2_zero_probability_drift_on_v28_p1_and_pseb():
    """Passing arbitrary decoupled `*_true` risk labels into `seb_p1.infer` MUST produce
    bit-exact 0.0 drift on `probabilities_vec` (P1) and `canonical_pseb_vec` (P_seb)."""
    v28 = _load_v28()
    for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
        for st, is_int, (ordered, ivs, p0) in (
            ("ZGGG", True, _celsius_ladder()),
            ("KATL", False, _fahrenheit_ladder()),
        ):
            p0_mu = seb_p1.compute_discrete_bucket_expectation_c(
                ordered_buckets=ordered, bucket_intervals_c=ivs, probabilities_vec=p0,
            )
            base_kw = dict(
                artifact=v28,
                station_id=st,
                event_date="2026-10-15",
                evidence_mode=mode,
                ordered_buckets=ordered,
                bucket_intervals_c=ivs,
                prior_p0=p0,
                p0_mu_c=p0_mu,
                excluded_indices=[0],
                is_integer_metar=is_int,
                tau=0.62,
                post_cut=0.0,
                c_fut_max_c=p0_mu + 0.4,
                t_dev_c=0.35,
                rmax_c=p0_mu - 0.1,
                cool_from_peak_c=0.2,
                hours_since_peak=0.5,
                yday_err_c=0.1,
                shape_spread_c=0.45,
                crit_trans=0.1,
                phi_mean=[0.0] * seb_p1.N_MEAN_FLUX_V12,
                x_scale_ua=[0.0] * 7,
                tau_orig=0.62,
                local_hour=13.5,
                peak_regime="NOCTURNAL_WARM_ADV",
                hours_to_peak=-11.5,
                post_pk_adv=0.65,
                m4_convergence_gate=0.15,
            )
            res_base = seb_p1.infer(**base_kw)
            res_a2 = seb_p1.infer(
                **base_kw,
                peak_regime_true="NORMAL_SOLAR",
                hours_to_peak_true=1.45,
                post_pk_adv_true=0.0,
            )
            assert res_a2["probabilities_vec"] == res_base["probabilities_vec"]
            assert res_a2["canonical_pseb_vec"] == res_base["canonical_pseb_vec"]
            assert res_a2["p_peak_locked"] == res_base["p_peak_locked"]
            # True labels passthrough cleanly while legacy labels remain untouched
            assert res_a2["peak_regime"] == "NOCTURNAL_WARM_ADV"
            assert res_a2["post_pk_adv"] == 0.65
            assert res_a2["hours_to_peak"] == -11.5
            assert res_a2["peak_regime_true"] == "NORMAL_SOLAR"
            assert res_a2["post_pk_adv_true"] == 0.0
            assert res_a2["hours_to_peak_true"] == 1.45


@pytest.mark.parametrize("station_spec", [
    ("ZGGG", True, _celsius_ladder()),
    ("KATL", False, _fahrenheit_ladder()),
])
def test_a3_ssot_expectation_matches_pseb_discrete_mean_within_1e12(station_spec):
    """Axiom-5 SSOT test: `|implied_tmax_c - sum(P_seb * m_k)| < 1e-12` on both 1°C and 2°F ladders."""
    st, is_int, (ordered, ivs, p0) = station_spec
    v28 = _load_v28()
    geom = finite_geometry(ordered, ivs)
    parsed = obs_lane._geometry_width_and_centers(geom)
    assert parsed is not None
    _, centers_c, _ = parsed

    p0_mu = float(sum(float(p) * float(m) for p, m in zip(p0, centers_c)))
    assert abs(
        seb_p1.compute_discrete_bucket_expectation_c(
            ordered_buckets=ordered, bucket_intervals_c=ivs, probabilities_vec=p0,
        )
        - p0_mu
    ) < 1e-12

    res = seb_p1.infer(
        artifact=v28,
        station_id=st,
        event_date="2026-10-15",
        evidence_mode="FULL_SAT",
        ordered_buckets=ordered,
        bucket_intervals_c=ivs,
        prior_p0=p0,
        p0_mu_c=p0_mu,
        excluded_indices=[0, 1],
        is_integer_metar=is_int,
        tau=0.72,
        post_cut=0.0,
        c_fut_max_c=p0_mu + 0.8,
        t_dev_c=0.9,
        rmax_c=p0_mu + 0.2,
        cool_from_peak_c=0.3,
        hours_since_peak=1.0,
        yday_err_c=0.0,
        shape_spread_c=0.4,
        crit_trans=0.0,
        phi_mean=[0.0] * seb_p1.N_MEAN_FLUX_V12,
        x_scale_ua=[0.0] * 7,
        tau_orig=0.72,
        local_hour=14.5,
        peak_regime="NORMAL_SOLAR",
        hours_to_peak=0.5,
        post_pk_adv=0.0,
        m4_convergence_gate=0.1,
    )
    e_pseb = float(sum(float(p) * float(m) for p, m in zip(res["canonical_pseb_vec"], centers_c)))
    e_p1 = float(sum(float(p) * float(m) for p, m in zip(res["probabilities_vec"], centers_c)))

    assert abs(float(res["implied_tmax_c"]) - e_pseb) < 1e-12
    assert abs(float(res["raw_expected_tmax_c"]) - e_pseb) < 1e-12
    assert abs(float(res["expected_tmax_eff_c"]) - e_pseb) < 1e-12
    assert abs((p0_mu + float(res["delta_total_c"])) - e_pseb) < 1e-12
    # Must NOT use Stage-B shrunk P1 expectation (A3_P1_DISC explicitly rejected)
    assert abs(e_pseb - e_p1) > 1e-4
    assert abs(float(res["implied_tmax_c"]) - e_p1) > 1e-4


def test_a2_build_live_seb_state_emits_true_labels_and_keeps_phi27_untouched():
    """Verify `build_live_seb_state()` emits `*_true` risk labels in parallel while leaving
    Stage-A `phi_29[27]`, `x_scale_v12[13]`, `tau_24h`, and legacy `post_pk_adv` untouched."""
    # Construct a midday clear-sky diurnal curve peaking at 14h (25.0C)
    c_24h = [
        15.0, 14.5, 14.0, 13.8, 13.5, 13.5, 14.0, 15.5, 17.5, 19.5, 21.0, 22.0,
        22.5, 24.2, 25.0, 24.4, 23.0, 21.2, 19.5, 18.0, 17.0, 16.5, 16.0, 15.5,
    ]
    matched = {
        10: {"temp_c": 21.0, "dewpoint_c": 14.0, "wind_kt": 6.0, "cloud_pct": 10.0, "is_integer_metar": True},
        11: {"temp_c": 22.0, "dewpoint_c": 14.0, "wind_kt": 6.0, "cloud_pct": 10.0, "is_integer_metar": True},
        12: {"temp_c": 22.6, "dewpoint_c": 14.0, "wind_kt": 6.0, "cloud_pct": 10.0, "is_integer_metar": True},
    }
    fc_by_h = {
        h: {"temp_c": c_24h[h], "cloud_pct": 15.0, "wind_kt": 6.0, "sw_wm2": max(0.0, 700.0 * np.sin(np.pi * max(0.0, h - 6.0) / 12.0))}
        for h in range(24)
    }
    st = seb_p1.build_live_seb_state(
        station_id="ZGGG",
        event_date="2026-10-15",
        tz_name="Asia/Shanghai",
        hour=12,
        c_nat_24h=c_24h,
        matched_reports=matched,
        forecast_by_hour=fc_by_h,
        swobs_by_hour={12: 650.0},
        running_max_c=22.6,
        cooling_from_peak_c=0.0,
        hours_since_peak=0.0,
        yday_err_c=0.0,
        shape_spread_c=0.5,
        as_of_local_hour=12.5,
    )
    assert float(st["post_pk_adv"]) > 0.15
    assert float(st["phi_29"][27]) == pytest.approx(float(st["post_pk_adv"]), abs=1e-6)
    assert float(st["x_scale_v12"][5]) == pytest.approx(float(st["post_pk_adv"]) * 0.25, abs=1e-6)
    assert st["peak_regime"] == "NOCTURNAL_WARM_ADV"
    # Decoupled true risk labels cleanly clear the midday false trigger!
    assert float(st["post_pk_adv_true"]) == 0.0
    assert st["peak_regime_true"] == "NORMAL_SOLAR"
    assert st["hours_to_peak_true"] is not None and 1.0 <= float(st["hours_to_peak_true"]) <= 2.5

    # And `build_canonical_infer_kwargs` threads both legacy and `*_true` cleanly
    v28 = _load_v28()
    ordered, ivs, p0 = _celsius_ladder()
    kw = seb_p1.build_canonical_infer_kwargs(
        artifact=v28,
        station_id="ZGGG",
        event_date="2026-10-15",
        evidence_mode="FULL_SAT",
        ordered_buckets=ordered,
        bucket_intervals_c=ivs,
        prior_p0=p0,
        p0_mu_c=25.0,
        excluded_indices=[],
        rmax_c=22.6,
        cool_from_peak_c=0.0,
        hours_since_peak=0.0,
        seb_state=st,
    )
    assert kw["post_pk_adv"] == st["post_pk_adv"]
    assert kw["post_pk_adv_true"] == 0.0
    assert kw["peak_regime_true"] == "NORMAL_SOLAR"
    assert kw["hours_to_peak_true"] == st["hours_to_peak_true"]

    # End-to-end infer via `build_canonical_infer_kwargs` satisfies BOTH 0.0 prob drift & <1e-12 SSOT
    res = seb_p1.infer(**kw)
    res_no_true = seb_p1.infer(**{k: v for k, v in kw.items() if not k.endswith("_true")})
    assert res["probabilities_vec"] == res_no_true["probabilities_vec"]
    assert res["canonical_pseb_vec"] == res_no_true["canonical_pseb_vec"]
    e_pseb = seb_p1.compute_discrete_bucket_expectation_c(
        ordered_buckets=ordered,
        bucket_intervals_c=ivs,
        probabilities_vec=res["canonical_pseb_vec"],
    )
    assert abs(float(res["implied_tmax_c"]) - e_pseb) < 1e-12
    assert abs((25.0 + float(res["delta_total_c"])) - e_pseb) < 1e-12


def test_a2_downstream_risk_machine_unlocks_lock_cap_on_true_labels():
    """Downstream `classify_seb_bsm_regime` unlocks LOCK_CAP when true labels clear midday false NOCTURNAL_WARM_ADV."""
    # Under legacy false-trigger labels (NOCTURNAL_WARM_ADV / padv=0.51), LOCK_CAP is falsely blocked to STEADY
    reg_old = seb_lane.classify_seb_bsm_regime(
        tau=0.80,
        cooling_from_peak_c=0.4,
        p_peak_locked=0.83,
        peak_regime="NOCTURNAL_WARM_ADV",
        post_pk_adv=0.5088,
        is_floor_bucket=True,
    )
    assert reg_old == seb_lane.REGIME_STEADY

    # Under decoupled true labels (NORMAL_SOLAR / padv_true=0.0), LOCK_CAP unlocks cleanly
    reg_true = seb_lane.classify_seb_bsm_regime(
        tau=0.80,
        cooling_from_peak_c=0.4,
        p_peak_locked=0.83,
        peak_regime="NORMAL_SOLAR",
        post_pk_adv=0.0,
        is_floor_bucket=True,
    )
    assert reg_true == seb_lane.REGIME_LOCK_CAP


def test_e2e_materializer_v28_ssot_and_true_risk_labels():
    """Full end-to-end `materialize_mos_bayes` + `assert_mos_execution_evidence` with live v28 artifact:
    verifies `*_true` risk labels propagate into `seb_bayes_p1` envelope and Axiom-5 SSOT `< 1e-12` holds."""
    from bayes_basket_target import mos_bayes_materializer as M
    from tests.test_mos_bayes_materializer import fixture as base_fixture, hard_bound, reseal

    c_24h = [
        15.0, 14.5, 14.0, 13.8, 13.5, 13.5, 14.0, 15.5, 17.5, 19.5, 21.0, 22.0,
        22.5, 24.2, 25.0, 24.4, 23.0, 21.2, 19.5, 18.0, 17.0, 16.5, 16.0, 15.5,
    ]
    matched = {
        10: {"temp_c": 21.0, "dewpoint_c": 14.0, "wind_kt": 6.0, "cloud_pct": 10.0, "is_integer_metar": True},
        11: {"temp_c": 22.0, "dewpoint_c": 14.0, "wind_kt": 6.0, "cloud_pct": 10.0, "is_integer_metar": True},
        12: {"temp_c": 22.6, "dewpoint_c": 14.0, "wind_kt": 6.0, "cloud_pct": 10.0, "is_integer_metar": True},
    }
    fc_by_h = {
        h: {"temp_c": c_24h[h], "cloud_pct": 15.0, "wind_kt": 6.0, "sw_wm2": max(0.0, 700.0 * np.sin(np.pi * max(0.0, h - 6.0) / 12.0))}
        for h in range(24)
    }
    state = seb_p1.build_live_seb_state(
        station_id="ZUUU",
        event_date="2026-10-10",
        tz_name="Asia/Shanghai",
        hour=12,
        c_nat_24h=c_24h,
        matched_reports=matched,
        forecast_by_hour=fc_by_h,
        swobs_by_hour={12: 650.0},
        running_max_c=22.6,
        cooling_from_peak_c=0.0,
        hours_since_peak=0.0,
        yday_err_c=0.0,
        shape_spread_c=0.5,
        as_of_local_hour=12.5,
    )
    chain = base_fixture(zone="Asia/Shanghai", station="ZUUU", hour=12)
    root, prefix, mos_art, kwargs = chain
    prefix_with_seb = reseal(prefix, seb_physical_state=state, cooling_from_peak_c=0.0, hours_since_peak=0.0)
    proof, excluded = hard_bound(chain, high=20.5)
    obs = {
        "canonical_observation_event_id": "obs-a2a3-1",
        "canonical_observation_sha256": proof["canonical_observation_content_sha256"],
        "canonical_observation_committed_at": kwargs["decision_at_utc"],
        "settlement_timezone": root.settlement_timezone,
        "source_lane": "AWC",
        "report_type": "METAR",
        "hard_bound_id": "ZUUU:2026-10-10:AWC:obs-a2a3-1",
    }
    v28_art = _load_v28()
    env = M.materialize_mos_bayes(
        root, prefix_with_seb, mos_art,
        excluded_buckets=excluded, hard_bound_proof=proof,
        observation_evidence_lineage=obs, seb_artifact=v28_art,
        **kwargs,
    )
    M.assert_mos_execution_evidence(env.lineage, envelope=env, p0_root=root)
    upd = json.loads(env.lineage["mos_bayes_update_json"])
    seb_doc = upd["seb_bayes_p1"]
    math_rec = upd["math_receipt"]

    # 1. A2_PLUS_H2P true risk labels propagated intact alongside untouched legacy labels
    assert seb_doc["peak_regime"] == "NOCTURNAL_WARM_ADV"
    assert float(seb_doc["post_pk_adv"]) > 0.15
    assert seb_doc["peak_regime_true"] == "NORMAL_SOLAR"
    assert float(seb_doc["post_pk_adv_true"]) == 0.0
    assert seb_doc["hours_to_peak_true"] is not None

    # 2. A3_PSEB_DISC Axiom-5 SSOT holds end-to-end (< 1e-12)
    geom = upd["geometry"]
    e_pseb = seb_p1.compute_discrete_bucket_expectation_c(
        ordered_buckets=geom["ordered_buckets"],
        bucket_intervals_c=geom["bucket_intervals_c"],
        probabilities_vec=seb_doc["canonical_pseb_vec"],
    )
    assert abs(float(seb_doc["implied_tmax_c"]) - e_pseb) < 1e-12
    assert abs(float(math_rec["mu_c"]) - e_pseb) < 1e-12
    assert abs((float(upd["forecast_tmax_c"]) + float(upd["delta_total_c"])) - e_pseb) < 1e-12
