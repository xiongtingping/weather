"""Unit tests for the dual-track expansion temperature L2 archiver (`scripts/archive_expansion_temp_l2_frames.py`)."""
from __future__ import annotations

import json
import sqlite3
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import archive_expansion_temp_l2_frames as exp_arch  # noqa: E402


def test_parse_lowest_temp_slug_and_sorting() -> None:
    assert exp_arch.parse_lowest_temp_slug("lowest-temperature-in-tokyo-on-december-30-2026") == (
        "tokyo",
        "2026-12-30",
    )
    assert exp_arch.parse_lowest_temp_slug("lowest-temperature-in-los-angeles-on-january-5-2027") == (
        "los-angeles",
        "2027-01-05",
    )
    assert exp_arch.parse_lowest_temp_slug("highest-temperature-in-tokyo-on-december-30-2026") is None

    # Polymarket CLOB returns asks descending (0.99 -> best ask); verify compact_levels normalizes best ask first
    raw_asks = [{"price": "0.99", "size": "100"}, {"price": "0.34", "size": "25.5"}, {"price": "0.36", "size": "10"}]
    raw_bids = [{"price": "0.10", "size": "50"}, {"price": "0.31", "size": "40"}, {"price": "0.29", "size": "12"}]
    assert exp_arch.compact_levels(raw_asks, reverse=False, top_n=2) == [[0.34, 25.5], [0.36, 10.0]]
    assert exp_arch.compact_levels(raw_bids, reverse=True, top_n=2) == [[0.31, 40.0], [0.29, 12.0]]


def test_classify_and_archive_dual_track_end_to_end(tmp_path: Path) -> None:
    bindings = exp_arch.load_fleet_city_bindings()
    assert bindings["tokyo"]["station_id"] == "RJTT"
    assert bindings["nyc"]["settlement_unit"] == "F"
    assert "hong-kong" not in bindings  # Non-ICAO HKO excluded from fleet

    sample_events = [
        {
            "id": "101",
            "slug": "lowest-temperature-in-tokyo-on-december-30-2026",
            "title": "Lowest temperature in Tokyo on December 30?",
            "description": "Routine (METAR) observation for Tokyo Haneda Airport (RJTT) on 30 Dec '26.",
            "closed": False,
            "markets": [
                {"groupItemTitle": "2°C or below", "clobTokenIds": json.dumps(["tok_rjtt_0", "no_0"]), "closed": False},
                {"groupItemTitle": "3°C", "clobTokenIds": json.dumps(["tok_rjtt_1", "no_1"]), "closed": False},
            ],
        },
        {
            "id": "102",
            "slug": "lowest-temperature-in-hong-kong-on-december-30-2026",
            "title": "Lowest temperature in Hong Kong on December 30?",
            "description": "Hong Kong Observatory Daily Extract 0.1C.",
            "closed": False,
            "markets": [
                {"groupItemTitle": "11°C or below", "clobTokenIds": json.dumps(["tok_hko_0", "no_0"]), "closed": False},
            ],
        },
        {
            "id": "201",
            "slug": "december-2026-temperature-increase-c",
            "title": "December 2026 Temperature Increase (ºC)",
            "description": "Global Land-Ocean Temperature Index (GLB.Ts+dSST.txt) for December 2026.",
            "closed": False,
            "markets": [
                {"groupItemTitle": "1.60–1.64ºC", "clobTokenIds": json.dumps(["tok_giss_0", "no_g0"]), "closed": False},
            ],
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if "public-search" in str(request.url):
            return httpx.Response(200, json={"events": sample_events})
        if str(request.url).endswith("/books"):
            body = json.loads(request.content.decode("utf-8"))
            out = []
            for item in body:
                tid = item["token_id"]
                out.append({
                    "asset_id": tid,
                    "tick_size": "0.001" if tid == "tok_rjtt_1" else "0.01",
                    "timestamp": "1798502400000",
                    "asks": [{"price": "0.95", "size": "100"}, {"price": "0.42", "size": "30"}],
                    "bids": [{"price": "0.38", "size": "25"}],
                })
            return httpx.Response(200, json=out)
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    res = exp_arch.archive_expansion_once(
        archive_dir=tmp_path,
        slot_minutes=5,
        top_n=5,
        force_refresh_catalog=True,
        client=mock_client,
        now_utc=datetime(2026, 12, 29, 0, 42, 19, tzinfo=timezone.utc),
    )
    assert res["ok"] is True
    assert res["scopes_discovered"] == 2  # RJTT + GISS (HKO skipped)
    assert res["family_counts"] == {
        exp_arch.FAMILY_DAILY_TMIN: 1,
        exp_arch.FAMILY_MACRO_GISS: 1,
    }
    db_file = tmp_path / "expansion_temp_l2_frames_2026_12.sqlite"
    assert db_file.is_file()

    conn = sqlite3.connect(str(db_file))
    rows = conn.execute(
        "SELECT market_family, scope_id, event_key, slot_utc, n_buckets, n_live_asks, buckets_zlib "
        "FROM official_expansion_l2_frames ORDER BY market_family"
    ).fetchall()
    conn.close()
    assert len(rows) == 2
    assert rows[0][:6] == ("DAILY_TMIN", "RJTT", "2026-12-30", "2026-12-29T00:40Z", 2, 2)
    payload_rjtt = json.loads(zlib.decompress(rows[0][6]).decode("utf-8"))
    assert payload_rjtt[1]["t"] == 0.001
    assert payload_rjtt[1]["a"] == [[0.42, 30.0], [0.95, 100.0]]
    assert payload_rjtt[1]["d"] == [[0.38, 25.0]]

    status_file = tmp_path / "expansion_temp_latest_status.json"
    assert status_file.is_file()
    st_doc = json.loads(status_file.read_text(encoding="utf-8"))
    assert st_doc["rows"] == 2
    assert st_doc["slots"] == 1
    assert st_doc["by_family"]["DAILY_TMIN"]["distinct_scopes"] == 1
