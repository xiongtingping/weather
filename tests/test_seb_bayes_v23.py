#!/usr/bin/env python3
"""Contract tests for p0_seb_bayes_v23 (Stage-B Plan A closure, dual-mode) and 4-field CLOB frame sync."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target.clob_replay_frame_sync import (
    assert_clob_replay_frame_synced,
    sync_clob_replay_frame,
)
from bayes_basket_target.contracts import ContractError
from scripts import seb_bsm_board as board

ROOT = Path(__file__).resolve().parents[1]
V22_PATH = ROOT / "config/artifacts/p0_seb_bayes_v22.json"
V23_PATH = ROOT / "config/artifacts/p0_seb_bayes_v23.json"


def _load_v23() -> dict:
    return seb_p1.validate_artifact(json.loads(V23_PATH.read_text(encoding="utf-8")))


def _reseal(doc: dict) -> dict:
    return seb_p1._seal({k: v for k, v in doc.items() if k != "content_sha256"})


def test_v23_stage_a_frozen_bit_identical_and_stage_b_10p_dual_mode_gates():
    v22 = seb_p1.validate_artifact(json.loads(V22_PATH.read_text(encoding="utf-8")))
    v23 = _load_v23()
    assert v23["schema"] == seb_p1.ARTIFACT_SCHEMA_V23
    assert v23["posterior_version"] == seb_p1.POSTERIOR_VERSION_V23 == "p0_seb_bayes_v23"
    assert v23["retired_mean_slots"] == list(seb_p1.V23_RETIRED_MEAN_SLOTS)
    assert v23["retired_scale_slots"] == list(seb_p1.V23_RETIRED_SCALE_SLOTS)
    assert v23["retired_pool_slots"] == [3]
    assert seb_p1.v22_mean_sign_violations(v23) == []
    assert seb_p1.v22_scale_sign_violations(v23) == []

    for mode_name in seb_p1.EVIDENCE_MODES:
        m22 = v22["modes"][mode_name]
        m23 = v23["modes"][mode_name]
        # Stage-A 100% frozen bit-identical to sealed v22
        for k in ("physics_fleet", "physics_by_station_season", "mixture_params", "s_cal_oof_3", "adv_mixture_params"):
            assert m23.get(k) == m22.get(k), f"Stage-A drift in {mode_name}:{k}"
        # Stage-B S3: 11-dim fixed layout, bp[3] == 0.0, k_dis[8] >= 0.0
        s3 = m23["pooling_s3_global"]
        assert len(s3) == 11
        assert float(s3[3]) == 0.0
        assert float(s3[8]) >= 0.0


def test_v23_validator_rejects_nonzero_bp_and_negative_k_dis():
    v23 = _load_v23()

    bad_bp = json.loads(json.dumps(v23))
    bad_bp["modes"]["FULL_SAT"]["pooling_s3_global"][3] = 0.02
    with pytest.raises(ContractError, match="v23_frozen_pool_slot_nonzero"):
        seb_p1.validate_artifact(_reseal(bad_bp))

    bad_bp_mo = json.loads(json.dumps(v23))
    bad_bp_mo["modes"]["METAR_ONLY_NO_SAT"]["pooling_s3_global"][3] = 0.01
    with pytest.raises(ContractError, match="v23_frozen_pool_slot_nonzero"):
        seb_p1.validate_artifact(_reseal(bad_bp_mo))

    bad_kdis = json.loads(json.dumps(v23))
    bad_kdis["modes"]["FULL_SAT"]["pooling_s3_global"][8] = -0.01
    with pytest.raises(ContractError, match="s3_sign_invalid"):
        seb_p1.validate_artifact(_reseal(bad_kdis))


def test_v23_infer_matches_v22_canonical_pseb_exact_and_board_waterfall_closes():
    v22 = seb_p1.validate_artifact(json.loads(V22_PATH.read_text(encoding="utf-8")))
    v23 = _load_v23()
    ordered = ["13", "14", "15", "16", "17", "18"]
    ivd = {
        "13": [None, 13.5], "14": [13.5, 14.5], "15": [14.5, 15.5],
        "16": [15.5, 16.5], "17": [16.5, 17.5], "18": [17.5, None],
    }
    p0 = [0.05, 0.10, 0.20, 0.30, 0.25, 0.10]
    phi = [0.15] * 29
    phi[16] = 0.25
    phi[27] = 0.40
    for mode_name in seb_p1.EVIDENCE_MODES:
        kw = dict(
            station_id="EPWA", event_date="2026-12-10", evidence_mode=mode_name,
            ordered_buckets=ordered, bucket_intervals_c=ivd, prior_p0=p0, p0_mu_c=16.0,
            excluded_indices=[0], is_integer_metar=True, tau=0.55, post_cut=1.5,
            c_fut_max_c=16.2, t_dev_c=-0.8, rmax_c=14.0, cool_from_peak_c=0.75,
            hours_since_peak=0.8, yday_err_c=0.4, shape_spread_c=0.6, crit_trans=0.3,
            phi_mean=phi, x_scale_ua=[0.2, 0.3, 1.5, 0.1, 0.2, 0.1, 0.3],
            tau_orig=0.55, local_hour=13.0, m4_convergence_gate=0.15,
            ua_adv_raw=0.4, raw_slope_anom=0.8,
        )
        r22 = seb_p1.infer(artifact=v22, **kw)
        r23 = seb_p1.infer(artifact=v23, **kw)
        assert r23["posterior_version"] == "p0_seb_bayes_v23"
        # Frozen Stage-A: canonical P_seb and mu_fut_c must be bit-identical to v22!
        assert r23["mu_fut_c"] == pytest.approx(r22["mu_fut_c"], abs=1e-12)
        assert r23["sigma_fut_eff_c"] == pytest.approx(r22["sigma_fut_eff_c"], abs=1e-12)
        assert r23["canonical_pseb_vec"] == pytest.approx(r22["canonical_pseb_vec"], abs=1e-12)
        assert sum(r23["probabilities_vec"]) == pytest.approx(1.0, abs=1e-9)

        if mode_name == "FULL_SAT":
            md = v23["modes"][mode_name]
            params = md["physics_by_station_season"]["EPWA:cool"]
            phi_p = seb_p1.v22_purify_phi(phi, "EPWA", metar_only=False)
            tdev_eff = -0.8 + seb_p1.compute_v22_midday_rebound_c(
                tau_orig=0.55, cool=0.75, hrs=0.8, is_integer_metar=True
            )
            ch = board._compute_t8_channels(
                phi=phi_p, th=params[4:33], rho_eff=float(r23["rho_effective"]),
                t_dev_eff=tdev_eff, yday_err_c=0.4, b0_rem_c=float(params[3]) * (1.0 - 0.55),
            )
            assert 16.2 + sum(ch.values()) == pytest.approx(float(r23["mu_fut_c"]), abs=3e-5)


def test_clob_replay_frame_sync_locks_all_four_probability_views():
    ordered = ["10°C", "11°C", "12°C"]
    orig = {
        "p1_vec": [0.2, 0.5, 0.3],
        "pseb_vec": [0.1, 0.6, 0.3],
        "p1_map": {"10°C": 0.2, "11°C": 0.5, "12°C": 0.3},
        "pseb_map": {"10°C": 0.1, "11°C": 0.6, "12°C": 0.3},
        "tau": 0.5,
    }
    synced = sync_clob_replay_frame(
        orig,
        ordered_buckets=ordered,
        p1_vec=[0.1, 0.7, 0.2],
        pseb_vec=[0.05, 0.75, 0.2],
        extra_fields={"mu_fut_c": 11.2},
    )
    assert synced["p1_map"] == {"10°C": 0.1, "11°C": 0.7, "12°C": 0.2}
    assert synced["pseb_map"] == {"10°C": 0.05, "11°C": 0.75, "12°C": 0.2}
    assert synced["mu_fut_c"] == 11.2
    assert_clob_replay_frame_synced(synced, ordered_buckets=ordered)

    # Deliberately stale p1_map (the exact v21 harness bug) must fail closed!
    stale = dict(synced)
    stale["p1_map"] = dict(orig["p1_map"])
    with pytest.raises(ValueError, match="clob_replay_frame_desync"):
        assert_clob_replay_frame_synced(stale, ordered_buckets=ordered)

    # Deliberately stale pseb_map must also fail closed!
    stale_s = dict(synced)
    stale_s["pseb_map"] = dict(orig["pseb_map"])
    with pytest.raises(ValueError, match="clob_replay_frame_desync"):
        assert_clob_replay_frame_synced(stale_s, ordered_buckets=ordered)
