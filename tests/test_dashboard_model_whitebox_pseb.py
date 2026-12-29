"""Tests for updated Model tab layers (P0 v13 29-dim/Copula + white-box P_seb Stage-A + P1 Stage-B v23)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import calibration_dashboard as C  # noqa: E402


def test_collect_p0_ngr_and_seb_whitebox_from_live_artifacts() -> None:
    p0 = C.collect_p0_ngr(fleet={"hours": 18, "station_days": 49, "served": 49, "states": {"SERVED": 49}})
    assert p0["available"] is True
    assert p0["rule"] in {"p0_ngr_v16", "p0_ngr_v17"}
    assert p0["is_v16"] is True
    assert p0["full_day_ensemble_guard"] is True
    assert p0["half_bucket_llshift_soft_cap_c"] == pytest.approx(0.4)
    assert p0["arm04_curve_rule"] == "arm04_19m_wn3_causal_skill_closed"
    assert isinstance(p0["v16_transform_counts"], dict) and p0["v16_transform_counts"].get("s3b_fullday_entries_applied", 0) > 0
    assert isinstance(p0["ens_fleet_mae"], dict) and "ECMWF" in p0["ens_fleet_mae"]
    assert p0["copula_meta"]["calibrator"] == "SmoothUnitCopulaCalibrator"
    assert p0["theta_dim"] == 31
    assert isinstance(p0["copula_calibrator"], dict)
    assert "C" in p0["copula_calibrator"] and "F" in p0["copula_calibrator"]
    assert p0["station_sd_mult_summary"]["count"] >= 48
    assert p0["all_band_ens_skill"] is True
    wb = p0["det_whitebox"]
    assert isinstance(wb, dict) and "products" in wb and "lsm_gate" in wb and "sflux_diag" in wb
    assert len(wb["dedicated_stations"]) >= 3
    assert wb["products"]["WN3_0P05"]["w_st_med_pct"] is not None
    assert wb["products"]["AIFS"]["st_bias_sd"] is not None
    assert wb["products"]["GFS"]["active_weight_stations"] + wb["products"]["GFS_SFLUX"]["active_weight_stations"] == 49
    ewb = p0["ens_whitebox"]
    assert isinstance(ewb, dict) and "ens_skill_by_family" in ewb and "sd_mult_extremes" in ewb
    assert len(ewb["sd_mult_extremes"]["low"]) == 3 and len(ewb["sd_mult_extremes"]["high"]) == 3

    mb = C.collect_mos_bayes(live={
        "hours": 18, "served_stations": 48, "total_stations": 48,
        "versions": {"p0_seb_bayes_v27": 48},
        "evidence_modes": {"FULL_SAT_MOS": 48},
        "rmax_scopes": {"ALL_SETTLING_REPORTS_UP_TO_CEILING": 48},
        "pseb_live": {
            "station_count": 1,
            "summary": {
                "delta_mu_c": {"n": 1, "nonzero": 1, "mean": 0.12, "sd": 0.0, "median": 0.12, "p10": 0.12, "p90": 0.12, "min": 0.12, "max": 0.12},
                "floor_lift_c": {"n": 1, "nonzero": 1, "mean": 0.08, "sd": 0.0, "median": 0.08, "p10": 0.08, "p90": 0.08, "min": 0.08, "max": 0.08},
                "sigma_fut_c": {"n": 1, "nonzero": 1, "mean": 1.28, "sd": 0.0, "median": 1.28, "p10": 1.28, "p90": 1.28, "min": 1.28, "max": 1.28},
                "sigma_eff_c": {"n": 1, "nonzero": 1, "mean": 1.23, "sd": 0.0, "median": 1.23, "p10": 1.23, "p90": 1.23, "min": 1.23, "max": 1.23},
                "var_eff_c2": {"n": 1, "nonzero": 1, "mean": 1.513, "sd": 0.0, "median": 1.513, "p10": 1.513, "p90": 1.513, "min": 1.513, "max": 1.513},
                "theo_var_c2": {"n": 1, "nonzero": 1, "mean": 2.189, "sd": 0.0, "median": 2.189, "p10": 2.189, "p90": 2.189, "min": 2.189, "max": 2.189},
                "nu": {"n": 1, "nonzero": 1, "mean": 6.47, "sd": 0.0, "median": 6.47, "p10": 6.47, "p90": 6.47, "min": 6.47, "max": 6.47},
                "rho_eff": {"n": 1, "nonzero": 1, "mean": 0.12, "sd": 0.0, "median": 0.12, "p10": 0.12, "p90": 0.12, "min": 0.12, "max": 0.12},
                "w_seb": {"n": 1, "nonzero": 1, "mean": 0.48, "sd": 0.0, "median": 0.48, "p10": 0.48, "p90": 0.48, "min": 0.48, "max": 0.48},
                "p_peak_locked": {"n": 1, "nonzero": 1, "mean": 0.17, "sd": 0.0, "median": 0.17, "p10": 0.17, "p90": 0.17, "min": 0.17, "max": 0.17},
                "pi_break": {"n": 1, "nonzero": 1, "mean": 0.098, "sd": 0.0, "median": 0.098, "p10": 0.098, "p90": 0.098, "min": 0.098, "max": 0.098},
                "pi_adv": {"n": 1, "nonzero": 0, "mean": 0.0, "sd": 0.0, "median": 0.0, "p10": 0.0, "p90": 0.0, "min": 0.0, "max": 0.0},
                "sky_c": {"n": 1, "nonzero": 1, "mean": -0.15, "sd": 0.0, "median": -0.15, "p10": -0.15, "p90": -0.15, "min": -0.15, "max": -0.15},
            },
            "stations": [{
                "station_id": "ZUUU", "is_paused": False, "event_date": "2026-12-17", "evidence_hour": 8, "tau": 0.01,
                "solar_phase": "growth", "peak_regime": "NORMAL_SOLAR", "hours_to_peak": 5.5,
                "c_fut_c": 7.73, "delta_flat_c": -0.12, "mu_fut_c": 7.80, "delta_mu_c": 0.07,
                "expected_tmax_c": 7.90, "floor_lift_c": 0.10, "rmax_c": 6.0, "sigma_eff_c": 1.23,
                "var_eff_c2": 1.513, "nu": 6.47, "theo_var_c2": 2.189, "sky_c": -0.15, "wind_c": 0.0,
                "upper_air_c": 0.02, "rho_static": 0.18, "m4_gate": 0.25, "rho_eff": 0.12, "w_seb": 0.48,
                "mu_lock_c": 7.80, "mu_break_c": 8.40, "dmu_break_c": 0.60, "mu_adv_c": 7.95, "dmu_adv_c": 0.15,
                "w_tail": 0.008, "a2_loc_c": 7.80, "a2_sig_c": 1.25, "whipsaw_2h_c": 0.22,
                "t8_subitems": [{"ch": "traj_base_c", "label": "实况温差留存", "val": 0.12}],
                "upper_air_status": "cached", "l2_swr_frames": 3, "metar_tags": ["RMK亚度"],
                "shape_mode": "SKILL_AGE_DELTA_STITCH_V2",
                "pseb_mode_bucket": "8°C",
                "pseb_mode_prob": 0.29, "p1_mode_bucket": "8°C", "p1_mode_prob": 0.40,
            }],
        },
    })
    assert mb["available"] is True
    sb = mb["seb"]
    assert sb["available"] is True
    assert sb["posterior_version"] == "p0_seb_bayes_v38_1_w6_dtr_ortho_4expert_sbv4"
    assert isinstance(sb["w6_weather_regime"], dict) and sb["w6_weather_regime"]["enabled"] is True
    assert sb["w6_weather_regime"]["merged_with_v37_5_perturb_width"] is True
    assert sb["w6_weather_regime"]["station_wx_count_full_sat"] == 98
    assert len(sb["w6_weather_regime"]["wx_groups"]) == 2
    assert sb["stage_b_pooling_mode"] == "S3_SERIAL_PCHIP_D3_V32"
    assert sb["enable_d3"] is True
    assert isinstance(sb["v32_architecture"], dict)
    assert sb["v32_architecture"]["active_profile"] == "V36_P0V15_P5_ARM_EF_FULL_CHAIN"
    assert len(sb["mean_slots"]) == 29
    assert sb["active_mean_count"] == 25 and sb["retired_mean_count"] == 4
    assert sb["mean_slots"][1]["retired"] is True and sb["mean_slots"][1]["retired_full_sat_only"] is True
    assert sb["mean_slots"][7]["retired"] is True and sb["mean_slots"][7]["zero_pct"] is None
    assert sb["mean_slots"][20]["retired"] is True and sb["mean_slots"][20]["zero_pct"] is None
    assert sb["mean_slots"][27]["retired"] is False and sb["mean_slots"][27]["code"] == "post_pk_adv_tanh"
    assert sb["mean_slots"][26]["retired"] is False and sb["mean_slots"][26]["zero_pct"] == 0.0
    assert sb["mean_slots"][17]["retired"] is False and sb["mean_slots"][17]["zero_pct"] == 0.0
    assert sb["mean_slots"][6]["retired"] is False and sb["mean_slots"][6]["zero_pct"] == 0.0
    assert sb["mean_slots"][4]["retired"] is False and sb["mean_slots"][4]["zero_pct"] == 0.0
    assert sb["mean_slots"][15]["retired"] is False and sb["mean_slots"][15]["zero_pct"] == 0.0
    assert sb["mean_slots"][25]["retired"] is False and sb["mean_slots"][25]["zero_pct"] == 0.0
    assert sb["mean_slots"][23]["retired"] is False and sb["mean_slots"][23]["zero_pct"] == 0.0
    assert sb["scale_slots"][5]["retired"] is False and sb["scale_slots"][5]["zero_pct"] == 0.0
    assert len(sb["scale_slots"]) == 15
    assert sb["active_scale_count"] == 11 and sb["retired_scale_count"] == 4
    assert sb["scale_slots"][5]["retired"] is False and sb["scale_slots"][5]["code"] == "abs_tdev_bifurc"
    assert sb["scale_slots"][13]["retired"] is True and sb["scale_slots"][13]["retired_full_sat_only"] is True
    assert sb["scale_slots"][13]["retired"] is True and sb["scale_slots"][13]["retired_full_sat_only"] is True
    assert sb["scale_slots"][13]["zero_pct"] is None
    assert len(sb["pool_slots"]) == 11
    assert sb["active_pool_count"] == 10 and sb["retired_pool_count"] == 1
    assert sb["pool_slots"][3]["retired"] is True
    assert sb["pool_slots"][3]["w_full_sat"] == 0.0
    assert [r["bound"] for r in sb["pool_slots"]] == [
        "截距/logit", "无硬锁(同向)", "曲率", "=0",
        "截距/logit", "无硬锁(同向)", "曲率", "无硬锁(同向)",
        ">=0", "无硬锁(同向)", "截距/logit",
    ]
    assert len(sb["channels"]) == 6
    assert sb["mean_slots"][0]["ss_median"] is not None and sb["mean_slots"][0]["ss_sd"] is not None
    assert sb["scale_slots"][1]["ss_median"] is not None and sb["scale_slots"][1]["ss_sd"] is not None
    assert sb["four_gate"]["available"] is True
    assert sb["four_gate"]["all_pass"] is True
    assert sb["four_gate"]["mean_sign_violations"] == 0
    assert sb["four_gate"]["scale_sign_violations"] == 0
    # New Stage-A white-box modules
    gmt = sb["global_mixture_table"]
    assert "FULL_SAT" in gmt and "METAR_ONLY_NO_SAT" in gmt and "a2floor_params" in gmt
    assert len(gmt["FULL_SAT"]["mixture_params"]) == 4
    assert len(gmt["FULL_SAT"]["adv_mixture_params"]) == 3
    assert len(gmt["FULL_SAT"]["s_cal_oof_3"]) == 3
    assert len(sb["station_season_profiles"]) >= 48
    sample_st = next(iter(sb["station_season_profiles"].values()))
    assert "warm" in sample_st and "cool" in sample_st
    assert all(k in sample_st["warm"] for k in ("b0", "rho05", "nu", "s0", "c_tau", "mean", "scale", "z_rob_max"))
    assert isinstance(sb["outlier_radar"], list) and len(sb["outlier_radar"]) <= 30
    assert isinstance(sb["pinned_zero_radar"], list)
    reg = sb["regularization_profile"]
    assert reg["hierarchy"] == "Fleet → 7 Archetypes → Station×Season"
    assert reg["reg_fl"] == pytest.approx(1e-3)
    assert reg["reg_arch"] == pytest.approx(2e-3)
    assert reg["reg_st_base"] == pytest.approx(5e-3)
    assert reg["reg_st_scale"] == pytest.approx(1e-2)
    assert reg["reg_st_upper_air"] == pytest.approx(1.2e-2)
    assert reg["nominal_active_dof"] == 98 * (4 + 25 + 11) + 11
    assert reg["mean_pinned_zero_pct"] is not None and 0.0 <= reg["mean_pinned_zero_pct"] < 15.0
    assert reg["b0_span"] is not None and reg["b0_span"] > 0.5
    assert sb["mean_slots"][0]["zero_pct"] is not None and sb["mean_slots"][0]["outlier_gt35_count"] >= 0
    assert sb["mean_slots"][2]["retired"] is True and sb["mean_slots"][2]["zero_pct"] is None
    assert sb["scale_slots"][1]["zero_pct"] is not None
    assert len(sb["station_atlas"]) >= 48


def test_model_sidebar_and_whitebox_boards_render_in_node() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required")

    src_03 = (C.DASHBOARD_ASSETS_DIR / "app_03_health_and_sections.js").read_text(encoding="utf-8")
    src_07 = (C.DASHBOARD_ASSETS_DIR / "app_07_station_day_trade_and_boot.js").read_text(encoding="utf-8")

    # Sidebar must follow clean 4-section P0 architecture: P0 总览 -> 均值 -> 方差 -> 分布
    for token in (
        'nav:"总览"',
        'nav:"P0"',
        '["sec-model-1-0","P0 总览"]',
        '["sec-model-1-1","均值"]',
        '["sec-model-1-2","方差"]',
        '["sec-model-1-3","分布"]',
        '[ngrOverviewSection,"P0 总览"]',
        '[ngrMeanSection,"均值"]',
        '[ngrVarianceSection,"方差"]',
        '[ngrDistributionSection,"分布"]',
        'nav:"P_seb"',
        '["pseb-mv","均值与方差"]',
        '["pseb-ops","通道与算子"]',
        '["pseb-ledger","逐站账本"]',
        'nav:"P1·SEB"',
        '["p1-pool","融合参数"]',
        '["p1-gates","四门验收"]',
        'nav:"L2 评估"',
        '[l2EvalPanel,"L2 评估面板"]',
        '[psebPhysicsBoard,"P_seb 物理层"]',
    ):
        assert token in src_07, f"missing sidebar token {token}"

    p0 = C.collect_p0_ngr(fleet={"hours": 18, "station_days": 49, "served": 49, "states": {"SERVED": 49}})
    mb = C.collect_mos_bayes(live={
        "hours": 18, "served_stations": 48, "total_stations": 48,
        "versions": {"p0_seb_bayes_v27": 48},
        "evidence_modes": {"FULL_SAT_MOS": 48},
        "rmax_scopes": {"ALL_SETTLING_REPORTS_UP_TO_CEILING": 48},
        "pseb_live": {
            "station_count": 1,
            "summary": {
                "delta_mu_c": {"n": 1, "nonzero": 1, "mean": 0.12, "sd": 0.0, "median": 0.12, "p10": 0.12, "p90": 0.12, "min": 0.12, "max": 0.12},
                "floor_lift_c": {"n": 1, "nonzero": 1, "mean": 0.08, "sd": 0.0, "median": 0.08, "p10": 0.08, "p90": 0.08, "min": 0.08, "max": 0.08},
                "sigma_fut_c": {"n": 1, "nonzero": 1, "mean": 1.28, "sd": 0.0, "median": 1.28, "p10": 1.28, "p90": 1.28, "min": 1.28, "max": 1.28},
                "sigma_eff_c": {"n": 1, "nonzero": 1, "mean": 1.23, "sd": 0.0, "median": 1.23, "p10": 1.23, "p90": 1.23, "min": 1.23, "max": 1.23},
                "var_eff_c2": {"n": 1, "nonzero": 1, "mean": 1.513, "sd": 0.0, "median": 1.513, "p10": 1.513, "p90": 1.513, "min": 1.513, "max": 1.513},
                "theo_var_c2": {"n": 1, "nonzero": 1, "mean": 2.189, "sd": 0.0, "median": 2.189, "p10": 2.189, "p90": 2.189, "min": 2.189, "max": 2.189},
                "nu": {"n": 1, "nonzero": 1, "mean": 6.47, "sd": 0.0, "median": 6.47, "p10": 6.47, "p90": 6.47, "min": 6.47, "max": 6.47},
                "rho_eff": {"n": 1, "nonzero": 1, "mean": 0.12, "sd": 0.0, "median": 0.12, "p10": 0.12, "p90": 0.12, "min": 0.12, "max": 0.12},
                "w_seb": {"n": 1, "nonzero": 1, "mean": 0.48, "sd": 0.0, "median": 0.48, "p10": 0.48, "p90": 0.48, "min": 0.48, "max": 0.48},
                "p_peak_locked": {"n": 1, "nonzero": 1, "mean": 0.17, "sd": 0.0, "median": 0.17, "p10": 0.17, "p90": 0.17, "min": 0.17, "max": 0.17},
                "pi_break": {"n": 1, "nonzero": 1, "mean": 0.098, "sd": 0.0, "median": 0.098, "p10": 0.098, "p90": 0.098, "min": 0.098, "max": 0.098},
                "pi_adv": {"n": 1, "nonzero": 0, "mean": 0.0, "sd": 0.0, "median": 0.0, "p10": 0.0, "p90": 0.0, "min": 0.0, "max": 0.0},
                "sky_c": {"n": 1, "nonzero": 1, "mean": -0.15, "sd": 0.0, "median": -0.15, "p10": -0.15, "p90": -0.15, "min": -0.15, "max": -0.15},
            },
            "stations": [{
                "station_id": "ZUUU", "is_paused": False, "event_date": "2026-12-17", "evidence_hour": 8, "tau": 0.01,
                "solar_phase": "growth", "peak_regime": "NORMAL_SOLAR", "hours_to_peak": 5.5,
                "c_fut_c": 7.73, "delta_flat_c": -0.12, "mu_fut_c": 7.80, "delta_mu_c": 0.07,
                "expected_tmax_c": 7.90, "floor_lift_c": 0.10, "rmax_c": 6.0, "sigma_eff_c": 1.23,
                "var_eff_c2": 1.513, "nu": 6.47, "theo_var_c2": 2.189, "sky_c": -0.15, "wind_c": 0.0,
                "upper_air_c": 0.02, "rho_static": 0.18, "m4_gate": 0.25, "rho_eff": 0.12, "w_seb": 0.48,
                "mu_lock_c": 7.80, "mu_break_c": 8.40, "dmu_break_c": 0.60, "mu_adv_c": 7.95, "dmu_adv_c": 0.15,
                "w_tail": 0.008, "a2_loc_c": 7.80, "a2_sig_c": 1.25, "whipsaw_2h_c": 0.22,
                "t8_subitems": [{"ch": "traj_base_c", "label": "实况温差留存", "val": 0.12}],
                "upper_air_status": "cached", "l2_swr_frames": 3, "metar_tags": ["RMK亚度"],
                "shape_mode": "SKILL_AGE_DELTA_STITCH_V2",
                "pseb_mode_bucket": "8°C",
                "pseb_mode_prob": 0.29, "p1_mode_bucket": "8°C", "p1_mode_prob": 0.40,
            }],
        },
    })
    payload = {
        "p0_ngr": p0,
        "single_system_width": {"available": True, "summary": [], "rows": []},
        "mos_bayes": mb,
        "seb_edge_stop_lane": {"settings": {"brake_mode": "lcb_var_brake", "brake_lcb_lambda": 0.75, "brake_var_c0": 0.06, "brake_center_c1": 0.02, "disagree_penalty_k": 0.25}},
        "model_version_scope": {"p0_ngr_rule": "p0_ngr_v16", "p1_posterior_version": "p0_seb_bayes_v36"},
    }
    script = (
        "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
        "const attr = h;\n"
        "const pctS = v => v == null ? '—' : (Number(v)*100).toFixed(0) + '%';\n"
        "const whenZ = s => String(s || '—');\n"
        "const hours = v => v == null ? '—' : `${Number(v).toFixed(1)}h前`;\n"
        "const SD_DET_LABEL = {AIFS:'AIFS',IFS_HRES:'IFS HRES',GFS:'GFS',AIGFS:'AIGFS',GDPS:'GDPS',ICON_GLOBAL:'ICON 全球',UKMO_GLOBAL:'UKMO',AURO_IFS:'Aurora 0.25° AI',WN3_0P05:'WeatherNext 3 (5km)',HRRR:'HRRR',NBM:'NBM',ICON_EU:'ICON-EU',MSM:'JMA MSM'};\n"
        "const famJia = () => '六家';\n"
        "const satelliteCoverage = L => ({satFull:48, satNo:0, satTot:48, satPct:'100%'});\n"
        f"const D = {json.dumps(payload, ensure_ascii=False)};\n"
        + src_03[src_03.index("function modelChainSummary(){"):src_03.index("function modelAccuracyBoard(){")]
        + "\n"
        + src_03[src_03.index("const NGR_FAM_LABEL ="):src_03.index("function consensusBridgeSection(){")]
        + "\n"
        + src_03[src_03.index("function psebPhysicsBoard(){"):src_03.index("// The newest day of a daily series")]
        + "\n"
        "const s1 = modelChainSummary();\n"
        "const s1o = ngrOverviewSection();\n"
        "const s1m = ngrMeanSection();\n"
        "const s1v = ngrVarianceSection();\n"
        "const s1d = ngrDistributionSection();\n"
        "const s4 = psebPhysicsBoard();\n"
        "const s5 = mosBayesBoard();\n"
        "const all = s1 + s1o + s1m + s1v + s1d + s4 + s5;\n"
        "for (const needle of ['P0 总览', '均值 · 报几度', '方差 · 多拿不准', '分布 · 准不准', '准不准（对比单用集合）', '异常轮次防护', '全天升温曲线', '正常运行', '集合预报 vs 单一预报：最终中心听谁多', '集合总波动 σ', '波动来源（族内 / 族间）', '两拨预报分歧', '最终宽度 σ · 站倍率', '对比单用集合', 'β<sub>lapse·rad</sub>', '普通站启用，盆地专属站跳过', '盆地专属站', 'SmoothUnitCopulaCalibrator', 'P_seb 物理层（Stage-A', '白盒前向方程', '模块 ① · 单站 × 季节 49 维参数透视', '全网 98 组「极值 |Z_rob| &gt; 3 &amp; 卡零边界」雷达表', '模块 ② · 全队动力学与 M4 阻尼变速箱', 'Stage-A 三层收缩正则与参数体检', 'Fleet → 7 Archetypes → Station×Season', 'reg_st=5e-3', '单模式名义活跃 DOF', '活跃均值平均卡零率', '卡零率', '|Z|&gt;3.5', '6 大正交物理通道总览', '实盘全队 P<sub>seb</sub> 均值 · 尺度 σ · 方差 σ²', 'Student-t 理论总方差', '均值通量算子全表：φ[0..28]', '方差 / 异方差尺度算子全表：x_scale[0..14]', '全队逐站实盘 P_seb 通道 · 均值 · 方差账本', 'pseb-det-ZUUU', '原子算子瀑布与守恒校验', '新代 Bayes 全链路白盒方程', 'S3_SERIAL_PCHIP_D3_V32', 'D3 自校准开', '纯 NumPy PCHIP 零 CDF 回调', 'Brake_LCB_VAR06', 'Stage-B 全局融合参数全表：pooling_s3_global[0..10]', '截距/logit', '曲率', '无硬锁(同向)', '≥ 0', '=0 退役', 'ALL PASS']) {\n"
        "  if (!all.includes(needle)) { console.error('MISSING:', needle); process.exit(2); }\n"
        "}\n"
        "if (s5.includes('>free<')) { console.error('UNEXPECTED free pill in mosBayesBoard'); process.exit(3); }\n"
        "console.log('OK', s1.length, s1o.length, s1m.length, s1v.length, s1d.length, s4.length, s5.length);\n"
    )
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_frontend_assets_have_zero_hardcoded_active_model_versions() -> None:
    """Guard against hardcoded active p0_seb_bayes_vNN / p0_ngr_vNN literals in frontend JS/HTML.

    Frontend must read active model versions from backend payload (`D.model_version_scope`,
    `curP0Rule()`, `curP1Ver()`, `r.engine_version`) so future version upgrades never leave
    stale strings in the UI.
    """
    import re

    pat = re.compile(r"\b(?:p0_seb_bayes_v\d+|p0_ngr_v\d+|calibrated_native_cross_ensemble_p0_v\d+)\b")
    files = sorted(C.DASHBOARD_ASSETS_DIR.glob("*.js")) + [ROOT / "scripts" / "seb_bsm_assets" / "board.html"]
    offenders: list[str] = []
    for fpath in files:
        for lineno, line in enumerate(fpath.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("/*") or stripped.startswith("*"):
                continue
            code_part = line.split("//", 1)[0] if "://" not in line else line
            m = pat.search(code_part)
            if m:
                offenders.append(f"{fpath.name}:{lineno}:{m.group(0)}")
    assert offenders == [], f"Hardcoded active model versions found in frontend: {offenders}"


def test_p0_v16_card_and_models_render_guard_badges_in_node() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required")

    src_03 = (C.DASHBOARD_ASSETS_DIR / "app_03_health_and_sections.js").read_text(encoding="utf-8")
    src_04 = (C.DASHBOARD_ASSETS_DIR / "app_04_calibration_charts.js").read_text(encoding="utf-8")
    src_05 = (C.DASHBOARD_ASSETS_DIR / "app_05_station_day_core.js").read_text(encoding="utf-8")
    ngr_block = src_04[src_04.index("function sdNgrBlock(g"):src_04.index("function sdStageMove(")]
    models_block = src_05[src_05.index("function sdModels(day){"):src_05.index("// Evidence: radiation shift")]
    fam_block = src_03[src_03.index("const NGR_FAM_BASE6 ="):src_03.index("function ngrFWeight(")]

    script = (
        "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
        "const sdEsc = h, sdN = (v, d=2) => v == null ? '—' : Number(v).toFixed(d);\n"
        "const sdSg = (v, d=2) => v == null ? '—' : (Number(v)>=0?'+':'') + Number(v).toFixed(d);\n"
        "const sdPc = (v, d=1) => v == null ? '—' : (Number(v)*100).toFixed(d) + '%';\n"
        "const sdTemp = (v, d=2) => v == null ? '—' : Number(v).toFixed(d) + '°C';\n"
        "const sdTempV = (v, d=2) => v == null ? '—' : Number(v).toFixed(d);\n"
        "const sdTempDiff = (v, d=2) => v == null ? '—' : Number(v).toFixed(d) + '°C';\n"
        "const sdTempDiffV = (v, d=2) => v == null ? '—' : (Number(v)>=0?'+':'') + Number(v).toFixed(d);\n"
        "const sdTempSg = (v, d=2) => v == null ? '—' : (Number(v)>=0?'+':'') + Number(v).toFixed(d) + '°C';\n"
        "const sdTempU = () => '°C', sdIsF = () => false;\n"
        "const sdLocal = t => String(t || '').slice(11, 16);\n"
        "const sdNgrDetTable = () => '', sdNgrFoot = () => '', curP0Rule = () => 'p0_ngr_v16';\n"
        "const SD_NGR_REASON = {};\n"
        "const D = { p0_ngr: { rule: 'p0_ngr_v16', theta: { r_warm: 0.1, r_cold: -0.1, beta_ECMWF: 0.2 }, families: ['ECMWF'] } };\n"
        "const SD = { station: 'EGLC' };\n"
        + fam_block + "\n" + ngr_block + "\n" + models_block + "\n"
        + """
const g = {
  rule: 'p0_ngr_v16', state: 'SERVED', f_c: 10.2, mu_c: 10.35, sd_c: 0.85, sd_det_c: 0.42, z: 0.35, df: 10, L: -0.5,
  radiation_standardised: 0.2, half_bucket_llshift_soft_cap_c: 0.4, full_day_ensemble_guard: true,
  copula_calibrated: true, wn3_family_seated: true,
  post_midnight_filtered_systems: ['NOAA_GEFS_05'],
  full_day_replaced_systems: { ECMWF_IFS_ENS_OPEN_PF50: { from_init_utc: '2026-12-24T00:00:00Z', to_init_utc: '2026-12-23T18:00:00Z' } },
  centre_terms: { ensemble_c: 10.0, f_pull_c: 0.2, f_weight: 0.6, radiation_c: 0.05, cloud_lat_c: -0.02, peak_off_noon_c: 0.0, lapse_rad_c: 0.07, constant_c: 0.05 },
  family_moments: { ECMWF: [10.0, 0.8] },
  buckets: [{ bucket: '10°C', post: 0.42 }]
};
const cardHtml = sdNgrBlock(g, 10.33);
const modHtml = sdModels({
  stages: {
    P0: {
      decided_at_utc: '2026-12-24T09:00:00Z', version: 'v40', lead_bucket: 'h00_12', season_bin: 'TROUGH',
      ngr: g,
      models: [
        { system_id: 'ECMWF_IFS_ENS_OPEN_PF50', family: 'ECMWF', seated: true, run_init_utc: '2026-12-24T00:00:00Z', calibrated_centre_c: 10.0, weight: 0.5 },
        { system_id: 'NOAA_GEFS_05', family: 'NOAA_GEFS', seated: false, run_init_utc: '2026-12-24T06:00:00Z', calibrated_centre_c: 9.7, weight: 0.0 }
      ]
    }
  }
});
for (const tok of ['<b>均值</b>', 'sd-ngr-wf', 'sd-ngr-eq-row', '<span>确定性 ×60%</span>', '<span>全球集合 ×40%</span>', '<span>融合基值</span>', '<span>其他修正</span>', '<span>回归中心</span>', '<span>切桶与0.1%地板</span>', '<span>分布均值 → 交付</span>', '<b>方差</b>', '宽度 <b>', '<b>分布</b>', '回退全天 1 家', 'ECMWF_IFS_ENS_OPEN_PF50', '2026-12-24T00:00:00Z → 2026-12-23T18:00:00Z', '剔除 1 家', 'NOAA_GEFS_05']) {
  if (!cardHtml.includes(tok)) { console.error('CARD MISSING:', tok); process.exit(2); }
}
for (const tok of ['>全天替<', '2026-12-24T00:00:00Z 已回退为全天轮次 2026-12-23T18:00:00Z', '>午夜截断剔除<']) {
  if (!modHtml.includes(tok)) { console.error('MODELS MISSING:', tok); process.exit(3); }
}
console.log('OK_V16_CARD_AND_MODELS');
"""
    )
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_upper_air_regime_isolated_z_rob_no_false_us_alarm() -> None:
    """G1-Forcing upper-air/BLH slots must compute Z_rob within US vs INTL regime so US stations are not false-flagged."""
    cfg = json.loads((ROOT / "config/trading/mos_bayes_production_v1.json").read_text(encoding="utf-8"))
    sb = C._collect_seb_bayes_whitebox(cfg)
    assert sb["available"] is True
    klax_warm = sb["station_season_profiles"]["KLAX"]["warm"]
    assert "s9" not in {k for k, _ in klax_warm["z_outliers"]}
    for item in sb["outlier_radar"]:
        if item["kind"] == "scale" and item["slot"] in (8, 9):
            assert item["z_regime"] in ("US", "INTL")
        if item["kind"] == "mean" and item["slot"] in (18, 19, 20):
            assert item["z_regime"] in ("US", "INTL")


def test_outlier_radar_tier_dedup_and_no_zero_shrinkage_false_alarm() -> None:
    """Outlier radar must deduplicate scale[0]/dyn[s0] and Tier-S/Tier-A pooled slots,
    and never flag conservative shrinkage toward zero (`|val| <= |fleet_med|`) on unidirectional slots."""
    cfg = json.loads((ROOT / "config/trading/mos_bayes_production_v1.json").read_text(encoding="utf-8"))
    sb = C._collect_seb_bayes_whitebox(cfg)
    assert sb["available"] is True
    radar = sb["outlier_radar"]
    mean_bnds = {int(r["idx"]): str(r["bound"]) for r in sb["mean_slots"]}
    scale_bnds = {int(r["idx"]): str(r["bound"]) for r in sb["scale_slots"]}

    seen_tier_s: set[tuple[str, int, str]] = set()
    for item in radar:
        # 1) scale[0] is identical to dyn['s0'] and must not double-emit
        assert not (item["kind"] == "scale" and item["slot"] == 0)
        # 2) Unidirectional monotonic slots must only flag outward amplification (|val| > |fleet_med|)
        if item["kind"] == "mean":
            bnd = mean_bnds[int(item["slot"])]
        elif item["kind"] == "scale":
            bnd = scale_bnds[int(item["slot"])]
        else:
            bnd = "free"
        if bnd in (">=0", "<=0"):
            assert abs(float(item["val"])) >= abs(float(item["fleet_med"])) - 1e-4, f"shrinkage false alarm: {item}"
        # 3) Tier-S (`season == 'all'`) emits at most once per (kind, slot, station_id)
        if item["season"] == "all":
            k = (str(item["kind"]), int(item["slot"]), str(item["station_id"]))
            assert k not in seen_tier_s
            seen_tier_s.add(k)

    # Genuine basin low-cloud radiative trapping at ZUUU remains clearly visible
    assert any(r["station_id"] == "ZUUU" and r["kind"] == "mean" and r["slot"] == 16 for r in radar)
    # Dormant US summer L=0 cells must not cause false outlier on KSFO phi[18]
    assert not any(r["station_id"] == "KSFO" and r["kind"] == "mean" and r["slot"] == 18 for r in radar)


def test_v36_5_reactivated_ortho_slots_22_active_and_phi20_dichotomous() -> None:
    """Live Stage-A v36.8 F4 must report 23 active + 6 retired mean slots & active x_scale[5], while v36.7 keeps 20/9 and v36.6 keeps 22/7."""
    cfg_live = json.loads((ROOT / "config/trading/mos_bayes_production_v1.json").read_text(encoding="utf-8"))
    sb_live = C._collect_seb_bayes_whitebox(cfg_live)
    assert sb_live["available"] is True
    assert sb_live["active_mean_count"] == 25 and sb_live["retired_mean_count"] == 4
    assert sb_live["active_scale_count"] == 11 and sb_live["retired_scale_count"] == 4
    slots_live = {int(r["idx"]): r for r in sb_live["mean_slots"]}
    sc_live = {int(r["idx"]): r for r in sb_live["scale_slots"]}
    assert slots_live[7]["retired"] is True
    assert slots_live[18]["code"] == "ua_shallow_inv_nobase"
    assert slots_live[4]["retired"] is False and slots_live[4]["code"] == "fast4_nwp_rem" and slots_live[4]["bound"] == ">=0"
    assert slots_live[6]["retired"] is False and slots_live[6]["code"] == "peak_brake_v7" and slots_live[6]["bound"] == "<=0"
    assert slots_live[17]["retired"] is False and slots_live[26]["retired"] is False
    assert slots_live[10]["retired"] is False and slots_live[10]["code"] == "phi_cap_lock" and slots_live[10]["bound"] == "<=0"
    assert slots_live[14]["retired"] is False and slots_live[14]["code"] == "phi_convective_rebound" and slots_live[14]["bound"] == ">=0"
    assert slots_live[15]["retired"] is False and slots_live[15]["bound"] == "<=0"
    assert slots_live[25]["retired"] is False and slots_live[25]["bound"] == "<=0"
    assert slots_live[23]["retired"] is False and slots_live[23]["bound"] == ">=0"
    assert slots_live[20]["retired"] is True and slots_live[20]["bound"] == "=0"
    assert slots_live[27]["retired"] is False and slots_live[27]["code"] == "post_pk_adv_tanh" and slots_live[27]["bound"] == ">=0"
    assert slots_live[21]["retired"] is False and slots_live[21]["code"] == "ua_cold_adv_obs" and slots_live[21]["bound"] == "<=0"
    assert sc_live[5]["retired"] is False and sc_live[5]["code"] == "abs_tdev_bifurc" and sc_live[5]["bound"] == ">=0"

    # Coexisting v36.7 C3 backward check (20 active + 9 retired)
    cfg_v36_7 = dict(cfg_live, seb_artifact_path="config/artifacts/p0_seb_bayes_v36_7_c3_joint_xsc5a_ret4_ret6_probmix_sbv2.json")
    sb_7 = C._collect_seb_bayes_whitebox(cfg_v36_7)
    assert sb_7["active_mean_count"] == 20 and sb_7["retired_mean_count"] == 9

    # Coexisting v36.6 backward check (22 active + 7 retired, 0 overreach alerts)
    cfg_v36_6 = dict(cfg_live, seb_artifact_path="config/artifacts/p0_seb_bayes_v36_6_obs_mirror20_cold21_probmix_sbv2.json")
    sb_6 = C._collect_seb_bayes_whitebox(cfg_v36_6)
    assert sb_6["active_mean_count"] == 22 and sb_6["retired_mean_count"] == 7
    assert sb_6["overreach_alert_count"] == 0 and sb_6["overreach_alert_slots"] == []

    # Also verify coexisting v36.5 overreach alert rendering (`zero_pct > 30%` AND `outlier_gt35_count > 0`)
    cfg_v36_5 = dict(cfg_live, seb_artifact_path="config/artifacts/p0_seb_bayes_v36_5_coldadv_rebound_caplock_probmix_sbv2.json")
    sb = C._collect_seb_bayes_whitebox(cfg_v36_5)
    slots = {int(r["idx"]): r for r in sb["mean_slots"]}
    assert slots[20]["verified_dichotomous"] is True and "二分体制已验真" in slots[20]["label"]
    assert sb["overreach_alert_count"] == 1
    assert sb["overreach_alert_slots"] == ["φ[20] ua_adv"]
    assert slots[20]["overreach_alert"] is True
    assert sb["regularization_profile"]["overreach_alert_count"] == 1
    assert len(sb["overreach_alerts"]) == 1 and sb["overreach_alerts"][0]["max_abs_z_rob"] > 3.5

    node = shutil.which("node")
    if node:
        src_03 = (ROOT / "scripts" / "dashboard_assets" / "app_03_health_and_sections.js").read_text(encoding="utf-8")
        sb_zero = dict(sb)
        sb_zero["overreach_alert_count"] = 0
        sb_zero["overreach_alert_slots"] = []
        sb_zero["overreach_alerts"] = []
        sb_zero["mean_slots"] = [dict(r, overreach_alert=False) for r in sb["mean_slots"]]
        script = (
            "globalThis.window = globalThis;\n"
            "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
            "const attr = h;\n"
            f"let D = {{ model_version_scope: {{ p1_posterior_version: 'p0_seb_bayes_v36' }}, mos_bayes: {{ available: true, live: {{ hours: 18, pseb_live: {{ stations: [], summary: {{}} }} }}, seb: {json.dumps(sb, ensure_ascii=False)} }} }};\n"
            + src_03[src_03.index("function psebPhysicsBoard(){"):src_03.index("// The newest day of a daily series")]
            + "\nconst htmlAlert = psebPhysicsBoard();\n"
            + "for (const tok of ['越位警报 1 槽', 'φ[20] ua_adv', '49 维槽位与单调/越位体检', '>越位</span>']) {\n"
            + "  if (!htmlAlert.includes(tok)) { console.error('ALERT MISSING:', tok); process.exit(2); }\n"
            + "}\n"
            + f"D.mos_bayes.seb = {json.dumps(sb_zero, ensure_ascii=False)};\n"
            + "const htmlZero = psebPhysicsBoard();\n"
            + "for (const tok of ['全 49 维零越位警报 (0)', '全 49 维零越位 (0)', 'alerts = 0 []', 'pseb-pz-mech', 'pseb-pz-samp']) {\n"
            + "  if (!htmlZero.includes(tok)) { console.error('ZERO MISSING:', tok); process.exit(3); }\n"
            + "}\n"
            + "console.log('OK_OVERREACH_UI_BOTH_STATES');\n"
        )
        proc = subprocess.run([node], input=script, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stdout + proc.stderr

    css_src = (ROOT / "scripts" / "dashboard_assets" / "styles.css").read_text(encoding="utf-8")
    assert "table{width:100%;border-collapse:collapse;font-size:14px;overflow-wrap:normal;word-break:normal}" in css_src
    assert ".os-tab td.pseb-pz-samp{" in css_src and "min-width:150px" in css_src


def test_whitebox_six_channels_100pct_t8_canonical_and_dynamic() -> None:
    """Whitebox overview must derive all 6 active physical channels + short tags 100% dynamically from seb_t8_ledger."""
    from bayes_basket_target import seb_t8_ledger as t8

    cfg_live = json.loads((ROOT / "config/trading/mos_bayes_production_v1.json").read_text(encoding="utf-8"))
    art_live = json.loads((ROOT / cfg_live["seb_artifact_path"]).read_text(encoding="utf-8"))
    sb_live = C._collect_seb_bayes_whitebox(cfg_live)
    assert sb_live["available"] is True

    channels = sb_live["channels"]
    assert [c["key"] for c in channels] == list(t8.T8_CHANNEL_KEYS)
    assert [c["channel"] for c in channels] == [t8.T8_CHANNEL_META[k]["name_zh"] for k in t8.T8_CHANNEL_KEYS]
    assert all(c["channel"] != "退役冻结" for c in channels)
    assert sum(int(c["active_count"]) for c in channels) == int(sb_live["active_mean_count"]) == 25
    assert all(int(c["active_count"]) > 0 for c in channels)

    cat = t8.resolve_t8_channel_catalog(art_live)
    by_idx = {int(r["idx"]): r for r in sb_live["mean_slots"]}
    for idx in (4, 6, 17, 23, 26):
        ch_key, zh = cat[idx]
        assert by_idx[idx]["retired"] is False
        assert by_idx[idx]["channel_key"] == ch_key
        assert by_idx[idx]["channel"] == t8.T8_CHANNEL_META[ch_key]["name_zh"]
        assert by_idx[idx]["short_zh"] == zh
        assert idx in next(c["slot_indices"] for c in channels if c["key"] == ch_key)
    assert by_idx[23]["channel_key"] == "adv_press_c"
    for idx in (1, 2, 7, 20):
        assert by_idx[idx]["retired"] is True
        assert by_idx[idx]["channel"] == "退役冻结"
        assert all(idx not in c["slot_indices"] for c in channels)

    node = shutil.which("node")
    if node:
        src_03 = (ROOT / "scripts" / "dashboard_assets" / "app_03_health_and_sections.js").read_text(encoding="utf-8")
        assert "slotShortZh" not in src_03 and "5 组活跃物理因子" not in src_03
        script = (
            "globalThis.window = globalThis;\n"
            "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
            "const attr = h;\n"
            f"let D = {{ model_version_scope: {{ p1_posterior_version: 'p0_seb_bayes_v36' }}, mos_bayes: {{ available: true, live: {{ hours: 18, pseb_live: {{ stations: [], summary: {{}} }} }}, seb: {json.dumps(sb_live, ensure_ascii=False)} }} }};\n"
            + src_03[src_03.index("function psebPhysicsBoard(){"):src_03.index("// The newest day of a daily series")]
            + "\nconst out = psebPhysicsBoard();\n"
            + "for (const tok of ['6 大正交物理通道总览（与站日 T8 账本 100% 同源', '热力初值与轨迹', '辐射与云光学', '潜热/降水/融雪', '破雾与垂直混合', '风场与高空平流', '对流冷池与雨后反弹', '日内快报NWP余窗修正', '过峰波峰过冲刹车', '晴夜辐射冷池消散', '上风向40km云墙平流', '已冻结退役（4 槽原地归零']) {\n"
            + "  if (!out.includes(tok)) { console.error('T8_WHITEBOX_MISSING:', tok); process.exit(4); }\n"
            + "}\n"
            + "for (const bad of ['5 组活跃物理因子', '对流雷暴下击']) {\n"
            + "  if (out.includes(bad)) { console.error('STALE_HARDCODE_FOUND:', bad); process.exit(5); }\n"
            + "}\n"
            + "console.log('OK_WHITEBOX_T8_6CH');\n"
        )
        proc = subprocess.run([node], input=script, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stdout + proc.stderr



def test_collect_mos_bayes_live_prefers_inner_seb_posterior_version() -> None:
    """Hot-upgraded SEB artifacts keep outer envelope.posterior_version pinned to the
    contract constant while recording the active sub-generation in
    lineage_json.mos_bayes_update_json.seb_bayes_p1.posterior_version.
    collect_mos_bayes_live must report the inner SEB version (falling back to outer)
    so mosBayesBoard / modelChainSummary do not raise a false stale-version warning."""
    import sqlite3
    from datetime import datetime, timezone

    cfg_live = json.loads((ROOT / "config/trading/mos_bayes_production_v1.json").read_text(encoding="utf-8"))
    art_live = json.loads((ROOT / cfg_live["seb_artifact_path"]).read_text(encoding="utf-8"))
    active_seb_ver = str(art_live["posterior_version"])
    outer_contract_ver = str(cfg_live["posterior_version"])
    stations = sorted((cfg_live.get("stations") or {}).keys())
    assert len(stations) >= 2

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE basket_probability_envelope (
            station_id TEXT,
            stage TEXT,
            state TEXT,
            event_date TEXT,
            posterior_version TEXT,
            decision_at_utc TEXT,
            created_at TEXT,
            probabilities_json TEXT,
            bucket_ordinals_json TEXT,
            lineage_json TEXT
        )
        """
    )
    for st in stations:
        lineage = {
            "mos_bayes_evidence_mode": "FULL_SAT_MOS",
            "mos_bayes_rmax_observation_scope": "ALL_SETTLING_REPORTS_UP_TO_CEILING",
            "mos_bayes_update_json": json.dumps(
                {"seb_bayes_p1": {"posterior_version": active_seb_ver}},
                ensure_ascii=False,
            ),
            "reported_high_c": 12.0,
        }
        conn.execute(
            "INSERT INTO basket_probability_envelope VALUES (?, 'P1', 'COMMITTED', '2026-12-28', ?, ?, ?, ?, ?, ?)",
            (
                st,
                outer_contract_ver,
                now_iso,
                now_iso,
                json.dumps({"12°C": 0.6, "13°C": 0.4}),
                json.dumps({"12°C": 0, "13°C": 1}),
                json.dumps(lineage, ensure_ascii=False),
            ),
        )

    live_all_active = C.collect_mos_bayes_live(conn)
    assert live_all_active["served_stations"] == len(stations)
    assert live_all_active["versions"] == {active_seb_ver: len(stations)}
    if live_all_active["zuuu_latest"] is not None:
        assert live_all_active["zuuu_latest"]["posterior_version"] == active_seb_ver

    # Also verify fallback when inner seb_bayes_p1 is absent on one station.
    conn.execute(
        "UPDATE basket_probability_envelope SET lineage_json=? WHERE station_id=?",
        (
            json.dumps(
                {
                    "mos_bayes_evidence_mode": "FULL_SAT_MOS",
                    "mos_bayes_rmax_observation_scope": "ALL_SETTLING_REPORTS_UP_TO_CEILING",
                    "mos_bayes_update_json": json.dumps({}, ensure_ascii=False),
                }
            ),
            stations[0],
        ),
    )
    live_mixed = C.collect_mos_bayes_live(conn)
    assert live_mixed["versions"] == {
        active_seb_ver: len(stations) - 1,
        outer_contract_ver: 1,
    }

    node = shutil.which("node")
    if node:
        mb = C.collect_mos_bayes(live=live_all_active)
        src_03 = (ROOT / "scripts" / "dashboard_assets" / "app_03_health_and_sections.js").read_text(encoding="utf-8")
        payload = {
            "mos_bayes": mb,
            "seb_edge_stop_lane": {"settings": {"brake_mode": "p1_entropy_brake", "brake_entropy_c": 0.025}},
            "model_version_scope": {"p0_ngr_rule": "p0_ngr_v17", "p1_posterior_version": outer_contract_ver},
        }
        script = (
            "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
            "const attr = h;\n"
            "const whenZ = s => String(s || '—');\n"
            "const satelliteCoverage = L => ({satFull:48, satNo:0, satTot:48, satPct:'100%'});\n"
            "const _cardTone = t => t === 'bad' ? 'down' : (t === 'good' ? 'up' : '');\n"
            "const _diagPill = (t, s) => `<span>${s}</span>`;\n"
            f"const D = {json.dumps(payload, ensure_ascii=False)};\n"
            + src_03[src_03.index("function mosBayesBoard(){"):src_03.index("function l2EvalPanel(){")]
            + "\nconst html = mosBayesBoard();\n"
            + "if (html.includes('停留在旧版')) { console.error('FALSE_STALE_WARNING:', html); process.exit(2); }\n"
            + f"if (!html.includes('pill green\">{active_seb_ver} × {len(stations)}')) {{ console.error('MISSING_GREEN_PILL:', html); process.exit(3); }}\n"
        )
        proc = subprocess.run([node], input=script, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stdout + proc.stderr


def test_stage_a_full_anomaly_audit_renders_all_seven_categories_in_node() -> None:
    """Ensure Stage-A whitebox explicitly surfaces all 7 anomaly dimensions across all 4 matrices
    (overreach, pinned-zero & mode inversion, compensation, definition/boundary, sign/physics,
    dead parameters, and internal composites) and renders them in psebPhysicsBoard()."""
    cfg_live = json.loads((ROOT / "config/trading/mos_bayes_production_v1.json").read_text(encoding="utf-8"))
    sb = C._collect_seb_bayes_whitebox(cfg_live)
    assert sb["available"] is True
    aa = sb["anomaly_audit"]
    assert aa["matrices_scanned"] == ["BG_FS", "WX_FS", "BG_MO", "WX_MO"]
    cat_keys = [c["key"] for c in aa["categories"]]
    assert cat_keys == [
        "overreach",
        "pinned_zero",
        "compensation",
        "definition_boundary",
        "sign_physics",
        "dead_params",
        "composites",
    ]
    assert aa["total_count"] >= 7

    # Deduplicated 4-matrix pinned-zero dictionary present on active slots
    slots = {int(r["idx"]): r for r in sb["mean_slots"]}
    assert set(slots[13]["zero_pct_by_matrix"].keys()) == {"BG_FS", "WX_FS", "BG_MO", "WX_MO"}
    assert slots[5]["eligible_ss_count"] == 58  # 29 onshore stations * 2 seasons

    node = shutil.which("node")
    if node:
        src_03 = (ROOT / "scripts" / "dashboard_assets" / "app_03_health_and_sections.js").read_text(encoding="utf-8")
        script = (
            "globalThis.window = globalThis;\n"
            "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
            "const attr = h;\n"
            f"let D = {{ model_version_scope: {{ p1_posterior_version: 'p0_mos_bayes_v10' }}, mos_bayes: {{ available: true, live: {{ hours: 18, pseb_live: {{ stations: [], summary: {{}} }} }}, seb: {json.dumps(sb, ensure_ascii=False)} }} }};\n"
            + src_03[src_03.index("function psebPhysicsBoard(){"):src_03.index("// The newest day of a daily series")]
            + "\nconst html = psebPhysicsBoard();\n"
            + "for (const tok of ['pseb-anomaly-audit', '全维异常显式诊断台', '越位警报', '卡零率与双模配权倒挂', '跨槽/截距代偿与两极撕裂', '定义与日落/钟点边界硬伤', '反号与违反物理单调/相态律', '100% 死参数·死开关与空心通道', '特征函数内部手工拼盘与硬阶跃', 'b2_ua 高空斜率 100% 卡零']) {\n"
            + "  if (!html.includes(tok)) { console.error('ANOMALY_UI_MISSING:', tok); process.exit(2); }\n"
            + "}\n"
            + "console.log('OK_ANOMALY_BOARD_7CAT');\n"
        )
        proc = subprocess.run([node], input=script, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stdout + proc.stderr


