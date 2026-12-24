"""Unit tests for single-system width calibration dashboard metrics & UI display (Fix 1)."""
from __future__ import annotations

import json
import math
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import calibration_dashboard as C  # noqa: E402
from bayes_basket_target.native_ensemble_oos import LOGLOSS_REFIT_SPREAD_BOUNDS  # noqa: E402
from tests.dashboard_source import DASHBOARD_ASSETS_DIR  # noqa: E402


def _make_ssot_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE calibration_native_ensemble_activation (
            artifact_id TEXT,
            ensemble_system_id_or_star TEXT,
            station_id TEXT,
            lead_bucket TEXT,
            run_cycle TEXT,
            season_bin TEXT,
            generation INTEGER,
            artifact_kind TEXT,
            authority_scope TEXT,
            valid_from_utc TEXT,
            valid_until_utc TEXT
        );
        CREATE TABLE calibration_native_ensemble_system_artifact (
            system_artifact_id TEXT,
            ensemble_system_id TEXT,
            spread_parameters_json TEXT,
            bias_parameters_json TEXT
        );
        """
    )
    rows = [
        # High static bias (1.4C) with exact debiased calibration (sigma=1.0, spread=0.5, factor=2.0 -> ratio=1.0)
        ("a1", "ECMWF_AIFS_ENS_GLOBAL", "KSFO", "h00_12", "00Z", "TROUGH", 2.0, 0.50, 1.00, 1.40),
        # Factor 3.5x: above old stale 3.0x flag, MUST NOT count as bound hit under real 5.0x cap
        ("a2", "ECMWF_AIFS_ENS_GLOBAL", "KLAX", "h00_12", "00Z", "TROUGH", 3.5, 0.30, 1.05, 1.10),
        # Factor 5.0x: real upper cap hit (counts!)
        ("a3", "ECMWF_AIFS_ENS_GLOBAL", "KDEN", "h00_12", "00Z", "TROUGH", 5.0, 0.25, 1.25, 0.50),
        # Factor 0.5x: real lower floor hit (counts!)
        ("a4", "ECMWF_AIFS_ENS_GLOBAL", "MMMX", "h00_12", "00Z", "TROUGH", 0.5, 1.40, 0.70, 0.20),
    ]
    for idx, (aid, sys_id, st, lead, cyc, season, fac, spr, sig, bias_c) in enumerate(rows, 1):
        raw_rmse = math.hypot(sig, bias_c)
        conn.execute(
            "INSERT INTO calibration_native_ensemble_activation VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (aid, sys_id, st, lead, cyc, season, idx, "NATIVE_ENSEMBLE_SYSTEM_CALIBRATION",
             "PRODUCTION_NO_LIVE_ONLY", "2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO calibration_native_ensemble_system_artifact VALUES (?,?,?,?)",
            (
                aid, sys_id,
                json.dumps({
                    "spread_factor": fac,
                    "train_mean_spread_c": spr,
                    "train_residual_sigma_c": sig,
                    "train_rmse_c": raw_rmse,
                }),
                json.dumps({"bias_c": bias_c}),
            ),
        )
    conn.commit()
    return conn


def test_collect_single_system_width_debiased_ratio_and_real_cap_bounds() -> None:
    conn = _make_ssot_conn()
    try:
        out = C.collect_single_system_width(conn)
    finally:
        conn.close()

    assert out["available"] is True
    assert out["spread_factor_bounds"] == [float(LOGLOSS_REFIT_SPREAD_BOUNDS[0]), float(LOGLOSS_REFIT_SPREAD_BOUNDS[1])]
    assert out["spread_factor_bounds"] == [0.5, 5.0]
    assert len(out["summary"]) == 1
    s = out["summary"][0]
    # True debiased ratio = sigma / (factor * spread) = 1.0 across all 4 rows (never conflated with raw RMSE!)
    assert s["debiased_width_ratio"] == pytest.approx(1.0, abs=1e-6)
    # Raw un-debiased RMSE / sigma is strictly > 1.0 due to static station bias
    assert s["raw_rmse_to_sigma"] > 1.4
    # Only 0.5x and 5.0x hit the true bounds (3.5x MUST NOT count as bound hit)
    assert s["extreme_factor_n"] == 2
    assert "rmse_to_sigma" not in s


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
def test_single_system_width_js_renders_debiased_ratio_and_5x_bounds() -> None:
    node_script = r"""
const fs = require("fs");
const vm = require("vm");
const base = process.argv[1];
const src3 = fs.readFileSync(base + "/app_03_health_and_sections.js", "utf8");
const sandbox = {
  D: {
    p0_ngr: { families: ["ECMWF","ECMWF_AIFS","NOAA_GEFS","NOAA_AIGEFS","DWD_ICON_EPS","ECCC_GEM","GOOGLE_WN3"], theta: { beta_GOOGLE_WN3: 1.6 } },
    single_system_width: {
      available: true,
      spread_factor_bounds: [0.5, 5.0],
      summary: [
        {
          label: "AIFS 集合", system_id: "ECMWF_AIFS_ENS_GLOBAL", lead: "h00_12", fits: 192, stations: 49,
          bias_median: 1.30, bias_sd: 0.70, member_spread_c: 0.50, factor_median: 1.95,
          factor_p10: 1.10, factor_p90: 3.40, extreme_factor_n: 2,
          residual_sigma_c: 1.00, rmse_c: 1.72, debiased_width_ratio: 1.00, raw_rmse_to_sigma: 1.72,
          over_confident_share: 0.85,
        }
      ],
      rows: [],
    },
  },
  window: {},
  document: { body: null, addEventListener: () => {} },
  h: s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]),
  pctS: v => v == null ? "—" : (Number(v) * 100).toFixed(0) + "%",
  _diagPill: (cls, txt) => `<span class="pill ${cls}">${txt}</span>`,
  Date, Math, Number, String, Object, Array, Set, Map, JSON, isFinite, isNaN,
};
vm.runInNewContext(src3, sandbox);
const htmlGood = sandbox.ngrVarianceSection();

// Now inject a genuinely under-calibrated debiased ratio (1.35x) to confirm alert still fires!
sandbox.D.single_system_width.summary[0].debiased_width_ratio = 1.35;
const htmlBad = sandbox.ngrVarianceSection();

console.log(JSON.stringify({ htmlGood, htmlBad }));
"""
    done = subprocess.run(
        ["node", "-e", node_script, str(DASHBOARD_ASSETS_DIR)],
        capture_output=True, text=True, timeout=30,
    )
    assert done.returncode == 0, done.stderr
    res = json.loads(done.stdout)
    good = res["htmlGood"]
    assert "1.00×" in good and "原值RMSE 1.72°C" in good
    assert "原分歧 0.50°C" in good
    assert "校准后宽度全达标" in good
    assert "上游原成员抱团 (≥1.8×，已自动拉宽)" in good
    assert "原抱团" in good
    assert "触界截断 (≤0.5× 或 ≥5×): 2/192 份 (1.0%)" in good
    assert "严重过自信" not in good
    assert "过自信" not in good
    assert "宽度比偏离" not in good
    assert "≥3.0×" not in good

    bad = res["htmlBad"]
    assert "宽度比偏离 [0.85,1.15]×: 1/1 组" in bad
    assert "校准后宽度全达标" not in bad
    assert "过窄" in bad


def test_collect_single_system_width_includes_google_wn3_all_four_leads() -> None:
    conn = _make_ssot_conn()
    conn.executescript(
        """
        CREATE TABLE calibration_station_daily_high_truth (
            station_id TEXT,
            local_date TEXT,
            official_tmax_c REAL,
            source_lane TEXT,
            qc_status TEXT,
            revision_no INTEGER
        );
        CREATE TABLE calibration_regional_point_run (
            ensemble_system_id TEXT,
            station_id TEXT,
            target_local_date TEXT,
            run_init_utc TEXT,
            lead_hours_to_local_day_start REAL,
            forecast_tmax_c REAL,
            remaining_peak_complete INTEGER
        );
        CREATE TABLE calibration_regional_point_run_quantiles (
            ensemble_system_id TEXT,
            station_id TEXT,
            target_local_date TEXT,
            run_init_utc TEXT,
            hourly_p10_json TEXT,
            hourly_p90_json TEXT
        );
        """
    )
    z90_10 = 2.5631031310892007
    # 6 closed days with known bias (+0.5C), debiased residual sigma (1.0C), raw spread (1.0C -> factor 1.0x)
    errs = [-1.0, -1.0, -1.0, +1.0, +1.0, +1.0]  # mean 0, std 1.0
    lead_specs = [
        ("h00_12", 6.0, "18:00:00Z"),
        ("h12_24", 18.0, "06:00:00Z"),
        ("h24_48", 30.0, "18:00:00Z"),
        ("h48_plus", 54.0, "18:00:00Z"),
    ]
    for idx, e in enumerate(errs, 1):
        dy = f"2026-12-0{idx}"
        fc = 20.0
        truth = fc + 0.5 + e
        conn.execute(
            "INSERT INTO calibration_station_daily_high_truth VALUES (?,?,?,?,?,?)",
            ("KSFO", dy, truth, "AWC", "ACCEPTED", 1),
        )
        # Also insert an older lead inside h00_12 (10h vs 6h) to verify dedup picks newest pre-day run!
        conn.execute(
            "INSERT INTO calibration_regional_point_run VALUES (?,?,?,?,?,?,?)",
            ("GOOGLE_WN3_0P05_STAT_MEAN", "KSFO", dy, f"{dy}T00:00:00Z", 10.0, 99.0, 1),
        )
        conn.execute(
            "INSERT INTO calibration_regional_point_run_quantiles VALUES (?,?,?,?,?,?)",
            ("GOOGLE_WN3_0P05_STAT_MEAN", "KSFO", dy, f"{dy}T00:00:00Z",
             json.dumps({"h1": 0.0}), json.dumps({"h1": 100.0})),
        )
        for _lb, lh, suffix in lead_specs:
            rinit = f"2026-12-0{idx}T{suffix}"
            conn.execute(
                "INSERT INTO calibration_regional_point_run VALUES (?,?,?,?,?,?,?)",
                ("GOOGLE_WN3_0P05_STAT_MEAN", "KSFO", dy, rinit, lh, fc, 1),
            )
            p10_v = 19.0
            p90_v = p10_v + 1.0 * z90_10  # exact spread = 1.0C
            conn.execute(
                "INSERT INTO calibration_regional_point_run_quantiles VALUES (?,?,?,?,?,?)",
                ("GOOGLE_WN3_0P05_STAT_MEAN", "KSFO", dy, rinit,
                 json.dumps({"h14": p10_v}), json.dumps({"h14": p90_v})),
            )
    conn.commit()
    try:
        out = C.collect_single_system_width(conn)
    finally:
        conn.close()

    wn3_summary = {s["lead"]: s for s in out["summary"] if s["system_id"] == "GOOGLE_WN3_0P05_STAT_MEAN"}
    assert set(wn3_summary.keys()) == {"h00_12", "h12_24", "h24_48", "h48_plus"}
    for lb, s in wn3_summary.items():
        assert s["label"] == "WN3", lb
        assert s["stations"] == 1
        assert s["fits"] == 1
        assert s["bias_median"] == pytest.approx(0.5, abs=1e-6)
        assert s["member_spread_c"] == pytest.approx(1.0, abs=1e-6)
        assert s["residual_sigma_c"] == pytest.approx(1.0, abs=1e-6)
        assert s["rmse_c"] == pytest.approx(math.hypot(1.0, 0.5), abs=1e-6)
        assert s["factor_median"] == pytest.approx(1.0, abs=1e-6)
        assert s["debiased_width_ratio"] == pytest.approx(1.0, abs=1e-6)
        assert s["raw_rmse_to_sigma"] == pytest.approx(math.hypot(1.0, 0.5), abs=1e-6)
        assert s["extreme_factor_n"] == 0
    wn3_rows = [r for r in out["rows"] if r["system_id"] == "GOOGLE_WN3_0P05_STAT_MEAN"]
    assert len(wn3_rows) == 4
    assert all(r["season"] == "TROUGH" and r["cycle"] == "ALL" for r in wn3_rows)
