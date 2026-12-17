"""Station board P1 card: surface current evidence/satellite mode and satellite
change causes (mode switches, source switches, sky-forcing shifts)."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from bayes_basket_target import station_day_board as board
from tests.dashboard_source import read_dashboard_source

DASHBOARD = read_dashboard_source()


def _js_fn(name: str) -> str:
    start = DASHBOARD.index(f"function {name}(")
    depth = 0
    for idx in range(DASHBOARD.index("{", start), len(DASHBOARD)):
        depth += {"{": 1, "}": -1}.get(DASHBOARD[idx], 0)
        if depth == 0:
            return DASHBOARD[start:idx + 1]
    raise AssertionError(name)


def _js_const(name: str) -> str:
    start = DASHBOARD.index(f"const {name} =")
    end = DASHBOARD.index("};", start) + 2
    return DASHBOARD[start:end]


def _p1_why(
    *,
    runs: dict[str, str] | None = None,
    high: str = "16",
    root: str = "root-1",
    ev_mode: str = "FULL_SAT_MOS",
    sat_mode: str = "FALLBACK_REPUBLISHER",
    sat_prod: str = "eumetsat_lsa_saf_iodc",
    sky: float | None = -0.86,
) -> tuple:
    runs_json = json.dumps(runs or {"DWD_ICON_GLOBAL_EPS": "2026-12-05T12:00:00Z"})
    return (
        runs_json, None, None, high, root,
        None, None, None, None,
        ev_mode, sat_mode, sat_prod, sky,
    )


def test_timeline_cause_reports_satellite_drop_recovery_and_sky_shift() -> None:
    full_sat = _p1_why(ev_mode="FULL_SAT_MOS", sat_mode="FALLBACK_REPUBLISHER", sat_prod="eumetsat_lsa_saf_iodc", sky=-0.03)
    no_sat = _p1_why(ev_mode="METAR_ONLY_NO_SAT", sat_mode="NO_SATELLITE_METAR_ONLY", sat_prod="NONE", sky=-0.05)
    recovered = _p1_why(ev_mode="FULL_SAT_MOS", sat_mode="FALLBACK_REPUBLISHER", sat_prod="eumetsat_lsa_saf_iodc", sky=-0.86)

    assert board._timeline_cause("P1", no_sat, full_sat) == ["丢星降级（卫星＋报文→无卫星）"]
    assert board._timeline_cause("P1", recovered, no_sat) == [
        "卫星恢复（无卫星→卫星＋报文，IODC）",
        "天空强迫 -0.05→-0.86°C",
    ]

    native_back = _p1_why(ev_mode="FULL_SAT_MOS", sat_mode="PRIMARY_NATIVE", sat_prod="jaxa_himawari_l3_swr", sky=-0.84)
    assert board._timeline_cause("P1", native_back, recovered) == ["卫星回切原生 Himawari"]

    sky_only = _p1_why(ev_mode="FULL_SAT_MOS", sat_mode="PRIMARY_NATIVE", sat_prod="jaxa_himawari_l3_swr", sky=-0.40)
    assert board._timeline_cause("P1", sky_only, native_back) == ["天空强迫 -0.84→-0.40°C"]


def test_p1_brief_exposes_evidence_mode_and_sky_forcing() -> None:
    head = {
        "version": "p0_mos_bayes_v10",
        "lineage": {
            "mos_bayes_evidence_mode": "METAR_ONLY_NO_SAT",
            "mos_bayes_sky_forcing_c": -0.0545,
            "mos_satellite_source_mode": "NO_SATELLITE_METAR_ONLY",
            "mos_bayes_update_json": json.dumps({"evidence_hour": 11, "evidence_phase": "MORNING", "math_receipt": {"mu_c": 20.3}}),
        },
    }
    brief = board._p1_brief(head)
    assert brief["evidence_mode"] == "METAR_ONLY_NO_SAT"
    assert brief["sky_forcing_c"] == pytest.approx(-0.0545)

    seb_head = {
        "version": "p0_seb_bayes_v1",
        "lineage": {
            "mos_bayes_evidence_mode": "METAR_ONLY_NO_SAT",
            "mos_satellite_source_mode": "NO_SATELLITE_METAR_ONLY",
            "mos_bayes_update_json": json.dumps({
                "evidence_hour": 12,
                "evidence_phase": "MIDDAY",
                "delta_total_c": 1.20147,
                "forecast_tmax_c": 20.24968,
                "seb_bayes_p1": {
                    "solar_phase": "growth",
                    "tau": 0.36888,
                    "w_seb": 0.46086,
                    "mu_fut_c": 21.44767,
                    "sigma_fut_c": 1.12808,
                    "nu": 11.1376,
                    "rad_forcing_c": 0.11241,
                    "wind_forcing_c": 0.0,
                    "p_peak_locked": 0.00046,
                    "sky_forcing_c": 0.11241,
                },
                "math_receipt": {"mu_c": 21.45115},
            }),
            "source_lane": "madis_hfmetar",
            "report_type": "ASOS_HF",
        },
    }
    seb_brief = board._p1_brief(seb_head)
    assert seb_brief["probability_method"] == "P0_SEB_BAYES"
    assert seb_brief["seb"]["solar_phase"] == "growth"
    assert seb_brief["seb"]["w_seb"] == pytest.approx(0.46086)
    assert seb_brief["seb"]["mu_fut_c"] == pytest.approx(21.44767)
    assert seb_brief["sky_forcing_c"] == pytest.approx(0.11241)
    assert seb_brief["obs_source_lane"] == "madis_hfmetar"
    assert seb_brief["obs_report_type"] == "ASOS_HF"


def test_p1_card_renders_current_mode_and_satellite_cause_in_js() -> None:
    node = shutil.which("node")
    if node is None:  # pragma: no cover
        pytest.skip("node is required")

    script = (
        "const SD = {data: {timezone: 'Asia/Shanghai'}};\n"
        "const SD_RECENT_OPEN = new Set();\n"
        "const sdEsc = s => String(s == null ? '' : s).replace(/[&<>\"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'})[c]);\n"
        "const sdN = (v, d) => Number(v).toFixed(d);\n"
        "const sdSg = (v, d) => (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(Number(v)).toFixed(d);\n"
        "const sdTemp = (v, d) => v == null ? '—' : Number(v).toFixed(d) + '°C';\n"
        "const sdTempV = (v, d) => v == null ? '—' : Number(v).toFixed(d);\n"
        "const sdTempSg = (v, d) => v == null ? '—' : sdSg(v, d) + '°C';\n"
        "const sdTempDiff = (v, d) => v == null ? '—' : Number(v).toFixed(d) + '°C';\n"
        "const sdTempDiffV = (v, d) => v == null ? '—' : sdSg(v, d) + '°C';\n"
        "const sdPc = (v, d) => (Number(v) * 100).toFixed(d) + '%';\n"
        "const sdWarmCls = v => v > 0 ? 'up' : 'down';\n"
        "const sdLocal = t => String(t).slice(5, 16);\n"
        + _js_const("SD_MOS_SAT_NAME") + "\n"
        + _js_const("SD_MOS_OBS_NAME") + "\n"
        + _js_const("SD_SEB_PHASE_LABEL") + "\n"
        + _js_fn("sdMosSatName") + "\n"
        + _js_fn("sdMosObsName") + "\n"
        + _js_fn("sdIsSebP1") + "\n"
        + _js_fn("sdIsProdP1") + "\n"
        + _js_fn("sdSebPhaseLabel") + "\n"
        + _js_fn("sdMosModeLabel") + "\n"
        + _js_fn("sdMosSatCorner") + "\n"
        + _js_fn("sdMosSatInline") + "\n"
        + _js_fn("sdMoveBox") + "\n"
        + _js_fn("sdStageMove") + "\n"
        + _js_fn("sdMv") + "\n"
        + _js_fn("sdWhyRow") + "\n"
        + _js_fn("sdFormatCauseCell") + "\n"
        + _js_fn("sdRecentTable") + "\n"
        + _js_fn("sdRecentRuns") + "\n"
        + """
        const eNoSat = {probability_method: 'P0_MOS_BAYES', evidence_mode: 'METAR_ONLY_NO_SAT', satellite_source_mode: 'NO_SATELLITE_METAR_ONLY', obs_source_lane: 'awc', obs_report_type: 'METAR', sky_forcing_c: -0.05};
        const ePreDawn = {probability_method: 'P0_SEB_BAYES', evidence_mode: 'METAR_ONLY_NO_SAT', satellite_source_mode: 'PRE_DAWN_NO_SATELLITE', obs_source_lane: 'madis_hfmetar', obs_report_type: 'ASOS_HF'};
        const ePrimary = {probability_method: 'P0_SEB_BAYES', evidence_mode: 'FULL_SAT_MOS', satellite_source_mode: 'PRIMARY_NATIVE', satellite_selected_product: 'noaa_goes_abi_l2_dsrf', obs_source_lane: 'asos_1min', sky_forcing_c: 0.42};
        const eFallback = {probability_method: 'P0_MOS_BAYES', evidence_mode: 'FULL_SAT_MOS', satellite_source_mode: 'FALLBACK_REPUBLISHER', satellite_primary_product: 'jaxa_himawari_l3_swr', satellite_selected_product: 'eumetsat_lsa_saf_iodc', sky_forcing_c: -0.86};
        const eSeb = {
          version: 'p0_seb_bayes_v1',
          probability_method: 'P0_SEB_BAYES',
          evidence_mode: 'METAR_ONLY_NO_SAT',
          satellite_source_mode: 'NO_SATELLITE_METAR_ONLY',
          evidence_hour: 12,
          delta_total_c: 1.20,
          forecast_tmax_c: 20.25,
          running_high_c: 18.0,
          sky_forcing_c: 0.11,
          excluded: ['15°C or below', '16°C', '17°C'],
          seb: {solar_phase: 'growth', tau: 0.37, w_seb: 0.46, mu_fut_c: 21.45, sigma_fut_c: 1.13, nu: 11.1, rad_forcing_c: 0.11, wind_forcing_c: 0.0, p_peak_locked: 0.0005},
          stage_move: {root_stage: 'P0', delta_c: 1.20, pre: {mean_c: 20.25, mode: '20°C', mode_p: 0.33}, post: {mean_c: 21.45, mode: '21°C', mode_p: 0.40}, buckets: [{bucket: '21°C', pre: 0.28, post: 0.40}]},
        };
        const day = {event_date: '2026-12-06', timeline: [
          {stage: 'P1', at_utc: '2026-12-06T03:26:34Z', evidence_mode: 'METAR_ONLY_NO_SAT', stats: {mode: '21°C', mode_p: 0.391}, vector: {'21°C': 0.391, '19°C': 0.056}, cause: ['新报文']},
          {stage: 'P1', at_utc: '2026-12-06T03:27:00Z', evidence_mode: 'FULL_SAT_MOS', stats: {mode: '19°C', mode_p: 0.360}, vector: {'21°C': 0.065, '19°C': 0.360}, cause: ['卫星恢复（无卫星→卫星＋报文，IODC）', '天空强迫 -0.05→-0.86°C']},
        ]};
        console.log(JSON.stringify({
          cornerNoSat: sdMosSatCorner(eNoSat),
          cornerPreDawn: sdMosSatCorner(ePreDawn),
          cornerPrimary: sdMosSatCorner(ePrimary),
          cornerFallback: sdMosSatCorner(eFallback),
          cornerSeb: sdMosSatCorner(eSeb),
          inlineFallback: sdMosSatInline(eFallback),
          inlinePrimary: sdMosSatInline(ePrimary),
          moveSeb: sdStageMove(eSeb, 'P1'),
          recent: sdRecentRuns(day, 'P1'),
        }));
        """
    )
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    assert "当前使用：AWC METAR（无卫星降级）" in res["cornerNoSat"]
    assert "当前使用：MADIS 5分钟 ASOS（06:00 前无需卫星）" in res["cornerPreDawn"]
    assert '<div class="sd-sat-native-badge"' in res["cornerPrimary"] and ">当前使用：NOAA GOES（原生）</div>" in res["cornerPrimary"]
    assert "卫星＋报文" not in res["cornerPrimary"]
    assert "卫星＋报文" not in res["cornerFallback"]
    assert '<div class="sd-sat-fallback-badge"' in res["cornerFallback"] and ">当前使用：备选 EUMETSAT IODC（Open-Meteo）</div>" in res["cornerFallback"]
    assert '<div class="sd-sat-nosat-badge"' in res["cornerFallback"] and ">主源 JAXA Himawari（原生） 不可用</div>" in res["cornerFallback"]
    assert "升温期 · τ 37% · w_seb 46%" in res["cornerSeb"]
    assert "当前使用：METAR（无卫星降级）" in res["cornerSeb"]
    assert "备选 EUMETSAT IODC（Open-Meteo）" in res["inlineFallback"] and "天空强迫" in res["inlineFallback"] and "−0.86°C" in res["inlineFallback"]
    assert "卫星＋报文" not in res["inlineFallback"]
    assert "当前使用 <b>NOAA GOES（原生）</b>" in res["inlinePrimary"]
    assert "SEB 贝叶斯挪" in res["moveSeb"] and '<th class="sd-cmv-th-post">p1</th>' in res["moveSeb"]
    assert "sd-seb-kpi" in res["moveSeb"] and "锁顶概率" in res["moveSeb"] and "21.45±1.13°C" in res["moveSeb"]
    assert "卫星恢复（无卫星→卫星＋报文，IODC）" in res["recent"]
    assert "sd-recent-wide" in res["recent"]
    assert "触发原因与具体变动" in res["recent"]
    assert "sd-rc-why" in res["recent"]
    assert "sd-mode-nosat-tag" in res["recent"] and "sd-mode-sat-tag" in res["recent"]

    # Verify concrete P1 detailed cause breakdown replaces vague '新报文' / '前序阶段更新'
    base_meta = {
        "ev_h": 8, "rep_type": "METAR", "fc_c": 7.73, "mu_fut_c": 7.80,
        "tau": 0.006, "w_seb": 0.48, "p_lock": 0.17,
        "rad_c": 0.0, "wind_c": 0.0, "ua_c": 0.02, "ent_c": 0.0,
        "pi_brk": 0.10, "pi_adv": 0.0, "rmax_c": 6.0,
    }
    obs_meta = {
        **base_meta,
        "ev_h": 9, "mu_fut_c": 7.62, "tau": 0.028, "rad_c": -0.11, "pi_adv": 0.05,
    }
    dummy_why = ("{}", None, None, "6", "root-1", None, None, None, None, "FULL_SAT_MOS", "PRIMARY_NATIVE", "himawari_l1b_heliosat_v1", "0.0")
    c_obs = board._timeline_cause("P1", dummy_why, dummy_why, p1_now=obs_meta, p1_prev=base_meta)
    assert c_obs[0] == "09:00 整点报"
    assert any("物理中心 7.80→7.62°C (-0.18°)" in x for x in c_obs)
    assert any("辐射 +0.00→-0.11°C" in x for x in c_obs)
    assert any("平流突破 0%→5%" in x for x in c_obs)

    c_quiet = board._timeline_cause("P1", dummy_why, dummy_why, p1_now=base_meta, p1_prev=base_meta)
    assert c_quiet == ["定时巡检复算（实况与物理输入未变）"]

    p0_why = dummy_why[:4] + ("root-2",) + dummy_why[5:]
    c_p0 = board._timeline_cause(
        "P1", p0_why, dummy_why,
        p1_now={**base_meta, "fc_c": 7.60}, p1_prev=base_meta,
        p0_root_cause=["IFS 00Z→06Z"],
    )
    assert c_p0[0] == "P0 根更新（IFS 00Z→06Z；盘前基准 7.73→7.60°C）"


def test_p1_t8_hero_card_and_p1_brief_render_s3_fusion_and_cloud_break() -> None:
    v23_head = {
        "version": "p0_seb_bayes_v23",
        "lineage": {
            "mos_bayes_evidence_mode": "FULL_SAT_MOS",
            "mos_satellite_source_mode": "PRIMARY_NATIVE",
            "mos_satellite_selected_product": "jaxa_himawari_l3_swr",
            "hard_excluded_buckets": "8°C,9°C",
            "reported_high_c": "10.0",
            "mos_bayes_update_json": json.dumps({
                "evidence_hour": 13,
                "evidence_phase": "peak",
                "delta_total_c": -0.35,
                "forecast_tmax_c": 10.65,
                "geometry": {"ordered_buckets": ["8°C", "9°C", "10°C", "11°C", "12°C"]},
                "seb_bayes_p1": {
                    "solar_phase": "peak",
                    "tau": 0.68,
                    "w_seb": 0.62,
                    "mu_fut_c": 10.12,
                    "sigma_fut_c": 0.64,
                    "mu_fut_eff_c": 10.12,
                    "sigma_fut_eff_c": 0.48,
                    "mixture_mu_lock_c": 10.12,
                    "mixture_mu_break_c": 10.71,
                    "mixture_pi_break": 0.237,
                    "mixture_dmu_break_c": 0.59,
                    "mixture_mu_adv_c": 11.05,
                    "mixture_pi_adv": 0.124,
                    "mixture_dmu_adv_c": 0.93,
                    "a2floor_w_tail": 0.005,
                    "rho_effective": 0.61,
                    "b0_index": 2,
                    "nu": 6.4,
                    "p_peak_locked": 0.753,
                    "raw_expected_tmax_c": 10.38,
                    "lam_lin": 0.017,
                    "rad_forcing_c": 0.14,
                    "wind_forcing_c": -0.02,
                    "upper_air_forcing_c": 0.08,
                },
                "math_receipt": {"mu_c": 10.38},
            }),
            "source_lane": "awc",
            "report_type": "METAR",
        },
    }
    brief = board._p1_brief(v23_head)
    seb_b = brief["seb"]
    assert seb_b["is_v11"] is True
    assert seb_b["mixture_mu_lock_c"] == pytest.approx(10.12)
    assert seb_b["mixture_mu_break_c"] == pytest.approx(10.71)
    assert seb_b["mixture_pi_break"] == pytest.approx(0.237)
    assert seb_b["mixture_dmu_break_c"] == pytest.approx(0.59)
    assert seb_b["mixture_mu_adv_c"] == pytest.approx(11.05)
    assert seb_b["mixture_pi_adv"] == pytest.approx(0.124)
    assert seb_b["mixture_dmu_adv_c"] == pytest.approx(0.93)
    assert seb_b["a2floor_w_tail"] == pytest.approx(0.005)
    assert seb_b["rho_effective"] == pytest.approx(0.61)
    assert seb_b["b0_bucket"] == "10°C"
    assert seb_b["lam_lin"] == pytest.approx(0.017)

    node = shutil.which("node")
    if node is None:  # pragma: no cover
        pytest.skip("node is required")

    script = (
        "const D = {p0_mos_bayes_version: 'p0_seb_bayes_v23'};\n"
        "const SD = {data: {timezone: 'Asia/Shanghai'}};\n"
        "const SD_COL = {P1: '#0f766e'};\n"
        "const SD_RECENT_OPEN = new Set();\n"
        "const sdEsc = s => String(s == null ? '' : s).replace(/[&<>\"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'})[c]);\n"
        "const sdN = (v, d) => Number(v).toFixed(d);\n"
        "const sdSg = (v, d) => (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(Number(v)).toFixed(d);\n"
        "const sdTemp = (v, d) => v == null ? '—' : Number(v).toFixed(d) + '°C';\n"
        "const sdTempV = (v, d) => v == null ? '—' : Number(v).toFixed(d);\n"
        "const sdTempSg = (v, d) => v == null ? '—' : sdSg(v, d) + '°C';\n"
        "const sdTempDiff = (v, d) => v == null ? '—' : Number(v).toFixed(d) + '°C';\n"
        "const sdTempDiffV = (v, d) => v == null ? '—' : sdSg(v, d) + '°C';\n"
        "const sdPc = (v, d) => (Number(v) * 100).toFixed(d) + '%';\n"
        "const sdTemperature = v => v == null ? '—' : Number(v).toFixed(2) + '°C';\n"
        "const sdWarmCls = v => v > 0 ? 'up' : 'down';\n"
        "const sdLocal = t => String(t).slice(5, 16);\n"
        "const sdAgeSpan = () => '';\n"
        "const sdTrendBadge = () => '';\n"
        "const sdContinuousModeC = () => 10.42;\n"
        "const sdStageTrend = () => '';\n"
        "const sdSideTempStrip = () => '';\n"
        "const sdFoldRecent = () => '';\n"
        + _js_const("SD_MOS_SAT_NAME") + "\n"
        + _js_const("SD_MOS_OBS_NAME") + "\n"
        + _js_const("SD_SEB_PHASE_LABEL") + "\n"
        + _js_fn("sdMosSatName") + "\n"
        + _js_fn("sdMosObsName") + "\n"
        + _js_fn("sdIsSebP1") + "\n"
        + _js_fn("sdIsProdP1") + "\n"
        + _js_fn("sdSebPhaseLabel") + "\n"
        + _js_fn("sdMosModeLabel") + "\n"
        + _js_fn("sdMosSatCorner") + "\n"
        + _js_fn("sdMosSatInline") + "\n"
        + _js_fn("sdStageVersionTag") + "\n"
        + _js_fn("sdBucketTempOrder") + "\n"
        + _js_fn("sdMoveBox") + "\n"
        + _js_fn("sdStageMove") + "\n"
        + _js_fn("sdMv") + "\n"
        + _js_fn("sdWhyRow") + "\n"
        + _js_fn("sdFormatCauseCell") + "\n"
        + _js_fn("sdRecentTable") + "\n"
        + _js_fn("sdRecentRuns") + "\n"
        + _js_fn("_sdTriPickBuckets") + "\n"
        + _js_fn("_sdTriBuildFrames") + "\n"
        + _js_fn("_sdTriComputeLayout") + "\n"
        + _js_fn("_sdTriRenderSvgInner") + "\n"
        + _js_fn("_sdTriFootMetaHtml") + "\n"
        + _js_fn("sdP1TriDistChart") + "\n"
        + _js_fn("sdP1HeroCard") + "\n"
        + """
        const dayV11 = {
          event_date: '2026-12-11',
          market: {stats: {mean_c: 10.60}},
          timeline: [
            {
              stage: 'P1', at_utc: '2026-12-11T04:34:00Z', evidence_mode: 'FULL_SAT_MOS',
              stats: {mean_c: 10.61, mode: '11°C', mode_p: 0.48},
              vector: {'9°C': 0.02, '10°C': 0.35, '11°C': 0.48, '12°C': 0.15},
              p0_vector: {'9°C': 0.12, '10°C': 0.31, '11°C': 0.41, '12°C': 0.16},
              seb_vector: {'9°C': 0.0, '10°C': 0.42, '11°C': 0.46, '12°C': 0.12},
              p1_meta: {ev_h: 12, mu_fut_c: 10.55, w_seb: 0.52, p_lock: 0.42},
              cause: ['12:00 整点报'],
            },
            {
              stage: 'P1', at_utc: '2026-12-11T05:34:00Z', evidence_mode: 'FULL_SAT_MOS',
              stats: {mean_c: 10.43, mode: '10°C', mode_p: 0.6427},
              vector: {'9°C': 0.0, '10°C': 0.6427, '11°C': 0.2834, '12°C': 0.0739},
              p0_vector: {'9°C': 0.12, '10°C': 0.31, '11°C': 0.41, '12°C': 0.16},
              seb_vector: {'9°C': 0.0, '10°C': 0.753, '11°C': 0.2144, '12°C': 0.0326},
              p1_meta: {ev_h: 13, mu_fut_c: 10.12, w_seb: 0.62, p_lock: 0.753},
              cause: ['13:00 整点报', '物理中心 10.55→10.12°C (-0.43°)'],
            },
          ],
          stages: {
            P1: {
              version: 'p0_seb_bayes_v23',
              probability_method: 'P0_SEB_BAYES',
              evidence_mode: 'FULL_SAT_MOS',
              satellite_source_mode: 'PRIMARY_NATIVE',
              satellite_selected_product: 'jaxa_himawari_l3_swr',
              decided_at_utc: '2026-12-11T05:34:00Z',
              evidence_hour: 13,
              evidence_phase: 'peak',
              delta_total_c: -0.35,
              forecast_tmax_c: 10.65,
              running_high_c: 10.0,
              excluded: ['8°C', '9°C'],
              vector: {'8°C': 0.0, '9°C': 0.0, '10°C': 0.6427, '11°C': 0.2834, '12°C': 0.0739},
              stats: {mean_c: 10.43, median_c: 10.31, mode: '10°C', mode_p: 0.6427, mean_bucket: '10°C'},
              seb: {
                is_v11: true, solar_phase: 'peak', tau: 0.68, w_seb: 0.62,
                mu_fut_c: 10.12, sigma_fut_c: 0.64, sigma_fut_eff_c: 0.48,
                mixture_mu_lock_c: 10.12, mixture_mu_break_c: 10.71,
                mixture_pi_break: 0.237, mixture_dmu_break_c: 0.59,
                mixture_mu_adv_c: 11.05, mixture_pi_adv: 0.124, mixture_dmu_adv_c: 0.93,
                rho_effective: 0.61, b0_bucket: '10°C', nu: 6.4,
                p_peak_locked: 0.753, raw_expected_tmax_c: 10.38,
                lam_lin: 0.017, k_dis_cold_term: 0.25,
                rad_forcing_c: 0.14, wind_forcing_c: -0.02, upper_air_forcing_c: 0.08,
              },
              stage_move: {
                root_stage: 'P0', delta_c: -0.22,
                pre: {mean_c: 10.65, mode: '11°C', mode_p: 0.41},
                post: {mean_c: 10.43, mode: '10°C', mode_p: 0.6427},
                buckets: [
                  {bucket: '9°C', pre: 0.12, seb: 0.0, post: 0.0},
                  {bucket: '10°C', pre: 0.31, seb: 0.753, post: 0.6427},
                  {bucket: '11°C', pre: 0.41, seb: 0.2144, post: 0.2834},
                  {bucket: '12°C', pre: 0.16, seb: 0.0326, post: 0.0739},
                ],
              },
            },
          },
        };
        const dayV11Calm = JSON.parse(JSON.stringify(dayV11));
        dayV11Calm.stages.P1.seb.mixture_pi_break = 0.0;
        dayV11Calm.stages.P1.seb.mixture_dmu_break_c = 0.0;
        dayV11Calm.stages.P1.seb.mixture_mu_break_c = 10.12;
        dayV11Calm.stages.P1.seb.mixture_pi_adv = 0.0;
        dayV11Calm.stages.P1.seb.mixture_dmu_adv_c = 0.0;
        dayV11Calm.stages.P1.seb.mixture_mu_adv_c = 10.12;
        const dayV9 = JSON.parse(JSON.stringify(dayV11));
        dayV9.stages.P1.version = 'p0_seb_bayes_v9';
        delete dayV9.stages.P1.seb.is_v11;
        delete dayV9.stages.P1.seb.mixture_pi_break;
        delete dayV9.stages.P1.seb.mixture_dmu_break_c;
        delete dayV9.stages.P1.seb.mixture_mu_lock_c;
        delete dayV9.stages.P1.seb.mixture_mu_break_c;
        delete dayV9.stages.P1.seb.mixture_pi_adv;
        delete dayV9.stages.P1.seb.mixture_dmu_adv_c;
        delete dayV9.stages.P1.seb.mixture_mu_adv_c;
        console.log(JSON.stringify({v11: sdP1HeroCard(dayV11), calm: sdP1HeroCard(dayV11Calm), v9: sdP1HeroCard(dayV9)}));
        """
    )
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    h11, h_calm, h9 = res["v11"], res["calm"], res["v9"]
    # V23 three-state plain-Chinese assertions
    assert "sd-p1-hero-title" in h11
    assert 'class="sd-p1-stageb-prot"' in h11 and 'data-has-server="1"' in h11
    assert "SEB-BSM 三态融合（10 标量 · 零气象补丁）" in h11
    assert "零单站特权" in h11
    assert "有效温度桶（已排除已超低温桶）" in h11 and "有效 <b>3</b> 桶" in h11 and "已排除 <b>2</b> 桶" in h11
    assert "盘前预报权重" in h11 and "38%" in h11 and "盘中实况权重" in h11 and "62%" in h11
    assert "防极端归零保底" in h11 and "1.7%" in h11
    assert "破云冲高风险" in h11 and "23.7%" in h11 and "10.12°C → 10.71°C" in h11
    assert "平流突破风险" in h11 and "12.4%" in h11 and "10.12°C → 11.05°C" in h11
    assert "冷否决保护" not in h11  # hidden on v11+ even if k_dis_cold_term is set
    assert "不散云预期" not in h11 and "不散云" not in h11
    assert "text-decoration:line-through" in h11 and ">已排除<" in h11
    assert ">保底桶<" in h11 and ">头号桶<" in h11
    assert "物理预期最高温" in h11 and "维持 → 破云 / 平流" in h11 and "10.1 → 10.7 / 11.1°C" in h11 and "封顶概率" in h11 and "白天进度 · 证据" in h11
    # P0 / P_seb / P1 interactive comparison chart with dynamic timeline controls
    assert "sd-tri-box" in h11
    assert "P0 · P_seb · P1 分桶概率分布对比" in h11
    assert "▶ 播放演变" in h11 and "sd-tri-slider" in h11 and "2/2" in h11
    assert 'data-s="p0"' in h11 and 'data-s="seb"' in h11 and 'data-s="p1"' in h11
    # Quiescent v23: single crisp 2-decimal 综合物理中心 without arrow
    assert "当前无破云/平流突破 · 单一剧本" in h_calm
    assert "<span>综合物理中心</span><b>10.12°C</b>" in h_calm
    assert "综合中心 → 若破云" not in h_calm and "不散云预期" not in h_calm
    # Source file contains zero 不散云预期
    from pathlib import Path
    assert "不散云预期" not in (Path(__file__).resolve().parents[1] / "scripts/dashboard_assets/app_04_calibration_charts.js").read_text(encoding="utf-8")
    # Legacy v9 still shows cold-veto protection when k_dis_cold_term > 0.005
    assert "冷否决保护" in h9
    assert "SEB-BSM 三态融合" not in h9

