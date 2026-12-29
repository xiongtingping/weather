"""Regression tests for multi-service & internal-lane self-recovery mechanisms (2026-12-29)."""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from bayes_basket_target import mos_bayes_runtime as M  # noqa: E402
import calibration_dashboard as cd  # noqa: E402
import weather_basket_yes_watchdog as W  # noqa: E402


def _iso(epoch: float) -> str:
    return (
        datetime.fromtimestamp(epoch, tz=timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


@pytest.fixture(scope="module")
def daemon():
    spec = importlib.util.spec_from_file_location(
        "weather_basket_yes_daemon_self_recovery_20261229",
        ROOT / "scripts" / "weather_basket_yes_daemon.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _DummyFuture:
    def __init__(self, result=None, done=False):
        self._result = result
        self._done = done

    def done(self):
        return self._done

    def result(self):
        return self._result


class _DummyPool:
    def __init__(self):
        self.shutdown_called = False

    def submit(self, fn, *args, **kwargs):
        return _DummyFuture(result={"source": {}}, done=False)

    def shutdown(self, wait=False, **kwargs):
        self.shutdown_called = True


def _bare_resident(stations: dict[str, dict]) -> M.ResidentMOS:
    r = object.__new__(M.ResidentMOS)
    r.config = {"stations": stations}
    r.ready = {}
    r.pending = {}
    r.last = {}
    r.last_attempt = {}
    r.errors = {}
    r.retry_after = {}
    r._seed_order = {}
    r._obs_woken = set()
    r._rerun_after_pending = set()
    r._past_peak_frozen = {}
    r._wake_event = threading.Event()
    r._stop_event = threading.Event()
    r._stopped = False
    r._status_write_lock = threading.Lock()
    r._last_config_check = 0.0
    r.last_status = 0.0
    r.status_identity = None
    r.last_jaxa_schedule = 1e18
    r.last_quota_check = 1e18
    r.quota_rebuild = None
    r.quota_retry_after = 0.0
    r.lock = threading.Lock()
    r.pool = _DummyPool()
    return r


def test_resident_mos_reload_config_in_place_and_thread_safe_status_write(
    tmp_path: Path, monkeypatch
) -> None:
    """Fixes 03:41Z ``mos_status_unreadable:JSONDecodeError`` and 08:13Z 29-station
    ``seb_p1_artifact_digest_pinned_mismatch`` blackout on config/artifact cutovers."""
    monkeypatch.setattr(M, "RUNTIME", tmp_path)
    r = _bare_resident({"KORD": {"settlement_timezone": "America/Chicago"}})
    r.ready["KORD"] = {"content_sha256": "old"}
    r.pending["KORD"] = _DummyFuture(done=False)
    r.errors["KORD"] = "ContractError:seb_p1_artifact_digest_pinned_mismatch"
    r.errors["KLGA"] = "ContractError:MOS_SOURCE_DEADLINE"

    new_cfg = {
        "stations": {
            "KORD": {"settlement_timezone": "America/Chicago"},
            "KLGA": {"settlement_timezone": "America/New_York"},
        }
    }
    assert r.reload_config(new_cfg, cfg_sig=(12345, 999)) is True
    assert r.config is new_cfg
    assert r._config_mtime_sig == (12345, 999)
    assert r.ready == {}
    assert "KORD" in r._rerun_after_pending
    # Digest-mismatch errors are cleared immediately; unrelated station errors remain truthful
    assert "KORD" not in r.errors
    assert r.errors.get("KLGA") == "ContractError:MOS_SOURCE_DEADLINE"

    # Concurrent poll() calls from 6 threads must never collide on status.tmp or corrupt status.json
    parse_errors: list[Exception] = []

    def _hammer_poll(idx: int) -> None:
        for step in range(15):
            with r.lock:
                r.errors["KLGA"] = f"step_{idx}_{step}"
            r.last_status = 0.0
            r.poll()
            try:
                doc = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
                assert doc["schema"] == "mos_bayes_runtime_status_v1"
            except Exception as exc:  # noqa: BLE001
                parse_errors.append(exc)

    threads = [threading.Thread(target=_hammer_poll, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert parse_errors == []

    # Stopping an instance halts its pool and stops any late status overwrite
    r.stop()
    assert r._stopped is True
    assert r.pool.shutdown_called is True


def test_readonly_hosted_sweep_failure_fast_backoff_preserves_writer_sweeps(daemon) -> None:
    """Fixes fit_p0_ngr / fit_stage_b waiting 24h after a transient timeout_killed,
    while keeping SSOT-writing sweeps strictly on their full interval."""
    # 1) Read-only 24h sweep (fit_p0_ngr, domain="none"): 30m -> 1h -> 2h -> reset on ok
    entry = None
    expected_delays = (1800.0, 3600.0, 7200.0)
    for streak, exp_delay in enumerate(expected_delays, start=1):
        entry = daemon.hosted_sweep_clock_entry(
            entry,
            {"state": "timeout_killed", "duration_sec": 1800.0},
            name="fit_p0_ngr",
            now_utc="2026-12-28T12:20:00Z",
        )
        assert entry["readonly_failure_streak"] == streak
        boot_outcome = daemon.hosted_sweep_boot_outcome(entry)
        assert (
            daemon.hosted_sweep_interval_after(
                boot_outcome, 86400.0, name="fit_p0_ngr"
            )
            == exp_delay
        )

    ok_entry = daemon.hosted_sweep_clock_entry(
        entry,
        {"state": "ok", "duration_sec": 2.0},
        name="fit_p0_ngr",
        now_utc="2026-12-28T12:55:00Z",
    )
    assert "readonly_failure_streak" not in ok_entry
    assert (
        daemon.hosted_sweep_interval_after(
            daemon.hosted_sweep_boot_outcome(ok_entry), 86400.0, name="fit_p0_ngr"
        )
        == 86400.0
    )

    # 2) SSOT writer sweeps (and unnamed 2-arg calls) keep full interval on timeout/failure
    writer_entry = daemon.hosted_sweep_clock_entry(
        None,
        {"state": "timeout_killed", "duration_sec": 1800.0},
        name="capture_noaa_conus_forward",
        now_utc="2026-12-28T12:20:00Z",
    )
    assert "readonly_failure_streak" not in writer_entry
    assert (
        daemon.hosted_sweep_interval_after(
            daemon.hosted_sweep_boot_outcome(writer_entry),
            21600.0,
            name="capture_noaa_conus_forward",
        )
        == 21600.0
    )
    assert daemon.hosted_sweep_interval_after({"state": "timeout_killed"}, 21600.0) == 21600.0


def test_awc_fast_lane_worker_ensure_alive_respawns_dead_thread_with_backoff(
    daemon, tmp_path: Path
) -> None:
    worker = daemon.AwcFastLaneWorker(tmp_path / "dummy.db", config={})
    spawned: list[str] = []

    class _DeadThread:
        def is_alive(self) -> bool:
            return False

    class _LiveThread:
        def is_alive(self) -> bool:
            return True

    worker.thread = _DeadThread()  # type: ignore[assignment]

    def _fake_start() -> None:
        spawned.append("started")
        worker.thread = _LiveThread()  # type: ignore[assignment]

    worker.start = _fake_start  # type: ignore[method-assign]
    assert worker.ensure_alive(now_mono=100.0, backoff_sec=30.0) is True
    assert spawned == ["started"]
    assert worker.snapshot()["restarts"] == 1

    # Dies again inside 30s backoff -> throttled; past 30s -> respawns cleanly
    worker.thread = _DeadThread()  # type: ignore[assignment]
    assert worker.ensure_alive(now_mono=115.0, backoff_sec=30.0) is False
    assert worker.ensure_alive(now_mono=135.0, backoff_sec=30.0) is True
    assert worker.snapshot()["restarts"] == 2


def test_watchdog_macos_sleep_wake_grace_prevents_false_kill_and_recovers_if_still_hung(
    tmp_path: Path, monkeypatch
) -> None:
    """Replays today's 08:04:39Z ``heartbeat_stale_4499s`` post-sleep false kill."""
    plist = tmp_path / "svc.plist"
    plist.write_text("<plist/>", encoding="utf-8")
    status_path = tmp_path / "weather_basket_yes_status.json"
    mos_dir = tmp_path / "mos_bayes_production"
    mos_dir.mkdir(parents=True, exist_ok=True)
    mos_status_path = mos_dir / "status.json"

    now_box = [1_800_000_000.0]
    monkeypatch.setattr(W.time, "time", lambda: now_box[0])
    monkeypatch.setattr(W, "SERVICE_PLIST", plist)
    monkeypatch.setattr(W, "MANUAL_STOP_FLAG", tmp_path / "manual.flag")
    monkeypatch.setattr(W, "WATCHDOG_STATUS_PATH", tmp_path / "wd.json")
    monkeypatch.setattr(W, "STATUS_PATH", status_path)
    monkeypatch.setattr(W, "_cold_offload_running", lambda: False)
    monkeypatch.setattr(W, "_launchd_service_state", lambda _uid: (True, 61949))

    calls: list[list[str]] = []
    monkeypatch.setattr(
        W.subprocess,
        "run",
        lambda cmd, **kw: (calls.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr="")),
    )

    # Tick 1 before sleep: healthy
    t0 = now_box[0]
    status_path.write_text(
        json.dumps({
            "started_at": _iso(t0 - 3600.0),
            "heartbeat_at": _iso(t0 - 5.0),
            "fast_react": {"at_utc": _iso(t0 - 30.0)},
        }),
        encoding="utf-8",
    )
    mos_status_path.write_text(
        json.dumps({"at_utc": _iso(t0 - 10.0), "errors": {}, "ready": [], "pending": []}),
        encoding="utf-8",
    )
    r0 = W.check_and_recover()
    assert r0["action"] == "healthy"
    assert calls == []

    # Tick 2 immediately after 4500s macOS sleep: daemon hasn't had a CPU slice yet
    now_box[0] = t0 + 4500.0
    r_wake = W.check_and_recover()
    assert r_wake["action"] == "healthy_wake_grace"
    assert "macos_sleep_wake_grace:heartbeat_stale_" in str(r_wake["reason"])
    assert calls == []

    # Tick 3 (+30s): daemon writes fresh heartbeat, MOS status still catching up -> still protected
    now_box[0] = t0 + 4530.0
    status_path.write_text(
        json.dumps({
            "started_at": _iso(t0 - 3600.0),
            "heartbeat_at": _iso(now_box[0] - 2.0),
            "fast_react": {"at_utc": _iso(t0 - 30.0)},
        }),
        encoding="utf-8",
    )
    r_wake_mos = W.check_and_recover()
    assert r_wake_mos["action"] == "healthy_wake_grace"
    assert "macos_sleep_wake_grace:mos_status_stale_" in str(r_wake_mos["reason"])
    assert calls == []

    # Explicit fatal ContractErrors are NEVER masked even inside wake grace
    mos_status_path.write_text(
        json.dumps({
            "at_utc": _iso(now_box[0] - 1.0),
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
    r_fatal = W.check_and_recover()
    assert r_fatal["action"] == "restarted_on_mos_p1_stall"
    assert len(calls) == 1

    # Past 90s wake grace, a genuinely frozen heartbeat IS restarted
    now_box[0] = t0 + 4620.0
    status_path.write_text(
        json.dumps({
            "started_at": _iso(t0 - 3600.0),
            "heartbeat_at": _iso(t0 - 5.0),
        }),
        encoding="utf-8",
    )
    r_expired = W.check_and_recover()
    assert r_expired["action"] == "restarted_on_stall"
    assert len(calls) == 2


def test_watchdog_recovers_stalled_internal_supply_lanes_with_30m_cooldown(
    tmp_path: Path, monkeypatch
) -> None:
    plist = tmp_path / "svc.plist"
    plist.write_text("<plist/>", encoding="utf-8")
    status_path = tmp_path / "weather_basket_yes_status.json"
    nwp_rot = tmp_path / "runtime" / "bayes_basket_target_nwp" / "rotation_state.json"
    nwp_rot.parent.mkdir(parents=True, exist_ok=True)

    now_ep = 1_800_000_000.0
    monkeypatch.setattr(W.time, "time", lambda: now_ep)
    monkeypatch.setattr(W, "SERVICE_PLIST", plist)
    monkeypatch.setattr(W, "MANUAL_STOP_FLAG", tmp_path / "manual.flag")
    monkeypatch.setattr(W, "WATCHDOG_STATUS_PATH", tmp_path / "wd.json")
    monkeypatch.setattr(W, "STATUS_PATH", status_path)
    monkeypatch.setattr(W, "_cold_offload_running", lambda: False)
    monkeypatch.setattr(W, "_launchd_service_state", lambda _uid: (True, 90228))

    calls: list[list[str]] = []
    monkeypatch.setattr(
        W.subprocess,
        "run",
        lambda cmd, **kw: (calls.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr="")),
    )

    # Healthy heartbeat + P1, but NWP rotation stopped 5000s (>4500s) while uptime is 2000s (>900s)
    status_path.write_text(
        json.dumps({
            "started_at": _iso(now_ep - 2000.0),
            "heartbeat_at": _iso(now_ep - 5.0),
            "fast_react": {"at_utc": _iso(now_ep - 40.0)},
        }),
        encoding="utf-8",
    )
    nwp_rot.write_text(
        json.dumps({"updated_at_utc": _iso(now_ep - 5000.0), "catalog_scope_count": 135}),
        encoding="utf-8",
    )
    r1 = W.check_and_recover()
    assert r1["supply_lanes_health"] == "red"
    assert r1["action"] == "restarted_on_supply_stall"
    assert r1["reason"] == "supply_nwp_rotation_stopped_5000s"
    assert len(calls) == 1

    # Inside 30m supply cooldown: reports supply_lane_alert_throttled without thrashing
    r2 = W.check_and_recover()
    assert r2["action"] == "supply_lane_alert_throttled"
    assert len(calls) == 1


def test_watchdog_supervises_and_recovers_peer_core_services_without_touching_resident(
    tmp_path: Path, monkeypatch
) -> None:
    plist = tmp_path / "com.weather.weather_basket_yes.plist"
    plist.write_text("<plist/>", encoding="utf-8")
    (tmp_path / "com.weather.market_ws.plist").write_text("<plist/>", encoding="utf-8")
    (tmp_path / "com.weather.clob_order_service.plist").write_text("<plist/>", encoding="utf-8")

    status_path = tmp_path / "weather_basket_yes_status.json"
    ws_hb = tmp_path / "market_ws_heartbeat.json"
    now_ep = 1_800_000_000.0
    status_path.write_text(
        json.dumps({
            "started_at": _iso(now_ep - 1200.0),
            "heartbeat_at": _iso(now_ep - 5.0),
            "fast_react": {"at_utc": _iso(now_ep - 30.0)},
        }),
        encoding="utf-8",
    )
    ws_hb.write_text(
        json.dumps({"ok": True, "status": "connected", "assets": 100, "updated_at": _iso(now_ep - 500.0)}),
        encoding="utf-8",
    )

    monkeypatch.setattr(W.time, "time", lambda: now_ep)
    monkeypatch.setattr(W, "SERVICE_PLIST", plist)
    monkeypatch.setattr(W, "MANUAL_STOP_FLAG", tmp_path / "manual.flag")
    monkeypatch.setattr(W, "WATCHDOG_STATUS_PATH", tmp_path / "wd.json")
    monkeypatch.setattr(W, "STATUS_PATH", status_path)
    monkeypatch.setattr(W, "MARKET_WS_HEARTBEAT_PATH", ws_hb)
    monkeypatch.setattr(W, "MARKET_WS_MANIFEST_PATH", tmp_path / "no_manifest.json")
    monkeypatch.setattr(W, "_cold_offload_running", lambda: False)
    monkeypatch.setattr(W, "_launchd_service_state", lambda _uid: (True, 90228))

    peer_states = {
        "com.weather.market_ws": (False, None),
        "com.weather.clob_order_service": (True, 90272),
    }
    monkeypatch.setattr(W, "_launchd_label_state", lambda _uid, lbl: peer_states[lbl])
    monkeypatch.setattr(W, "_probe_http_json_ok", lambda *_a, **_k: (False, "URLError:refused"))

    cmds: list[list[str]] = []
    monkeypatch.setattr(
        W.subprocess,
        "run",
        lambda cmd, **kw: (cmds.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr="")),
    )

    # Tick 1: unloaded market_ws is bootstrapped immediately; clob_order_service records fail_streak=1
    r1 = W.check_and_recover()
    assert r1["action"] == "healthy"
    assert r1["peer_services"]["market_ws"]["action"] == "bootstrapped"
    assert r1["peer_services"]["clob_order_service"]["action"] == "probe_degraded_observing"
    assert r1["peer_services"]["clob_order_service"]["fail_streak"] == 1
    assert any(cmd[:2] == ["launchctl", "bootstrap"] for cmd in cmds)

    # Now market_ws is loaded (pid 90245) with stale heartbeat (>240s), past cooldown
    peer_states["com.weather.market_ws"] = (True, 90245)
    monkeypatch.setattr(W.time, "time", lambda: now_ep + 310.0)
    status_path.write_text(
        json.dumps({
            "started_at": _iso(now_ep - 1200.0),
            "heartbeat_at": _iso(now_ep + 305.0),
            "fast_react": {"at_utc": _iso(now_ep + 290.0)},
        }),
        encoding="utf-8",
    )

    # Tick 2: market_ws fail_streak=1, clob_order_service fail_streak=2
    r2 = W.check_and_recover()
    assert r2["peer_services"]["market_ws"]["action"] == "probe_degraded_observing"
    assert r2["peer_services"]["clob_order_service"]["fail_streak"] == 2

    # Tick 3 (+10s, so no sleep gap): market_ws hits streak=2 -> restarted --only market_ws;
    # clob_order_service hits streak=3 -> restarted --only clob_order_service!
    cmds.clear()
    monkeypatch.setattr(W.time, "time", lambda: now_ep + 320.0)
    r3 = W.check_and_recover()
    assert r3["action"] == "healthy"
    assert r3["peer_services"]["market_ws"]["action"] == "restarted"
    assert r3["peer_services"]["clob_order_service"]["action"] == "restarted"
    assert len(cmds) == 2
    assert ["--only", "market_ws", "--force"] == cmds[0][-3:]
    assert ["--only", "clob_order_service", "--force"] == cmds[1][-3:]


def test_transient_json_read_retry_recovers_concurrent_atomic_replace(
    tmp_path: Path, monkeypatch
) -> None:
    target = tmp_path / "transient.json"
    attempts = {"n": 0}
    orig_read_text = Path.read_text

    def _flaky_read_text(self: Path, *args, **kwargs):
        if self == target and attempts["n"] == 0:
            attempts["n"] += 1
            return '{"partial": '
        return orig_read_text(self, *args, **kwargs)

    target.write_text('{"ok": true}', encoding="utf-8")
    monkeypatch.setattr(W, "READ_RETRY_DELAY_SEC", 0.01)
    monkeypatch.setattr(Path, "read_text", _flaky_read_text)
    assert W._read_json_with_retry(target) == {"ok": True}
    assert attempts["n"] == 1


def test_watchdog_defers_cleanly_when_restart_lock_busy_and_triggers_post_recovery_refresh(
    tmp_path: Path, monkeypatch
) -> None:
    """Replays 04:03:49Z ``returncode=3`` lock contention and verifies post-recovery health redraw."""
    plist = tmp_path / "com.weather.weather_basket_yes.plist"
    plist.write_text("<plist/>", encoding="utf-8")
    (tmp_path / "com.weather.dashboard_health.plist").write_text("<plist/>", encoding="utf-8")
    sweep_sh = tmp_path / "dashboard_health_sweep.sh"
    sweep_sh.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    payload_path = tmp_path / "cal_dashboard_payload.json"

    now_ep = 1_800_000_000.0
    payload_path.write_text(
        json.dumps({"overall_health": "red", "generated_at_utc": _iso(now_ep - 200.0)}),
        encoding="utf-8",
    )
    status_path = tmp_path / "weather_basket_yes_status.json"
    status_path.write_text(
        json.dumps({
            "started_at": _iso(now_ep - 900.0),
            "heartbeat_at": _iso(now_ep - 300.0),
        }),
        encoding="utf-8",
    )

    monkeypatch.setattr(W.time, "time", lambda: now_ep)
    monkeypatch.setattr(W, "SERVICE_PLIST", plist)
    monkeypatch.setattr(W, "MANUAL_STOP_FLAG", tmp_path / "manual.flag")
    monkeypatch.setattr(W, "WATCHDOG_STATUS_PATH", tmp_path / "wd.json")
    monkeypatch.setattr(W, "STATUS_PATH", status_path)
    monkeypatch.setattr(W, "DASHBOARD_HEALTH_SWEEP_SCRIPT", sweep_sh)
    monkeypatch.setattr(W, "DASHBOARD_PAYLOAD_PATH", payload_path)
    monkeypatch.setattr(W, "_cold_offload_running", lambda: False)
    monkeypatch.setattr(W, "_launchd_service_state", lambda _uid: (True, 29334))

    monkeypatch.setattr(
        W.subprocess,
        "run",
        lambda cmd, **kw: SimpleNamespace(
            returncode=3,
            stdout="",
            stderr="restart_resident: another session holds the restart lock",
        ),
    )
    r_busy = W.check_and_recover()
    assert r_busy["action"] == "restart_deferred_lock_busy"
    assert r_busy["returncode"] == 3

    # Next tick: other session completed the restart -> daemon is healthy, and stale red
    # dashboard payload triggers a background read-only health redraw automatically
    popens: list[list[str]] = []
    monkeypatch.setattr(
        W.subprocess,
        "Popen",
        lambda cmd, **kw: (popens.append(cmd) or SimpleNamespace(pid=99999)),
    )
    status_path.write_text(
        json.dumps({
            "started_at": _iso(now_ep - 100.0),
            "heartbeat_at": _iso(now_ep - 2.0),
            "fast_react": {"at_utc": _iso(now_ep - 10.0)},
        }),
        encoding="utf-8",
    )
    r_recovered = W.check_and_recover()
    assert r_recovered["action"] == "healthy"
    assert r_recovered.get("dashboard_health_refresh_triggered") is True
    assert len(popens) == 1
    assert str(sweep_sh) in popens[0]


def test_vercel_publish_uninstalled_launchagent_treats_stale_receipt_as_disabled(
    tmp_path: Path, monkeypatch
) -> None:
    fake_home = tmp_path / "home"
    (fake_home / "Library" / "LaunchAgents").mkdir(parents=True, exist_ok=True)
    fake_root = tmp_path / "repo"
    status_file = fake_root / "data" / "runtime" / "vercel_dashboard_publish_status.json"
    status_file.parent.mkdir(parents=True, exist_ok=True)
    status_file.write_text(
        json.dumps({
            "status": "ok",
            "mode": "page_only",
            "finished_at_utc": "2026-12-20T00:00:00Z",
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(cd.Path, "home", classmethod(lambda _cls: fake_home))
    monkeypatch.setattr(cd, "ROOT", fake_root)
    monkeypatch.setattr(cd, "VERCEL_PUBLISH_STATUS_FILE", status_file)
    h = cd._vercel_publish_health(datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc))
    assert h["status"] == "disabled"
    assert h["health"] == "disabled"
    assert cd._vercel_publish_health_alerts(h) == []

