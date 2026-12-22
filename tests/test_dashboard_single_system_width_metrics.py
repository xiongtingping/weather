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
          label: "AIFS 集合", system_id: "ECMWF_AIFS_ENS_GLOBAL", lead: "h00_12", stations: 49,
          bias_median: 1.30, bias_sd: 0.70, member_spread_c: 0.50, factor_median: 1.95,
          factor_p10: 1.10, factor_p90: 3.40, extreme_factor_n: 2,
          residual_sigma_c: 1.00, rmse_c: 1.72, debiased_width_ratio: 1.00, raw_rmse_to_sigma: 1.72,
          over_confident_share: 0.85,
        }
      ],
      rows: [],
    },
  },
  document: { body: null, addEventListener: () => {} },
  h: s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]),
  pctS: v => v == null ? "—" : (Number(v) * 100).toFixed(0) + "%",
  _diagPill: (cls, txt) => `<span class="pill ${cls}">${txt}</span>`,
  Date, Math, Number, String, Object, Array, Set, Map, JSON, isFinite, isNaN,
};
vm.runInNewContext(src3, sandbox);
const htmlGood = sandbox.singleSystemWidth();

// Now inject a genuinely under-calibrated debiased ratio (1.35x) to confirm alert still fires!
sandbox.D.single_system_width.summary[0].debiased_width_ratio = 1.35;
const htmlBad = sandbox.singleSystemWidth();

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
    assert "去偏宽度比 σ/(k·分歧) 偏离理想" not in good
    assert "≤0.5× 或 ≥5×" in good
    assert "≥3.0×" not in good
    assert "原值 RMSE（未去偏）" in good

    bad = res["htmlBad"]
    assert "去偏宽度比 σ/(k·分歧) 偏离理想 [0.85,1.15]×: 1/1 组 (最大 1.35×)" in bad
    assert "过窄" in bad
