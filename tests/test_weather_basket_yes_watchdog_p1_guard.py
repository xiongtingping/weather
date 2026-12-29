"""Regression tests for watchdog P1/ResidentMOS blackout detection, 90s restart timeout, and dashboard red alert."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import calibration_dashboard as cd  # noqa: E402
import weather_basket_yes_watchdog as W  # noqa: E402


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _setup_watchdog_env(tmp_path: Path, monkeypatch, *, now_ep: float) -> tuple[Path, Path]:
    plist = tmp_path / "svc.plist"
    plist.write_text("<plist/>", encoding="utf-8")
    status_path = tmp_path / "weather_basket_yes_status.json"
    mos_dir = tmp_path / "mos_bayes_production"
    mos_dir.mkdir(parents=True, exist_ok=True)
    mos_status_path = mos_dir / "status.json"

    monkeypatch.setattr(W.time, "time", lambda: now_ep)
    monkeypatch.setattr(W, "SERVICE_PLIST", plist)
    monkeypatch.setattr(W, "MANUAL_STOP_FLAG", tmp_path / "manual.flag")
    monkeypatch.setattr(W, "WATCHDOG_STATUS_PATH", tmp_path / "wd.json")
    monkeypatch.setattr(W, "STATUS_PATH", status_path)
    monkeypatch.setattr(W, "_cold_offload_running", lambda: False)
    monkeypatch.setattr(W, "_launchd_service_state", lambda _uid: (True, 82540))
    return status_path, mos_status_path


def test_watchdog_uses_90s_timeout_and_handles_timeout_expired_cleanly(tmp_path, monkeypatch) -> None:
    now_ep = 1_800_000_000.0
    status_path, _ = _setup_watchdog_env(tmp_path, monkeypatch, now_ep=now_ep)
    status_path.write_text(
        json.dumps({
            "started_at": _iso(now_ep - 900.0),
            "heartbeat_at": _iso(now_ep - 300.0),
        }),
        encoding="utf-8",
    )

    observed_timeouts: list[float] = []

    def fake_timeout_run(cmd, **kw):
        observed_timeouts.append(float(kw.get("timeout") or 0.0))
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kw.get("timeout", 90.0), stderr="slow_status_confirm")

    monkeypatch.setattr(W.subprocess, "run", fake_timeout_run)
    res = W.check_and_recover()
    assert observed_timeouts == [90.0]
    assert res["action"] == "restart_timeout"
    assert res["reason"] == "heartbeat_stale_300s"
    assert "TimeoutExpired:90s" in str(res.get("stderr") or "")


def test_watchdog_detects_fatal_mos_json_structure_cap_and_enforces_30m_cooldown(tmp_path, monkeypatch) -> None:
    """Replays the 2026-12-28 v38.0 596KB artifact `physical_json_structure_cap` silent P1 blackout."""
    now_ep = 1_800_000_000.0
    status_path, mos_status_path = _setup_watchdog_env(tmp_path, monkeypatch, now_ep=now_ep)
    status_path.write_text(
        json.dumps({
            "started_at": _iso(now_ep - 600.0),
            "heartbeat_at": _iso(now_ep - 5.0),
            "fast_react": {"at_utc": _iso(now_ep - 500.0)},
        }),
        encoding="utf-8",
    )
    mos_status_path.write_text(
        json.dumps({
            "at_utc": _iso(now_ep - 10.0),
            "errors": {
                "KORD": "ContractError:physical_json_structure_cap",
                "KLGA": "ContractError:physical_json_structure_cap",
                "KATL": "ContractError:physical_json_structure_cap",
                "KSEA": "ContractError:physical_json_structure_cap",
            },
            "ready": [],
            "pending": [],
        }),
        encoding="utf-8",
    )

    calls: list[list[str]] = []
    monkeypatch.setattr(
        W.subprocess,
        "run",
        lambda cmd, **kw: (calls.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr="")),
    )

    r1 = W.check_and_recover()
    assert r1["mos_p1_health"] == "red"
    assert r1["action"] == "restarted_on_mos_p1_stall"
    assert "mos_p1_fatal_error_4st_physical_json_structure_cap" == r1["reason"]
    assert len(calls) == 1
    assert "watchdog_mos_p1_fatal_error_4st_physical_json_structure_cap" in calls[0]

    # 6 minutes later (past 5m warmup, inside 30m MOS cooldown): keeps red alert without thrashing NWP cursor
    monkeypatch.setattr(W.time, "time", lambda: now_ep + 360.0)
    status_path.write_text(
        json.dumps({
            "started_at": _iso(now_ep + 10.0),
            "heartbeat_at": _iso(now_ep + 355.0),
            "fast_react": {"at_utc": _iso(now_ep - 500.0)},
        }),
        encoding="utf-8",
    )
    mos_status_path.write_text(
        json.dumps({
            "at_utc": _iso(now_ep + 350.0),
            "errors": {
                "KORD": "ContractError:physical_json_structure_cap",
                "KLGA": "ContractError:physical_json_structure_cap",
                "KATL": "ContractError:physical_json_structure_cap",
            },
            "ready": [],
            "pending": [],
        }),
        encoding="utf-8",
    )
    r2 = W.check_and_recover()
    assert r2["mos_p1_health"] == "red"
    assert r2["action"] == "mos_p1_alert_throttled"
    assert len(calls) == 1


def test_watchdog_ignores_benign_midnight_rollover_missing_bounds(tmp_path, monkeypatch) -> None:
    now_ep = 1_800_000_000.0
    status_path, mos_status_path = _setup_watchdog_env(tmp_path, monkeypatch, now_ep=now_ep)
    status_path.write_text(
        json.dumps({
            "started_at": _iso(now_ep - 1200.0),
            "heartbeat_at": _iso(now_ep - 5.0),
            "fast_react": {"at_utc": _iso(now_ep - 60.0)},
        }),
        encoding="utf-8",
    )
    # 8 European stations rolling past local midnight before first METAR arrives
    mos_status_path.write_text(
        json.dumps({
            "at_utc": _iso(now_ep - 12.0),
            "errors": {
                f"EGP{i}": "ContractError:mos_runtime_canonical_bounds_missing"
                for i in range(8)
            },
            "ready": ["RKSI"],
            "pending": [],
        }),
        encoding="utf-8",
    )

    calls: list[list[str]] = []
    monkeypatch.setattr(
        W.subprocess,
        "run",
        lambda cmd, **kw: (calls.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr="")),
    )
    res = W.check_and_recover()
    assert res["action"] == "healthy"
    assert res["mos_p1_health"] == "green"
    assert calls == []


def test_watchdog_detects_p1_commit_drought_and_stale_mos_thread(tmp_path, monkeypatch) -> None:
    now_ep = 1_800_000_000.0
    status_path, mos_status_path = _setup_watchdog_env(tmp_path, monkeypatch, now_ep=now_ep)
    calls: list[list[str]] = []
    monkeypatch.setattr(
        W.subprocess,
        "run",
        lambda cmd, **kw: (calls.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr="")),
    )

    # Case A: ResidentMOS poll thread stopped updating status.json (>600s)
    status_path.write_text(
        json.dumps({
            "started_at": _iso(now_ep - 900.0),
            "heartbeat_at": _iso(now_ep - 5.0),
            "fast_react": {"at_utc": _iso(now_ep - 700.0)},
        }),
        encoding="utf-8",
    )
    mos_status_path.write_text(
        json.dumps({"at_utc": _iso(now_ep - 750.0), "errors": {}, "ready": [], "pending": []}),
        encoding="utf-8",
    )
    r_stale = W.check_and_recover()
    assert r_stale["mos_p1_health"] == "red"
    assert r_stale["reason"] == "mos_status_stale_750s"
    assert r_stale["action"] == "restarted_on_mos_p1_stall"

    # Reset watchdog state to test Case B: P1 commit drought (>2400s) while mos_status is fresh
    (tmp_path / "wd.json").unlink(missing_ok=True)
    status_path.write_text(
        json.dumps({
            "started_at": _iso(now_ep - 3600.0),
            "heartbeat_at": _iso(now_ep - 5.0),
            "fast_react": {"at_utc": _iso(now_ep - 3000.0)},
        }),
        encoding="utf-8",
    )
    mos_status_path.write_text(
        json.dumps({"at_utc": _iso(now_ep - 20.0), "errors": {}, "ready": [], "pending": []}),
        encoding="utf-8",
    )
    r_drought = W.check_and_recover()
    assert r_drought["mos_p1_health"] == "red"
    assert r_drought["reason"] == "mos_p1_commit_stale_3000s"
    assert r_drought["action"] == "restarted_on_mos_p1_stall"


def test_dashboard_production_health_surfaces_mos_p1_blackout_in_red() -> None:
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    healthy_status = {
        "started_at": "2026-12-28T00:00:00Z",
        "heartbeat_at": now_iso,
        "fast_react": {"at_utc": now_iso},
        "production": {
            "ok": True,
            "state": "committed",
            "worker_checked_at": now_iso,
            "committed_scope_count": 5,
            "blocked_scope_count": 0,
            "stage_timings_ms": {"cycle_total": 12000.0},
        },
    }
    broken_mos = {
        "at_utc": now_iso,
        "errors": {
            "KORD": "ContractError:physical_json_structure_cap",
            "KLGA": "ContractError:physical_json_structure_cap",
            "KATL": "ContractError:physical_json_structure_cap",
        },
    }
    out_red = cd._production_health(healthy_status, mos_status=broken_mos)
    assert out_red["production_health"] == "red"
    assert "P1/ResidentMOS 异常断流" in out_red["production_note"]
    assert "physical_json_structure_cap" in out_red["production_note"]

    benign_mos = {
        "at_utc": now_iso,
        "errors": {"EGLC": "ContractError:mos_runtime_canonical_bounds_missing"},
    }
    out_green = cd._production_health(healthy_status, mos_status=benign_mos)
    assert out_green["production_health"] == "green"

    no_commit_status = {k: v for k, v in healthy_status.items() if k != "fast_react"}
    out_no_commit = cd._production_health(no_commit_status, mos_status=benign_mos)
    assert out_no_commit["production_health"] == "red"
    assert "零信封提交" in out_no_commit["production_note"]

