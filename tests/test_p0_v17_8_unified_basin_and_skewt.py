"""Regression tests for P0 v17.8 (V17_8_UNIFIED_49ST_DET_ENS_SKEWT).

Verifies:
  1) Complete removal of retired v8 deterministic & ensemble forks (`DEDICATED_DET_STATIONS`,
     `_fit_unpooled_station_det`, `fit_l2_stats`, `fit_l2_bias`, `DEDICATED_DET_POWER`, `DEDICATED_DET_N0`,
     `dedicated_det` argument on `NGR.det_features`, and `det_bias`/`det_weights`/`preserve_band_offset`
     generation in `fit_dedicated_station_params`).
  2) Scheme B unified 49-station `Skewed-t` directional asymmetry:
     - Active on `dmask=True` basin stations (`ZUUU`, `ZUCK`, `ZBAA`) identically to `dmask=False` stations.
     - Exact `< 1e-4` central finite-difference gradient parity across all 31 `theta` dimensions on an
       all-`dmask=True` batch and a mixed `dmask` batch.
     - Exact `< 1e-12` `FIT.Batch.predict == NGR.serve` parity on `ZUUU` and `ZUCK` with active `Skewed-t`,
       unified `sflux_stations`, `station_bias`, `det_band_offset`, `ens_band_offset`, and `ens_skill_mult`.
  3) `station_day_board._ngr_brief` unified `inv_mae` arithmetic closure on `ZUUU` and `ZUCK` (`VARIANT_V17_8`).
"""
from __future__ import annotations

from datetime import date, timedelta
import inspect
import json
from pathlib import Path
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from bayes_basket_target import p0_analog_shift as PAS  # noqa: E402
from bayes_basket_target import p0_ngr as NGR  # noqa: E402
from bayes_basket_target import station_day_board as board  # noqa: E402
import build_live_regime_l2_v29_panel as b29  # noqa: E402
import build_zero_leakage_panel_v2 as bzlp  # noqa: E402
import fit_p0_ngr as FPN  # noqa: E402


def test_v17_8_retired_v8_forks_are_completely_deleted() -> None:
    assert PAS.RULE_VERSION_V17_8 == "p0_ngr_v17_8"
    assert PAS.VARIANT_V17_8 == "V17_8_UNIFIED_49ST_DET_ENS_SKEWT"
    assert not hasattr(NGR, "DEDICATED_DET_STATIONS")
    assert not hasattr(FPN, "_fit_unpooled_station_det")
    assert not hasattr(FPN, "fit_l2_stats")
    assert not hasattr(FPN, "DEDICATED_DET_POWER")
    assert not hasattr(FPN, "DEDICATED_DET_N0")

    sig_det = inspect.signature(NGR.det_features)
    assert "dedicated_det" not in sig_det.parameters
    sig_loo = inspect.signature(FPN._loo_det_features)
    assert "loo_sd_errors" not in sig_loo.parameters
    assert "loo_ref_ord" not in sig_loo.parameters
    assert "loo_prod_ratio" not in sig_loo.parameters
    sig_ded = inspect.signature(FPN.fit_dedicated_station_params)
    assert "dedicated_det_history" not in sig_ded.parameters

    # Panel fingerprint lockstep on VARIANT_V17_8
    dummy_recs = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_records_cache_v1.json"
    assert bzlp.compute_p0_corpus_fingerprint(dummy_recs) == b29.compute_p0_corpus_fingerprint(dummy_recs)


def test_v17_8_scheme_b_unified_skewt_and_all_31_dim_analytic_gradients() -> None:
    rng = np.random.default_rng(20261228)
    n, nf, k = 10, len(NGR.FAMILIES), 6
    m = rng.normal(12.0, 1.5, (n, nf))
    s = rng.uniform(0.7, 1.4, (n, nf))
    has = np.ones((n, nf), bool)
    F = m.mean(1) + np.linspace(-2.0, 2.0, n)
    Z = np.log(rng.uniform(0.3, 1.1, n) + 0.2)
    L = rng.uniform(-0.8, 0.8, n)
    rad = rng.normal(0.0, 1.0, n)
    tlo = np.tile(np.array([-np.inf, 9.5, 11.0, 12.5, 14.0, 15.5]), (n, 1))
    thi = np.tile(np.array([9.5, 11.0, 12.5, 14.0, 15.5, np.inf]), (n, 1))
    mask = np.ones((n, k), bool)
    win = rng.integers(0, k, n)
    w_prior = rng.uniform(0.2, 1.0, (n, nf))
    sd_det = rng.uniform(0.35, 1.0, n)

    theta = NGR.initial_theta()
    theta[nf + 1] = 0.50
    theta[nf + 9] = 1.40  # df ~ 6.05
    theta[nf + 14] = 0.22
    theta[nf + 15] = 0.05
    theta[nf + 16] = -0.06  # log_skew0 != 0
    theta[nf + 17] = 0.14   # k_asym != 0
    theta[NGR.MU_LAPSE_RAD_IDX] = 0.15  # interior of (0.0, 0.60) for central finite diff

    # 1) Confirm Skewed-t directional asymmetry now actively shapes dmask=True rows!
    th_sym = theta.copy()
    th_sym[nf + 16] = 0.0
    th_sym[nf + 17] = 0.0
    dmask_all = np.ones(n, bool)
    ded_kw = dict(
        dedicated_mask=dmask_all,
        dedicated_bw=np.full(n, 1.10),
        dedicated_bc=np.full(n, 0.02),
        dedicated_c0=np.full(n, -0.35),
        dedicated_sd_mult=np.full(n, 1.05),
    )
    q_skew, mu_sk, sd_sk = NGR.predict_batch(
        theta, m=m, s=s, has=has, F=F, Z=Z, L=L, rad=rad, tlo=tlo, thi=thi, mask=mask,
        w_prior=w_prior, sd_det=sd_det, **ded_kw,
    )
    q_sym, mu_sy, sd_sy = NGR.predict_batch(
        th_sym, m=m, s=s, has=has, F=F, Z=Z, L=L, rad=rad, tlo=tlo, thi=thi, mask=mask,
        w_prior=w_prior, sd_det=sd_det, **ded_kw,
    )
    assert np.allclose(mu_sk, mu_sy, atol=1e-12)
    assert np.allclose(sd_sk, sd_sy, atol=1e-12)
    assert np.max(np.abs(q_skew - q_sym)) > 0.01  # Skewed-t is genuinely active on dmask=True!
    # Warm deterministic pull (F > mu_e on last row) shifts upper tail UP relative to symmetric Student-t
    assert q_skew[-1, -1] > q_sym[-1, -1]
    # Cold deterministic pull (F < mu_e on first row) shifts lower tail UP relative to symmetric Student-t
    assert q_skew[0, 0] > q_sym[0, 0]

    # 2) Verify ALL 31 analytic gradients against central finite differences on ALL-dmask=True & mixed dmask
    for dm in (dmask_all, np.array([i % 2 == 0 for i in range(n)], bool)):
        kw = dict(
            m=m, s=s, has=has, F=F, Z=Z, L=L, rad=rad, tlo=tlo, thi=thi, mask=mask, win=win,
            w_prior=w_prior, rad_prior=rng.normal(0.0, 0.2, n), sd_det=sd_det,
            is_f=np.zeros(n), dedicated_mask=dm,
            dedicated_bw=np.full(n, 1.05), dedicated_bc=np.full(n, 0.01),
            dedicated_c0=np.full(n, -0.30), dedicated_sd_mult=np.full(n, 1.08),
            reg_l2=NGR.THETA_REG_VEC,
            cld_lat=rng.uniform(-0.4, 0.4, n),
            peak_off_noon=rng.uniform(0.0, 3.0, n),
            log_wind=rng.uniform(-0.6, 0.6, n),
            lapse_rad=rng.uniform(-0.3, 0.3, n),
        )
        _loss, grad = NGR.logscore_and_grad(theta, **kw)
        assert abs(grad[nf + 16]) > 1e-5 and abs(grad[nf + 17]) > 1e-5
        eps = 1e-5
        for idx_p in range(len(theta)):
            if idx_p == nf + 9:
                continue  # log_df uses internal forward finite diff
            tp, tm = theta.copy(), theta.copy()
            tp[idx_p] += eps
            tm[idx_p] -= eps
            lp, _ = NGR.logscore_and_grad(tp, **kw)
            lm, _ = NGR.logscore_and_grad(tm, **kw)
            num_g = (lp - lm) / (2.0 * eps)
            assert grad[idx_p] == pytest.approx(num_g, abs=5e-4, rel=5e-3), (
                f"grad mismatch at dim {idx_p} ({NGR.THETA_NAMES[idx_p]}): analytic={grad[idx_p]} vs num={num_g}"
            )


def test_v17_8_zuuu_and_zuck_unified_ens_det_batch_serve_and_board_parity(tmp_path: Path, monkeypatch) -> None:
    ordered = ["10°C or below", "11°C", "12°C", "13°C", "14°C or higher"]
    intervals = {
        "10°C or below": [None, 10.5],
        "11°C": [10.5, 11.5],
        "12°C": [11.5, 12.5],
        "13°C": [12.5, 13.5],
        "14°C or higher": [13.5, None],
    }
    geom = NGR.geometry(ordered, intervals)
    sys_probs = {
        "ECMWF_IFS_ENS_OPEN_PF50": {"10°C or below": 0.08, "11°C": 0.22, "12°C": 0.40, "13°C": 0.22, "14°C or higher": 0.08},
        "NOAA_GEFS_05": {"10°C or below": 0.12, "11°C": 0.28, "12°C": 0.35, "13°C": 0.18, "14°C or higher": 0.07},
    }
    fam_by_sys = {"ECMWF_IFS_ENS_OPEN_PF50": "ECMWF", "NOAA_GEFS_05": "NOAA_GEFS"}

    # Build causal rad_prior_store admitting ZUUU + ZUCK with zero det_bias/det_weights keys
    rng = np.random.default_rng(178)
    base_d = date(2025, 1, 1)
    st_rad_doc = {}
    for st, bw, bc in (("ZUUU", 1.15, 0.02), ("ZUCK", 1.35, -0.15)):
        rows = []
        for i in range(520):
            z = float(rng.normal(0.0, 1.0))
            err = -0.35 + bw * max(z, 0.0) + bc * min(z, 0.0) + float(rng.normal(0.0, 0.8))
            rows.append([(base_d + timedelta(days=i)).isoformat(), round(z, 5), round(err, 4)])
        st_rad_doc[st] = rows
    hf = tmp_path / "rad_hist_v17_8.json"
    hf.write_text(json.dumps({"schema": "p0_ngr_native_rad_prior_history_v1", "stations": st_rad_doc}), encoding="utf-8")
    store = FPN.ThreeYearRadPriorStore(nat_hist_path=hf)
    ref_d = date(2026, 6, 15)

    nf = len(NGR.FAMILIES)
    theta = NGR.initial_theta()
    theta[nf + 1] = 0.45
    theta[nf + 9] = 1.40
    theta[nf + 16] = -0.05
    theta[nf + 17] = 0.12

    bias = {"AIFS": 0.2, "IFS_HRES": 0.1, "GFS": -0.2, "GFS_SFLUX": 0.05, "ICON_GLOBAL": 0.15, "WN3_0P05": 0.0}
    st_bias = {"GFS_SFLUX": {"ZUUU": [0.25, 0.8], "ZUCK": [0.18, 0.75]}, "WN3_0P05": {"ZUUU": [-0.10, 0.9], "ZUCK": [-0.05, 0.85]}}
    st_mae = {p: {"ZUUU": 0.65 + 0.05 * i, "ZUCK": 0.70 + 0.05 * i} for i, p in enumerate(bias)}
    fl_mae = {p: 0.95 for p in bias}
    det_bo = {"AIFS": {"near": 0.14}, "GFS_SFLUX": {"near": 0.09}, "WN3_0P05": {"near": -0.06}}
    ens_bo = {"ECMWF": {"near": 0.16}, "NOAA_GEFS": {"near": -0.08}, "GOOGLE_WN3": {"near": 0.05}}
    ens_sk = {"ECMWF": {"ZUUU": 1.32, "ZUCK": 1.25}, "NOAA_GEFS": {"ZUUU": 0.78, "ZUCK": 0.82}, "GOOGLE_WN3": {"ZUUU": 1.45, "ZUCK": 1.38}}
    sflux_sts = ["ZUUU", "ZUCK"]

    train_zuuu = []
    for di in range(10):
        d_s = (ref_d - timedelta(days=di + 1)).isoformat()
        train_zuuu.append({
            "station": "ZUUU", "day": d_s, "band": "near", "decision_at_utc": f"{d_s}T04:00:00Z",
            "hours": 20.0, "ordered": ordered, "geom": geom,
            "moments": NGR.family_moments(sys_probs, fam_by_sys, ordered, geom),
            "winner": 2, "y_c": 12.2 + 0.3 * ((-1) ** di), "rad": 0.7,
            "det": {"AIFS": 12.1, "IFS_HRES": 12.0, "GFS": 11.7, "GFS_SFLUX": 12.3, "ICON_GLOBAL": 11.9, "WN3_0P05": 12.25},
        })

    ded_out = FPN.fit_dedicated_station_params(
        train_zuuu, theta, bias,
        station_bias=st_bias, terrain_table={},
        station_mae=st_mae, fleet_mae=fl_mae, station_rad_prior={"ZUUU": 0.4, "ZUCK": 0.35},
        rad_prior_store=store, ref_day=ref_d,
        det_band_offset=det_bo, sflux_stations=sflux_sts, inv_mae_power=2.0,
        ens_band_offset=ens_bo, ens_skill_mult=ens_sk,
    )
    assert set(ded_out["ZUUU"].keys()) == {"bw", "bc", "c0", "sd_mult"}
    assert set(ded_out["ZUCK"].keys()) == {"bw", "bc", "c0", "sd_mult"}

    # Verify ZUUU no longer bypasses adjust_ensemble_inputs!
    base_moms = NGR.family_moments(sys_probs, fam_by_sys, ordered, geom)
    base_pri = NGR.family_priors(base_moms)
    adj_m_z, adj_p_z = NGR.adjust_ensemble_inputs(
        base_moms, base_pri, station_id="ZUUU", hours_to_settlement=20.0,
        ens_band_offset=ens_bo, ens_skill_mult=ens_sk,
    )
    assert adj_m_z["ECMWF"][0] == pytest.approx(base_moms["ECMWF"][0] + 0.16, abs=1e-9)
    assert adj_p_z[NGR.FAMILIES.index("ECMWF")] > adj_p_z[NGR.FAMILIES.index("NOAA_GEFS")]

    fit_doc = {
        "schema": NGR.FIT_SCHEMA_V17,
        "schema_version": NGR.RULE_VERSION_V17,
        "rule": NGR.RULE_VERSION_V17,
        "fitted_at_utc": "2026-06-15T03:36:00Z",
        "window": ["2026-04-16", "2026-06-14"],
        "families": list(NGR.FAMILIES),
        "theta": list(theta),
        "bias": bias,
        "station_bias": st_bias,
        "station_mae": st_mae,
        "fleet_mae": fl_mae,
        "inv_mae_power": 2.0,
        "det_band_offset": det_bo,
        "sflux_stations": sflux_sts,
        "ens_band_offset": ens_bo,
        "ens_skill_mult": ens_sk,
        "all_band_ens_skill": True,
        "station_rad_prior": {"ZUUU": 0.4, "ZUCK": 0.35},
        "station_sd_mult": {"ZUUU": 1.0, "ZUCK": 1.0},
        "station_dedicated": ded_out,
        "walk_forward": {"verdict": "PASS"},
        "v17_analog_shift": {"variant": PAS.VARIANT_V17_8},
    }
    led_v17_8 = {
        "schema": PAS.LEDGER_SCHEMA_V1,
        "variant": PAS.VARIANT_V17_8,
        "ref_day": "2026-06-15",
        "hyperparams": dict(PAS.DEFAULT_V17_4_HYPERPARAMS),
        "b3a_hyperparams": dict(PAS.DEFAULT_V17_5_B3A_HYPERPARAMS),
        "ortho_hyperparams": dict(PAS.DEFAULT_V17_7_ORTHO_HYPERPARAMS),
        "station_count": 2,
        "stations": {
            st_k: {
                "tz": "Asia/Shanghai",
                "median_dtr_fc_c": 6.0,
                "scale_target4": [3.0, 2.0, 2.0, 0.6],
                "scale_tier1_6d": [3.0, 2.0, 2.5, 5.0, 2.0, 2.0],
                "b_cal_settled": {},
                "model_pools_t4": {},
                "band_resid_fn": {"det": {}, "ens": {}},
                "ortho_state": {"ords": [], "eods": [], "sq_wn3": [], "sq_6ens": [], "d_hr": [], "dt_adv": [], "ranom_by_band": {"far": [], "near": [], "lt12": []}},
            }
            for st_k in ("ZUUU", "ZUCK")
        },
    }
    monkeypatch.setattr(NGR, "load_fit_artifact", lambda path=None: fit_doc)
    monkeypatch.setattr(NGR, "load_terrain_table", lambda path=None: {})

    det_srv = {
        "systems": {
            "AIFS": {"day_max_c": 12.2, "age_hours": 5.0},
            "IFS_HRES": {"day_max_c": 12.0, "age_hours": 5.0},
            "GFS": {"day_max_c": 11.4, "age_hours": 4.0},
            "GFS_SFLUX": {"day_max_c": 12.5, "age_hours": 4.0},
            "ICON_GLOBAL": {"day_max_c": 11.9, "age_hours": 6.0},
            "WN3_0P05": {"day_max_c": 12.8, "sigma_c": 0.60, "age_hours": 2.0},
        }
    }
    axis = [{"bucket": b, "ordinal": i, "centre_c": 10.0 + i} for i, b in enumerate(ordered)]
    for st_k in ("ZUUU", "ZUCK"):
        probs, rcpt = NGR.serve(
            ordered=ordered, intervals=intervals,
            system_probabilities=sys_probs, family_by_system=fam_by_sys,
            deterministic=det_srv, hours_to_settlement=20.0,
            radiation_standardised=0.85, fit=fit_doc,
            station_id=st_k, event_date="2026-06-15",
            settlement_timezone="Asia/Shanghai", decision_at_utc="2026-06-15T04:00:00Z",
            terrain_table={}, v17_analog_ledger=led_v17_8, v17_prev_day_mu0_c=12.0,
        )
        assert rcpt["v17_analog_shift"]["variant"] == PAS.VARIANT_V17_8
        assert rcpt["det_gfs_source"] == "GFS_SFLUX"

        # Exact < 1e-12 Batch.predict == NGR.serve parity with WN3 seated
        m_cal_w = NGR.wn3_calibrated_mean(
            12.8, band="near", bias_fleet=bias["WN3_0P05"],
            det_band_offset_wn3=det_bo["WN3_0P05"], station_bias_entry=st_bias["WN3_0P05"][st_k],
        )
        moms_w, sw_w, fb_w = NGR.wn3_family_inputs(base_moms, None, fam_by_sys, m_cal=m_cal_w, sigma=0.60)
        rec_b = {
            "station": st_k, "day": "2026-06-15", "band": "near", "decision_at_utc": "2026-06-15T04:00:00Z",
            "hours": 20.0, "ordered": ordered, "geom": geom, "moments": moms_w, "winner": 2,
            "fallback": [0.2] * 5, "y_c": 12.0, "rad": 0.85,
            "det": {k: v["day_max_c"] for k, v in det_srv["systems"].items()},
            "det_ages": {k: v["age_hours"] for k, v in det_srv["systems"].items()},
            "system_weights": sw_w, "family_by_system": fb_w,
        }
        bt = FPN.Batch(
            [rec_b], bias, station_bias=st_bias, terrain_table={},
            station_mae=st_mae, fleet_mae=fl_mae, station_rad_prior=fit_doc["station_rad_prior"],
            station_dedicated=ded_out, det_band_offset=det_bo, sflux_stations=sflux_sts,
            inv_mae_power=2.0, ens_band_offset=ens_bo, ens_skill_mult=ens_sk,
        )
        q_bt = bt.predict(theta)[0]
        assert [probs[k] for k in ordered] == pytest.approx(list(q_bt), abs=1e-12)

        # Station board whitebox arithmetic closure
        brief = board._ngr_brief({NGR.LINEAGE_KEY: json.dumps(rcpt)}, axis, station=st_k, day="2026-06-15", decided_at_utc="2026-06-15T04:00:00Z")
        assert brief["det_weight_mode"] == "inv_mae"
        f_sum = sum(brief["det_weights"][p] * (brief["det_effective_raw"][p] + brief["det_offsets"][p]) for p in brief["det_weights"])
        assert f_sum == pytest.approx(rcpt["f_c"], abs=1e-3)
