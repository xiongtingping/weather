import importlib.util
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("split_archive_hot_cold", ROOT / "scripts" / "split_archive_hot_cold.py")
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)


def _source(path: Path) -> None:
    c = sqlite3.connect(path)
    c.executescript(
        """
        PRAGMA journal_mode=WAL;
        CREATE TABLE polls(poll_id TEXT PRIMARY KEY, body BLOB, n REAL);
        CREATE TABLE seqd(id INTEGER PRIMARY KEY AUTOINCREMENT, v TEXT);
        CREATE INDEX idx_polls_n ON polls(n);
        CREATE TRIGGER polls_no_update BEFORE UPDATE ON polls BEGIN SELECT RAISE(ABORT,'append only'); END;
        CREATE TABLE posterior_checkpoints(id TEXT PRIMARY KEY, blob BLOB);
        CREATE INDEX idx_cp ON posterior_checkpoints(blob);
        CREATE TABLE strong_observation_updates(x);
        CREATE TABLE event_fact_summary_cache(y);
        """
    )
    c.executemany("INSERT INTO polls VALUES (?,?,?)", [(f"p{i}", bytes([i % 256]) * 50, i / 3) for i in range(5000)])
    c.execute("DELETE FROM polls WHERE poll_id='p7'")  # rowid gap must survive
    c.executemany("INSERT INTO seqd(v) VALUES (?)", [("a",), ("b",), (None,)])
    c.execute("DELETE FROM seqd WHERE id=3")
    c.execute("INSERT INTO posterior_checkpoints VALUES ('c', x'00')")
    c.commit()
    c.close()


def test_copy_drops_cold_tables_and_keeps_rows_rowids_and_objects(tmp_path):
    src = tmp_path / "archive.db"
    dst = tmp_path / "hot.db"
    _source(src)
    receipt = mod.copy_tables(src, dst, log=lambda m: None)
    assert receipt["verified"] is True
    assert set(receipt["cold_tables"]) == set(mod.COLD_TABLES)
    c = sqlite3.connect(dst)
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
    assert "posterior_checkpoints" not in names and "idx_cp" not in names
    assert {"polls", "seqd", "idx_polls_n", "polls_no_update"} <= names
    s = sqlite3.connect(src)
    assert c.execute("SELECT rowid,* FROM polls ORDER BY rowid").fetchall() == s.execute(
        "SELECT rowid,* FROM polls ORDER BY rowid").fetchall()
    assert c.execute("SELECT seq FROM sqlite_sequence WHERE name='seqd'").fetchone() == (3,)
    assert c.execute("PRAGMA journal_mode").fetchone() == ("wal",)


def test_write_during_copy_is_not_verified(tmp_path, monkeypatch):
    src = tmp_path / "archive.db"
    dst = tmp_path / "hot.db"
    _source(src)
    real_feed = mod._feed
    state = {"done": False}

    def feed(digest, rows):
        if not state["done"]:
            state["done"] = True
            w = sqlite3.connect(src)
            w.execute("INSERT INTO seqd(v) VALUES ('late')")
            w.commit()
            w.close()
        return real_feed(digest, rows)

    monkeypatch.setattr(mod, "_feed", feed)
    receipt = mod.copy_tables(src, dst, log=lambda m: None)
    assert receipt["source_written_during_copy"] is True
    assert receipt["verified"] is False
