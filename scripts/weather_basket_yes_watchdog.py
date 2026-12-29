#!/usr/bin/env python3
"""Read-only multi-service & internal-lane watchdog for the local weather trading stack.

Runs every 30s in the user launchd domain (no sudo, no SSOT writes):
  1. Yields safely whenever ``ssot_cold_offload.py --apply`` is running or the
     manual stop flag ``data/runtime/weather_basket_yes_manual_stop.flag`` exists.
  2. Protects against macOS sleep/wake false kills: detects wall-clock jumps
     across suspended ticks (>180s gap with pre-sleep daemon heartbeat) and grants
     a 90s post-wake grace window for staleness timers while never masking explicit
     fatal ``ContractError``s.
  3. Automatically bootstraps ``com.weather.weather_basket_yes`` if unloaded, or
     recovers via ``scripts/restart_resident.sh`` if it has no live PID, stale
     heartbeat (>180s), or hung production cycle (>1200s), bounded by a
     restart-storm guard (at most 2 forced restarts per 10 minutes).
  4. Audits ``ResidentMOS`` / ``P1`` health (``data/mos_bayes_production/status.json``
     and ``fast_react.at_utc``) AND internal supply lanes (``forecast_inflight``,
     ``NWP 轮转`` ``rotation_state.json``, and ``awc_fast_lane``) with zero SSOT
     queries, triggering controlled self-healing (30m cooldown) on silent stalls.
  5. Supervises peer core LaunchAgents installed alongside the resident
     (``com.weather.market_ws``, ``com.weather.clob_order_service``,
     ``com.weather.live_control``, ``com.weather.dashboard_static``) via
     ``scripts/restart_resident.sh --only <service>`` (leaving the resident's NWP
     cursor untouched) whenever a peer unloads, loses its PID, or wedges its
     heartbeat / loopback health endpoint across consecutive ticks.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_STATUS_PATH = ROOT / "data" / "weather_basket_yes_status.json"
STATUS_PATH = _DEFAULT_STATUS_PATH
_DEFAULT_MOS_STATUS_PATH = ROOT / "data" / "mos_bayes_production" / "status.json"
MOS_STATUS_PATH = _DEFAULT_MOS_STATUS_PATH
_DEFAULT_NWP_ROTATION_STATE_PATH = (
    ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "rotation_state.json"
)
NWP_ROTATION_STATE_PATH = _DEFAULT_NWP_ROTATION_STATE_PATH

MARKET_WS_HOT_DIR = Path(
    os.environ.get("PM_MARKET_WS_HOT_DIR", "/Users/xiong/weather_hot/market_ws")
)
MARKET_WS_HEARTBEAT_PATH = MARKET_WS_HOT_DIR / "market_ws_heartbeat.json"
MARKET_WS_MANIFEST_PATH = (
    MARKET_WS_HOT_DIR / "bayes_basket_target_official_ws_manifest.json"
)
CLOB_HEALTH_URL = "http://127.0.0.1:8765/health"
LIVE_CONTROL_HEALTH_URL = "http://127.0.0.1:8788/api/state"
DASHBOARD_STATIC_HOST = "127.0.0.1"
DASHBOARD_STATIC_PORT = 8791
DASHBOARD_PAYLOAD_PATH = ROOT / "tmp" / "cal_dashboard_payload.json"
DASHBOARD_HEALTH_SWEEP_SCRIPT = ROOT / "scripts" / "dashboard_health_sweep.sh"

MANUAL_STOP_FLAG = ROOT / "data" / "runtime" / "weather_basket_yes_manual_stop.flag"
WATCHDOG_STATUS_PATH = ROOT / "data" / "runtime" / "weather_basket_yes_watchdog_status.json"
SERVICE_LABEL = "com.weather.weather_basket_yes"
SERVICE_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"

HEARTBEAT_STALE_SEC = 180.0
# Must stay strictly above ``PRODUCTION_CYCLE_OVERDUE_SEC`` (720s) and the
# dashboard's 900s red threshold so an actively-heartbeating heavy NWP/satellite
# cycle (600-720s) is never killed mid-commit; truly frozen loops stop updating
# ``heartbeat_at`` and are still recovered within ``HEARTBEAT_STALE_SEC`` (180s).
INFLIGHT_HANG_SEC = 1200.0
INFLIGHT_OVERDUE_MARGIN_SEC = 480.0
MAX_RESTARTS_PER_WINDOW = 2
RESTART_WINDOW_SEC = 600.0
# ``restart_resident.sh`` waits for launchd new PID + status.json confirmation,
# which commonly takes 25-55s under load; 30s previously aborted valid recoveries.
RESTART_SCRIPT_TIMEOUT_SEC = 90.0
READ_RETRY_DELAY_SEC = 0.15

# macOS sleep/wake suspension guard (30s nominal tick; >180s jump + pre-sleep hb)
SLEEP_GAP_DETECT_SEC = 180.0
WAKE_GRACE_SEC = 90.0

# ResidentMOS / P1 silent-blackout guards (zero-DB pure JSON checks)
MOS_P1_WARMUP_SEC = 300.0
MOS_STATUS_STALE_SEC = 600.0
P1_COMMIT_STALE_SEC = 2400.0
MOS_FATAL_ERROR_MIN_STATIONS = 3
MOS_MASS_ERROR_MIN_STATIONS = 10
MOS_TOTAL_ERROR_HARD_CAP = 20
# Limit MOS/P1-triggered restarts to once per 30 minutes so a persistent on-disk
# artifact bug raises a continuous red alert without thrashing the NWP cursor.
MOS_P1_RESTART_COOLDOWN_SEC = 1800.0

# Internal supply-lane silent-stall guards (forecast_executor / NWP / fast METAR)
SUPPLY_LANE_WARMUP_SEC = 900.0
FORECAST_INFLIGHT_HANG_SEC = 2400.0
NWP_ROTATION_WATCHDOG_STALE_SEC = 4500.0
AWC_FAST_DEAD_STREAK_LIMIT = 3
SUPPLY_LANE_RESTART_COOLDOWN_SEC = 1800.0

# Peer core service readiness & liveness thresholds
PEER_RESTART_COOLDOWN_SEC = 300.0
PEER_HTTP_PROBE_TIMEOUT_SEC = 3.0
PEER_TCP_PROBE_TIMEOUT_SEC = 2.0
PEER_HTTP_FAIL_STREAK_LIMIT = 3
MARKET_WS_FAIL_STREAK_LIMIT = 2
MARKET_WS_HEARTBEAT_STALE_SEC = 240.0
MARKET_WS_MANIFEST_STALE_SEC = 420.0
DASHBOARD_REFRESH_MIN_GAP_SEC = 120.0

FATAL_MOS_ERROR_SUBSTRINGS: tuple[str, ...] = (
    "physical_json_",
    "physical_fact_",
    "mos_runtime_config_",
    "mos_runtime_stored_envelope_hash_mismatch",
    "artifact_sha256",
    "seb_artifact",
    "ImportError",
    "SyntaxError",
    "AttributeError",
    "NameError",
    "TypeError",
)

BENIGN_ROLLOVER_MOS_ERRORS: tuple[str, ...] = (
    "mos_runtime_canonical_bounds_missing",
    "mos_runtime_p0_missing",
    "mos_runtime_p0_stale",
    "mos_runtime_sidecar_superseded",
)

STALENESS_MOS_REASON_PREFIXES: tuple[str, ...] = (
    "mos_status_stale_",
    "mos_p1_commit_stale_",
    "mos_p1_no_commit_since_boot_",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _read_json_with_retry(path: Path) -> Any:
    """Read a JSON file with one brief retry to tolerate concurrent atomic replace."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        if READ_RETRY_DELAY_SEC > 0:
            time.sleep(READ_RETRY_DELAY_SEC)
        return json.loads(path.read_text(encoding="utf-8"))


def _resolve_mos_status_path() -> Path:
    if MOS_STATUS_PATH != _DEFAULT_MOS_STATUS_PATH:
        return MOS_STATUS_PATH
    return STATUS_PATH.parent / "mos_bayes_production" / "status.json"


def _resolve_nwp_rotation_path() -> Path:
    if NWP_ROTATION_STATE_PATH != _DEFAULT_NWP_ROTATION_STATE_PATH:
        return NWP_ROTATION_STATE_PATH
    return STATUS_PATH.parent / "runtime" / "bayes_basket_target_nwp" / "rotation_state.json"


def _cold_offload_running() -> bool:
    try:
        proc = subprocess.run(
            ["pgrep", "-f", "ssot_cold_offload\\.py.*--apply"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except Exception:  # noqa: BLE001
        return False


def _launchd_label_state(uid: int, label: str) -> tuple[bool, int | None]:
    """Return ``(loaded, pid_or_none)`` for any user-domain launchd label."""
    proc = subprocess.run(
        ["launchctl", "print", f"gui/{uid}/{label}"],
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    if proc.returncode != 0:
        return False, None
    pid: int | None = None
    for line in proc.stdout.splitlines():
        s = line.strip()
        if s.startswith("pid = "):
            try:
                pid = int(s.split("=", 1)[1].strip())
            except ValueError:
                pid = None
            break
    return True, pid


def _launchd_service_state(uid: int) -> tuple[bool, int | None]:
    """Return ``(loaded, pid_or_none)`` for ``com.weather.weather_basket_yes``."""
    return _launchd_label_state(uid, SERVICE_LABEL)


def _load_watchdog_state_full(now_epoch: float) -> dict[str, Any]:
    empty: dict[str, Any] = {
        "recent": [],
        "last_mos_ep": None,
        "last_supply_ep": None,
        "prev_checked_epoch": None,
        "wake_grace_until_epoch": None,
        "awc_dead_streak": 0,
        "peer_state": {},
        "prev_action": None,
        "last_dashboard_refresh_epoch": None,
    }
    try:
        data = json.loads(WATCHDOG_STATUS_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, Mapping):
            return empty
        hist = data.get("recent_recovery_epochs") or []
        recent = [
            float(x)
            for x in hist
            if isinstance(x, (int, float)) and (now_epoch - float(x)) < RESTART_WINDOW_SEC
        ]
        def _opt_float(key: str) -> float | None:
            raw = data.get(key)
            return float(raw) if isinstance(raw, (int, float)) else None

        peer_raw = data.get("peer_state")
        peer_state = dict(peer_raw) if isinstance(peer_raw, Mapping) else {}
        return {
            "recent": recent,
            "last_mos_ep": _opt_float("last_mos_p1_recovery_epoch"),
            "last_supply_ep": _opt_float("last_supply_recovery_epoch"),
            "prev_checked_epoch": _opt_float("checked_epoch"),
            "wake_grace_until_epoch": _opt_float("wake_grace_until_epoch"),
            "awc_dead_streak": max(0, int(data.get("awc_dead_streak") or 0)),
            "peer_state": peer_state,
            "prev_action": str(data.get("action") or "") or None,
            "last_dashboard_refresh_epoch": _opt_float("last_dashboard_refresh_epoch"),
        }
    except Exception:  # noqa: BLE001
        return empty


def _load_watchdog_state(now_epoch: float) -> tuple[list[float], float | None]:
    full = _load_watchdog_state_full(now_epoch)
    return full["recent"], full["last_mos_ep"]


def _write_status(payload: dict[str, Any]) -> None:
    try:
        WATCHDOG_STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = WATCHDOG_STATUS_PATH.with_name(f".{WATCHDOG_STATUS_PATH.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, WATCHDOG_STATUS_PATH)
    except OSError:
        pass


def _invoke_restart_resident(
    reason_tag: str,
    *,
    only_service: str = "weather_basket_yes",
) -> tuple[str, int | None, str | None]:
    """Invoke ``restart_resident.sh`` safely with a 90s timeout and zero unhandled crash."""
    cmd = [
        "bash",
        str(ROOT / "scripts" / "restart_resident.sh"),
        f"watchdog_{reason_tag}",
        "--who", "watchdog", "--only", only_service, "--force",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=RESTART_SCRIPT_TIMEOUT_SEC,
            check=False,
        )
        err = proc.stderr.strip()[:240] if (proc.stderr and proc.stderr.strip()) else None
        if proc.returncode == 0:
            return "ok", 0, err
        if proc.returncode == 3:
            return "lock_busy", 3, err
        return "failed", int(proc.returncode), err
    except subprocess.TimeoutExpired as exc:
        stderr_txt = ""
        if isinstance(exc.stderr, bytes):
            stderr_txt = exc.stderr.decode("utf-8", errors="replace").strip()
        elif isinstance(exc.stderr, str):
            stderr_txt = exc.stderr.strip()
        detail = f"TimeoutExpired:{int(RESTART_SCRIPT_TIMEOUT_SEC)}s"
        if stderr_txt:
            detail = f"{detail}:{stderr_txt[:180]}"
        return "timeout", None, detail


def _probe_http_json_ok(
    url: str,
    *,
    require_ok_true: bool = False,
    timeout_sec: float = PEER_HTTP_PROBE_TIMEOUT_SEC,
) -> tuple[bool, str | None]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            status_code = int(getattr(resp, "status", 200) or 200)
            body = resp.read(32_768)
            if status_code != 200:
                return False, f"http_{status_code}"
            if require_ok_true:
                doc = json.loads(body.decode("utf-8", errors="replace"))
                if not isinstance(doc, Mapping) or doc.get("ok") is not True:
                    return False, "payload_not_ok"
            return True, None
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}:{str(exc)[:80]}"


def _probe_tcp_port(
    host: str,
    port: int,
    *,
    timeout_sec: float = PEER_TCP_PROBE_TIMEOUT_SEC,
) -> tuple[bool, str | None]:
    try:
        with socket.create_connection((host, port), timeout=timeout_sec):
            return True, None
    except OSError as exc:
        return False, f"{type(exc).__name__}:{str(exc)[:80]}"


def inspect_mos_p1_health(
    resident_status: Mapping[str, Any],
    *,
    now_epoch: float,
    mos_status_path: Path | None = None,
) -> dict[str, Any]:
    """Audit ``ResidentMOS`` and ``P1`` commit freshness without touching SSOT."""
    started_ep = _parse_iso(
        resident_status.get("started_at")
        if isinstance(resident_status.get("started_at"), str)
        else None
    )
    uptime_sec = (now_epoch - started_ep) if started_ep is not None else None

    fast_react = resident_status.get("fast_react")
    fr_ep = (
        _parse_iso(fast_react.get("at_utc"))
        if isinstance(fast_react, Mapping) and isinstance(fast_react.get("at_utc"), str)
        else None
    )
    p1_commit_age_sec = (now_epoch - fr_ep) if fr_ep is not None else None

    diag: dict[str, Any] = {
        "mos_p1_health": "green",
        "mos_p1_reason": None,
        "mos_status_age_sec": None,
        "p1_commit_age_sec": None if p1_commit_age_sec is None else round(p1_commit_age_sec, 1),
        "mos_error_station_count": 0,
        "mos_fatal_error_count": 0,
    }

    if uptime_sec is not None and uptime_sec < MOS_P1_WARMUP_SEC:
        diag["mos_p1_health"] = "warmup"
        return diag

    m_path = mos_status_path if mos_status_path is not None else _resolve_mos_status_path()
    if m_path.is_file():
        try:
            mos_doc = _read_json_with_retry(m_path)
        except Exception as exc:  # noqa: BLE001
            diag["mos_p1_health"] = "red"
            diag["mos_p1_reason"] = f"mos_status_unreadable:{type(exc).__name__}"
            return diag

        if isinstance(mos_doc, Mapping):
            mos_ep = _parse_iso(
                mos_doc.get("at_utc") if isinstance(mos_doc.get("at_utc"), str) else None
            )
            mos_age = (now_epoch - mos_ep) if mos_ep is not None else None
            diag["mos_status_age_sec"] = None if mos_age is None else round(mos_age, 1)

            raw_errors = mos_doc.get("errors")
            station_errors: dict[str, str] = {}
            if isinstance(raw_errors, Mapping):
                for k, v in raw_errors.items():
                    ks = str(k or "").strip()
                    # Station ICAO codes are 4 uppercase alphanumeric chars (excludes 'physical_quota_rebuild')
                    if len(ks) == 4 and ks.isalnum() and ks.upper() == ks:
                        station_errors[ks] = str(v or "")

            diag["mos_error_station_count"] = len(station_errors)

            fatal_hits: list[tuple[str, str]] = []
            non_benign_hits: list[tuple[str, str]] = []
            for st_id, err_msg in station_errors.items():
                if any(sub in err_msg for sub in FATAL_MOS_ERROR_SUBSTRINGS):
                    fatal_hits.append((st_id, err_msg))
                if not any(b in err_msg for b in BENIGN_ROLLOVER_MOS_ERRORS):
                    non_benign_hits.append((st_id, err_msg))

            diag["mos_fatal_error_count"] = len(fatal_hits)

            if len(fatal_hits) >= MOS_FATAL_ERROR_MIN_STATIONS:
                sample_err = fatal_hits[0][1].split(":")[-1][:48]
                diag["mos_p1_health"] = "red"
                diag["mos_p1_reason"] = (
                    f"mos_p1_fatal_error_{len(fatal_hits)}st_{sample_err}"
                )
                return diag

            if len(non_benign_hits) >= MOS_MASS_ERROR_MIN_STATIONS:
                sample_err = non_benign_hits[0][1].split(":")[-1][:48]
                diag["mos_p1_health"] = "red"
                diag["mos_p1_reason"] = (
                    f"mos_p1_mass_errors_{len(non_benign_hits)}st_{sample_err}"
                )
                return diag

            if len(station_errors) >= MOS_TOTAL_ERROR_HARD_CAP:
                first_err = next(iter(station_errors.values())).split(":")[-1][:48]
                diag["mos_p1_health"] = "red"
                diag["mos_p1_reason"] = (
                    f"mos_p1_fleet_errors_{len(station_errors)}st_{first_err}"
                )
                return diag

            if mos_age is not None and mos_age > MOS_STATUS_STALE_SEC:
                diag["mos_p1_health"] = "red"
                diag["mos_p1_reason"] = f"mos_status_stale_{int(mos_age)}s"
                return diag

    # Check P1 commit drought via fast_react receipt timestamp when available
    if p1_commit_age_sec is not None and p1_commit_age_sec > P1_COMMIT_STALE_SEC:
        diag["mos_p1_health"] = "red"
        diag["mos_p1_reason"] = f"mos_p1_commit_stale_{int(p1_commit_age_sec)}s"
        return diag
    if (
        m_path.is_file()
        and p1_commit_age_sec is None
        and uptime_sec is not None
        and uptime_sec > P1_COMMIT_STALE_SEC
    ):
        diag["mos_p1_health"] = "red"
        diag["mos_p1_reason"] = f"mos_p1_no_commit_since_boot_{int(uptime_sec)}s"
        return diag

    return diag


def inspect_supply_lanes_health(
    resident_status: Mapping[str, Any],
    *,
    now_epoch: float,
    prev_awc_dead_streak: int = 0,
    nwp_rotation_path: Path | None = None,
) -> dict[str, Any]:
    """Audit internal supply executors (NWP/TAF forecast refresh & fast METAR lane)."""
    started_ep = _parse_iso(
        resident_status.get("started_at")
        if isinstance(resident_status.get("started_at"), str)
        else None
    )
    uptime_sec = (now_epoch - started_ep) if started_ep is not None else None

    fc_inflight = (
        resident_status.get("forecast_inflight")
        if isinstance(resident_status.get("forecast_inflight"), Mapping)
        else None
    )
    fc_elapsed = float(fc_inflight.get("elapsed_sec") or 0.0) if fc_inflight else 0.0

    awc_lane = (
        resident_status.get("awc_fast_lane")
        if isinstance(resident_status.get("awc_fast_lane"), Mapping)
        else None
    )
    awc_state = str(awc_lane.get("state") or "") if awc_lane is not None else ""
    awc_dead_streak = (
        prev_awc_dead_streak + 1
        if awc_state in {"stopped", "failed"}
        else 0
    )

    nwp_path = nwp_rotation_path if nwp_rotation_path is not None else _resolve_nwp_rotation_path()
    nwp_age_sec: float | None = None
    if nwp_path.is_file():
        try:
            rot_doc = _read_json_with_retry(nwp_path)
            if isinstance(rot_doc, Mapping):
                rot_ep = _parse_iso(
                    rot_doc.get("updated_at_utc")
                    if isinstance(rot_doc.get("updated_at_utc"), str)
                    else None
                )
                if rot_ep is not None:
                    nwp_age_sec = max(0.0, now_epoch - rot_ep)
        except Exception:  # noqa: BLE001
            nwp_age_sec = None

    diag: dict[str, Any] = {
        "supply_lanes_health": "green",
        "supply_lanes_reason": None,
        "forecast_inflight_elapsed_sec": round(fc_elapsed, 1),
        "nwp_rotation_age_sec": None if nwp_age_sec is None else round(nwp_age_sec, 1),
        "awc_dead_streak": awc_dead_streak,
    }

    if uptime_sec is not None and uptime_sec < SUPPLY_LANE_WARMUP_SEC:
        diag["supply_lanes_health"] = "warmup"
        return diag

    if fc_elapsed > FORECAST_INFLIGHT_HANG_SEC:
        diag["supply_lanes_health"] = "red"
        diag["supply_lanes_reason"] = f"supply_forecast_inflight_hung_{int(fc_elapsed)}s"
        return diag

    if awc_dead_streak >= AWC_FAST_DEAD_STREAK_LIMIT:
        diag["supply_lanes_health"] = "red"
        diag["supply_lanes_reason"] = f"supply_awc_fast_lane_dead_{awc_state}"
        return diag

    if nwp_age_sec is not None and nwp_age_sec > NWP_ROTATION_WATCHDOG_STALE_SEC:
        diag["supply_lanes_health"] = "red"
        diag["supply_lanes_reason"] = f"supply_nwp_rotation_stopped_{int(nwp_age_sec)}s"
        return diag

    return diag


def _check_market_ws_readiness(*, now_epoch: float) -> tuple[bool, str | None]:
    if not MARKET_WS_HEARTBEAT_PATH.is_file():
        return True, None
    try:
        hb = _read_json_with_retry(MARKET_WS_HEARTBEAT_PATH)
    except Exception as exc:  # noqa: BLE001
        return False, f"heartbeat_unreadable:{type(exc).__name__}"
    if not isinstance(hb, Mapping):
        return False, "heartbeat_invalid"
    hb_ep = _parse_iso(
        hb.get("updated_at") if isinstance(hb.get("updated_at"), str) else None
    )
    if hb_ep is not None and (now_epoch - hb_ep) > MARKET_WS_HEARTBEAT_STALE_SEC:
        return False, f"heartbeat_stale_{int(now_epoch - hb_ep)}s"
    ws_status = str(hb.get("status") or "")
    ws_assets = int(hb.get("assets") or 0)
    if ws_status == "connected" and ws_assets > 0 and MARKET_WS_MANIFEST_PATH.is_file():
        try:
            manifest_age = max(0.0, now_epoch - MARKET_WS_MANIFEST_PATH.stat().st_mtime)
        except OSError:
            manifest_age = 0.0
        if manifest_age > MARKET_WS_MANIFEST_STALE_SEC:
            return False, f"manifest_stale_{int(manifest_age)}s"
    return True, None


def check_and_recover_peer_services(
    *,
    uid: int,
    now_epoch: float,
    in_wake_grace: bool,
    prev_peer_state: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Supervise installed peer LaunchAgents without touching the resident's NWP cursor."""
    plist_dir = SERVICE_PLIST.parent
    next_peer_state: dict[str, Any] = {}
    peer_summary: dict[str, Any] = {}
    peer_recoveries: list[str] = []

    peer_specs: tuple[tuple[str, str, int], ...] = (
        ("market_ws", "com.weather.market_ws", MARKET_WS_FAIL_STREAK_LIMIT),
        ("clob_order_service", "com.weather.clob_order_service", PEER_HTTP_FAIL_STREAK_LIMIT),
        ("live_control", "com.weather.live_control", PEER_HTTP_FAIL_STREAK_LIMIT),
        ("dashboard_static", "com.weather.dashboard_static", PEER_HTTP_FAIL_STREAK_LIMIT),
    )

    for short_name, label, streak_limit in peer_specs:
        plist_path = plist_dir / f"{label}.plist"
        if not plist_path.is_file():
            continue
        prev_entry = (
            dict(prev_peer_state.get(short_name))
            if isinstance(prev_peer_state.get(short_name), Mapping)
            else {}
        )
        last_rec_ep = (
            float(prev_entry["last_recovery_epoch"])
            if isinstance(prev_entry.get("last_recovery_epoch"), (int, float))
            else None
        )
        fail_streak = max(0, int(prev_entry.get("fail_streak") or 0))
        in_cooldown = (
            last_rec_ep is not None
            and (now_epoch - last_rec_ep) < PEER_RESTART_COOLDOWN_SEC
        )

        loaded, pid = _launchd_label_state(uid, label)
        if not loaded:
            proc = subprocess.run(
                ["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            act = "bootstrapped" if proc.returncode == 0 else "bootstrap_failed"
            if proc.returncode == 0:
                last_rec_ep = now_epoch
                fail_streak = 0
                peer_recoveries.append(f"{short_name}:bootstrapped")
            peer_summary[short_name] = {
                "loaded": False,
                "pid": None,
                "action": act,
                "reason": "service_unloaded",
            }
            next_peer_state[short_name] = {
                "fail_streak": fail_streak,
                "last_recovery_epoch": last_rec_ep,
            }
            continue

        if pid is None:
            if in_cooldown:
                peer_summary[short_name] = {
                    "loaded": True,
                    "pid": None,
                    "action": "cooldown_throttled",
                    "reason": "no_live_pid",
                }
            elif short_name == "dashboard_static":
                # KeepAlive respawns dashboard_static automatically; report waiting
                peer_summary[short_name] = {
                    "loaded": True,
                    "pid": None,
                    "action": "awaiting_launchd_keepalive",
                    "reason": "no_live_pid",
                }
            else:
                outcome, rc, err = _invoke_restart_resident(
                    f"peer_{short_name}_no_live_pid",
                    only_service=short_name,
                )
                act = "restarted" if outcome == "ok" else f"restart_{outcome}"
                if outcome == "ok":
                    last_rec_ep = now_epoch
                    fail_streak = 0
                    peer_recoveries.append(f"{short_name}:no_live_pid")
                peer_summary[short_name] = {
                    "loaded": True,
                    "pid": None,
                    "action": act,
                    "reason": "no_live_pid",
                    "returncode": rc,
                    **({"stderr": err} if err else {}),
                }
            next_peer_state[short_name] = {
                "fail_streak": fail_streak,
                "last_recovery_epoch": last_rec_ep,
            }
            continue

        if in_wake_grace:
            peer_summary[short_name] = {
                "loaded": True,
                "pid": pid,
                "action": "healthy_wake_grace",
                "reason": None,
            }
            next_peer_state[short_name] = {
                "fail_streak": 0,
                "last_recovery_epoch": last_rec_ep,
            }
            continue

        if short_name == "market_ws":
            probe_ok, probe_err = _check_market_ws_readiness(now_epoch=now_epoch)
        elif short_name == "clob_order_service":
            probe_ok, probe_err = _probe_http_json_ok(
                CLOB_HEALTH_URL, require_ok_true=True
            )
        elif short_name == "live_control":
            probe_ok, probe_err = _probe_http_json_ok(
                LIVE_CONTROL_HEALTH_URL, require_ok_true=False
            )
        else:
            probe_ok, probe_err = _probe_tcp_port(
                DASHBOARD_STATIC_HOST, DASHBOARD_STATIC_PORT
            )

        if probe_ok:
            peer_summary[short_name] = {
                "loaded": True,
                "pid": pid,
                "action": "healthy",
                "reason": None,
            }
            next_peer_state[short_name] = {
                "fail_streak": 0,
                "last_recovery_epoch": last_rec_ep,
            }
            continue

        fail_streak += 1
        reason = f"peer_{short_name}_{probe_err or 'unresponsive'}"
        if fail_streak < streak_limit:
            peer_summary[short_name] = {
                "loaded": True,
                "pid": pid,
                "action": "probe_degraded_observing",
                "reason": reason,
                "fail_streak": fail_streak,
            }
        elif in_cooldown:
            peer_summary[short_name] = {
                "loaded": True,
                "pid": pid,
                "action": "cooldown_throttled",
                "reason": reason,
                "fail_streak": fail_streak,
            }
        elif short_name == "dashboard_static":
            try:
                os.kill(pid, signal.SIGTERM)
                last_rec_ep = now_epoch
                fail_streak = 0
                act = "terminated_for_keepalive_respawn"
                peer_recoveries.append(f"{short_name}:respawned")
            except OSError as exc:
                act = f"terminate_failed:{type(exc).__name__}"
            peer_summary[short_name] = {
                "loaded": True,
                "pid": pid,
                "action": act,
                "reason": reason,
            }
        else:
            outcome, rc, err = _invoke_restart_resident(
                reason[:72],
                only_service=short_name,
            )
            act = "restarted" if outcome == "ok" else f"restart_{outcome}"
            if outcome == "ok":
                last_rec_ep = now_epoch
                fail_streak = 0
                peer_recoveries.append(f"{short_name}:restarted")
            peer_summary[short_name] = {
                "loaded": True,
                "pid": pid,
                "action": act,
                "reason": reason,
                "returncode": rc,
                **({"stderr": err} if err else {}),
            }

        next_peer_state[short_name] = {
            "fail_streak": fail_streak,
            "last_recovery_epoch": last_rec_ep,
        }

    return peer_summary, next_peer_state, peer_recoveries


def _maybe_trigger_dashboard_health_refresh(
    *,
    now_epoch: float,
    prev_action: str | None,
    last_refresh_ep: float | None,
    peer_recoveries: list[str],
) -> tuple[bool, float | None]:
    """Trigger a background read-only health redraw when recovering from a red/stall state."""
    if not (SERVICE_PLIST.parent / "com.weather.dashboard_health.plist").is_file():
        return False, last_refresh_ep
    if not DASHBOARD_HEALTH_SWEEP_SCRIPT.is_file() or not DASHBOARD_PAYLOAD_PATH.is_file():
        return False, last_refresh_ep
    if (
        last_refresh_ep is not None
        and (now_epoch - last_refresh_ep) < DASHBOARD_REFRESH_MIN_GAP_SEC
    ):
        return False, last_refresh_ep
    just_recovered = (
        prev_action not in {None, "healthy", "healthy_warmup", "healthy_wake_grace"}
        or bool(peer_recoveries)
    )
    try:
        payload = json.loads(DASHBOARD_PAYLOAD_PATH.read_text(encoding="utf-8"))
        overall = str(payload.get("overall_health") or "green")
        gen_ep = _parse_iso(
            payload.get("generated_at_utc")
            if isinstance(payload.get("generated_at_utc"), str)
            else None
        )
    except Exception:  # noqa: BLE001
        return False, last_refresh_ep

    stale_non_green = (
        overall != "green"
        and (gen_ep is None or (now_epoch - gen_ep) >= DASHBOARD_REFRESH_MIN_GAP_SEC)
    )
    if not (just_recovered and overall != "green") and not (
        stale_non_green and (gen_ep is None or (now_epoch - gen_ep) >= 360.0)
    ):
        return False, last_refresh_ep

    try:
        subprocess.Popen(
            ["/bin/bash", str(DASHBOARD_HEALTH_SWEEP_SCRIPT)],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, now_epoch
    except OSError:
        return False, last_refresh_ep


def check_and_recover() -> dict[str, Any]:
    now_epoch = time.time()
    uid = os.getuid()
    wd_state = _load_watchdog_state_full(now_epoch)
    recent: list[float] = wd_state["recent"]
    last_mos_ep: float | None = wd_state["last_mos_ep"]
    last_supply_ep: float | None = wd_state["last_supply_ep"]
    prev_checked_ep: float | None = wd_state["prev_checked_epoch"]
    wake_grace_until: float | None = wd_state["wake_grace_until_epoch"]

    out: dict[str, Any] = {
        "schema": "weather_basket_yes_watchdog_v1",
        "checked_at_utc": _utc_now(),
        "checked_epoch": round(now_epoch, 3),
        "service": SERVICE_LABEL,
        "action": "healthy",
        "reason": None,
        "recent_recovery_epochs": recent,
        "last_mos_p1_recovery_epoch": last_mos_ep,
        "last_supply_recovery_epoch": last_supply_ep,
        "wake_grace_until_epoch": wake_grace_until,
        "awc_dead_streak": wd_state["awc_dead_streak"],
        "peer_state": wd_state["peer_state"],
        "last_dashboard_refresh_epoch": wd_state["last_dashboard_refresh_epoch"],
    }

    if not ROOT.is_dir() or not SERVICE_PLIST.is_file():
        out["action"] = "skipped_missing_volume_or_plist"
        _write_status(out)
        return out

    if MANUAL_STOP_FLAG.exists():
        out["action"] = "skipped_manual_stop_flag"
        _write_status(out)
        return out

    if _cold_offload_running():
        out["action"] = "skipped_cold_offload_active"
        _write_status(out)
        return out

    # Detect macOS sleep/wake wall-clock jump BEFORE probing peer services or
    # judging resident staleness so the very first tick after wake protects both.
    pre_status_doc: Mapping[str, Any] | None = None
    pre_hb_ep: float | None = None
    if STATUS_PATH.is_file():
        try:
            loaded_doc = _read_json_with_retry(STATUS_PATH)
            if isinstance(loaded_doc, Mapping):
                pre_status_doc = loaded_doc
                pre_hb_ep = _parse_iso(
                    loaded_doc.get("heartbeat_at")
                    if isinstance(loaded_doc.get("heartbeat_at"), str)
                    else None
                )
        except Exception:  # noqa: BLE001
            pre_status_doc = None
    if (
        prev_checked_ep is not None
        and (now_epoch - prev_checked_ep) > SLEEP_GAP_DETECT_SEC
        and pre_hb_ep is not None
        and pre_hb_ep <= (prev_checked_ep + 60.0)
    ):
        wake_grace_until = max(wake_grace_until or 0.0, now_epoch + WAKE_GRACE_SEC)
        out["wake_grace_until_epoch"] = round(wake_grace_until, 3)

    in_wake_grace = bool(
        wake_grace_until is not None and now_epoch < wake_grace_until
    )

    # Supervise peer core LaunchAgents when their plists are installed alongside SERVICE_PLIST
    peer_summary, next_peer_state, peer_recoveries = check_and_recover_peer_services(
        uid=uid,
        now_epoch=now_epoch,
        in_wake_grace=in_wake_grace,
        prev_peer_state=wd_state["peer_state"],
    )
    out["peer_state"] = next_peer_state
    if peer_summary:
        out["peer_services"] = peer_summary
    if peer_recoveries:
        out["peer_recoveries"] = peer_recoveries

    loaded, pid = _launchd_service_state(uid)
    out["loaded"] = loaded
    out["pid"] = pid

    if not loaded:
        proc = subprocess.run(
            ["launchctl", "bootstrap", f"gui/{uid}", str(SERVICE_PLIST)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        out["action"] = "bootstrapped" if proc.returncode == 0 else "bootstrap_failed"
        out["reason"] = "service_unloaded"
        out["returncode"] = proc.returncode
        if proc.stderr.strip():
            out["stderr"] = proc.stderr.strip()[:240]
        if proc.returncode == 0:
            recent.append(now_epoch)
        _write_status(out)
        return out

    if pid is None:
        outcome, rc, err = _invoke_restart_resident("no_live_pid")
        if outcome == "ok":
            out["action"] = "kickstarted"
            recent.append(now_epoch)
        elif outcome == "lock_busy":
            out["action"] = "restart_deferred_lock_busy"
        elif outcome == "timeout":
            out["action"] = "restart_timeout"
        else:
            out["action"] = "kickstart_failed"
        out["reason"] = "no_live_pid"
        out["returncode"] = rc
        if err:
            out["stderr"] = err
        _write_status(out)
        return out

    # Check heartbeat & inflight hang from status JSON (with atomic-replace retry)
    if pre_status_doc is not None:
        st: Mapping[str, Any] = pre_status_doc
    else:
        try:
            st = _read_json_with_retry(STATUS_PATH)
        except Exception as exc:  # noqa: BLE001
            out["action"] = "status_unreadable"
            out["reason"] = f"{type(exc).__name__}:{exc}"[:160]
            _write_status(out)
            return out

    started_ep = _parse_iso(st.get("started_at"))
    hb_ep = _parse_iso(st.get("heartbeat_at"))

    inflight = st.get("production_inflight") if isinstance(st.get("production_inflight"), dict) else None
    inflight_elapsed = float(inflight.get("elapsed_sec") or 0.0) if inflight else 0.0
    overdue_after = float(inflight.get("overdue_after_sec") or 0.0) if inflight else 0.0
    hang_limit_sec = max(
        INFLIGHT_HANG_SEC,
        (overdue_after + INFLIGHT_OVERDUE_MARGIN_SEC) if overdue_after > 0.0 else 0.0,
    )
    hb_age = (now_epoch - hb_ep) if hb_ep is not None else None
    out["heartbeat_age_sec"] = None if hb_age is None else round(hb_age, 1)
    out["inflight_elapsed_sec"] = round(inflight_elapsed, 1)
    out["inflight_hang_limit_sec"] = round(hang_limit_sec, 1)

    if started_ep is not None and (now_epoch - started_ep) < 90.0:
        out["action"] = "healthy_warmup"
        _write_status(out)
        return out

    stall_reason: str | None = None
    if hb_age is not None and hb_age > HEARTBEAT_STALE_SEC:
        stall_reason = f"heartbeat_stale_{int(hb_age)}s"
    elif inflight_elapsed > hang_limit_sec:
        stall_reason = f"production_inflight_hung_{int(inflight_elapsed)}s"

    if stall_reason:
        if in_wake_grace:
            out["action"] = "healthy_wake_grace"
            out["reason"] = f"macos_sleep_wake_grace:{stall_reason}"
            _write_status(out)
            return out
        if len(recent) >= MAX_RESTARTS_PER_WINDOW:
            out["action"] = "restart_throttled"
            out["reason"] = stall_reason
            _write_status(out)
            return out
        outcome, rc, err = _invoke_restart_resident(stall_reason)
        if outcome == "ok":
            out["action"] = "restarted_on_stall"
            recent.append(now_epoch)
        elif outcome == "lock_busy":
            out["action"] = "restart_deferred_lock_busy"
        elif outcome == "timeout":
            out["action"] = "restart_timeout"
        else:
            out["action"] = "restart_failed"
        out["reason"] = stall_reason
        out["returncode"] = rc
        if err:
            out["stderr"] = err
        _write_status(out)
        return out

    # Audit ResidentMOS / P1 silent blackouts when main daemon loop is otherwise alive
    mos_diag = inspect_mos_p1_health(st, now_epoch=now_epoch)
    out.update(mos_diag)
    if mos_diag.get("mos_p1_health") == "red":
        mos_reason = str(mos_diag.get("mos_p1_reason") or "mos_p1_unhealthy")
        if in_wake_grace and mos_reason.startswith(STALENESS_MOS_REASON_PREFIXES):
            out["action"] = "healthy_wake_grace"
            out["reason"] = f"macos_sleep_wake_grace:{mos_reason}"
            _write_status(out)
            return out
        out["reason"] = mos_reason
        in_mos_cooldown = (
            last_mos_ep is not None
            and (now_epoch - last_mos_ep) < MOS_P1_RESTART_COOLDOWN_SEC
        )
        if in_mos_cooldown or len(recent) >= MAX_RESTARTS_PER_WINDOW:
            out["action"] = "mos_p1_alert_throttled"
            _write_status(out)
            return out
        outcome, rc, err = _invoke_restart_resident(mos_reason)
        if outcome == "ok":
            out["action"] = "restarted_on_mos_p1_stall"
            recent.append(now_epoch)
            out["last_mos_p1_recovery_epoch"] = now_epoch
        elif outcome == "lock_busy":
            out["action"] = "restart_deferred_lock_busy"
        elif outcome == "timeout":
            out["action"] = "restart_timeout"
        else:
            out["action"] = "restart_failed"
        out["returncode"] = rc
        if err:
            out["stderr"] = err
        _write_status(out)
        return out

    # Audit internal supply executors (forecast_inflight / NWP rotation / awc_fast_lane)
    supply_diag = inspect_supply_lanes_health(
        st,
        now_epoch=now_epoch,
        prev_awc_dead_streak=wd_state["awc_dead_streak"],
    )
    out.update(supply_diag)
    if supply_diag.get("supply_lanes_health") == "red":
        supply_reason = str(supply_diag.get("supply_lanes_reason") or "supply_lane_stalled")
        if in_wake_grace:
            out["action"] = "healthy_wake_grace"
            out["reason"] = f"macos_sleep_wake_grace:{supply_reason}"
            _write_status(out)
            return out
        out["reason"] = supply_reason
        in_supply_cooldown = (
            last_supply_ep is not None
            and (now_epoch - last_supply_ep) < SUPPLY_LANE_RESTART_COOLDOWN_SEC
        )
        if in_supply_cooldown or len(recent) >= MAX_RESTARTS_PER_WINDOW:
            out["action"] = "supply_lane_alert_throttled"
            _write_status(out)
            return out
        outcome, rc, err = _invoke_restart_resident(supply_reason)
        if outcome == "ok":
            out["action"] = "restarted_on_supply_stall"
            recent.append(now_epoch)
            out["last_supply_recovery_epoch"] = now_epoch
        elif outcome == "lock_busy":
            out["action"] = "restart_deferred_lock_busy"
        elif outcome == "timeout":
            out["action"] = "restart_timeout"
        else:
            out["action"] = "restart_failed"
        out["returncode"] = rc
        if err:
            out["stderr"] = err
        _write_status(out)
        return out

    triggered_refresh, refresh_ep = _maybe_trigger_dashboard_health_refresh(
        now_epoch=now_epoch,
        prev_action=wd_state["prev_action"],
        last_refresh_ep=wd_state["last_dashboard_refresh_epoch"],
        peer_recoveries=peer_recoveries,
    )
    out["last_dashboard_refresh_epoch"] = refresh_ep
    if triggered_refresh:
        out["dashboard_health_refresh_triggered"] = True

    _write_status(out)
    return out


if __name__ == "__main__":
    result = check_and_recover()
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0)
