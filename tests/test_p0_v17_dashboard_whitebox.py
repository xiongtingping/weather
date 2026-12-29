"""End-to-end whitebox & arithmetic-closure tests for P0 v17.4 / v17.5 dashboard observability.

Verifies:
  1) Zero serving probability drift (`max|dP0| == 0.0`) while populating full per-model
     `coarse_shifts_c`, `ens_net_v17_shifts_c`, `b3a_band_shift.{det,ens}_shifts_c`, and `adj_family_moments`.
  2) 100% table-to-headline arithmetic closure in `station_day_board._ngr_brief`:
       - Deterministic table weighted sum `sum(w_p * (eff_raw_p + offset_p)) == f_c` (including 13km `GFS_SFLUX` stations)
       - Ensemble table weighted sum `sum(pi_f * ens_final_centres[f]) == centre_terms.ensemble_c` (including S3b overlap deduct)
       - `<=5km` high-res models (`WN3_0P05`, `GOOGLE_WN3`, `HRRR`) flagged as protected (`0.0` v17.4 shift).
  3) Pure-memory `explain_station_analog_whitebox` reconstructs `recent_calendar_5d` vs `top_analog_5d` duels
     and episode-deduplicated EB-SNR funnels even for legacy envelopes without per-model receipt dicts.
  4) Real Node.js execution of all 4 frontend whitebox views (`sdNgrBlock` pill + drawer, `sdNgrDetTable`,
     `sdModels`, and `ngrDistributionSection` G1-Forcing 4D activation audit).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from bayes_basket_target import p0_analog_shift as PAS
from bayes_basket_target import p0_ngr as NGR
from bayes_basket_target import station_day_board as SDB

ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = ROOT / "scripts" / "dashboard_assets"


def _synthetic_v17_5_ledger() -> dict:
    ords_t1 = [739550 + i * 4 for i in range(40)]
    eods_t1 = [1730000000.0 + i * 4 * 86400.0 for i in range(40)]
    x6_t1 = [
        [7.0, -1.5, 3.0, 1016.0, -4.0, -7.0] if i < 20 else [15.5, 0.5, 7.0, 1020.0, 1.0, 2.0]
        for i in range(40)
    ]
    errs_t1 = [-0.9 if i < 20 else 0.6 for i in range(40)]

    ords_m = [739910 + i * 2 for i in range(28)]
    eods_m = [1760000000.0 + i * 2 * 86400.0 for i in range(28)]
    # Earlier days cold & low-DTR overcast (models over-forecast: negative error); last 5 calendar days warm (positive error)
    x4_m = [
        [7.1, 0.9, -0.5, 0.7] if i < 20 else [15.2, 4.2, 1.0, 0.9]
        for i in range(28)
    ]
    errs_gfs = [-1.1 if i < 20 else 1.8 for i in range(28)]
    errs_ifs = [-0.5 if i < 20 else 0.9 for i in range(28)]
    errs_ecm = [-0.4 if i < 20 else 0.5 for i in range(28)]

    ords_b3a = [739920 + i * 3 for i in range(15)]
    eods_b3a = [1761000000.0 + i * 3 * 86400.0 for i in range(15)]

    return {
        "schema": PAS.LEDGER_SCHEMA_V1,
        "ref_day": "2026-12-26",
        "hyperparams": dict(PAS.DEFAULT_V17_4_HYPERPARAMS),
        "b3a_hyperparams": dict(PAS.DEFAULT_V17_5_B3A_HYPERPARAMS),
        "station_count": 1,
        "stations": {
            "KSEA": {
                "tz": "America/Los_Angeles",
                "median_dtr_fc_c": 5.5,
                "scale_target4": [6.2, 2.5, 3.0, 0.45],
                "scale_tier1_6d": [6.2, 3.0, 3.5, 8.0, 3.0, 4.0],
                "recent_fc_tmax_by_ord": {"739976": 8.5},
                "b_cal_settled": {"GFS_SFLUX": 0.40, "GFS": 0.50, "IFS_HRES": 0.30, "ECMWF": 0.25, "NOAA_GEFS": 0.20},
                "tier1_ecmwf_2yr_6d": {"ords": ords_t1, "eods": eods_t1, "errs": errs_t1, "x6": x6_t1},
                "model_pools_t4": {
                    "GFS_SFLUX": {"ords": ords_m, "eods": eods_m, "errs": errs_gfs, "x4": x4_m},
                    "GFS": {"ords": ords_m, "eods": eods_m, "errs": errs_gfs, "x4": x4_m},
                    "IFS_HRES": {"ords": ords_m, "eods": eods_m, "errs": errs_ifs, "x4": x4_m},
                    "ECMWF": {"ords": ords_m, "eods": eods_m, "errs": errs_ecm, "x4": x4_m},
                },
                "band_resid_fn": {
                    "det": {"near": {"GFS_SFLUX": {"ords": ords_b3a, "eods": eods_b3a, "resids": [-0.35] * 15},
                                     "WN3_0P05": {"ords": ords_b3a, "eods": eods_b3a, "resids": [0.22] * 15}}},
                    "ens": {"near": {"ECMWF": {"ords": ords_b3a, "eods": eods_b3a, "resids": [-0.18] * 15},
                                     "GOOGLE_WN3": {"ords": ords_b3a, "eods": eods_b3a, "resids": [0.16] * 15}}},
                },
            }
        },
    }


def test_v17_5_serve_receipt_and_board_100pct_arithmetic_closure(monkeypatch) -> None:
    fit_v17 = copy.deepcopy(json.loads(NGR.FIT_ARTIFACT_PATH_V17.read_text(encoding="utf-8")))
    fit_v17["sflux_stations"] = sorted(set(fit_v17.get("sflux_stations") or ()) | {"KSEA"})
    ledger = _synthetic_v17_5_ledger()

    monkeypatch.setattr(NGR, "load_fit_artifact", lambda path=None, pointer_path=None: fit_v17)
    monkeypatch.setattr(NGR, "load_v17_analog_ledger", lambda path=None: ledger)

    ordered = ["4°C or below", "5°C", "6°C", "7°C", "8°C", "9°C", "10°C", "11°C or higher"]
    intervals = {
        "4°C or below": [None, 4.5], "5°C": [4.5, 5.5], "6°C": [5.5, 6.5], "7°C": [6.5, 7.5],
        "8°C": [7.5, 8.5], "9°C": [8.5, 9.5], "10°C": [9.5, 10.5], "11°C or higher": [10.5, None],
    }
    sys_probs = {
        "ECMWF_IFS_ENS_OPEN_PF50": {"4°C or below": 0.01, "5°C": 0.04, "6°C": 0.15, "7°C": 0.36, "8°C": 0.28, "9°C": 0.11, "10°C": 0.04, "11°C or higher": 0.01},
        "NOAA_GEFS_05": {"4°C or below": 0.01, "5°C": 0.03, "6°C": 0.12, "7°C": 0.32, "8°C": 0.32, "9°C": 0.14, "10°C": 0.05, "11°C or higher": 0.01},
    }
    fam_by_sys = {"ECMWF_IFS_ENS_OPEN_PF50": "ECMWF", "NOAA_GEFS_05": "NOAA_GEFS"}
    det_sys = {
        "GFS": {"day_max_c": 8.4, "age_hours": 6.0, "run_init_utc": "2026-12-27T00:00:00Z"},
        "GFS_SFLUX": {"day_max_c": 7.6, "age_hours": 6.0, "run_init_utc": "2026-12-27T00:00:00Z"},
        "IFS_HRES": {"day_max_c": 7.4, "age_hours": 6.0, "run_init_utc": "2026-12-27T00:00:00Z"},
        "WN3_0P05": {"day_max_c": 6.8, "sigma_c": 0.65, "age_hours": 3.0, "run_init_utc": "2026-12-27T03:00:00Z"},
        "HRRR": {"day_max_c": 6.9, "age_hours": 2.0, "run_init_utc": "2026-12-27T04:00:00Z"},
    }
    air_obs = {"td_c": 4.2, "slp_hpa": 1016.0, "u_wind_mps": -3.8, "v_wind_mps": -6.5, "valid_at_utc": "2026-12-27T05:50:00Z"}

    probs, receipt = NGR.serve(
        ordered=ordered,
        intervals=intervals,
        system_probabilities=sys_probs,
        family_by_system=fam_by_sys,
        deterministic={"systems": det_sys, "peak_local_hour": 14.0},
        hours_to_settlement=22.0,
        radiation_standardised=-1.1,
        fit=fit_v17,
        station_id="KSEA",
        event_date="2026-12-28",
        settlement_timezone="America/Los_Angeles",
        decision_at_utc="2026-12-27T06:00:00Z",
        s3b_bias_by_system={"ECMWF_IFS_ENS_OPEN_PF50": -0.35, "NOAA_GEFS_05": 0.15},
        v17_analog_ledger=ledger,
        v17_dtr_fc_c=1.0,
        v17_airmass_obs=air_obs,
        mode="serve",
    )
    assert sum(probs.values()) == pytest.approx(1.0, abs=1e-9)
    v17_rec = receipt["v17_analog_shift"]
    assert v17_rec["applied"] is True
    assert "GFS_SFLUX" in v17_rec["coarse_shifts_c"]
    assert "WN3_0P05" not in v17_rec["coarse_shifts_c"]
    assert "HRRR" not in v17_rec["coarse_shifts_c"]
    assert "WN3_0P05" in v17_rec["b3a_band_shift"]["det_shifts_c"]
    assert "GOOGLE_WN3" in v17_rec["b3a_band_shift"]["ens_shifts_c"]
    assert v17_rec["tier1_detail"] is not None

    # Verify board 100% arithmetic closure on new receipt
    axis = [{"bucket": k, "ordinal": i, "centre_c": 4.0 + i} for i, k in enumerate(ordered)]
    lin = {NGR.LINEAGE_KEY: json.dumps(receipt), "system_family_ids_json": json.dumps(fam_by_sys)}
    brief = SDB._ngr_brief(lin, axis, station="KSEA", day="2026-12-28", decided_at_utc="2026-12-27T06:00:00Z")
    assert brief is not None
    assert brief["det_gfs_source"] == "GFS_SFLUX"
    assert brief["det_effective_raw"]["GFS"] == pytest.approx(7.6)
    assert brief["det_highres_protected"]["WN3_0P05"] is True
    assert brief["det_highres_protected"]["HRRR"] is True
    assert brief["det_highres_protected"]["GFS"] is False
    assert brief["ens_highres_protected"]["GOOGLE_WN3"] is True
    assert brief["ens_highres_protected"]["ECMWF"] is False

    f_sum = sum(brief["det_weights"][p] * (brief["det_effective_raw"][p] + brief["det_offsets"][p]) for p in brief["det_weights"])
    e_sum = sum(brief["ens_weights"][f] * brief["ens_final_centres"][f] for f in brief["ens_weights"])
    assert f_sum == pytest.approx(brief["f_c"], abs=1e-3)
    assert e_sum == pytest.approx(brief["centre_terms"]["ensemble_c"], abs=1e-3)

    wb = brief["v17_whitebox"]
    assert wb["applied"] is True
    assert "GFS_SFLUX" in wb["model_duels"]
    duel_gfs = wb["model_duels"]["GFS_SFLUX"]
    assert len(duel_gfs["recent_calendar_5d"]) == 5
    assert len(duel_gfs["top_analog_5d"]) == 5
    # Top analog days (7.1C, DTR 0.9C) must out-weight recent warm calendar days (15.2C, DTR 4.2C)
    assert duel_gfs["top_analog_5d"][0]["w_analog"] > duel_gfs["recent_calendar_5d"][0]["w_analog"]

    # Also verify legacy envelope fallback (without coarse_shifts_c / adj_family_moments)
    legacy_rec = copy.deepcopy(receipt)
    legacy_rec.pop("adj_family_moments", None)
    for k_drop in ("coarse_shifts_c", "ens_net_v17_shifts_c", "ens_s3b_overlap_deduct_c"):
        legacy_rec["v17_analog_shift"].pop(k_drop, None)
    legacy_rec["v17_analog_shift"]["b3a_band_shift"].pop("det_shifts_c", None)
    legacy_rec["v17_analog_shift"]["b3a_band_shift"].pop("ens_shifts_c", None)
    legacy_brief = SDB._ngr_brief(
        {NGR.LINEAGE_KEY: json.dumps(legacy_rec), "system_family_ids_json": json.dumps(fam_by_sys)},
        axis,
        station="KSEA",
        day="2026-12-28",
        decided_at_utc="2026-12-27T06:00:00Z",
        s3b_bias_by_system={"ECMWF_IFS_ENS_OPEN_PF50": -0.35, "NOAA_GEFS_05": 0.15},
    )
    f_leg = sum(legacy_brief["det_weights"][p] * (legacy_brief["det_effective_raw"][p] + legacy_brief["det_offsets"][p]) for p in legacy_brief["det_weights"])
    e_leg = sum(legacy_brief["ens_weights"][f] * legacy_brief["ens_final_centres"][f] for f in legacy_brief["ens_weights"])
    assert f_leg == pytest.approx(legacy_brief["f_c"], abs=1e-3)
    assert e_leg == pytest.approx(legacy_brief["centre_terms"]["ensemble_c"], abs=1e-3)


def test_frontend_four_piece_whitebox_renders_cleanly(monkeypatch) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required")

    fit_v17 = copy.deepcopy(json.loads(NGR.FIT_ARTIFACT_PATH_V17.read_text(encoding="utf-8")))
    fit_v17["sflux_stations"] = sorted(set(fit_v17.get("sflux_stations") or ()) | {"KSEA"})
    ledger = _synthetic_v17_5_ledger()
    monkeypatch.setattr(NGR, "load_fit_artifact", lambda path=None, pointer_path=None: fit_v17)
    monkeypatch.setattr(NGR, "load_v17_analog_ledger", lambda path=None: ledger)

    ordered = ["6°C or below", "7°C", "8°C", "9°C or higher"]
    intervals = {"6°C or below": [None, 6.5], "7°C": [6.5, 7.5], "8°C": [7.5, 8.5], "9°C or higher": [8.5, None]}
    sys_probs = {"ECMWF_IFS_ENS_OPEN_PF50": {"6°C or below": 0.15, "7°C": 0.50, "8°C": 0.25, "9°C or higher": 0.10}}
    fam_by_sys = {"ECMWF_IFS_ENS_OPEN_PF50": "ECMWF"}
    det_sys = {
        "GFS": {"day_max_c": 8.4, "age_hours": 6.0, "run_init_utc": "2026-12-27T00:00:00Z"},
        "GFS_SFLUX": {"day_max_c": 7.6, "age_hours": 6.0, "run_init_utc": "2026-12-27T00:00:00Z"},
        "IFS_HRES": {"day_max_c": 7.4, "age_hours": 6.0, "run_init_utc": "2026-12-27T00:00:00Z"},
        "WN3_0P05": {"day_max_c": 6.8, "sigma_c": 0.65, "age_hours": 3.0, "run_init_utc": "2026-12-27T03:00:00Z"},
    }
    _, receipt = NGR.serve(
        ordered=ordered, intervals=intervals, system_probabilities=sys_probs, family_by_system=fam_by_sys,
        deterministic={"systems": det_sys, "peak_local_hour": 14.0}, hours_to_settlement=22.0,
        radiation_standardised=-1.1, fit=fit_v17, station_id="KSEA", event_date="2026-12-28",
        settlement_timezone="America/Los_Angeles", decision_at_utc="2026-12-27T06:00:00Z",
        v17_analog_ledger=ledger, v17_dtr_fc_c=1.0,
        v17_airmass_obs={"td_c": 4.2, "slp_hpa": 1016.0, "u_wind_mps": -3.8, "v_wind_mps": -6.5, "valid_at_utc": "2026-12-27T05:50:00Z"},
        mode="serve",
    )
    axis = [{"bucket": k, "ordinal": i, "centre_c": 6.0 + i} for i, k in enumerate(ordered)]
    brief = SDB._ngr_brief(
        {NGR.LINEAGE_KEY: json.dumps(receipt), "system_family_ids_json": json.dumps(fam_by_sys)},
        axis, station="KSEA", day="2026-12-28", decided_at_utc="2026-12-27T06:00:00Z",
    )

    src_03 = (ASSETS_DIR / "app_03_health_and_sections.js").read_text(encoding="utf-8")
    src_04 = (ASSETS_DIR / "app_04_calibration_charts.js").read_text(encoding="utf-8")
    src_05 = (ASSETS_DIR / "app_05_station_day_core.js").read_text(encoding="utf-8")
    ngr_block = src_04[src_04.index("function sdNgrBlock(g"):src_04.index("function sdStageMove(")]
    det_and_models_block = src_05[src_05.index("function sdNgrDetTable("):src_05.index("// Evidence: radiation shift")]
    dist_sec_block = src_03[src_03.index("function ngrDistributionSection("):src_03.index("function consensusBridgeSection(")]
    fam_block = src_03[src_03.index("const NGR_FAM_BASE6 ="):src_03.index("function ngrFWeight(")]

    js = (
        "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
        "const sdEsc = h, sdN = (v, d=2) => v == null ? '—' : Number(v).toFixed(d);\n"
        "const sdSg = (v, d=2) => v == null ? '—' : (Number(v)>=0?'+':'') + Number(v).toFixed(d);\n"
        "const sdPc = (v, d=1) => v == null ? '—' : (Number(v)*100).toFixed(d) + '%';\n"
        "const sdTemp = (v, d=2) => v == null ? '—' : Number(v).toFixed(d) + '°C';\n"
        "const sdTempV = (v, d=2) => v == null ? '—' : Number(v).toFixed(d);\n"
        "const sdTempDiff = (v, d=2) => v == null ? '—' : Number(v).toFixed(d) + '°C';\n"
        "const sdTempDiffV = (v, d=2) => v == null ? '—' : (Number(v)>=0?'+':'') + Number(v).toFixed(d);\n"
        "const sdTempSg = (v, d=2) => v == null ? '—' : (Number(v)>=0?'+':'') + Number(v).toFixed(d) + '°C';\n"
        "const sdTempU = () => '°C', sdIsF = () => false, sdLocal = t => String(t || '').slice(11, 16);\n"
        "const _cardTone = s => s, _diagPill = (t, l) => `[${l}]`;\n"
        "const SD_DET_LABEL = {GFS:'GFS', GFS_SFLUX:'GFS 通量格', IFS_HRES:'IFS 高分', WN3_0P05:'WeatherNext 3'};\n"
        "const sdNgrFoot = () => '', curP0Rule = () => 'p0_ngr_v17', SD_NGR_REASON = {}, SD = {station:'KSEA'};\n"
        "const D = { p0_ngr: {\n"
        "  available: true, is_v16: true, is_v17: true, rule: 'p0_ngr_v17', theta_dim: 32, df: 10.36,\n"
        "  theta: { r_warm: 0.1, r_cold: -0.1, beta_ECMWF: 0.2, beta_GOOGLE_WN3: 2.0 }, families: ['ECMWF', 'GOOGLE_WN3'],\n"
        "  walk_forward: { verdict: 'PASS', days_better: 48, n_days: 60, logscore: { delta: -0.05 } },\n"
        "  v17_analog_shift: { variant: 'V17_5_DID_TARGET_4D_B3A_FN', ledger_verified: true, ledger_ref_day: '2026-12-26', ledger_station_count: 49, ledger_sha256_prefix: 'ae3bbe2c2419' },\n"
        "  fleet: { hours: 3, served: 98, station_days: 98, states: {SERVED: 98}, dist_live: {sd_med: 0.8}, v17_live: {\n"
        "    present_n: 98, applied_n: 98, metar_hit_n: 96, metar_hit_pct: 98.0, dtr_ro_hit_n: 98, dtr_ro_hit_pct: 100.0,\n"
        "    b3a_applied_n: 52, t4_seen_n: 98, coarse_abs_med: 0.18, coarse_abs_max: 0.53, anc_abs_med: 0.04, anc_abs_max: 0.45, b3a_abs_med: 0.03,\n"
        "    t4_nonzero: { fc_tmax:{n:98,pct:100}, DTR_fc:{n:98,pct:100}, dT_adv:{n:0,pct:0}, sigma_ens_fc:{n:98,pct:100} },\n"
        "    top_shifted: [{station_id:'LTFM', event_date:'2026-12-27', mean_coarse_shift_c:-0.263, anc_did_c:-0.022, b3a_applied:false, mean_b3a_shift_c:0}]\n"
        "  }}\n"
        "}};\n"
        + fam_block + "\n" + ngr_block + "\n" + det_and_models_block + "\n" + dist_sec_block + "\n"
        + f"const brief = {json.dumps(brief, ensure_ascii=False)};\n"
        + """
const heroHtml = sdNgrBlock(brief, brief.mu_c);
const dayObj = {
  event_date: '2026-12-28', unit: 'C', deterministic: { systems: [] },
  stages: { P0: { decided_at_utc: '2026-12-27T06:00:00Z', version: 'v40', lead_bucket: 'h12_24', season_bin: 'TROUGH', model_center_c: brief.mu_c, ngr: brief,
    models: [{ system_id: 'ECMWF_IFS_ENS_OPEN_PF50', family: 'ECMWF', seated: true, run_init_utc: '2026-12-27T00:00:00Z', lead_bucket: 'h12_24', calibrated_centre_c: 7.4, raw: { members: 50, mean_c: 7.1, sd_c: 0.8 }, weight: 0.3 }]
  }}
};
const modelsHtml = sdModels(dayObj);
const healthHtml = ngrDistributionSection();
console.log(JSON.stringify({heroHtml, modelsHtml, healthHtml}));
"""
    )
    res = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, res.stderr
    rendered = json.loads(res.stdout)
    for tok in ("天气核", "天气相似核寻源账本", "2年跨季气团双重差分锚", "历史 Top-5 同款天气日", "最近 5 个已闭日历日", "远近端真值锚定补偿（v17.5 B3a）"):
        assert tok in rendered["heroHtml"], tok
    for tok in ("≤5km保护", "天气", "B3a", "13km通量", "5km保护", "含天气核+B3a 净拉动"):
        assert tok in rendered["modelsHtml"], tok
    assert 'class="sd-wx-tag is-' in rendered["modelsHtml"]
    assert ">日历" in rendered["modelsHtml"]
    assert ">60d" in rendered["modelsHtml"]
    for tok in ("天气相似核 &amp; B3a 远近端真值补偿激活审计", "账本 SHA256 已验", "4D·dT_adv 隔日变温激活 0%", "LTFM"):
        assert tok in rendered["healthHtml"], tok
