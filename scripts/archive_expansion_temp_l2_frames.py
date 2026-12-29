#!/usr/bin/env python3
"""Isolated Official Polymarket CLOB Multi-Level L2 Archiver for Expansion Temperature Markets.

Covers BOTH parallel expansion tracks with ZERO edits/writes/interference to live T_max services:
  1. Track I (`DAILY_TMIN`): All admissible fleet ICAO cities with `Lowest temperature in [City]`
     markets (mapped strictly via `config/trading/awc_truth_ingress_v1.json` Charter 276 contract;
     non-ICAO sources such as HKO are explicitly skipped).
  2. Track II (`MACRO_GISS_LOTI`): Active NASA GISS Global Land-Ocean Temperature Index markets
     (`Temperature Increase (ºC)` monthly anomaly brackets + monthly/annual `hottest on record` rank).

Architecture invariants:
  - Zero touches on `bayes_basket_target_ssot.db`, `archive.db`, or `market_ws_listener.py`.
  - Uses cached Gamma API catalog discovery (30-min TTL) + batched official CLOB `POST /books`
    to capture real multi-level L2 (`asks` ascending top-N, `bids` descending top-N, `tick_size`,
    `min_order_size`, `book_timestamp_ms`) at 5-minute `slot_utc` resolution.
  - Writes compressed `zlib` bucket payloads to `/Users/xiong/weather_hot/l2_archive/expansion_temp_l2_frames_YYYY_MM.sqlite`
    with `PRAGMA journal_mode=DELETE` (no lingering WAL files) and a 2.0 GiB free-disk fail-closed guard.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
import urllib.parse
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import httpx

ROOT = Path(__file__).resolve().parents[1]
HOT = Path("/Users/xiong/weather_hot")
ARCHIVE_DIR = HOT / "l2_archive"
AWC_CONFIG_PATH = ROOT / "config" / "trading" / "awc_truth_ingress_v1.json"
DEFAULT_CATALOG_CACHE_PATH = ARCHIVE_DIR / "expansion_temp_catalog_cache.json"

GAMMA_SEARCH_URL = "https://gamma-api.polymarket.com/public-search"
CLOB_BOOKS_URL = "https://clob.polymarket.com/books"
MIN_FREE_BYTES = 2 * 1024 * 1024 * 1024  # 2.0 GiB safety floor
CATALOG_TTL_SECONDS = 1800.0
CLOB_BATCH_SIZE = 150

FAMILY_DAILY_TMIN = "DAILY_TMIN"
FAMILY_MACRO_GISS = "MACRO_GISS_LOTI"

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS official_expansion_l2_frames (
    market_family TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    event_key TEXT NOT NULL,
    slot_utc TEXT NOT NULL,
    event_slug TEXT NOT NULL,
    local_date TEXT,
    local_hour INTEGER,
    local_minute INTEGER,
    settlement_timezone TEXT,
    settlement_unit TEXT,
    observed_at_utc TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    n_buckets INTEGER NOT NULL,
    n_live_asks INTEGER NOT NULL,
    n_live_bids INTEGER NOT NULL,
    buckets_zlib BLOB NOT NULL,
    PRIMARY KEY (market_family, scope_id, event_key, slot_utc)
);
CREATE INDEX IF NOT EXISTS idx_exp_l2_family_event
    ON official_expansion_l2_frames (market_family, event_key, scope_id);
CREATE INDEX IF NOT EXISTS idx_exp_l2_local
    ON official_expansion_l2_frames (market_family, local_date, scope_id, local_hour);
"""

_LOWEST_SLUG_RE = re.compile(
    r"^lowest-temperature-in-(?P<city>[a-z0-9-]+)-on-(?P<month>[a-z]+)-(?P<day>\d{1,2})-(?P<year>\d{4})$"
)
_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
}


def _candidate_proxies() -> list[str | None]:
    """Return `[env_proxy, None]` or `[None, 'http://127.0.0.1:1082']` so launchd runs survive proxy restarts."""
    seen: list[str | None] = []
    for key in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        val = str(os.environ.get(key) or "").strip()
        if val and val not in seen:
            seen.append(val)
    if None not in seen:
        seen.append(None)
    if "http://127.0.0.1:1082" not in seen:
        seen.append("http://127.0.0.1:1082")
    return seen


def _floor_slot_utc(dt: datetime, interval_minutes: int) -> str:
    step = max(1, int(interval_minutes))
    floored_min = (dt.minute // step) * step
    return dt.replace(minute=floored_min, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%MZ")


def compact_levels(raw_levels: Any, *, reverse: bool, top_n: int = 5) -> list[list[float]]:
    """Normalize CLOB price/size levels: ascending for asks (`reverse=False`), descending for bids (`reverse=True`)."""
    out: list[tuple[float, float]] = []
    if isinstance(raw_levels, Sequence):
        for lv in raw_levels:
            if not isinstance(lv, Mapping):
                continue
            try:
                px = float(lv.get("price"))
                sh = float(lv.get("size", lv.get("shares", 0.0)))
            except (TypeError, ValueError):
                continue
            if 0.0 < px < 1.0 and sh > 0.0:
                out.append((round(px, 4), round(sh, 4)))
    out.sort(key=lambda x: -x[0] if reverse else x[0])
    return [[px, sh] for px, sh in out[:top_n]]


def load_fleet_city_bindings(config_path: Path = AWC_CONFIG_PATH) -> dict[str, dict[str, str]]:
    """Load canonical `(city_slug -> {station_id, settlement_timezone, unit})` from Charter 205/276 config."""
    doc = json.loads(config_path.read_text(encoding="utf-8"))
    tz_map = doc.get("settlement_timezones") or {}
    cities_cfg = ((doc.get("settlement_source_contract") or {}).get("cities")) or {}
    bindings: dict[str, dict[str, str]] = {}
    for city_slug, entry in cities_cfg.items():
        if not isinstance(entry, Mapping):
            continue
        st = str(entry.get("station_id") or "").strip().upper()
        tz = str(tz_map.get(city_slug) or "").strip()
        unit = str(entry.get("unit") or "C").strip().upper()
        if len(st) == 4 and tz:
            bindings[str(city_slug).strip().lower()] = {
                "station_id": st,
                "settlement_timezone": tz,
                "settlement_unit": unit,
            }
    # Polymarket occasionally aliases `seoul-incheon` to `seoul` (RKSI)
    if "seoul" in bindings and "seoul-incheon" not in bindings:
        bindings["seoul-incheon"] = dict(bindings["seoul"])
    return bindings


def parse_lowest_temp_slug(slug: str) -> tuple[str, str] | None:
    """Extract `(city_slug, YYYY-MM-DD)` from a Polymarket daily lowest-temperature event slug."""
    m = _LOWEST_SLUG_RE.match(str(slug or "").strip().lower())
    if m is None:
        return None
    mon = _MONTHS.get(m.group("month"))
    if mon is None:
        return None
    day = int(m.group("day"))
    year = int(m.group("year"))
    try:
        ev_date = datetime(year, mon, day).strftime("%Y-%m-%d")
    except ValueError:
        return None
    return m.group("city"), ev_date


def classify_expansion_event(
    event: Mapping[str, Any],
    fleet_bindings: Mapping[str, Mapping[str, str]],
) -> dict[str, Any] | None:
    """Classify a Gamma event into `DAILY_TMIN` or `MACRO_GISS_LOTI` scope metadata, or None."""
    if event.get("closed") is True:
        return None
    slug = str(event.get("slug") or "").strip().lower()
    title = str(event.get("title") or "").strip()
    desc = str(event.get("description") or "")
    markets = event.get("markets") or []
    if not slug or not isinstance(markets, list) or not markets:
        return None

    # 1) Track I: Daily Lowest Temperature on admissible fleet ICAO station (routine METAR rule)
    parsed_low = parse_lowest_temp_slug(slug)
    if parsed_low is not None or "lowest temperature in " in title.lower():
        if parsed_low is None:
            return None
        city_slug, event_date = parsed_low
        binding = fleet_bindings.get(city_slug)
        if binding is None:
            return None
        # Charter 276 verification: ensure routine METAR / station ID match
        st = binding["station_id"]
        if f"({st})" not in desc and "routine (METAR)" not in desc and "Wunderground" not in desc:
            return None
        buckets = _extract_event_yes_tokens(markets)
        if not buckets:
            return None
        return {
            "market_family": FAMILY_DAILY_TMIN,
            "scope_id": st,
            "event_key": event_date,
            "event_slug": slug,
            "settlement_timezone": binding["settlement_timezone"],
            "settlement_unit": binding["settlement_unit"],
            "buckets": buckets,
        }

    # 2) Track II: NASA GISS Global Land-Ocean Temperature Index (Monthly Anomaly & Monthly/Annual Rank)
    if "Global Land-Ocean Temperature Index" in desc or "GLB.Ts+dSST" in desc:
        buckets = _extract_event_yes_tokens(markets)
        if not buckets:
            return None
        scope_id = "GISS_LOTI_ANOMALY" if "temperature-increase" in slug else "GISS_LOTI_RANK"
        return {
            "market_family": FAMILY_MACRO_GISS,
            "scope_id": scope_id,
            "event_key": slug,
            "event_slug": slug,
            "settlement_timezone": "America/New_York",
            "settlement_unit": "C_0.01" if scope_id == "GISS_LOTI_ANOMALY" else "RANK",
            "buckets": buckets,
        }

    return None


def _extract_event_yes_tokens(markets: Sequence[ Any ]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, m in enumerate(markets):
        if not isinstance(m, Mapping):
            continue
        if m.get("closed") is True:
            continue
        raw_clob = m.get("clobTokenIds")
        tok_list: list[str] = []
        if isinstance(raw_clob, str) and raw_clob.strip():
            try:
                parsed = json.loads(raw_clob)
                if isinstance(parsed, list):
                    tok_list = [str(x).strip() for x in parsed if str(x).strip()]
            except ValueError:
                tok_list = []
        elif isinstance(raw_clob, list):
            tok_list = [str(x).strip() for x in raw_clob if str(x).strip()]
        if not tok_list:
            continue
        label = str(m.get("groupItemTitle") or m.get("question") or f"bucket_{idx}").strip()
        out.append({
            "bucket_index": idx,
            "bucket": label,
            "yes_token_id": tok_list[0],
            "market_slug": str(m.get("slug") or ""),
            "condition_id": str(m.get("conditionId") or ""),
        })
    return out


def discover_active_expansion_scopes(
    client: httpx.Client,
    fleet_bindings: Mapping[str, Mapping[str, str]],
) -> list[dict[str, Any]]:
    """Query Gamma public-search across both expansion tracks and return deduplicated scope specs."""
    queries = (
        ("lowest temperature", 5),
        ("temperature increase", 2),
        ("hottest on record", 2),
        ("hottest years on record", 1),
    )
    raw_events: dict[str, Mapping[str, Any]] = {}
    for q, max_pages in queries:
        for page in range(1, max_pages + 1):
            url = (
                f"{GAMMA_SEARCH_URL}?q={urllib.parse.quote(q)}"
                f"&events_status=active&limit_per_type=50&page={page}"
            )
            resp = client.get(url, headers={"Accept": "application/json", "User-Agent": "weather-l2-sidecar/1"})
            resp.raise_for_status()
            evs = (resp.json() or {}).get("events") or []
            if not isinstance(evs, list) or not evs:
                break
            for ev in evs:
                if isinstance(ev, Mapping) and ev.get("id") is not None:
                    raw_events[str(ev["id"])] = ev
            if len(evs) < 50:
                break

    scopes_by_pk: dict[tuple[str, str, str], dict[str, Any]] = {}
    for ev in raw_events.values():
        spec = classify_expansion_event(ev, fleet_bindings)
        if spec is not None:
            pk = (spec["market_family"], spec["scope_id"], spec["event_key"])
            scopes_by_pk[pk] = spec
    return sorted(scopes_by_pk.values(), key=lambda s: (s["market_family"], s["event_key"], s["scope_id"]))


def load_or_refresh_catalog(
    client: httpx.Client,
    *,
    fleet_bindings: Mapping[str, Mapping[str, str]],
    cache_path: Path = DEFAULT_CATALOG_CACHE_PATH,
    ttl_seconds: float = CATALOG_TTL_SECONDS,
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    now_ts = time.time()
    if not force_refresh and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            fetched_ts = float(cached.get("fetched_at_unix") or 0.0)
            scopes = cached.get("scopes")
            if now_ts - fetched_ts <= ttl_seconds and isinstance(scopes, list) and scopes:
                return scopes
        except Exception:
            pass

    scopes = discover_active_expansion_scopes(client, fleet_bindings)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cache_path.with_suffix(".tmp")
    tmp_path.write_text(
        json.dumps(
            {
                "schema": "expansion_temp_catalog_cache_v1",
                "fetched_at_unix": now_ts,
                "fetched_at_utc": datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "scope_count": len(scopes),
                "scopes": scopes,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    tmp_path.replace(cache_path)
    return scopes


def fetch_clob_books_by_token(
    client: httpx.Client,
    token_ids: Sequence[str],
    *,
    batch_size: int = CLOB_BATCH_SIZE,
) -> dict[str, Mapping[str, Any]]:
    """Fetch multi-level official CLOB books via batched `POST /books`."""
    unique_tokens = list(dict.fromkeys(str(t).strip() for t in token_ids if str(t).strip()))
    books_by_token: dict[str, Mapping[str, Any]] = {}
    for start in range(0, len(unique_tokens), max(1, batch_size)):
        chunk = unique_tokens[start : start + max(1, batch_size)]
        payload = [{"token_id": tok} for tok in chunk]
        resp = client.post(
            CLOB_BOOKS_URL,
            json=payload,
            headers={"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "weather-l2-sidecar/1"},
        )
        resp.raise_for_status()
        items = resp.json()
        if isinstance(items, list):
            for item in items:
                if isinstance(item, Mapping):
                    aid = str(item.get("asset_id") or "").strip()
                    if aid:
                        books_by_token[aid] = item
    return books_by_token


def archive_expansion_once(
    *,
    archive_dir: Path = ARCHIVE_DIR,
    config_path: Path = AWC_CONFIG_PATH,
    cache_path: Path | None = None,
    slot_minutes: int = 5,
    top_n: int = 5,
    force_refresh_catalog: bool = False,
    dry_run: bool = False,
    client: httpx.Client | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    t0 = time.time()
    archive_dir.mkdir(parents=True, exist_ok=True)
    free_b = shutil.disk_usage(archive_dir).free
    if free_b < MIN_FREE_BYTES:
        return {"ok": False, "error": f"disk_free_below_min:{free_b}"}

    resolved_cache = cache_path if cache_path is not None else (archive_dir / "expansion_temp_catalog_cache.json")
    fleet_bindings = load_fleet_city_bindings(config_path)
    now_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    slot_utc = _floor_slot_utc(now_dt, slot_minutes)
    obs_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    own_client = client is None
    last_net_err: Exception | None = None
    scopes: list[dict[str, Any]] = []
    all_tokens: list[str] = []
    books_by_token: dict[str, Mapping[str, Any]] = {}

    if not own_client:
        assert client is not None
        scopes = load_or_refresh_catalog(
            client,
            fleet_bindings=fleet_bindings,
            cache_path=resolved_cache,
            force_refresh=force_refresh_catalog,
        )
        if not scopes:
            return {"ok": False, "error": "no_active_expansion_scopes_found"}
        all_tokens = [
            b["yes_token_id"]
            for sc in scopes
            for b in (sc.get("buckets") or [])
            if b.get("yes_token_id")
        ]
        books_by_token = fetch_clob_books_by_token(client, all_tokens)
    else:
        for proxy_cand in _candidate_proxies():
            try:
                with httpx.Client(proxy=proxy_cand, trust_env=False, timeout=20.0, follow_redirects=True) as tmp_cl:
                    scopes = load_or_refresh_catalog(
                        tmp_cl,
                        fleet_bindings=fleet_bindings,
                        cache_path=resolved_cache,
                        force_refresh=force_refresh_catalog,
                    )
                    if not scopes:
                        return {"ok": False, "error": "no_active_expansion_scopes_found"}
                    all_tokens = [
                        b["yes_token_id"]
                        for sc in scopes
                        for b in (sc.get("buckets") or [])
                        if b.get("yes_token_id")
                    ]
                    books_by_token = fetch_clob_books_by_token(tmp_cl, all_tokens)
                last_net_err = None
                break
            except Exception as exc:  # noqa: BLE001
                last_net_err = exc
        if last_net_err is not None and not books_by_token:
            return {"ok": False, "error": f"network_transport_failed:{type(last_net_err).__name__}:{last_net_err}"}

    zi_cache: dict[str, ZoneInfo] = {}
    rows_by_month: dict[str, list[tuple[Any, ...]]] = {}
    family_counts: dict[str, int] = {}

    for sc in scopes:
        tz_name = str(sc.get("settlement_timezone") or "UTC")
        tz = zi_cache.get(tz_name)
        if tz is None:
            try:
                tz = ZoneInfo(tz_name)
            except Exception:
                tz = ZoneInfo("UTC")
            zi_cache[tz_name] = tz
        loc_dt = now_dt.astimezone(tz)
        loc_date = loc_dt.strftime("%Y-%m-%d")

        buckets_out: list[dict[str, Any]] = []
        n_live_asks = 0
        n_live_bids = 0
        for b in sc.get("buckets") or []:
            tok = str(b["yes_token_id"])
            raw_book = books_by_token.get(tok) or {}
            asks = compact_levels(raw_book.get("asks"), reverse=False, top_n=top_n)
            bids = compact_levels(raw_book.get("bids"), reverse=True, top_n=top_n)
            if asks:
                n_live_asks += 1
            if bids:
                n_live_bids += 1
            try:
                tick = round(float(raw_book.get("tick_size") or 0.01), 4)
            except (TypeError, ValueError):
                tick = 0.01
            buckets_out.append({
                "b": b["bucket"],
                "i": int(b["bucket_index"]),
                "tok": tok,
                "t": tick,
                "a": asks,
                "d": bids,
                "ts": str(raw_book.get("timestamp") or ""),
            })

        if not buckets_out:
            continue
        raw_bytes = json.dumps(buckets_out, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        snap_sha = hashlib.sha256(raw_bytes).hexdigest()
        comp = zlib.compress(raw_bytes, level=6)
        ym = slot_utc[:7].replace("-", "_")
        fam = str(sc["market_family"])
        family_counts[fam] = family_counts.get(fam, 0) + 1
        rows_by_month.setdefault(ym, []).append((
            fam,
            str(sc["scope_id"]),
            str(sc["event_key"]),
            slot_utc,
            str(sc["event_slug"]),
            loc_date,
            int(loc_dt.hour),
            int(loc_dt.minute),
            tz_name,
            str(sc.get("settlement_unit") or ""),
            obs_iso,
            snap_sha,
            len(buckets_out),
            n_live_asks,
            n_live_bids,
            comp,
        ))

    written = 0
    db_files: list[str] = []
    if not dry_run:
        for ym, rows in sorted(rows_by_month.items()):
            db_path = archive_dir / f"expansion_temp_l2_frames_{ym}.sqlite"
            db_files.append(str(db_path))
            conn = sqlite3.connect(str(db_path), timeout=30.0)
            try:
                conn.execute("PRAGMA journal_mode=DELETE;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.executescript(SCHEMA_DDL)
                with conn:
                    conn.executemany(
                        """
                        INSERT OR REPLACE INTO official_expansion_l2_frames (
                            market_family, scope_id, event_key, slot_utc, event_slug,
                            local_date, local_hour, local_minute, settlement_timezone,
                            settlement_unit, observed_at_utc, snapshot_sha256,
                            n_buckets, n_live_asks, n_live_bids, buckets_zlib
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rows,
                    )
                written += len(rows)
                if ym == sorted(rows_by_month.keys())[-1]:
                    stat_row = conn.execute(
                        "SELECT COUNT(*), COUNT(DISTINCT slot_utc), MIN(slot_utc), MAX(slot_utc) "
                        "FROM official_expansion_l2_frames"
                    ).fetchone()
                    fam_rows = conn.execute(
                        "SELECT market_family, COUNT(*), COUNT(DISTINCT scope_id) "
                        "FROM official_expansion_l2_frames GROUP BY market_family"
                    ).fetchall()
                    all_files = sorted(archive_dir.glob("expansion_temp_l2_frames_*.sqlite"))
                    status_doc = {
                        "schema": "expansion_temp_l2_archive_status_v1",
                        "files": len(all_files),
                        "latest_file": db_path.name,
                        "rows": int((stat_row[0] if stat_row else 0) or 0),
                        "slots": int((stat_row[1] if stat_row else 0) or 0),
                        "first_slot_utc": str((stat_row[2] if stat_row else "") or ""),
                        "last_slot_utc": str((stat_row[3] if stat_row else "") or ""),
                        "size_mb": round(sum(f.stat().st_size for f in all_files) / (1024.0 * 1024.0), 3),
                        "by_family": {
                            str(f_k): {"rows": int(r_c), "distinct_scopes": int(s_c)}
                            for f_k, r_c, s_c in fam_rows
                        },
                        "latest_slot_family_counts": family_counts,
                        "updated_at_utc": obs_iso,
                    }
                    status_path = archive_dir / "expansion_temp_latest_status.json"
                    status_tmp = archive_dir / f".expansion_temp_latest_status.{os.getpid()}.tmp"
                    status_tmp.write_text(json.dumps(status_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    os.replace(status_tmp, status_path)
            finally:
                conn.close()
    else:
        written = sum(len(r) for r in rows_by_month.values())

    return {
        "ok": True,
        "dry_run": dry_run,
        "slot_utc": slot_utc,
        "scopes_discovered": len(scopes),
        "tokens_queried": len(all_tokens),
        "books_returned": len(books_by_token),
        "frames_written": written,
        "family_counts": family_counts,
        "db_files": db_files,
        "elapsed_s": round(time.time() - t0, 3),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Archive official multi-level CLOB L2 frames for expansion temperature markets.")
    ap.add_argument("--archive-dir", type=Path, default=ARCHIVE_DIR)
    ap.add_argument("--slot-minutes", type=int, default=5)
    ap.add_argument("--top-n", type=int, default=5)
    ap.add_argument("--force-refresh-catalog", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    res = archive_expansion_once(
        archive_dir=args.archive_dir,
        slot_minutes=args.slot_minutes,
        top_n=args.top_n,
        force_refresh_catalog=args.force_refresh_catalog,
        dry_run=args.dry_run,
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
