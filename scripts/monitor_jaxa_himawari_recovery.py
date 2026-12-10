#!/usr/bin/env python3
"""Daily monitor for JAXA Himawari L3 SWR (jaxa_himawari_l3_swr) recovery.

Read-only FTPS directory probe against ftp.ptree.jaxa.jp (no file downloads,
zero SSOT writes). Persists rolling daily history to
``data/runtime/jaxa_himawari_recovery_watch_v1.json`` and emits a macOS
notification on transition to ``RECOVERED``.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import jaxa_ptree_radiation as jaxa

SCHEMA = "jaxa_himawari_recovery_watch_v1"
DEFAULT_STATE_PATH = ROOT / "data" / "runtime" / "jaxa_himawari_recovery_watch_v1.json"
DEFAULT_MAX_LAG_HOURS = 6.0
HISTORY_KEEP = 60


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def probe_jaxa_l3_swr(
    now_utc: datetime | None = None,
    *,
    max_lag_hours: float = DEFAULT_MAX_LAG_HOURS,
    list_fn: Callable[[str], list[str]] | None = None,
) -> dict[str, Any]:
    """Inspect recent UTC directories on JAXA P-Tree L3 PAR."""
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    lister = list_fn or jaxa._listing

    try:
        versions = sorted(name for name in lister(jaxa.PRODUCT_DIR) if name.isdigit())
        if not versions:
            return {
                "checked_at_utc": _utc_iso(now),
                "state": "UNREACHABLE",
                "version": None,
                "latest_hour_utc": None,
                "latest_file": None,
                "lag_hours": None,
                "error": "no_product_version_directory",
            }
        ver = versions[-1]
    except Exception as exc:  # noqa: BLE001
        return {
            "checked_at_utc": _utc_iso(now),
            "state": "UNREACHABLE",
            "version": None,
            "latest_hour_utc": None,
            "latest_file": None,
            "lag_hours": None,
            "error": f"{type(exc).__name__}: {str(exc)[:180]}",
        }

    latest_dt: datetime | None = None
    latest_file: str | None = None
    last_err: str | None = None
    for delta_days in (0, 1, 2):
        day = now.date() - timedelta(days=delta_days)
        directory = f"{jaxa.PRODUCT_DIR}/{ver}/{day:%Y%m}/{day:%d}"
        try:
            names = lister(directory)
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {str(exc)[:180]}"
            continue
        for name in names:
            m = jaxa._FILE_RE.match(name)
            if not m:
                continue
            dt = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H").replace(tzinfo=timezone.utc)
            if latest_dt is None or dt > latest_dt:
                latest_dt = dt
                latest_file = f"{directory}/{name}"
        if latest_dt is not None:
            break

    if latest_dt is None:
        return {
            "checked_at_utc": _utc_iso(now),
            "state": "STALE",
            "version": ver,
            "latest_hour_utc": None,
            "latest_file": None,
            "lag_hours": None,
            "error": last_err or "no_files_in_recent_3_days",
        }

    lag_hours = round((now - (latest_dt + timedelta(hours=1))).total_seconds() / 3600.0, 2)
    state = "RECOVERED" if lag_hours <= max_lag_hours else "STALE"
    return {
        "checked_at_utc": _utc_iso(now),
        "state": state,
        "version": ver,
        "latest_hour_utc": latest_dt.strftime("%Y-%m-%dT%H:00Z"),
        "latest_file": latest_file,
        "lag_hours": lag_hours,
        "error": None,
    }


def _notify_macos(title: str, message: str) -> bool:
    if sys.platform != "darwin":
        return False
    safe_t = title.replace('"', '\\"')
    safe_m = message.replace('"', '\\"')
    try:
        res = subprocess.run(
            ["osascript", "-e", f'display notification "{safe_m}" with title "{safe_t}"'],
            capture_output=True,
            timeout=10,
            check=False,
        )
        return res.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def run_check(
    *,
    state_path: Path = DEFAULT_STATE_PATH,
    max_lag_hours: float = DEFAULT_MAX_LAG_HOURS,
    now_utc: datetime | None = None,
    list_fn: Callable[[str], list[str]] | None = None,
    notify: bool = True,
) -> dict[str, Any]:
    prev: dict[str, Any] = {}
    if state_path.exists():
        try:
            prev = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev = {}

    probe = probe_jaxa_l3_swr(now_utc=now_utc, max_lag_hours=max_lag_hours, list_fn=list_fn)
    prev_state = prev.get("state")
    state_changed = prev_state is not None and prev_state != probe["state"]
    just_recovered = probe["state"] == "RECOVERED" and prev_state != "RECOVERED"

    history = list(prev.get("history") or [])
    history.append({
        "checked_at_utc": probe["checked_at_utc"],
        "state": probe["state"],
        "latest_hour_utc": probe["latest_hour_utc"],
        "lag_hours": probe["lag_hours"],
        "error": probe["error"],
    })
    history = history[-HISTORY_KEEP:]

    notified = False
    if notify and just_recovered:
        msg = f"jaxa_himawari_l3_swr 已恢复：最新小时 {probe['latest_hour_utc']}（滞后 {probe['lag_hours']}h）"
        notified = _notify_macos("JAXA Himawari 恢复通知", msg)

    doc = {
        "schema": SCHEMA,
        "product": "jaxa_himawari_l3_swr",
        "max_lag_hours": max_lag_hours,
        **probe,
        "previous_state": prev_state,
        "state_changed": state_changed,
        "just_recovered": just_recovered,
        "recovered_at_utc": probe["checked_at_utc"] if just_recovered else prev.get("recovered_at_utc"),
        "notified": notified,
        "history": history,
    }

    state_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=state_path.parent, prefix=state_path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, state_path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return doc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-path", type=Path, default=DEFAULT_STATE_PATH)
    parser.add_argument("--max-lag-hours", type=float, default=DEFAULT_MAX_LAG_HOURS)
    parser.add_argument("--no-notify", action="store_true")
    args = parser.parse_args()

    doc = run_check(
        state_path=args.state_path,
        max_lag_hours=args.max_lag_hours,
        notify=not args.no_notify,
    )
    print(
        f"[{doc['checked_at_utc']}] jaxa_himawari_l3_swr state={doc['state']} "
        f"latest={doc['latest_hour_utc']} lag_h={doc['lag_hours']} "
        f"just_recovered={doc['just_recovered']} err={doc['error']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
