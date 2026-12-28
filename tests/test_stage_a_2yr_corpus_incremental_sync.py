from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import time
import numpy as np
import pytest

from bayes_basket_target import incremental_closed_days as icd
from bayes_basket_target import stage_a_corpus_sync as sac

ROOT = Path(__file__).resolve().parents[1]


def _make_mini_stage_a_bundle(days: list[str], rows_per_day: int = 3) -> tuple[dict, dict, dict]:
    st_list = ["KLGA", "ZUUU", "KBKF"]
    arch_list = ["G1_BASIN", "G4_NA"]
    n = len(days) * rows_per_day
    dates = np.array([d for d in days for _ in range(rows_per_day)], dtype="<U10")
    arrays: dict[str, np.ndarray] = {
        "phi_29_raw": np.ones((n, 29), dtype=np.float64) * 0.1,
        "xsc_15_raw": np.ones((n, 15), dtype=np.float64) * 0.2,
        "st_idx": np.array([i % 3 for i in range(n)], dtype=np.int32),
        "arch_idx": np.array([i % 2 for i in range(n)], dtype=np.int32),
        "is_cool": np.ones(n, dtype=bool),
        "is_int": np.array([i % 3 != 0 for i in range(n)], dtype=bool),
        "H": np.array([10 + (i % rows_per_day) for i in range(n)], dtype=np.int32),
    }
    for k in sac.ARRAY_46_KEYS:
        if k not in arrays:
            arrays[k] = np.zeros(n, dtype=(bool if k == "has_prev" else np.float64))
    arrays["t_obs_c"] = np.linspace(5.0, 15.0, n)
    arrays["c_now_c"] = np.linspace(4.5, 14.5, n)
    arrays["cfut"] = arrays["c_now_c"] + 2.0
    arrays["tdev"] = arrays["t_obs_c"] - arrays["c_now_c"]
    arrays["rmax"] = arrays["t_obs_c"]
    arrays["y_true"] = arrays["cfut"] + 0.3
    arrays["eff_h_float"] = arrays["H"].astype(np.float64) + 0.4

    sidecars = {
        k: (
            np.array([st_list[int(si)] for si in arrays["st_idx"]], dtype="<U8")
            if k == "station_codes"
            else np.zeros(n, dtype=np.float64)
        )
        for k in sac.SIDECAR_KEYS
    }
    corp = {
        "schema": sac.CORPUS_SCHEMA,
        "built_utc": "2026-12-27T00:00:00Z",
        "min_day": min(days),
        "max_day": max(days),
        "N": n,
        "n_days": len(days),
        "retention_days": 5,
        "st_list": st_list,
        "arch_list": arch_list,
        "c_now_c_patched_interpolated": True,
        "arrays": arrays,
        "dates": dates,
        "sidecars": sidecars,
    }
    ef_doc = {
        "schema": "stage_a_2yr_v36_ef_rolling_v1",
        "min_day": min(days),
        "max_day": max(days),
        "N": n,
        "feat_v36_ef": {
            "phi_29": np.ones((n, 29), dtype=np.float64) * 0.05,
            "xsc_15": np.ones((n, 15), dtype=np.float64) * 0.1,
            "tau_24h": np.full(n, 0.5, dtype=np.float64),
            "rem_24": np.full(n, 0.5, dtype=np.float64),
            "breakup_feasibility": np.full(n, 0.8, dtype=np.float64),
            "ri_b_wmo": np.full(n, 0.1, dtype=np.float64),
        },
        "aux_2yr_d": {
            "sin_el": np.full(n, 0.5, dtype=np.float64),
            "r_half": np.full(n, 0.9, dtype=np.float64),
            "g_rh4": np.full(n, 0.3, dtype=np.float64),
            "sw_sc": np.ones(n, dtype=np.float64),
            "blh_pk_m": np.full(n, 900.0, dtype=np.float64),
            "has_blh_pk": np.ones(n, dtype=bool),
        },
    }
    kf_doc = {
        "d_hat": np.zeros(n, dtype=np.float64),
        "b_hat": np.zeros(n, dtype=np.float64),
        "nis": np.ones(n, dtype=np.float64),
        "v_hat": np.ones(n, dtype=np.float64),
        "n_updates": n,
    }
    return corp, ef_doc, kf_doc


def test_fast_path_noop_when_manifest_up_to_date(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    days = ["2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"]
    corp, ef_doc, kf_doc = _make_mini_stage_a_bundle(days)
    cp = tmp_path / "corp.pkl"
    ep = tmp_path / "ef.pkl"
    kp = tmp_path / "kf.pkl"
    mp = tmp_path / "manifest.json"
    sac._atomic_write_pickle(cp, corp)
    sac._atomic_write_pickle(ep, ef_doc)
    sac._atomic_write_pickle(kp, kf_doc)
    sac._atomic_write_json(
        mp,
        {
            "schema": sac.MANIFEST_SCHEMA,
            "min_day": "2026-12-23",
            "max_day": "2026-12-27",
            "n_rows": corp["N"],
            "n_days": 5,
            "retention_days": 5,
        },
    )

    monkeypatch.setattr(icd, "compute_p0_corpus_fingerprint", lambda: "fp_test")
    monkeypatch.setattr(
        icd,
        "discover_closed_formal_truths",
        lambda **kw: (["2026-12-26", "2026-12-27"], {}, {"KLGA": "America/New_York"}),
    )

    t0 = time.perf_counter()
    res = sac.sync_stage_a_2yr_corpus(
        corpus_pkl=cp,
        v36_ef_pkl=ep,
        kf_pkl=kp,
        manifest_json=mp,
        retention_days=5,
    )
    dt_s = time.perf_counter() - t0
    assert res["ok"] is True and res["skipped"] is True
    assert res["reason"] == "already_up_to_date"
    assert dt_s < 0.25


def test_incremental_append_and_rolling_retention_pruning_lockstep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    days0 = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25"]
    corp, ef_doc, kf_doc = _make_mini_stage_a_bundle(days0, rows_per_day=2)
    cp = tmp_path / "corp.pkl"
    ep = tmp_path / "ef.pkl"
    kp = tmp_path / "kf.pkl"
    mp = tmp_path / "manifest.json"
    sac._atomic_write_pickle(cp, corp)
    sac._atomic_write_pickle(ep, ef_doc)
    sac._atomic_write_pickle(kp, kf_doc)

    # New closed day `2026-12-26` (maps `KDEN -> KBKF` slot 2 while recording `KDEN` in `station_codes`)
    fake_state = {
        "is_integer_metar": False,
        "tau": 0.45,
        "tau_24h": 0.50,
        "g_m4_sat": 0.1,
        "post_pk_adv_true": 0.2,
        "peak_hour_local": 15.0,
        "cool_day_c": 0.3,
        "hrs_since_day_peak": 0.2,
        "solar_elev_deg": 28.0,
        "solar_noon_elev_deg": 32.0,
        "local_hour_for_tail": 13.4,
        "c_fut_max_c": 11.5,
        "t_obs_c": 9.8,
        "eff_local_hour": 13.4,
        "t_dev_c": 0.6,
        "yday_err_c": -0.4,
        "shape_spread_c": 0.7,
        "sw_day_scale": 0.9,
        "crit_trans": 0.0,
        "snow_melt_pin": 0.0,
        "phi_29": [0.05] * 29,
        "phi_29_v34": [0.04 if j not in (1, 2, 10, 14, 15, 17, 21, 23, 25, 26) else 0.0 for j in range(29)],
        "x_scale_v12": [0.1, 0.2, 0.0, -0.1, 0.15, 0.0, 0.0],
        "x_scale_v12_v34": [0.1, 0.1, 0.0, -0.1, 0.15, 0.0, 0.0],
        "metar_16cat_channels": {"dP_syn_dt": -0.3, "dTd_dt": 0.2},
        "raw_slope_anom": 0.1,
        "ua_adv_raw": 0.25,
        "wspd_obs_ms": 3.5,
        "wspd_anom_ms": 0.8,
        "rh_obs_pct": 62.0,
        "lo_6h": 0.2,
        "dt_1h_c": 0.7,
        "upwind_kt_40km_gsol": 0.4,
        "fast4_nwp_phi": 0.12,
        "r_rem_solar": 0.55,
        "gfs_blh_pk_m": 1100.0,
        "intraday_obs_series": [
            {"eff_h": 12.4, "t_obs_c": 9.1, "c_now_c": 8.6, "obs_ts": "2026-12-26T19:24:00Z"},
            {"eff_h": 13.4, "t_obs_c": 9.8, "c_now_c": 9.2, "obs_ts": "2026-12-26T20:24:00Z"},
        ],
    }
    new_rows = [
        {
            "st": "KDEN",
            "day": "2026-12-26",
            "H": 13,
            "cutoff_ts": None,
            "is_int": False,
            "rm": 9.8,
            "hard_bound_c": 9.8,
            "yday_err": -0.4,
            "yt": 12.2,
            "state": fake_state,
        }
    ]
    monkeypatch.setattr(icd, "compute_p0_corpus_fingerprint", lambda: "fp_test2")
    monkeypatch.setattr(
        icd,
        "discover_closed_formal_truths",
        lambda **kw: (["2026-12-26"], {("KDEN", "2026-12-26"): 12.2}, {"KDEN": "America/Denver"}),
    )
    monkeypatch.setattr(icd, "sync_incremental_closed_day_rows", lambda **kw: {"rows": new_rows})
    monkeypatch.setattr(icd, "_load_strict_d1_upper_air", lambda *a, **kw: ({}, {}))

    res = sac.sync_stage_a_2yr_corpus(
        corpus_pkl=cp,
        v36_ef_pkl=ep,
        kf_pkl=kp,
        manifest_json=mp,
        retention_days=5,
    )
    assert res["ok"] is True and res["skipped"] is False
    # Retention=5 from max_day=2026-12-26 prunes `2026-12-21` -> keeps `2026-12-22..2026-12-26`!
    assert res["min_day"] == "2026-12-22"
    assert res["max_day"] == "2026-12-26"
    assert res["new_days_appended"] == ["2026-12-26"]
    assert res["n_rows"] == 4 * 2 + 1  # 4 kept old days * 2 + 1 new KDEN row = 9

    # Mandatory `physics_train_cutoff` firewall check!
    sl = sac.load_stage_a_2yr_for_training(
        physics_train_cutoff="2026-12-24",
        window_days=3,
        corpus_pkl=cp,
        v36_ef_pkl=ep,
        kf_pkl=kp,
    )
    assert sl["corpus"]["min_day"] == "2026-12-22"
    assert sl["corpus"]["max_day"] == "2026-12-24"
    assert sl["corpus"]["N"] == 6
    assert all(str(d) <= "2026-12-24" for d in sl["corpus"]["dates"])
    for arr_v in sl["corpus"]["arrays"].values():
        assert arr_v.shape[0] == 6
    for sc_v in sl["corpus"]["sidecars"].values():
        assert sc_v.shape[0] == 6
    for ef_v in sl["feat_v36_ef"].values():
        assert ef_v.shape[0] == 6
    for k_nm in sac.KF_VECTOR_KEYS:
        assert sl["kf_full"][k_nm].shape[0] == 6

    with pytest.raises(ValueError):
        sac.load_stage_a_2yr_for_training(physics_train_cutoff="", corpus_pkl=cp, v36_ef_pkl=ep, kf_pkl=kp)


def test_hosted_sweeps_registered_writer_independent_domain_none() -> None:
    spec = importlib.util.spec_from_file_location(
        "_daemon_check_stage_ab_sweeps",
        ROOT / "scripts" / "weather_basket_yes_daemon.py",
    )
    daemon = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(daemon)

    hosted = {name: (script, interval, timeout) for name, script, interval, timeout in daemon.HOSTED_SWEEPS}
    for sw_name, expected_script in (
        ("fit_stage_b", "scripts/fit_stage_b_sweep.sh"),
        ("sync_stage_a_2yr_corpus", "scripts/sync_stage_a_2yr_corpus_sweep.sh"),
    ):
        assert sw_name in hosted
        assert hosted[sw_name][0] == expected_script
        assert hosted[sw_name][1] == 86400.0
        assert daemon.hosted_sweep_write_domain(sw_name) == "none"
        assert sw_name in daemon.WRITER_INDEPENDENT_SWEEPS
        script_p = ROOT / expected_script
        assert script_p.is_file() and os.access(script_p, os.X_OK)
