"""Minimal Passive Sidecar Store for Satellite `kt_ring[8, 2]` Telemetry.

Writes compact 34-byte ring records exclusively to `/Users/xiong/weather_hot/sat_kt_ring_live_v1.sqlite`
(`WITHOUT ROWID`, WAL, `busy_timeout=5000`).
NEVER touches `bayes_basket_target_ssot.db`, NEVER holds SSOT writer locks, and degrades fail-soft
on any exception so live scalar SWR pipelines are 100% unaffected.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import sqlite3
import threading
from typing import Any, Mapping, Sequence

from .sat_kt_ring_extractor import PACK_BYTES

DEFAULT_KT_RING_DB_PATH = Path("/Users/xiong/weather_hot/sat_kt_ring_live_v1.sqlite")
ENV_DB_PATH_KEY = "PM_SAT_KT_RING_DB_PATH"
MIN_FREE_DISK_BYTES = 1 * 1024 ** 3
BUSY_TIMEOUT_MS = 5000

_DDL = """
CREATE TABLE IF NOT EXISTS sat_kt_ring_frames (
    station_id TEXT NOT NULL,
    scan_utc TEXT NOT NULL,
    source_id TEXT NOT NULL,
    kt_0 REAL,
    valid_mask_u16 INTEGER NOT NULL,
    kt_ring_blob BLOB NOT NULL,
    created_at_utc TEXT NOT NULL,
    PRIMARY KEY (station_id, scan_utc, source_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_kt_ring_scan_utc ON sat_kt_ring_frames(scan_utc);
"""

_WRITE_LOCK = threading.Lock()
_INITIALIZED_PATHS: set[Path] = set()


def resolve_kt_ring_db_path(db_path: Path | str | None = None) -> Path | None:
    if db_path is not None:
        return Path(db_path)
    env_p = os.environ.get(ENV_DB_PATH_KEY, "").strip()
    if env_p:
        return Path(env_p)
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    return DEFAULT_KT_RING_DB_PATH


def _scan_utc_iso(dt_or_str: datetime | str) -> str:
    if isinstance(dt_or_str, datetime):
        return dt_or_str.astimezone(timezone.utc).replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%MZ")
    return str(dt_or_str).strip()


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def record_kt_ring_batch(
    rows: Sequence[Mapping[str, Any]],
    *,
    db_path: Path | str | None = None,
) -> int:
    """Persist a batch of compact 34-byte `kt_ring` records to the standalone WAL sidecar DB.

    Each row mapping expects: `station_id`, `scan_utc`, `source_id`, `kt_0`, `valid_mask_u16`, `packed_bytes`.
    Returns number of rows upserted.
    """
    if not rows:
        return 0
    target = resolve_kt_ring_db_path(db_path)
    if target is None:
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(target.parent).free < MIN_FREE_DISK_BYTES:
        return 0

    now_u = _now_utc_iso()
    payload: list[tuple[str, str, str, float | None, int, bytes, str]] = []
    for r in rows:
        blob = bytes(r["packed_bytes"])
        if len(blob) != PACK_BYTES:
            continue
        vm = int(r["valid_mask_u16"])
        kt0_raw = r.get("kt_0")
        kt0 = None if kt0_raw is None else float(kt0_raw)
        if vm == 0 and kt0 is None:
            continue
        payload.append((
            str(r["station_id"]).strip().upper(),
            _scan_utc_iso(r["scan_utc"]),
            str(r["source_id"]).strip(),
            kt0,
            vm,
            blob,
            now_u,
        ))
    if not payload:
        return 0

    with _WRITE_LOCK:
        con = sqlite3.connect(str(target), timeout=BUSY_TIMEOUT_MS / 1000.0)
        try:
            con.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            if target not in _INITIALIZED_PATHS:
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("PRAGMA synchronous=NORMAL")
                con.executescript(_DDL)
                _INITIALIZED_PATHS.add(target)
            with con:
                con.executemany(
                    "INSERT OR REPLACE INTO sat_kt_ring_frames "
                    "(station_id, scan_utc, source_id, kt_0, valid_mask_u16, kt_ring_blob, created_at_utc) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    payload,
                )
            return len(payload)
        finally:
            con.close()


def record_kt_ring_batch_safe(
    rows: Sequence[Mapping[str, Any]],
    *,
    db_path: Path | str | None = None,
) -> int:
    """Fail-soft wrapper: swallows all exceptions so passive telemetry NEVER impacts live SWR collection."""
    try:
        return record_kt_ring_batch(rows, db_path=db_path)
    except Exception:  # noqa: BLE001 -- passive sidecar MUST NEVER disrupt live SWR decoders
        return 0


__all__ = [
    "DEFAULT_KT_RING_DB_PATH",
    "ENV_DB_PATH_KEY",
    "resolve_kt_ring_db_path",
    "record_kt_ring_batch",
    "record_kt_ring_batch_safe",
]
