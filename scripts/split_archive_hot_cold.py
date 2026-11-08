#!/usr/bin/env python3
"""Split archive.db into an SSD hot store and an external-disk cold snapshot.

User ruling 2026-11-07 (「5」, ceiling kept at 110 GiB on 11-08): archive.db on
the USB disk (~250 random IOPS) stalled every production cycle -- a cycle ran
39 minutes to two hours against its 300 s target, the disk at 270-350 tps
with only ~6 MB/s moved.  Of its 20.8 GB, three tables (~8.7 GB) belong to
the retired sequential-Bayes line and nothing on the production import path
reads them (the daemon's 874 imported modules include none of the legacy
writers; no trigger, view or foreign key names them):

  strong_observation_updates  ~4.9 GB
  event_fact_summary_cache    ~2.2 GB  (zero references in the tree)
  posterior_checkpoints       ~1.6 GB

Every other table is copied, row for row with its rowid, into a new hot file
on the SSD.  The original file is not edited: it is renamed whole into the
cold tier and stays the full history, so nothing is deleted and the move is
reversible by renaming it back.

Fails closed: each copied table is hashed while it is read from the source
and again from the new file; any mismatch, a failed quick_check, or a write
to the source while the copy ran (``PRAGMA data_version``) leaves the source
in place and the new file unused.

The caller stops every writer first (``--swap`` refuses while the source WAL
holds frames written after the copy started).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import struct
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

COLD_TABLES = (
    "strong_observation_updates",
    "event_fact_summary_cache",
    "posterior_checkpoints",
)
SCHEMA = "archive_hot_cold_split_v1"
READ_BATCH = 2000


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _encode(value: Any) -> bytes:
    if value is None:
        return b"N"
    if isinstance(value, int):
        return b"I" + str(value).encode()
    if isinstance(value, float):
        return b"F" + struct.pack(">d", value)
    if isinstance(value, str):
        raw = value.encode("utf-8", "surrogatepass")
        return b"S" + str(len(raw)).encode() + b":" + raw
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        return b"B" + str(len(raw)).encode() + b":" + raw
    raise TypeError(f"unexpected sqlite value type {type(value)!r}")


def _feed(digest: "hashlib._Hash", rows: Iterable[Sequence[Any]]) -> int:
    count = 0
    for row in rows:
        digest.update(b"(")
        for value in row:
            digest.update(_encode(value))
            digest.update(b",")
        digest.update(b")")
        count += 1
    return count


def _rowid_alias(conn: sqlite3.Connection, schema: str, table: str) -> bool:
    info = conn.execute(f"PRAGMA {schema}.table_info({_q(table)})").fetchall()
    pks = [row for row in info if row[5]]
    return len(pks) == 1 and str(pks[0][2]).strip().upper() == "INTEGER"


def _columns(conn: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA {schema}.table_xinfo({_q(table)})")]


def copy_tables(source: Path, target: Path, *, cold: Sequence[str] = COLD_TABLES,
                log=print) -> dict[str, Any]:
    """Build ``target`` from ``source`` minus ``cold``; return the receipt."""

    if target.exists():
        raise SystemExit(f"target exists: {target}")
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=60.0)
    src.execute("PRAGMA query_only=ON")
    version_start = src.execute("PRAGMA data_version").fetchone()[0]
    objects = src.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
        "ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 WHEN 'view' THEN 2 ELSE 3 END, rowid"
    ).fetchall()
    tables = [o for o in objects if o[0] == "table"]
    missing = [t for t in cold if t not in {o[1] for o in tables}]
    if missing:
        raise SystemExit(f"cold tables missing from source: {missing}")
    page_size = src.execute("PRAGMA page_size").fetchone()[0]
    user_version = src.execute("PRAGMA user_version").fetchone()[0]
    application_id = src.execute("PRAGMA application_id").fetchone()[0]

    dst = sqlite3.connect(str(target), isolation_level=None)
    dst.execute(f"PRAGMA page_size={int(page_size)}")
    dst.execute("PRAGMA journal_mode=OFF")
    dst.execute("PRAGMA synchronous=OFF")
    dst.execute(f"PRAGMA user_version={int(user_version)}")
    dst.execute(f"PRAGMA application_id={int(application_id)}")

    receipt: dict[str, Any] = {
        "schema": SCHEMA,
        "source": str(source),
        "target": str(target),
        "started_at_utc": _utc(),
        "cold_tables": {},
        "hot_tables": {},
    }
    for _type, name, _tbl, sql in tables:
        if name in cold:
            n = src.execute(f"SELECT count(*) FROM {_q(name)}").fetchone()[0]
            receipt["cold_tables"][name] = {"rows": n}
            continue
        dst.execute(sql)
    hot = [o[1] for o in tables if o[1] not in cold]
    for name in hot:
        started = time.monotonic()
        cols = _columns(src, "main", name)
        alias = _rowid_alias(src, "main", name)
        select_cols = ([] if alias else ["rowid"]) + cols
        insert_cols = ([] if alias else ["rowid"]) + cols
        sel = f"SELECT {','.join(_q(c) if c != 'rowid' else 'rowid' for c in select_cols)} FROM {_q(name)} ORDER BY rowid"
        ins = (f"INSERT INTO {_q(name)}({','.join(_q(c) if c != 'rowid' else 'rowid' for c in insert_cols)}) "
               f"VALUES ({','.join('?' * len(insert_cols))})")
        digest = hashlib.sha256()
        rows = 0
        cur = src.execute(sel)
        dst.execute("BEGIN")
        while True:
            batch = cur.fetchmany(READ_BATCH)
            if not batch:
                break
            rows += _feed(digest, batch)
            dst.executemany(ins, batch)
        dst.execute("COMMIT")
        receipt["hot_tables"][name] = {
            "rows": rows,
            "sha256": digest.hexdigest(),
            "rowid_alias": alias,
            "copy_sec": round(time.monotonic() - started, 1),
        }
        if rows >= 50000 or time.monotonic() - started > 10:
            log(f"  {name}: {rows} rows {time.monotonic() - started:.0f}s")
    seq = src.execute("SELECT name FROM sqlite_master WHERE name='sqlite_sequence'").fetchone()
    if seq:
        seq_rows = src.execute(
            f"SELECT name,seq FROM sqlite_sequence WHERE name IN ({','.join('?' * len(hot))})", hot
        ).fetchall()
        if seq_rows:
            dst.execute("BEGIN")
            dst.execute("DELETE FROM sqlite_sequence")
            dst.executemany("INSERT INTO sqlite_sequence(name,seq) VALUES (?,?)", seq_rows)
            dst.execute("COMMIT")
        receipt["sqlite_sequence_rows"] = len(seq_rows)
    for type_, name, tbl, sql in objects:
        if type_ == "table" or sql is None or tbl in cold:
            continue
        dst.execute(sql)
    receipt["objects"] = {
        t: dst.execute("SELECT count(*) FROM sqlite_master WHERE type=?", (t,)).fetchone()[0]
        for t in ("table", "index", "trigger", "view")
    }
    version_end = src.execute("PRAGMA data_version").fetchone()[0]
    receipt["source_written_during_copy"] = version_end != version_start
    src.close()

    # Verify from the new file, independently of the copy path.
    for name, meta in receipt["hot_tables"].items():
        cols = _columns(dst, "main", name)
        select_cols = ([] if meta["rowid_alias"] else ["rowid"]) + cols
        sel = f"SELECT {','.join(_q(c) if c != 'rowid' else 'rowid' for c in select_cols)} FROM {_q(name)} ORDER BY rowid"
        digest = hashlib.sha256()
        cur = dst.execute(sel)
        n = 0
        while True:
            batch = cur.fetchmany(READ_BATCH)
            if not batch:
                break
            n += _feed(digest, batch)
        meta["verified"] = n == meta["rows"] and digest.hexdigest() == meta["sha256"]
    receipt["quick_check"] = dst.execute("PRAGMA quick_check").fetchone()[0]
    dst.execute("PRAGMA journal_mode=WAL")
    dst.close()
    receipt["target_bytes"] = target.stat().st_size
    receipt["finished_at_utc"] = _utc()
    receipt["verified"] = (
        all(m["verified"] for m in receipt["hot_tables"].values())
        and receipt["quick_check"] == "ok"
        and not receipt["source_written_during_copy"]
    )
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args(argv)
    receipt = copy_tables(args.source.resolve(), args.target, log=lambda m: print(m, flush=True))
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(receipt, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    bad = [n for n, m in receipt["hot_tables"].items() if not m["verified"]]
    print(json.dumps({k: receipt[k] for k in ("verified", "quick_check", "source_written_during_copy",
                                              "target_bytes", "objects")}), flush=True)
    if bad:
        print("UNVERIFIED:", bad, flush=True)
    return 0 if receipt["verified"] else 2


if __name__ == "__main__":
    sys.exit(main())
