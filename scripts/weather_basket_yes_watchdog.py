#!/usr/bin/env python3
"""Read-only watchdog for ``com.weather.weather_basket_yes``.

Runs every 30s in the user launchd domain (no sudo, no SSOT writes):
  1. Yields safely whenever ``ssot_cold_offload.py --apply`` is running or the
     manual stop flag ``data/runtime/weather_basket_yes_manual_stop.flag`` exists.
  2. Automatically bootstraps ``com.weather.weather_basket_yes`` if unloaded, or
     recovers via ``scripts/restart_resident.sh`` if it has no live PID.
  3. Automatically restarts the service via ``scripts/restart_resident.sh`` if its
     heartbeat stalls (>180s) or a production cycle hangs (>1200s), bounded by a
     restart-storm guard (at most 2 forced restarts per 10 minutes).
  4. Audits ``ResidentMOS`` / ``P1`` health (``data/mos_bayes_production/status.json``
     and ``fast_react.at_utc`` in ``weather_basket_yes_status.json``) with zero
     SSOT queries: flags red and triggers controlled self-healing (30m cooldown)
     on fatal artifact/config ``ContractError``s, mass station errors, dead
     ``ResidentMOS`` poll threads, or prolonged ``P1`` commit droughts.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_STATUS_PATH = ROOT / "data" / "weather_basket_yes_status.json"
STATUS_PATH = _DEFAULT_STATUS_PATH
_DEFAULT_MOS_STATUS_PATH = ROOT / "data" / "mos_bayes_production" / "status.json"
MOS_STATUS_PATH = _DEFAULT_MOS_STATUS_PATH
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


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _resolve_mos_status_path() -> Path:
    if MOS_STATUS_PATH != _DEFAULT_MOS_STATUS_PATH:
        return MOS_STATUS_PATH
    return STATUS_PATH.parent / "mos_bayes_production" / "status.json"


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


def _launchd_service_state(uid: int) -> tuple[bool, int | None]:
    """Return ``(loaded, pid_or_none)`` for ``com.weather.weather_basket_yes``."""
    proc = subprocess.run(
        ["launchctl", "print", f"gui/{uid}/{SERVICE_LABEL}"],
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


def _load_watchdog_state(now_epoch: float) -> tuple[list[float], float | None]:
    try:
        data = json.loads(WATCHDOG_STATUS_PATH.read_text(encoding="utf-8"))
        hist = data.get("recent_recovery_epochs") or []
        recent = [
            float(x)
            for x in hist
            if isinstance(x, (int, float)) and (now_epoch - float(x)) < RESTART_WINDOW_SEC
        ]
        last_mos_ep_raw = data.get("last_mos_p1_recovery_epoch")
        last_mos_ep = (
            float(last_mos_ep_raw)
            if isinstance(last_mos_ep_raw, (int, float))
            else None
        )
        return recent, last_mos_ep
    except Exception:  # noqa: BLE001
        return [], None


def _write_status(payload: dict[str, Any]) -> None:
    try:
        WATCHDOG_STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = WATCHDOG_STATUS_PATH.with_name(f".{WATCHDOG_STATUS_PATH.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, WATCHDOG_STATUS_PATH)
    except OSError:
        pass


def _invoke_restart_resident(reason_tag: str) -> tuple[str, int | None, str | None]:
    """Invoke ``restart_resident.sh`` safely with a 90s timeout and zero unhandled crash."""
    cmd = [
        "bash",
        str(ROOT / "scripts" / "restart_resident.sh"),
        f"watchdog_{reason_tag}",
        "--who", "watchdog", "--only", "weather_basket_yes", "--force",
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
        return ("ok" if proc.returncode == 0 else "failed"), int(proc.returncode), err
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
            mos_doc = json.loads(m_path.read_text(encoding="utf-8"))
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


def check_and_recover() -> dict[str, Any]:
    now_epoch = time.time()
    uid = os.getuid()
    recent, last_mos_ep = _load_watchdog_state(now_epoch)
    out: dict[str, Any] = {
        "schema": "weather_basket_yes_watchdog_v1",
        "checked_at_utc": _utc_now(),
        "service": SERVICE_LABEL,
        "action": "healthy",
        "reason": None,
        "recent_recovery_epochs": recent,
        "last_mos_p1_recovery_epoch": last_mos_ep,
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

    # Check heartbeat & inflight hang from status JSON
    try:
        st = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        out["action"] = "status_unreadable"
        out["reason"] = f"{type(exc).__name__}:{exc}"[:160]
        _write_status(out)
        return out

    # Give a freshly started process a grace window before judging heartbeat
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
        if len(recent) >= MAX_RESTARTS_PER_WINDOW:
            out["action"] = "restart_throttled"
            out["reason"] = stall_reason
            _write_status(out)
            return out
        outcome, rc, err = _invoke_restart_resident(stall_reason)
        if outcome == "ok":
            out["action"] = "restarted_on_stall"
            recent.append(now_epoch)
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
        elif outcome == "timeout":
            out["action"] = "restart_timeout"
        else:
            out["action"] = "restart_failed"
        out["returncode"] = rc
        if err:
            out["stderr"] = err
        _write_status(out)
        return out

    _write_status(out)
    return out


if __name__ == "__main__":
    result = check_and_recover()
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0)
