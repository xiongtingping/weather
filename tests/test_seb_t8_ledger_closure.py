"""Unit tests for exact, zero-hardcoding Stage-A 6-channel (T8) mu_lock decomposition."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import seb_t8_ledger as t8_ledger
from bayes_basket_target import mos_bayes_runtime as mbr

ROOT = Path(__file__).resolve().parents[1]
PROD_CFG_PATH = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"


def _sample_infer_kwargs(
    artifact: dict,
    *,
    station_id: str,
    event_date: str,
    evidence_mode: str,
) -> dict:
    buckets = ["10°C", "11°C", "12°C", "13°C", "14°C", "15°C", "16°C"]
    intervals = {
        "10°C": (9.5, 10.5),
        "11°C": (10.5, 11.5),
        "12°C": (11.5, 12.5),
        "13°C": (12.5, 13.5),
        "14°C": (13.5, 14.5),
        "15°C": (14.5, 15.5),
        "16°C": (15.5, 16.5),
    }
    prior = [0.03, 0.08, 0.16, 0.25, 0.24, 0.16, 0.08]
    phi = [0.0] * 29
    phi[0] = -0.35 if evidence_mode == "FULL_SAT" else 0.0
    phi[5] = 0.22
    phi[7] = 0.18
    phi[11] = 0.12
    phi[12] = 0.08
    phi[13] = -0.25
    phi[16] = 0.30
    phi[18] = 0.40
    phi[19] = 0.25
    phi[20] = 0.35
    phi[24] = 0.15
    phi[27] = 0.10
    return {
        "artifact": artifact,
        "station_id": station_id,
        "event_date": event_date,
        "evidence_mode": evidence_mode,
        "ordered_buckets": buckets,
        "bucket_intervals_c": intervals,
        "prior_p0": prior,
        "p0_mu_c": 13.4,
        "excluded_indices": [0],
        "tau": 0.38,
        "tau_orig": 0.38,
        "post_cut": 0.0,
        "t_dev_c": 0.45,
        "t_dev_01_c": 0.42,
        "rmax_c": 11.2,
        "c_fut_max_c": 13.6,
        "yday_err_c": -0.75,
        "shape_spread_c": 0.55,
        "crit_trans": 0.15,
        "cool_from_peak_c": 0.35,
        "hours_since_peak": 0.5,
        "is_integer_metar": True,
        "phi_mean": phi,
        "x_scale_ua": [0.2, 0.15, 0.0, -0.1, 0.05, 0.0, 0.0],
        "local_hour": 12.5,
        "hours_to_peak": 2.0,
        "m4_convergence_gate": 0.30,
        "ua_adv_raw": -0.85,
        "wspd_obs_ms": 5.5,
        "wspd_anom_ms": 2.8,
        "dp_syn_dt": 0.62,
        "dtd_dt": 0.90,
        "dt_airmass_24h_c": -2.4,
        "kalman_b_hat": 0.14,
        "kalman_v_hat": 1.12,
        "kalman_nis": 1.05,
        "kalman_n_obs": 4,
    }


def test_exact_mu_lock_closure_all_48_stations_both_modes() -> None:
    cfg = mbr.load_config(PROD_CFG_PATH)
    art_path = ROOT / str(cfg["seb_artifact_path"])
    art = json.loads(art_path.read_text(encoding="utf-8"))
    stations = sorted({
        k.split(":")[0]
        for k in (art["modes"]["FULL_SAT"]["physics_by_station_season"] or {}).keys()
        if ":" in k
    })
    assert len(stations) >= 48

    max_err = 0.0
    max_sub_err = 0.0
    for ev_date in ("2026-10-15", "2026-12-26"):
        for mode in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
            for t_dev_test in (0.45, -1.65):
                for stn in stations:
                    kw = _sample_infer_kwargs(art, station_id=stn, event_date=ev_date, evidence_mode=mode)
                    kw["t_dev_c"] = t_dev_test
                    kw["t_dev_01_c"] = t_dev_test
                    res = seb_p1.infer(**kw)
                    dec = t8_ledger.decompose_exact_mu_lock(artifact=art, infer_kwargs=kw, infer_res=res)
                    assert dec["closure_err_c"] < 1e-6, f"{stn} {ev_date} {mode} td={t_dev_test}: err={dec['closure_err_c']}"
                    max_err = max(max_err, dec["closure_err_c"])
                    reconstructed = float(kw["c_fut_max_c"]) + sum(dec["t8_channels"].values())
                    assert abs(reconstructed - float(res["mu_fut_c"])) < 5e-5
                    for ch_key, ch_val in dec["t8_channels"].items():
                        sub_sum = sum(float(x["val"]) for x in dec["t8_subitems"][ch_key])
                        # Subitems omit tiny terms < 0.0005°C, so tolerance matches display floor * max slots
                        max_sub_err = max(max_sub_err, abs(sub_sum - ch_val))
    assert max_err < 1e-6
    assert max_sub_err < 0.004


def test_dynamic_channel_catalog_tracks_artifact_metadata_without_hardcoding() -> None:
    cfg = mbr.load_config(PROD_CFG_PATH)
    art = json.loads((ROOT / str(cfg["seb_artifact_path"])).read_text(encoding="utf-8"))

    flags_live = t8_ledger.resolve_t8_active_flags(art)
    assert flags_live["dp_syn_active"] is True
    assert flags_live["wspd_anom_active"] is True
    assert flags_live["dtd_rise_active"] is True
    cat_live = t8_ledger.resolve_t8_channel_catalog(art)
    assert cat_live[25][0] == "adv_press_c"
    assert cat_live[15][0] == "adv_press_c"
    assert cat_live[23][0] == "le_wet_c"
    assert cat_live[21][0] == "adv_press_c"
    assert cat_live[10][0] == "sw_rad_c"
    assert cat_live[14][0] == "nowcast_trend_c"

    # Mutate metadata dynamically to legacy -> flags must flip automatically without code changes
    art_legacy = copy.deepcopy(art)
    art_legacy["stage_a_ortho_v36_4"]["dp_syn_mode"] = "legacy"
    art_legacy["stage_a_ortho_v36_4"]["wspd_anom_mode"] = "legacy"
    art_legacy["stage_a_ortho_v36_4"]["dtd_rise_mode"] = "legacy"
    flags_legacy = t8_ledger.resolve_t8_active_flags(art_legacy)
    assert flags_legacy["dp_syn_active"] is False
    assert flags_legacy["wspd_anom_active"] is False
    assert flags_legacy["dtd_rise_active"] is False
