from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest


def test_upstream_history_30d_computes_det_from_envelope_and_first_forecast(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deterministic 30d history uses P0 envelope's p0_ngr_json.f_c mapped on the day's
    canonical bucket intervals, falling back to first_forecast_view's F entry for older days."""
    from bayes_basket_target import station_day_board as sdb

    sdb._UPSTREAM_HIST30_CACHE.clear()

    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE calibration_station_daily_high_truth ("
        "station_id TEXT, local_date TEXT, official_tmax_c REAL, source_lane TEXT, qc_status TEXT, revision_no INTEGER)"
    )
    conn.executemany(
        "INSERT INTO calibration_station_daily_high_truth VALUES (?, ?, ?, 'AWC', 'ACCEPTED', 1)",
        [
            ("ZGGG", "2026-12-22", 14.0),  # envelope hit (det 14.2 -> 14°C)
            ("ZGGG", "2026-12-21", 11.0),  # envelope miss (det 13.6 -> 14°C)
            ("ZGGG", "2026-11-25", 19.0),  # first_forecast hit (det 19.3 -> 19°C)
            ("ZGGG", "2026-11-30", 20.0),  # missing both envelope & first_forecast -> none
        ],
    )

    intervals_json = json.dumps({
        "10°C or below": [None, 10.5],
        "11°C": [10.5, 11.5],
        "12°C": [11.5, 12.5],
        "13°C": [12.5, 13.5],
        "14°C": [13.5, 14.5],
        "15°C or higher": [14.5, None],
    })
    ordinals = {
        "10°C or below": 0,
        "11°C": 1,
        "12°C": 2,
        "13°C": 3,
        "14°C": 4,
        "15°C or higher": 5,
    }
    envelopes = {
        "2026-12-22": {
            "ordinals": ordinals,
            "vector": {"10°C or below": 0.02, "11°C": 0.03, "12°C": 0.05, "13°C": 0.10, "14°C": 0.70, "15°C or higher": 0.10},
            "lineage": {
                "bucket_intervals_c_json": intervals_json,
                "p0_ngr_json": json.dumps({"state": "SERVED", "f_c": 14.2, "centre_terms": {"ensemble_c": 13.8}}),
            },
        },
        "2026-12-21": {
            "ordinals": ordinals,
            "vector": {"10°C or below": 0.05, "11°C": 0.60, "12°C": 0.15, "13°C": 0.10, "14°C": 0.05, "15°C or higher": 0.05},
            "lineage": {
                "bucket_intervals_c_json": intervals_json,
                "p0_ngr_json": json.dumps({
                    "state": "SERVED",
                    "f_c": 13.6,
                    "family_moments": {"ECMWF": [11.2, 0.5], "DWD_ICON_EPS": [11.4, 0.6]},
                    "ens_weights": {"ECMWF": 0.75, "DWD_ICON_EPS": 0.25},
                }),
            },
        },
    }

    monkeypatch.setattr(sdb, "_envelope_head", lambda _c, _st, d_str, _stage: envelopes.get(d_str))
    monkeypatch.setattr(
        sdb,
        "first_forecast_view",
        lambda _st: {
            "days": {
                "2026-11-25": {
                    "methods": {
                        "P0": ["2026-11-23T05:00:00Z", 19.1, "19°C"],
                        "F": ["2026-11-23T05:00:00Z", 19.3, "19°C"],
                    }
                }
            }
        },
    )

    from bayes_basket_target import listing_forecast_f as lf

    monkeypatch.setattr(
        lf,
        "station_day_rungs",
        lambda _c, station_id, event_date, prefer_registry=False: [
            ("18°C or below", None, 18.5),
            ("19°C", 18.5, 19.5),
            ("20°C or higher", 19.5, None),
        ],
    )

    p0_hist, det_hist, ens_hist = sdb._upstream_history_30d(conn, "ZGGG", date(2026, 12, 23))
    conn.close()

    assert len(det_hist["days"]) == 30
    assert det_hist["scored"] == 3
    assert det_hist["hits"] == 2
    assert det_hist["misses"] == 1
    assert det_hist["hit_rate"] == round(2 / 3, 4)

    by_day = {r["date"]: r for r in det_hist["days"]}
    assert by_day["2026-12-22"]["hit"] is True
    assert by_day["2026-12-22"]["det_bucket"] == "14°C"
    assert by_day["2026-12-22"]["source"] == "envelope"
    assert by_day["2026-12-21"]["hit"] is False
    assert by_day["2026-12-21"]["det_bucket"] == "14°C"
    assert by_day["2026-12-21"]["truth_bucket"] == "11°C"
    assert by_day["2026-11-25"]["hit"] is True
    assert by_day["2026-11-25"]["det_bucket"] == "19°C"
    assert by_day["2026-11-25"]["source"] == "first_forecast"
    assert by_day["2026-11-30"]["hit"] is None

    # Global ensemble (mu_E) stats from centre_terms.ensemble_c and family_moments*ens_weights fallback.
    assert len(ens_hist["days"]) == 30
    assert ens_hist["scored"] == 2
    assert ens_hist["hits"] == 2
    assert ens_hist["misses"] == 0
    assert ens_hist["hit_rate"] == 1.0
    ens_by_day = {r["date"]: r for r in ens_hist["days"]}
    assert ens_by_day["2026-12-22"]["ens_bucket"] == "14°C"
    assert ens_by_day["2026-12-22"]["ens_c"] == 13.8
    assert ens_by_day["2026-12-22"]["source"] == "envelope"
    assert ens_by_day["2026-12-21"]["ens_bucket"] == "11°C"
    assert ens_by_day["2026-12-21"]["ens_c"] == 11.25
    assert ens_by_day["2026-11-25"]["hit"] is None

    # P0 stats remain intact in the same single pass.
    assert p0_hist["scored"] == 3
    assert p0_hist["hits"] == 3


def test_det_history_30d_js_renders_grid_and_embeds_in_deterministic_card() -> None:
    node = shutil.which("node")
    if node is None:  # pragma: no cover
        pytest.skip("node is required to render dashboard JS")

    root = Path(__file__).resolve().parents[1]
    if str(root / "scripts") not in sys.path:
        sys.path.insert(0, str(root / "scripts"))
    import calibration_dashboard as C  # noqa: PLC0415

    js_04 = (root / "scripts" / "dashboard_assets" / "app_04_calibration_charts.js").read_text(encoding="utf-8")
    js_05 = (root / "scripts" / "dashboard_assets" / "app_05_station_day_core.js").read_text(encoding="utf-8")

    assert "function sdDetHistory30dBlock(" in js_04
    assert "function sdEnsHistory30dBlock(" in js_04
    assert "sdDetHistory30dBlock()" in js_05
    assert "sdEnsHistory30dBlock()" in js_05
    assert "function sdDetHistory30dBlock(" in C.HTML_TEMPLATE
    assert "function sdEnsHistory30dBlock(" in C.HTML_TEMPLATE

    def _extract_fn(src: str, name: str) -> str:
        start = src.index(f"function {name}(")
        depth, end = 0, None
        for idx in range(src.index("{", start), len(src)):
            depth += {"{": 1, "}": -1}.get(src[idx], 0)
            if depth == 0:
                end = idx + 1
                break
        assert end is not None
        return src[start:end]

    fn_src = _extract_fn(js_04, "sdDetHistory30dBlock") + "\n" + _extract_fn(js_04, "sdEnsHistory30dBlock")

    payload = {
        "det_history_30d": {
            "window_days": 30,
            "scored": 2,
            "hits": 1,
            "misses": 1,
            "hit_rate": 0.5,
            "mae_c": 1.15,
            "bias_c": -0.35,
            "days": [
                {"date": "2026-12-20", "det_bucket": "12°C", "det_c": 11.88, "truth_c": 12.0, "truth_bucket": "12°C", "hit": True, "source": "envelope"},
                {"date": "2026-12-21", "det_bucket": "14°C", "det_c": 13.59, "truth_c": 11.0, "truth_bucket": "11°C", "hit": False, "source": "envelope"},
                {"date": "2026-12-22", "det_bucket": None, "det_c": None, "truth_c": 14.0, "truth_bucket": "14°C", "hit": None, "source": None},
            ],
        },
        "ens_history_30d": {
            "window_days": 30,
            "scored": 2,
            "hits": 2,
            "misses": 0,
            "hit_rate": 1.0,
            "mae_c": 0.42,
            "bias_c": 0.12,
            "days": [
                {"date": "2026-12-20", "ens_bucket": "12°C", "ens_c": 11.95, "truth_c": 12.0, "truth_bucket": "12°C", "hit": True, "source": "envelope"},
                {"date": "2026-12-21", "ens_bucket": "11°C", "ens_c": 11.20, "truth_c": 11.0, "truth_bucket": "11°C", "hit": True, "source": "envelope"},
                {"date": "2026-12-22", "ens_bucket": None, "ens_c": None, "truth_c": 14.0, "truth_bucket": "14°C", "hit": None, "source": None},
            ],
        },
    }
    script = (
        f"const SD = {{data: {json.dumps(payload, ensure_ascii=False)}}};\n"
        "const sdEsc = s => String(s == null ? '' : s);\n"
        "const sdTemp = (v, d) => `${Number(v).toFixed(d)}°C`;\n"
        "const sdTempDiff = (v, d) => `${Number(v).toFixed(d)}°C`;\n"
        "const sdTempSg = (v, d) => `${Number(v) >= 0 ? '+' : ''}${Number(v).toFixed(d)}°C`;\n"
        + fn_src
        + "\nconsole.log(JSON.stringify({det: sdDetHistory30dBlock(), ens: sdEnsHistory30dBlock()}));\n"
    )
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=10, check=True)
    rendered = json.loads(proc.stdout)
    html = rendered["det"]
    assert "近 30 天命中 <b>1/2</b>（50.0%）" in html
    assert "MAE 1.15°C" in html
    assert "偏差 -0.35°C" in html
    assert 'class="sd-p0h-cell hit"' in html
    assert 'class="sd-p0h-cell miss"' in html
    assert 'class="sd-p0h-cell none"' in html
    assert "[最新 F]" in html

    ens_html = rendered["ens"]
    assert "近 30 天命中 <b>2/2</b>（100.0%）" in ens_html
    assert "MAE 0.42°C" in ens_html
    assert "偏差 +0.12°C" in ens_html
    assert "全球集合 μ_E：12°C" in ens_html
    assert "[最新 μ_E]" in ens_html
