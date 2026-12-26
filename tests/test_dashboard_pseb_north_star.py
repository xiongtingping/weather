"""Regression tests for 3-stage (P0 / P_seb / P1) North Star LogScore & OOS45 LogLoss."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import calibration_dashboard as C  # noqa: E402
import refresh_l2_backtest_summary as R  # noqa: E402


def test_center_landing_entry_scores_paired_pseb_core() -> None:
    keys = ["10°C", "11°C", "12°C"]
    cell = {
        "station_id": "EGLC",
        "event_date": "2026-12-20",
        "decision_at_utc": "2026-12-20T12:00:00Z",
        "probabilities": {"10°C": 0.15, "11°C": 0.65, "12°C": 0.20},
        "ordered_keys": keys,
        "key_centers_c": [10.0, 11.0, 12.0],
        "settled_bucket": "11°C",
    }
    pseb = {"10°C": 0.25, "11°C": 0.50, "12°C": 0.25}
    entry = C._center_landing_entry(
        "P1", cell, {("EGLC", "2026-12-20"): 11.0}, pseb_probabilities=pseb,
    )
    assert entry is not None
    assert entry["core"]["nll"] == pytest.approx(-math.log(0.65), abs=1e-12)
    assert "core_pseb" in entry
    assert entry["core_pseb"]["nll"] == pytest.approx(-math.log(0.50), abs=1e-12)
    assert entry["error_pseb"] == pytest.approx(0.0, abs=1e-12)


def test_compute_panel_ll_includes_p0_pseb_p1() -> None:
    panel = {
        "sd_meta": {
            ("EGLC", "2026-10-10"): {
                "winner": 1,
                "ordered": ["10°C", "11°C", "12°C"],
                "p0_probs": {"10°C": 0.30, "11°C": 0.25, "12°C": 0.45},
            }
        },
        "frames": {
            ("EGLC", "2026-10-10", 12): {
                "p0_probs": {"10°C": 0.30, "11°C": 0.25, "12°C": 0.45},
                "pseb_vec": [0.20, 0.50, 0.30],
                "p1_vec": [0.15, 0.60, 0.25],
                "peak_regime": "NORMAL",
                "post_pk_adv": 0.0,
            }
        },
    }
    d = R._compute_panel_ll_and_nwa(panel, {"2026-10-10"}, set())
    assert d["oos45_p0_ll"] == pytest.approx(round(-math.log(0.25), 5))
    assert d["oos45_pseb_ll"] == pytest.approx(round(-math.log(0.50), 5))
    assert d["oos45_p1_ll"] == pytest.approx(round(-math.log(0.60), 5))


@pytest.mark.skipif(not shutil.which("node"), reason="requires node")
def test_north_star_block_renders_three_stages_p0_pseb_p1() -> None:
    src = (ROOT / "scripts/dashboard_assets/app_03_health_and_sections.js").read_text(encoding="utf-8")
    tc_fn = src[src.index("const TREND_COLORS"):src.index("\n// One tooltip for every chart")]
    ns_fn = src[src.index("const GUARDRAIL_MAX_RELATIVE_LOSS"):src.index("\nfunction tablesCorrection(")]
    payload = {
        "scorecard": {"min_event_days": 8},
        "previous_version_windows": {
            "P0": {"current_version": "p0_ngr_v16", "version": "p0_ngr_v15"},
            "P1": {"current_version": "p0_seb_bayes_v36_8", "version": "p0_seb_bayes_v36_7"},
        },
        "model_accuracy_trend": {"version_marks": []},
        "center_landing_version": {
            "stages": [
                {"stage": "P0", "core": {"nll": 1.32, "crps_c": 0.85, "bucket_brier": 0.081, "reliability": 0.002, "resolution": 0.015, "rmse_c": 1.2, "station_days": 40, "event_days": 10}, "core_recent": {"nll": 1.34, "crps_c": 0.86, "bucket_brier": 0.082, "station_days": 20, "event_days": 7}},
                {"stage": "P_seb", "core": {"nll": 0.75, "crps_c": 0.42, "bucket_brier": 0.044, "reliability": 0.001, "resolution": 0.025, "rmse_c": 0.7, "station_days": 40, "event_days": 10}, "core_recent": {"nll": 0.74, "crps_c": 0.41, "bucket_brier": 0.043, "station_days": 20, "event_days": 7}},
                {"stage": "P1", "core": {"nll": 0.70, "crps_c": 0.39, "bucket_brier": 0.040, "reliability": 0.001, "resolution": 0.028, "rmse_c": 0.65, "station_days": 40, "event_days": 10}, "core_recent": {"nll": 0.69, "crps_c": 0.38, "bucket_brier": 0.039, "station_days": 20, "event_days": 7}},
            ]
        },
        "center_landing_previous": {"stages": []},
    }
    ld = {
        "P0": [{"event_date": "2026-12-23", "nll": 1.35}, {"event_date": "2026-12-24", "nll": 1.31}],
        "P_seb": [{"event_date": "2026-12-23", "nll": 0.76}, {"event_date": "2026-12-24", "nll": 0.73}],
        "P1": [{"event_date": "2026-12-23", "nll": 0.71}, {"event_date": "2026-12-24", "nll": 0.69}],
    }
    script = (
        "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
        "const attr = h;\n"
        "const vShort = s => String(s || '—');\n"
        f"const D = {json.dumps(payload, ensure_ascii=False)};\n"
        f"const LD = {json.dumps(ld, ensure_ascii=False)};\n"
        + tc_fn + "\n" + ns_fn + "\n"
        "const landDates = ['2026-12-23', '2026-12-24'];\n"
        "const col = (rows, dts, key) => dts.map(d => { const r = (rows || []).find(x => x.event_date === d); return r && r[key] != null ? r[key] : null; });\n"
        "const out = northStarBlock(LD, landDates, col);\n"
        "if (!out.coreCards.includes('ns-pair ns-3')) { console.error('MISSING_NS3'); process.exit(2); }\n"
        "for (const tok of ['>P0<', '>P_seb<', '>P1<', 'P0 1.31', 'P_seb 0.73', 'P1 0.69']) {\n"
        "  if (!out.coreCards.includes(tok)) { console.error('MISSING_' + tok); process.exit(3); }\n"
        "}\n"
        "console.log('OK');\n"
    )
    proc = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
