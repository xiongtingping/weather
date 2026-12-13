"""Tests for switching 逐小时实况对预报 temperature reference to P0 + native shape."""
from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import sqlite3
import subprocess
from zoneinfo import ZoneInfo

import pytest

from bayes_basket_target import mos_native_shape as N
from bayes_basket_target import station_day_board as sdb
from bayes_basket_target.regional_point_lane import DDL as REGIONAL_DDL, SYSTEM_IDS

DAY = "2026-11-26"


def _hourly_curve_json(*, peak: float, amplitude: float) -> str:
    pts = {}
    for h in range(0, 25, 3):
        val = peak - amplitude * 0.5 * (1.0 - math.cos((h - 15) * math.pi / 12.0))
        day_part = DAY if h < 24 else "2026-11-27"
        pts[f"{day_part}T{h % 24:02d}:00:00Z"] = round(val, 2)
    return json.dumps(pts, sort_keys=True)


def _setup_conn(*, with_p0: bool = True, with_native: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE basket_probability_envelope (
          envelope_id TEXT PRIMARY KEY,
          stage TEXT NOT NULL,
          checkpoint_id TEXT NOT NULL,
          station_id TEXT NOT NULL,
          event_date TEXT NOT NULL,
          settlement_timezone TEXT NOT NULL,
          decision_at_utc TEXT NOT NULL,
          fresh_until_utc TEXT NOT NULL,
          bucket_ordinals_json TEXT NOT NULL,
          probabilities_json TEXT NOT NULL,
          posterior_version TEXT NOT NULL,
          posterior_sha256 TEXT NOT NULL,
          bridge_sha256 TEXT NOT NULL,
          lineage_json TEXT NOT NULL,
          content_sha256 TEXT NOT NULL,
          state TEXT NOT NULL,
          created_at TEXT NOT NULL
        )
        """
    )
    conn.executescript(REGIONAL_DDL)
    if with_p0:
        ordinals = {"20C": 0, "21C": 1, "22C": 2}
        probs = {"20C": 0.25, "21C": 0.50, "22C": 0.25}  # midpoints [20.0, 21.0, 22.0] -> exact mu_P0 = 21.0°C
        intervals = {"20C": [19.5, 20.5], "21C": [20.5, 21.5], "22C": [21.5, 22.5]}
        lineage = {"bucket_intervals_c_json": json.dumps(intervals)}
        conn.execute(
            """
            INSERT INTO basket_probability_envelope VALUES (
              'env-1', 'P0', 'cp-p0-1', 'ZUUU', ?, 'UTC',
              '2026-11-26T00:00:00Z', '2026-11-26T06:00:00Z',
              ?, ?, 'p0_ngr_v4', ?, ?, ?, ?, 'COMMITTED', '2026-11-26T00:00:00Z'
            )
            """,
            (
                DAY,
                json.dumps(ordinals),
                json.dumps(probs),
                "a" * 64,
                "b" * 64,
                json.dumps(lineage),
                "c" * 64,
            ),
        )
    if with_native:
        for idx, (prod, peak, amp) in enumerate((("IFS_HRES", 25.0, 6.0), ("GFS", 24.0, 8.0))):
            conn.execute(
                """
                INSERT INTO calibration_regional_point_run (
                  regional_point_run_id, ensemble_system_id, station_id, target_local_date,
                  settlement_timezone, run_init_utc, run_cycle_hour, lead_hours_to_local_day_start,
                  forecast_tmax_c, remaining_peak_complete, hours_wanted, hours_covered,
                  hourly_c_json, transport_provider_id, extraction_version, archive_query_at_utc,
                  knowable_at_utc, source_url, schema_version, content_sha256
                ) VALUES (
                  ?, ?, 'ZUUU', ?, 'UTC', '2026-11-25T18:00:00Z', 18,
                  6.0, ?, 1, 8, 8, ?, 'official_native', 'v1',
                  '2026-11-25T23:00:00Z', '2026-11-25T23:00:00Z', 'https://example.test', 'v1', ?
                )
                """,
                (
                    f"reg-{idx}",
                    SYSTEM_IDS[prod],
                    DAY,
                    peak,
                    _hourly_curve_json(peak=peak, amplitude=amp),
                    chr(ord("d") + idx) * 64,
                ),
            )
    conn.commit()
    return conn


def _stub_external(monkeypatch: pytest.MonkeyPatch, *, sat_available: bool = True) -> None:
    times = [f"{DAY}T{h:02d}:00" for h in range(24)]
    om_d1 = [14.0 + 4.0 * math.sin((h - 6) * math.pi / 12.0) for h in range(24)]  # peak 18.0°C (different from P0=21.0)
    om_now = [v + 0.5 for v in om_d1]
    sw_d1 = [max(0.0, 500.0 * math.sin((h - 6) * math.pi / 12.0)) for h in range(24)]
    fake_fc = {
        "available": True,
        "fetched_at_utc": f"{DAY}T13:05:00Z",
        "hourly": {
            "time": times,
            "temperature_2m": om_now,
            "temperature_2m_previous_day1": om_d1,
            "dew_point_2m": [8.0] * 24,
            "dew_point_2m_previous_day1": [7.5] * 24,
            "relative_humidity_2m": [55.0] * 24,
            "relative_humidity_2m_previous_day1": [50.0] * 24,
            "wind_speed_10m": [3.0] * 24,
            "wind_speed_10m_previous_day1": [2.5] * 24,
            "shortwave_radiation": sw_d1,
            "shortwave_radiation_previous_day1": sw_d1,
            "cloud_cover": [20.0] * 24,
            "cloud_cover_low": [10.0] * 24,
            "cloud_cover_previous_day1": [25.0] * 24,
            "precipitation": [0.0] * 24,
        },
    }
    sat_vals = [v if 6 <= h <= 13 else None for h, v in enumerate(sw_d1)]
    monkeypatch.setattr(sdb, "_station_lat_lon", lambda *a, **kw: (30.5785, 103.9471))
    monkeypatch.setattr(sdb, "_open_meteo_hourly", lambda *a, **kw: fake_fc)
    monkeypatch.setattr(
        sdb,
        "_jaxa_hours",
        lambda *a, **kw: {"available": sat_available, "values": sat_vals if sat_available else [None] * 24},
    )
    monkeypatch.setattr(sdb, "_open_meteo_satellite", lambda *a, **kw: {"available": False, "values": [None] * 24})
    monkeypatch.setattr(sdb, "_goes_hours", lambda *a, **kw: {"available": False, "values": [None] * 24})
    monkeypatch.setattr(sdb, "_pre_noon_radiation_forecast", lambda *a, **kw: None)
    monkeypatch.setattr(sdb, "_pre_noon_tmax_forecast", lambda *a, **kw: None)
    monkeypatch.setattr(sdb, "_sun_pct_slope", lambda *a, **kw: None)
    monkeypatch.setattr(sdb, "yday_error_c", lambda *a, **kw: None)


def _sample_metars() -> list[dict]:
    # 00..13 UTC == local UTC on ZUUU test fixture
    rows = []
    for h in range(14):
        temp = 17.5 + 0.4 * h  # at 13h -> 22.7°C (warmer than P0+shape)
        rows.append(
            {
                "valid_at_utc": f"{DAY}T{h:02d}:00:00Z",
                "temp_c": round(temp, 1),
                "dew_c": 8.0,
                "wind_mps": 3.0,
                "cloud_cover": 0.2,
                "cloud_cover_low": 0.1,
                "clouds": ["FEW030"],
                "weathers": [],
                "visibility_m": 10000,
                "precip": False,
            }
        )
    return rows


def test_backend_hourly_vs_forecast_switches_temp_ref_to_p0_native_and_uses_v4_frozen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_external(monkeypatch, sat_available=True)
    monkeypatch.setattr(
        sdb,
        "with_night_intercepts",
        lambda *a, **kw: pytest.fail("native v4 FROZEN_BASE_ONLY must not apply night/M18 intercepts"),
    )
    conn = _setup_conn(with_p0=True, with_native=True)
    zone = ZoneInfo("UTC")
    res = sdb._hourly_vs_forecast(conn, "ZUUU", DAY, zone, _sample_metars(), extras=False)

    assert res["temp_ref_mode"] == N.TEMPERATURE_REFERENCE_MODE_NATIVE
    assert res["temp_ref_p0_mu_c"] == 21.0
    assert res["temp_ref_p0_checkpoint_id"] == "cp-p0-1"
    assert res["temp_ref_native_systems"] == ["GFS", "IFS_HRES"]
    assert res["temp_ref_unavailable_reason"] is None

    by_hour = {r["hour"]: r for r in res["rows"]}
    # Peak of cosine shape at h=15 equals mu_P0=21.0°C, while Open-Meteo temp_c_d1 remains intact (18.0°C)
    assert by_hour[15]["forecast"]["temp_c_p0"] == pytest.approx(21.0, abs=0.05)
    assert by_hour[15]["forecast"]["temp_c_d1"] == pytest.approx(14.0 + 4.0 * math.sin(9 * math.pi / 12.0), abs=0.01)
    assert by_hour[15]["forecast"]["temp_c"] == pytest.approx(by_hour[15]["forecast"]["temp_c_d1"] + 0.5, abs=0.01)

    # Hourly temperature diff compares obs against P0 reference
    diffs_13 = [d for d in by_hour[13]["diffs"] if d["kind"] == "temp"]
    assert len(diffs_13) == 1
    assert "P0 基准" in diffs_13[0]["text"]
    expected_gap = by_hour[13]["obs"]["temp_c"] - by_hour[13]["forecast"]["temp_c_p0"]
    assert f"{abs(expected_gap):.2f}°C" in diffs_13[0]["text"]

    # Composite ΔT runs v4 native FROZEN_BASE_ONLY and keeps OM D1 tmax separately
    cx = res["composite_tmax_shift"]
    assert cx["state"] == "ok"
    assert cx["evidence_mode"] == "FULL_SAT_MOS"
    assert cx["temperature_reference_mode"] == N.TEMPERATURE_REFERENCE_MODE_NATIVE
    assert cx["base_policy"] == "FROZEN_BASE_ONLY"
    assert cx["forecast_tmax_ref_c"] == 21.0
    assert cx["forecast_tmax_d1_c"] == 21.0
    assert cx["om_d1_tmax_c"] == 18.0
    assert cx["native_shape_systems"] == ["GFS", "IFS_HRES"]
    assert cx["p0_checkpoint_id"] == "cp-p0-1"
    assert cx["hour"] == 13
    assert cx["x"]["tdev"] == pytest.approx(round(expected_gap, 2), abs=0.02)
    assert cx["x"]["rmax"] == pytest.approx(round(22.7 - 21.0, 2), abs=0.02)


def test_backend_hourly_vs_forecast_uses_native_metar_only_v4_when_sat_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_external(monkeypatch, sat_available=False)
    conn = _setup_conn(with_p0=True, with_native=True)
    res = sdb._hourly_vs_forecast(conn, "ZUUU", DAY, ZoneInfo("UTC"), _sample_metars(), extras=False)
    cx = res["composite_tmax_shift"]
    assert cx["state"] == "ok"
    assert cx["evidence_mode"] == "METAR_ONLY_NO_SAT"
    assert cx["temperature_reference_mode"] == N.TEMPERATURE_REFERENCE_MODE_NATIVE
    assert cx["base_policy"] == "FROZEN_BASE_ONLY"
    assert cx["forecast_tmax_ref_c"] == 21.0


@pytest.mark.parametrize(
    "with_p0,with_native,expected_reason",
    [
        (False, True, "p0_envelope_missing"),
        (True, False, "MOS_NATIVE_SHAPE_UNAVAILABLE"),
    ],
)
def test_backend_hourly_vs_forecast_fails_closed_to_d1_when_p0_or_shape_missing(
    monkeypatch: pytest.MonkeyPatch,
    with_p0: bool,
    with_native: bool,
    expected_reason: str,
) -> None:
    _stub_external(monkeypatch, sat_available=True)
    # Prevent fallback v1 test path from reading night intercepts on synthetic runtime files
    monkeypatch.setattr(sdb, "with_night_intercepts", lambda fit, *a, **kw: fit)
    conn = _setup_conn(with_p0=with_p0, with_native=with_native)
    res = sdb._hourly_vs_forecast(conn, "ZUUU", DAY, ZoneInfo("UTC"), _sample_metars(), extras=False)
    assert res["temp_ref_mode"] == N.TEMPERATURE_REFERENCE_MODE_OM
    assert res["temp_ref_unavailable_reason"] == expected_reason
    assert res["temp_ref_p0_mu_c"] is None
    assert all("temp_c_p0" not in (r.get("forecast") or {}) for r in res["rows"])
    cx = res["composite_tmax_shift"]
    assert cx["state"] == "ok"
    assert cx["temperature_reference_mode"] == N.TEMPERATURE_REFERENCE_MODE_OM
    assert cx["forecast_tmax_d1_c"] == 18.0


def _extract_js_function(path: Path, name: str) -> str:
    src = path.read_text(encoding="utf-8")
    start = src.index(f"function {name}(")
    brace = src.index("{", start)
    depth = 0
    for i in range(brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start : i + 1]
    raise AssertionError(f"function {name} not closed")


def test_frontend_renders_p0_temp_reference_and_keeps_best_match_separate() -> None:
    node = shutil.which("node")
    if node is None:  # pragma: no cover
        pytest.skip("node is required")
    sky_path = Path("scripts/dashboard_assets/app_06_station_day_sky_mos.js")
    cal_path = Path("scripts/dashboard_assets/app_04_calibration_charts.js")
    core_path = Path("scripts/dashboard_assets/app_05_station_day_core.js")
    harness = (
        """
const sdEsc = s => String(s == null ? '' : s);
const sdN = (v, d) => v == null ? '—' : Number(v).toFixed(d);
const sdSg = (v, d) => (Number(v) >= 0 ? '+' : '−') + Math.abs(Number(v)).toFixed(d);
const sdLocal = s => s || '';
const sdIcon = () => '';
const sdPct = (a, b) => a == null || b == null || b <= 0 ? null : 100 * (a - b) / b;
const sdWarmCls = v => v == null ? '' : v > 0 ? 'sd-warm' : v < 0 ? 'sd-cold' : '';
const sdDeltaT = v => String(v);
const sdSunCard = (icon, title, sub, big, cls, rows, tip) =>
  JSON.stringify({icon, title, sub, big, rows, tip}) + '<!--class="sd-pnl-c sd-sun-c"-->';
const sdSatCloudCell = () => '';
const sdSunRatio = () => '';
const sdSatelliteGap = () => ({word: '', detail: '', failed: false});
const sdSatelliteGapCell = () => '';
const sdSkyTable = (rows, nf, thead) => `<table data-n="${rows.length}">${thead}</table>`;
const sdMosSide = () => '';
const sdModelCard = obj => JSON.stringify(obj);
const sdDayStartMs = () => Date.parse('2026-11-26T00:00:00Z');
const sdTimeTempChart = () => '<svg></svg>';
const sdAxisOpts = () => ({});
const sdBeliefOf = () => ({stage:'P1', mean:21.5});
const sdAgeSpan = () => '';
const SD_COL = {MOS:'#0969da', METAR:'#1f883d'};
const SD_MOS_NAMES = {tdev:'气温差', rmax:'已观测最高温'};
const SD_RAIN4 = {a:['','',''],b:['','',''],c:['','',''],d:['','','']};
"""
        + _extract_js_function(sky_path, "sdSky")
        + "\n"
        + _extract_js_function(cal_path, "sdMosPoints")
        + "\n"
        + _extract_js_function(cal_path, "sdMos")
        + "\n"
        + _extract_js_function(core_path, "sdBestMatch")
        + """
const rows = [
  {hour:12, past:true, sun_elev_deg:35, sat_sw_wm2:400, obs:{temp_c:22.0, dew_c:8.0, rh_pct:50, wind_mps:3, cloud_cover_low:0.1},
   forecast:{sw_d1:400, sw:400, cloud_d1:20, dew_c_d1:7.5, rh_pct_d1:50, wind_mps_d1:2.5, temp_c_p0:20.8, temp_c_d1:18.0, temp_c:24.0, precip_mm:0}, diffs:[]},
  {hour:13, past:true, sun_elev_deg:32, sat_sw_wm2:410, obs:{temp_c:22.7, dew_c:8.0, rh_pct:48, wind_mps:3, cloud_cover_low:0.1},
   forecast:{sw_d1:410, sw:410, cloud_d1:20, dew_c_d1:7.5, rh_pct_d1:50, wind_mps_d1:2.5, temp_c_p0:21.0, temp_c_d1:17.5, temp_c:23.0, precip_mm:0}, diffs:[]},
];
const p0Day = {
  event_date:'2026-11-26',
  market:{stats:{mean_c:21.2}},
  hourly_sky:{
    available:true,
    temp_ref_mode:'P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE',
    temp_ref_p0_mu_c:21.0,
    temp_ref_native_systems:['GFS','IFS_HRES'],
    satellite:{product:'jaxa_ptree_himawari', last_hour:13},
    rows,
    composite_tmax_shift:{
      state:'ok', hour:13, station_fit:true,
      temperature_reference_mode:'P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE',
      base_policy:'FROZEN_BASE_ONLY',
      forecast_tmax_ref_c:21.0, forecast_tmax_d1_c:21.0, om_d1_tmax_c:18.0,
      native_shape_systems:['GFS','IFS_HRES'],
      total_c:0.9, resid_sd_c:0.65, t_df:8,
      parts_c:{rmax:0.7, tdev:0.2}, station_bias_c:0.0,
      x:{tdev:1.7, rh:-2, dew:0.5, wind:0.5, sw:0, rain:0, rmax:1.7},
      buckets:[{bucket:'22C', p:0.62}],
      series:[{hour:12, total_c:0.5, resid_sd_c:0.7, parts_c:{}}, {hour:13, total_c:0.9, resid_sd_c:0.65, parts_c:{}}],
      projection:{points:[]}, past_projections:{},
    },
  },
};
const skyHtml = sdSky(p0Day);
const mosCard = JSON.parse(sdMos(p0Day));
const bmCard = JSON.parse(sdBestMatch(p0Day));

const d1Day = {
  event_date:'2026-11-26',
  hourly_sky:{
    available:true,
    temp_ref_mode:'OPEN_METEO_BEST_MATCH_D1',
    satellite:{product:'jaxa_ptree_himawari', last_hour:13},
    rows: rows.map(r => ({...r, forecast:{...r.forecast, temp_c_p0:undefined}})),
    composite_tmax_shift:{
      state:'ok', hour:13, station_fit:true,
      temperature_reference_mode:'OPEN_METEO_BEST_MATCH_D1',
      forecast_tmax_d1_c:18.0, total_c:0.4, resid_sd_c:0.7,
      parts_c:{tdev:0.4}, station_bias_c:0.0,
      x:{tdev:1.0, rh:0, dew:0, wind:0, sw:0, rain:0},
      series:[{hour:13, total_c:0.4, resid_sd_c:0.7, parts_c:{}}],
      projection:{points:[]}, past_projections:{},
    },
  },
};
const d1SkyHtml = sdSky(d1Day);
console.log(JSON.stringify({skyHtml, mosCard, bmCard, d1SkyHtml}));
"""
    )
    out = subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout.strip())
    sky_html = res["skyHtml"]
    assert "实况（真实观测）：气温对 P0 · 其余对 D1" in sky_html
    assert "气温<small>实况 · P0</small>" in sky_html
    assert "气温 · P0 基准最高温" in sky_html
    assert "P0 中心 21.0" in sky_html
    assert "P0 基准" in sky_html

    mos = res["mosCard"]
    assert mos["tag"] == "看板与生产同基准 · P0 基准"
    assert "P0 中心 21.0°C" in mos["sub"]
    assert "看板与生产同基准" in mos["foot"]

    bm = res["bmCard"]
    assert bm["value"] == "24.0°C"
    assert "提前 1 天那轮是 MOS 的基准" not in bm["foot"]

    d1_html = res["d1SkyHtml"]
    assert "实况（真实观测）：对 D1" in d1_html
    assert "气温<small>实况 · D1</small>" in d1_html


def test_backend_fast_sky_only_preserves_p0_native_temp_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_external(monkeypatch, sat_available=True)
    conn = _setup_conn(with_p0=True, with_native=True)
    zone = ZoneInfo("UTC")
    res = sdb._hourly_vs_forecast(
        conn, "ZUUU", DAY, zone, _sample_metars(), extras=False, fast_sky_only=True
    )

    assert res["temp_ref_mode"] == N.TEMPERATURE_REFERENCE_MODE_NATIVE
    assert res["temp_ref_p0_mu_c"] == 21.0
    assert res["temp_ref_p0_checkpoint_id"] == "cp-p0-1"
    assert res["temp_ref_native_systems"] == ["GFS", "IFS_HRES"]
    assert res["composite_tmax_shift"] is None

    by_hour = {r["hour"]: r for r in res["rows"]}
    assert by_hour[15]["forecast"]["temp_c_p0"] == pytest.approx(21.0, abs=0.05)
    assert by_hour[15]["forecast"]["temp_c_d1"] == pytest.approx(
        14.0 + 4.0 * math.sin(9 * math.pi / 12.0), abs=0.01
    )
    diffs_13 = [d for d in by_hour[13]["diffs"] if d["kind"] == "temp"]
    assert len(diffs_13) == 1
    assert "P0 基准" in diffs_13[0]["text"]


def test_frontend_merge_sky_fast_preserves_p0_reference_and_pre_noon_freeze() -> None:
    node = shutil.which("node")
    if node is None:  # pragma: no cover
        pytest.skip("node is required")
    cal_path = Path("scripts/dashboard_assets/app_04_calibration_charts.js")
    harness = (
        _extract_js_function(cal_path, "sdMetarFreshness")
        + "\n"
        + _extract_js_function(cal_path, "sdCompareMetarFreshness")
        + "\n"
        + _extract_js_function(cal_path, "sdMergeSkyFastIntoDay")
        + """
const tdy = {
  event_date: '2026-12-13',
  metar: [{valid_at_utc: '2026-12-13T02:00:00Z', temp_c: 20.0}],
  hourly_sky: {
    temp_ref_mode: 'P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE',
    temp_ref_p0_mu_c: 23.01,
    temp_ref_p0_checkpoint_id: 'cp-p0',
    temp_ref_native_systems: ['IFS_HRES', 'GFS_HOURLY'],
    forecast_sw_source: 'pre_noon_ssot',
    forecast_sw_mj: 15.2,
    forecast_tmax_c: 24.7,
    forecast_frozen: true,
    composite_tmax_shift: {state: 'ok', total_c: 0.4},
    rows: [{hour: 14, forecast: {temp_c_p0: 23.01, temp_c_d1: 26.1, temp_c: 24.7}}],
  },
};
const fastDegraded = {
  available: true,
  event_date: '2026-12-13',
  built_at_utc: '2026-12-13T03:15:00Z',
  metar: [{valid_at_utc: '2026-12-13T03:00:00Z', temp_c: 21.0}],
  running_high_c: 21.0,
  hourly_sky: {
    temp_ref_mode: 'OPEN_METEO_D1',
    temp_ref_p0_mu_c: null,
    forecast_sw_source: 'hourly_causal',
    forecast_sw_mj: 11.0,
    forecast_tmax_c: 22.0,
    forecast_frozen: false,
    composite_tmax_shift: null,
    rows: [{hour: 14, forecast: {temp_c_d1: 26.1, temp_c: 24.7}}],
  },
};
const merged = sdMergeSkyFastIntoDay(tdy, fastDegraded, '2026-12-13T03:00:00Z');
console.log(JSON.stringify({merged, hourly_sky: tdy.hourly_sky}));
"""
    )
    out = subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout.strip())
    assert res["merged"] is True
    hs = res["hourly_sky"]
    assert hs["temp_ref_mode"] == "P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE"
    assert hs["temp_ref_p0_mu_c"] == 23.01
    assert hs["rows"][0]["forecast"]["temp_c_p0"] == 23.01
    assert hs["forecast_sw_source"] == "pre_noon_ssot"
    assert hs["forecast_tmax_c"] == 24.7
    assert hs["composite_tmax_shift"] == {"state": "ok", "total_c": 0.4}
