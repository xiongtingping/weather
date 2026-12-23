#!/usr/bin/env python3
"""Read-only watchdog for ``com.weather.weather_basket_yes``.

Runs every 30s in the user launchd domain (no sudo, no SSOT writes):
  1. Yields safely whenever ``ssot_cold_offload.py --apply`` is running or the
     manual stop flag ``data/runtime/weather_basket_yes_manual_stop.flag`` exists.
  2. Automatically bootstraps/kickstarts ``com.weather.weather_basket_yes`` if
     the service is unloaded or has no live PID (e.g. after a bulk cold offload
     or unexpected exit).
  3. Automatically restarts the service via ``launchctl kickstart -k`` if its
     heartbeat stalls (>180s) or a production cycle hangs (>1200s), bounded by a
     restart-storm guard (at most 2 forced restarts per 10 minutes).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
STATUS_PATH = ROOT / "data" / "weather_basket_yes_status.json"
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


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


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


def _load_watchdog_history() -> list[float]:
    try:
        data = json.loads(WATCHDOG_STATUS_PATH.read_text(encoding="utf-8"))
        hist = data.get("recent_recovery_epochs") or []
        now = time.time()
        return [float(x) for x in hist if isinstance(x, (int, float)) and (now - float(x)) < RESTART_WINDOW_SEC]
    except Exception:  # noqa: BLE001
        return []


def _write_status(payload: dict[str, Any]) -> None:
    try:
        WATCHDOG_STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = WATCHDOG_STATUS_PATH.with_name(f".{WATCHDOG_STATUS_PATH.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, WATCHDOG_STATUS_PATH)
    except OSError:
        pass


def check_and_recover() -> dict[str, Any]:
    now_epoch = time.time()
    uid = os.getuid()
    recent = _load_watchdog_history()
    out: dict[str, Any] = {
        "schema": "weather_basket_yes_watchdog_v1",
        "checked_at_utc": _utc_now(),
        "service": SERVICE_LABEL,
        "action": "healthy",
        "reason": None,
        "recent_recovery_epochs": recent,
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
        proc = subprocess.run(
            ["bash", str(ROOT / "scripts" / "restart_resident.sh"), "watchdog_no_live_pid", "--who", "watchdog", "--only", "weather_basket_yes", "--force"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        out["action"] = "kickstarted" if proc.returncode == 0 else "kickstart_failed"
        out["reason"] = "no_live_pid"
        out["returncode"] = proc.returncode
        if proc.returncode == 0:
            recent.append(now_epoch)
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
        proc = subprocess.run(
            ["bash", str(ROOT / "scripts" / "restart_resident.sh"), f"watchdog_{stall_reason}", "--who", "watchdog", "--only", "weather_basket_yes", "--force"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        out["action"] = "restarted_on_stall" if proc.returncode == 0 else "restart_failed"
        out["reason"] = stall_reason
        out["returncode"] = proc.returncode
        if proc.returncode == 0:
            recent.append(now_epoch)
        _write_status(out)
        return out

    _write_status(out)
    return out


if __name__ == "__main__":
    result = check_and_recover()
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0)
