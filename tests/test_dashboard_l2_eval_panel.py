"""Unit tests for the read-only L2 evaluation panel card on the calibration dashboard."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import calibration_dashboard as C  # noqa: E402


def _make_archive_db(archive_dir: Path, name: str = "official_l2_frames_2026_12.sqlite") -> Path:
    archive_dir.mkdir(parents=True, exist_ok=True)
    db_path = archive_dir / name
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE official_l2_scope_frames ("
            " station_id TEXT NOT NULL,"
            " event_date TEXT NOT NULL,"
            " slot_utc TEXT NOT NULL,"
            " local_date TEXT,"
            " local_hour INTEGER,"
            " local_minute INTEGER,"
            " settlement_timezone TEXT,"
            " observed_at_utc TEXT NOT NULL,"
            " snapshot_sha256 TEXT NOT NULL,"
            " n_buckets INTEGER NOT NULL,"
            " n_live_asks INTEGER NOT NULL,"
            " buckets_zlib BLOB NOT NULL,"
            " PRIMARY KEY (station_id, event_date, slot_utc))"
        )
        conn.execute(
            "INSERT INTO official_l2_scope_frames VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("EGLC", "2026-12-19", "2026-12-19T04:40Z", "2026-12-19", 4, 40, "Europe/London",
             "2026-12-19T04:40:05Z", "abc", 10, 5, b"x"),
        )
        conn.execute(
            "INSERT INTO official_l2_scope_frames VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("KATL", "2026-12-19", "2026-12-19T04:45Z", "2026-12-18", 23, 45, "America/New_York",
             "2026-12-19T04:45:05Z", "def", 10, 6, b"y"),
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


def test_collect_l2_eval_panel_synced_stale_and_missing(tmp_path: Path) -> None:
    archive_dir = tmp_path / "l2_archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    (archive_dir / "latest_status.json").write_text(json.dumps({
        "schema": "official_l2_archive_status_v1",
        "files": 1,
        "latest_file": "official_l2_frames_2026_12.sqlite",
        "rows": 2,
        "slots": 2,
        "first_slot_utc": "2026-12-19T04:40Z",
        "last_slot_utc": "2026-12-19T04:45Z",
        "size_mb": 0.152,
    }), encoding="utf-8")
    panel_file = tmp_path / "panel.pkl"
    panel_file.write_bytes(b"placeholder")
    prod_cfg = tmp_path / "mos_bayes_production_v1.json"
    prod_cfg.write_text(json.dumps({
        "posterior_version": "p0_seb_bayes_test1",
        "seb_artifact_content_sha256": "11112222333344445555666677778888",
    }), encoding="utf-8")
    manifest = tmp_path / "current.json"
    manifest.write_text(json.dumps({
        "schema": "live_regime_l2_clob_current_manifest_v1",
        "posterior_version": "p0_seb_bayes_test1",
        "artifact_sha256": "11112222333344445555666677778888",
        "feature_profile": "test_profile",
        "panel_path": str(panel_file),
        "built_at_utc": "2026-12-19T04:41:39Z",
        "n_frames": 22462,
        "n_mp_books": 82590,
        "n_frames_fallback": 0,
        "a2_a3_contract_stats": {"n_frames": 22462, "n_a2_applied": 22462, "max_ssot_err": 1.6e-16},
    }), encoding="utf-8")

    bt_path = tmp_path / "backtest_summary.json"
    bt_path.write_text(json.dumps({
        "schema": "live_regime_l2_clob_backtest_summary_v1",
        "protocol": "PROD_MATCH_LAG0",
        "current": {"posterior_version": "p0_seb_bayes_test1", "artifact_sha256": "11112222333344445555666677778888", "j4_act45_oos45": {"n": 569, "wr": 51.1, "pnl": 331.06, "roi": 21.1, "sharpe": 8.1, "max_dd": -72.57}},
        "previous": {"posterior_version": "p0_seb_bayes_prev", "artifact_sha256": "9999", "j4_act45_oos45": {"n": 618, "wr": 46.4, "pnl": 230.79, "roi": 13.9, "sharpe": 6.28, "max_dd": -70.51}},
    }), encoding="utf-8")

    ok = C.collect_l2_eval_panel(manifest_path=manifest, prod_cfg_path=prod_cfg, archive_dir=archive_dir, backtest_path=bt_path)
    assert ok["available"] is True
    assert ok["in_sync"] is True
    assert ok["mismatch_reasons"] == []
    assert ok["artifact_sha256_short"] == "111122223333"
    assert ok["n_frames"] == 22462
    assert ok["n_mp_books"] == 82590
    assert ok["archiver"]["available"] is True
    assert ok["archiver"]["rows"] == 2
    assert ok["archiver"]["slots"] == 2
    assert ok["archiver"]["last_slot_utc"] == "2026-12-19T04:45Z"
    assert ok["backtest"]["available"] is True
    assert ok["backtest"]["in_sync"] is True
    assert ok["backtest"]["current"]["j4_act45_oos45"]["pnl"] == 331.06
    assert ok["backtest"]["previous"]["j4_act45_oos45"]["pnl"] == 230.79

    # Stale SHA256 mismatch
    manifest.write_text(json.dumps({
        "schema": "live_regime_l2_clob_current_manifest_v1",
        "posterior_version": "p0_seb_bayes_test1",
        "artifact_sha256": "aaaabbbbccccddddeeeeffff00001111",
        "panel_path": str(panel_file),
    }), encoding="utf-8")
    stale = C.collect_l2_eval_panel(manifest_path=manifest, prod_cfg_path=prod_cfg, archive_dir=archive_dir, backtest_path=bt_path)
    assert stale["available"] is True
    assert stale["in_sync"] is False
    assert stale["mismatch_reasons"] == ["sha256_mismatch"]
    assert stale["backtest"]["available"] is True
    assert stale["backtest"]["in_sync"] is False

    # Missing panel file + version mismatch
    panel_file.unlink()
    manifest.write_text(json.dumps({
        "posterior_version": "p0_seb_bayes_old",
        "artifact_sha256": "11112222333344445555666677778888",
        "panel_path": str(panel_file),
    }), encoding="utf-8")
    broken = C.collect_l2_eval_panel(manifest_path=manifest, prod_cfg_path=prod_cfg, archive_dir=archive_dir)
    assert broken["in_sync"] is False
    assert set(broken["mismatch_reasons"]) == {"panel_file_missing", "posterior_version_mismatch"}

    # Missing manifest graceful fallback (archiver still visible)
    manifest.unlink()
    miss = C.collect_l2_eval_panel(manifest_path=manifest, prod_cfg_path=prod_cfg, archive_dir=archive_dir, backtest_path=bt_path)
    assert miss["available"] is False
    assert miss["in_sync"] is False
    assert miss["archiver"]["rows"] == 2

    # Strategy config SHA256 drift marks backtest stale even when model SHA256 matches
    lanes_cfg = tmp_path / "strategy_lanes_v1.json"
    lanes_cfg.write_text(json.dumps({"lanes": {"obs_vs_fc_shift": {"forbid_cold_underdog_b": True}, "seb_edge_stop": {}}}), encoding="utf-8")
    panel_file.write_bytes(b"placeholder")
    manifest.write_text(json.dumps({
        "posterior_version": "p0_seb_bayes_test1",
        "artifact_sha256": "11112222333344445555666677778888",
        "panel_path": str(panel_file),
    }), encoding="utf-8")
    bt_path.write_text(json.dumps({
        "schema": "live_regime_l2_clob_backtest_summary_v1",
        "strategy_lanes_sha256": "deadbeef",
        "current": {"posterior_version": "p0_seb_bayes_test1", "artifact_sha256": "11112222333344445555666677778888"},
    }), encoding="utf-8")
    drift = C.collect_l2_eval_panel(manifest_path=manifest, prod_cfg_path=prod_cfg, archive_dir=archive_dir, backtest_path=bt_path, lanes_cfg_path=lanes_cfg)
    assert drift["in_sync"] is True
    assert drift["backtest"]["lanes_in_sync"] is False
    assert drift["backtest"]["in_sync"] is False


def test_collect_l2_eval_panel_resolves_active_strategy_lanes_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bayes_basket_target import strategy_lanes

    archive_dir = tmp_path / "l2_archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    panel_file = tmp_path / "panel.pkl"
    panel_file.write_bytes(b"placeholder")
    prod_cfg = tmp_path / "mos_bayes_production_v1.json"
    prod_cfg.write_text(json.dumps({
        "posterior_version": "p0_seb_bayes_test1",
        "seb_artifact_content_sha256": "11112222333344445555666677778888",
    }), encoding="utf-8")
    manifest = tmp_path / "current.json"
    manifest.write_text(json.dumps({
        "posterior_version": "p0_seb_bayes_test1",
        "artifact_sha256": "11112222333344445555666677778888",
        "panel_path": str(panel_file),
    }), encoding="utf-8")

    v1_cfg = tmp_path / "strategy_lanes_v1.json"
    v2_cfg = tmp_path / "strategy_lanes_v2.json"
    ptr_file = tmp_path / "strategy_lanes_active_pointer.json"
    v1_cfg.write_text(json.dumps({"lanes": {"obs_vs_fc_shift": {"enabled": True}, "seb_edge_stop": {"brake_entropy_c": 0.055}}}), encoding="utf-8")
    v2_cfg.write_text(json.dumps({"lanes": {"obs_vs_fc_shift": {"enabled": True}, "seb_edge_stop": {"brake_entropy_c": 0.062}}}), encoding="utf-8")
    ptr_file.write_text(json.dumps({"config_path": str(v2_cfg)}), encoding="utf-8")

    monkeypatch.delenv(strategy_lanes.ENV_VAR, raising=False)
    monkeypatch.setattr(strategy_lanes, "DEFAULT_PATH", v1_cfg)
    monkeypatch.setattr(strategy_lanes, "ACTIVE_POINTER_PATH", ptr_file)

    v2_sha = C._compute_strategy_lanes_sha256(v2_cfg)
    bt_path = tmp_path / "backtest_summary.json"
    bt_path.write_text(json.dumps({
        "schema": "live_regime_l2_clob_backtest_summary_v1",
        "strategy_lanes_sha256": v2_sha,
        "current": {"posterior_version": "p0_seb_bayes_test1", "artifact_sha256": "11112222333344445555666677778888"},
    }), encoding="utf-8")

    res = C.collect_l2_eval_panel(
        manifest_path=manifest,
        prod_cfg_path=prod_cfg,
        archive_dir=archive_dir,
        backtest_path=bt_path,
    )
    assert res["in_sync"] is True
    assert res["backtest"]["lanes_in_sync"] is True
    assert res["backtest"]["in_sync"] is True
    assert res["backtest"]["strategy_lanes_sha256_short"] == v2_sha[:12]
    assert res["backtest"]["live_lanes_sha256_short"] == v2_sha[:12]


def test_l2_eval_panel_frontend_renders_synced_and_stale() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src_01 = (ROOT / "scripts" / "dashboard_assets" / "app_01_core_and_lanes.js").read_text(encoding="utf-8")
    src_03 = (ROOT / "scripts" / "dashboard_assets" / "app_03_health_and_sections.js").read_text(encoding="utf-8")

    payload = {
        "p0_ngr": {"rule": "p0_ngr_v14", "fleet": {"served": 49, "station_days": 49}, "walk_forward": {"verdict": "PASS", "logscore": {"delta": -0.02}}},
        "mos_bayes": {"available": True, "posterior_version": "p0_seb_bayes_test1", "live": {"served_stations": 48, "total_stations": 48}, "seb": {"available": True, "posterior_version": "p0_seb_bayes_test1", "four_gate": {"available": True, "all_pass": True}}},
        "model_version_scope": {"p0_ngr_rule": "p0_ngr_v14", "p1_posterior_version": "p0_seb_bayes_test1"},
        "seb_edge_stop_lane": {"available": True, "settings": {"enabled": True, "stake_usdc": 3}, "runtime": {}, "evaluations": {"available": False, "total": 0}, "exits": {}},
        "l2_eval_panel": {
            "available": True,
            "in_sync": True,
            "posterior_version": "p0_seb_bayes_test1",
            "live_posterior_version": "p0_seb_bayes_test1",
            "artifact_sha256": "1111222233334444",
            "artifact_sha256_short": "111122223333",
            "live_sha256": "1111222233334444",
            "live_sha256_short": "111122223333",
            "feature_profile": "test_profile",
            "built_at_utc": "2026-12-19T04:41:39Z",
            "n_frames": 22462,
            "n_mp_books": 82590,
            "n_frames_fallback": 0,
            "max_ssot_err": 1.6e-16,
            "mismatch_reasons": [],
            "archiver": {"available": True, "files": 1, "latest_file": "official_l2_frames_2026_12.sqlite", "rows": 176, "slots": 2, "first_slot_utc": "2026-12-19T04:40Z", "last_slot_utc": "2026-12-19T04:45Z", "size_mb": 0.152},
            "backtest": {
                "available": True,
                "in_sync": True,
                "protocol": "PROD_MATCH_LAG0",
                "rule_label": "Option 1",
                "evaluated_at_utc": "2026-12-19T04:45:00Z",
                "disclosure": "5-7 fold discount disclosure",
                "calibration_history": [
                    {"posterior_version": "p0_seb_bayes_v35_1", "label": "v35.1", "oos45_p0_ll": 1.33210, "oos45_p1_ll": 0.70100, "oos45_pseb_ll": 0.74500},
                    {"posterior_version": "p0_seb_bayes_prev", "label": "prev", "oos45_p0_ll": 1.32540, "oos45_p1_ll": 0.69081, "oos45_pseb_ll": 0.73684},
                    {"posterior_version": "p0_seb_bayes_test1", "label": "test1", "oos45_p0_ll": 1.31890, "oos45_p1_ll": 0.67387, "oos45_pseb_ll": 0.71111},
                ],
                "current": {
                    "posterior_version": "p0_seb_bayes_test1",
                    "oos45_p0_ll": 1.31890,
                    "oos45_p1_ll": 0.67387,
                    "oos45_pseb_ll": 0.71111,
                    "nwa_12_14_pct": 1.37,
                    "seb_act45_oos45": {"n": 441, "wr": 53.51, "pnl": 265.46, "roi": 19.94, "sharpe": 7.5, "max_dd": -66.35, "stopped": 16},
                    "j4_act45_oos45": {"n": 569, "wr": 51.1, "pnl": 331.06, "roi": 21.1, "sharpe": 8.1, "max_dd": -72.57},
                    "j4_lanes_act45_oos45": {"OBS_A": {"n": 105, "pnl": 64.07, "roi": 44.0}},
                    "seb_clusters_act45": {"C1": 126.66},
                    "j4_clusters_act45": {"C1": 155.6},
                },
                "previous": {
                    "posterior_version": "p0_seb_bayes_prev",
                    "oos45_p0_ll": 1.32540,
                    "oos45_p1_ll": 0.69081,
                    "oos45_pseb_ll": 0.73684,
                    "nwa_12_14_pct": 34.21,
                    "seb_act45_oos45": {"n": 443, "wr": 49.21, "pnl": 184.93, "roi": 13.81, "sharpe": 5.51, "max_dd": -79.13, "stopped": 34},
                    "j4_act45_oos45": {"n": 618, "wr": 46.4, "pnl": 230.79, "roi": 13.9, "sharpe": 6.28, "max_dd": -70.51},
                    "j4_lanes_act45_oos45": {"OBS_A": {"n": 144, "pnl": 28.87, "roi": 14.2}},
                    "seb_clusters_act45": {"C1": 92.11},
                    "j4_clusters_act45": {"C1": 120.04},
                },
            },
        },
    }
    fn_chain = src_03[src_03.index("function modelChainSummary(){"):src_03.index("function modelAccuracyBoard(){")]
    fn_mos = src_03[src_03.index("function mosBayesBoard(){"):src_03.index("// The newest day of a daily series")]
    fn_seb = src_01[src_01.index("function sebEdgeStopLane(opts){"):src_01.index("const _osRoot = typeof window", src_01.index("function sebEdgeStopLane(opts){"))] if "const _osRoot = typeof window" in src_01[src_01.index("function sebEdgeStopLane(opts){"):] else src_01[src_01.index("function sebEdgeStopLane(opts){"):]

    # Cut sebEdgeStopLane cleanly at its closing brace before the next function.
    seb_start = src_01.index("function sebEdgeStopLane(opts){")
    next_idx = src_01.find("\nfunction ", seb_start + 1)
    fn_seb = src_01[seb_start:next_idx] if next_idx != -1 else src_01[seb_start:]

    script = (
        "const h = s => String(s ?? '').replace(/[&<>\"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[m]));\n"
        "const attr = h;\n"
        "const whenZ = s => String(s || '—');\n"
        "const _osRoot = globalThis;\n"
        "const satelliteCoverage = L => ({satFull:48, satNo:0, satTot:48, satPct:'100%'});\n"
        f"const D = {json.dumps(payload, ensure_ascii=False)};\n"
        + fn_chain + "\n" + fn_mos + "\n" + fn_seb + "\n"
        "const a = modelChainSummary(), m = mosBayesBoard(), b = l2EvalPanel(), c = sebEdgeStopLane({embedded:true});\n"
        "if (m.includes('id=\"l2-eval-panel\"')) { console.error('MOS_SHOULD_NOT_EMBED_L2'); process.exit(8); }\n"
        "if (!a.includes('已同步 · p0_seb_bayes_test1') || !a.includes('联合 +$331')) { console.error('CHAIN_MISSING'); process.exit(2); }\n"
        "if (!b.includes('L2 评估面板') || !b.includes('111122223333') || !b.includes('official_l2_frames_2026_12.sqlite') || !b.includes('+$331.06') || !b.includes('+$230.79') || !b.includes('+$100.27') || !b.includes('5-7 fold discount disclosure') || !b.includes('回测同源') || !b.includes('<details') || !b.includes('<svg') || !b.includes('v35.1→test1 (3版)') || !b.includes('P0_LL') || !b.includes('1.3189') || !b.includes('P_seb_LL') || !b.includes('P1_LL')) { console.error('MOS_MISSING'); process.exit(3); }\n"
        "if (!c.includes('L2面板 已同步·p0_seb_bayes_test1') || !c.includes('+$331.06')) { console.error('LANE_MISSING'); process.exit(4); }\n"
        "D.l2_eval_panel.in_sync = false; D.l2_eval_panel.mismatch_reasons = ['sha256_mismatch']; D.l2_eval_panel.backtest.in_sync = false;\n"
        "const a2 = modelChainSummary(), b2 = l2EvalPanel(), c2 = sebEdgeStopLane({embedded:true});\n"
        "if (!a2.includes('待重刷') || !a2.includes('#l2-eval-panel')) { console.error('STALE_CHAIN_MISSING'); process.exit(5); }\n"
        "if (!b2.includes('sha256_mismatch') || !b2.includes('待重刷') || !b2.includes('回测待重跑')) { console.error('STALE_MOS_MISSING'); process.exit(6); }\n"
        "if (!c2.includes('L2面板 待重刷·p0_seb_bayes_test1')) { console.error('STALE_LANE_MISSING'); process.exit(7); }\n"
        "console.log('OK');\n"
    )
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
