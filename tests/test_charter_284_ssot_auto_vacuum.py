"""Charter 284: the rebuilt SSOT is INCREMENTAL auto_vacuum and the cold
offload hands freed pages back after each batch."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from scripts import rebuild_ssot_compact as rebuild
from scripts import ssot_cold_offload as offload


def _source(path: Path, rows: int = 400) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, payload TEXT)")
    conn.execute("CREATE INDEX t_payload ON t(payload)")
    conn.executemany("INSERT INTO t(payload) VALUES(?)", [("x" * 2000,) for _ in range(rows)])
    conn.commit()
    conn.close()


def test_build_creates_incremental_store(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(rebuild, "_residents_running", lambda: [])
    src, dst = tmp_path / "src.db", tmp_path / "dst.db"
    _source(src)
    built = rebuild.build(source=src, target=dst)
    assert built["state"] == "BUILT"
    conn = sqlite3.connect(str(dst))
    assert conn.execute("PRAGMA auto_vacuum").fetchone()[0] == rebuild.AUTO_VACUUM_CODE
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 400
    conn.close()
    checked = rebuild.verify(source=src, target=dst)
    assert checked["auto_vacuum"] == rebuild.AUTO_VACUUM_CODE


def test_return_free_pages_shrinks_incremental_store(tmp_path: Path) -> None:
    db = tmp_path / "inc.db"
    conn = sqlite3.connect(str(db), isolation_level=None)
    conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
    conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, payload TEXT)")
    conn.executemany("INSERT INTO t(payload) VALUES(?)", [("x" * 2000,) for _ in range(400)])
    before = conn.execute("PRAGMA page_count").fetchone()[0]
    conn.execute("DELETE FROM t WHERE id > 40")
    assert conn.execute("PRAGMA freelist_count").fetchone()[0] > 0
    offload._return_free_pages(conn)
    assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0
    assert conn.execute("PRAGMA page_count").fetchone()[0] < before / 2
    conn.close()


def test_return_free_pages_leaves_non_incremental_store(tmp_path: Path) -> None:
    db = tmp_path / "none.db"
    conn = sqlite3.connect(str(db), isolation_level=None)
    conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, payload TEXT)")
    conn.executemany("INSERT INTO t(payload) VALUES(?)", [("x" * 2000,) for _ in range(100)])
    conn.execute("DELETE FROM t")
    free = conn.execute("PRAGMA freelist_count").fetchone()[0]
    offload._return_free_pages(conn)
    assert conn.execute("PRAGMA freelist_count").fetchone()[0] == free
    conn.close()


def test_wait_for_wal_never_checkpoints(tmp_path: Path, monkeypatch) -> None:
    """The writer's TRUNCATE runs at busy_timeout=0; a checkpoint here would
    make it fail closed while the wait could never end (11-05 livelock)."""

    monkeypatch.setattr(offload, "MAX_WAL_BYTES", 16)
    db = tmp_path / "w.db"
    (tmp_path / "w.db-wal").write_bytes(b"\0" * 17)
    seen: list[str] = []

    class Conn:
        def execute(self, sql: str, *args):  # noqa: ANN001
            seen.append(sql)
            raise AssertionError("no statement may run while waiting")

    naps: list[float] = []
    assert offload._wait_for_wal(db, Conn(), limit_sec=30.0, sleep=naps.append) is False
    assert seen == []
    assert naps == [10.0, 10.0, 10.0]


def _blob_store(tmp_path: Path):
    import hashlib
    import json
    from datetime import datetime, timedelta, timezone

    from bayes_basket_target.p0_preselection import (
        STORED_BLOB_TABLE, STORED_BLOBS_KEY, STORED_BLOBS_SCHEMA, ensure_preselection_blob_schema,
    )

    db = tmp_path / "ssot.db"
    conn = sqlite3.connect(str(db), isolation_level=None)
    conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE basket_p0_preselection_plan(preselection_id TEXT PRIMARY KEY, plan_json TEXT)")
    ensure_preselection_blob_schema(conn)
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat().replace("+00:00", "Z")
    young = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    digests = {}
    for name, created in (("kept", old), ("gone", old), ("young", young)):
        text = json.dumps({"name": name, "pad": "x" * 200_000})
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        digests[name] = sha
        conn.execute(f"INSERT INTO {STORED_BLOB_TABLE} VALUES(?,?,?)", (sha, text, created))
    marker = {"schema": STORED_BLOBS_SCHEMA, "table": STORED_BLOB_TABLE,
              "paths": {"boundary": digests["kept"]}}
    conn.execute("INSERT INTO basket_p0_preselection_plan VALUES(?,?)",
                 ("p1", json.dumps({"compiled_plan": {STORED_BLOBS_KEY: marker}})))
    conn.execute("INSERT INTO basket_p0_preselection_plan VALUES(?,?)", ("p2", json.dumps({"compiled_plan": {}})))
    conn.close()
    return db, digests


def test_release_unreferenced_blobs(tmp_path: Path, monkeypatch) -> None:
    db, digests = _blob_store(tmp_path)
    cold_root = tmp_path / "cold"
    monkeypatch.setattr(offload, "BLOB_RELEASE_LOG", tmp_path / "release.jsonl")
    before = db.stat().st_size
    read = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    delete = offload._delete_connection(db)
    out = offload.release_unreferenced_blobs(
        ssot_path=db, read=read, delete=delete, cold_root=cold_root,
        budget=offload.MoveBudget(deadline=None), sleep=lambda _s: None,
        log=tmp_path / "release.jsonl",
    )
    read.close()
    delete.close()
    assert out["state"] == "released" and out["released_rows"] == 1
    conn = sqlite3.connect(str(db))
    left = {r[0] for r in conn.execute("SELECT blob_sha256 FROM basket_p0_preselection_blob")}
    conn.close()
    assert left == {digests["kept"], digests["young"]}
    assert db.stat().st_size < before
    cold = sqlite3.connect(str(offload.cold_path(cold_root, "basket_p0_preselection_plan")))
    assert {r[0] for r in cold.execute("SELECT blob_sha256 FROM basket_p0_preselection_blob")} == set(digests.values())
    cold.close()


def test_release_rechecks_plans_written_after_the_snapshot(tmp_path: Path, monkeypatch) -> None:
    import json

    from bayes_basket_target.p0_preselection import STORED_BLOB_TABLE, STORED_BLOBS_KEY, STORED_BLOBS_SCHEMA

    db, digests = _blob_store(tmp_path)
    real = offload._plan_blob_refs
    calls = {"n": 0}

    def late_plan(conn, *, after_rowid=0):
        calls["n"] += 1
        if calls["n"] == 2:  # under the write lock: a plan naming "gone" landed meanwhile
            marker = {"schema": STORED_BLOBS_SCHEMA, "table": STORED_BLOB_TABLE,
                      "paths": {"boundary": digests["gone"]}}
            conn.execute("INSERT INTO basket_p0_preselection_plan VALUES(?,?)",
                         ("p3", json.dumps({"compiled_plan": {STORED_BLOBS_KEY: marker}})))
        return real(conn, after_rowid=after_rowid)

    monkeypatch.setattr(offload, "_plan_blob_refs", late_plan)
    read = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    delete = offload._delete_connection(db)
    out = offload.release_unreferenced_blobs(
        ssot_path=db, read=read, delete=delete, cold_root=tmp_path / "cold",
        budget=offload.MoveBudget(deadline=None), sleep=lambda _s: None,
        log=tmp_path / "release.jsonl",
    )
    read.close()
    delete.close()
    assert out["released_rows"] == 0


def test_cold_plan_reads_its_released_blob(tmp_path: Path, monkeypatch) -> None:
    db, digests = _blob_store(tmp_path)
    cold_root = tmp_path / "cold"
    read = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    delete = offload._delete_connection(db)
    offload.release_unreferenced_blobs(
        ssot_path=db, read=read, delete=delete, cold_root=cold_root,
        budget=offload.MoveBudget(deadline=None), sleep=lambda _s: None,
        log=tmp_path / "release.jsonl",
    )
    cold = offload._open_cold(offload.cold_path(cold_root, "basket_p0_preselection_plan"))
    offload.ensure_cold_table(read, cold, "basket_p0_preselection_plan")
    cold.close()
    read.close()
    delete.close()
    conn = sqlite3.connect(f"file:{db}", uri=True)
    offload.attach_cold_history(conn, ["basket_p0_preselection_plan"], root=cold_root,
                                manifest=tmp_path / "none.jsonl")
    got = conn.execute("SELECT COUNT(*) FROM basket_p0_preselection_blob WHERE blob_sha256=?",
                       (digests["gone"],)).fetchone()[0]
    conn.close()
    assert got == 1
