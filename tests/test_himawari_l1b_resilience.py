"""Tests for P0 Himawari-9 L1b Heliosat resilience fixes:
1) Daily skipped earlier scan (e.g. 02:40Z housekeeping 404) commits immediately once 02:50Z is live.
2) Slow/stalled direct HTTP stream triggers wall-clock deadline and fails over to proxy (sticky).
3) East Asia 18:00 local hour schedules the [17:00, 18:00] (09:00Z) Himawari L1b hour.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from bayes_basket_target import himawari_l1b_radiation as hima
from bayes_basket_target import mos_bayes_runtime as mbr


def test_skipped_earlier_scan_commits_immediately_once_final_scan_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When 02:40Z is 404 (daily housekeeping) but 02:50Z is already available (5/6 scans),
    capture_physical_hour must commit immediately at 03:03Z instead of waiting 25 minutes."""
    hour_start = datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc)
    fake_now = datetime(2026, 12, 16, 3, 3, tzinfo=timezone.utc)

    class _FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now if tz else fake_now.replace(tzinfo=None)

    monkeypatch.setattr(hima, "datetime", _FakeDatetime)
    monkeypatch.setattr(hima, "CACHE_PATH", tmp_path / "himawari_l1b.json")

    def _fake_fetch_frame(dt_utc: datetime, *, stations, fetcher=None):
        if dt_utc.minute == 40:
            raise FileNotFoundError("housekeeping_skip_0240Z")
        return {
            "scan_utc": hima._scan_key(dt_utc),
            "segments": [{"segment": "S0310"}],
            "request_started_at_utc": "2026-12-16T03:02:40Z",
            "response_completed_at_utc": "2026-12-16T03:02:50Z",
            "values": {s: 400.0 for s in stations},
            "grid_meta": {s: {"latitude": 25.0, "longitude": 121.5} for s in stations},
        }

    monkeypatch.setattr(hima, "fetch_frame", _fake_fetch_frame)

    committed_calls = []

    class _FakeStore:
        def commit(self, *args, **kwargs):
            committed_calls.append(kwargs)
            return {"fact": {"fact_key_sha256": "deadbeef"}}

    res = hima.capture_physical_hour(hour_start, stations=("RCSS",), store=_FakeStore())
    assert res is not None
    assert res["status"] == "committed"
    assert res["values"]["RCSS"] == 400.0
    assert len(committed_calls) == 1


def test_missing_final_scan_still_waits_for_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the final :50Z scan itself is not yet published, still return waiting_frames."""
    hour_start = datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc)
    fake_now = datetime(2026, 12, 16, 3, 3, tzinfo=timezone.utc)

    class _FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now if tz else fake_now.replace(tzinfo=None)

    monkeypatch.setattr(hima, "datetime", _FakeDatetime)
    monkeypatch.setattr(hima, "CACHE_PATH", tmp_path / "himawari_l1b.json")

    def _fake_fetch_frame(dt_utc: datetime, *, stations, fetcher=None):
        if dt_utc.minute == 50:
            raise FileNotFoundError("not_published_yet_0250Z")
        return {
            "scan_utc": hima._scan_key(dt_utc),
            "segments": [{"segment": "S0310"}],
            "request_started_at_utc": "2026-12-16T03:02:40Z",
            "response_completed_at_utc": "2026-12-16T03:02:50Z",
            "values": {s: 400.0 for s in stations},
            "grid_meta": {s: {"latitude": 25.0, "longitude": 121.5} for s in stations},
        }

    monkeypatch.setattr(hima, "fetch_frame", _fake_fetch_frame)
    res = hima.capture_physical_hour(hour_start, stations=("RCSS",), store=SimpleNamespace())
    assert res is not None
    assert res["status"] == "waiting_frames"
    assert res["missing_scans"] == ["2026-12-16T02:50Z"]


def test_http_get_wall_timeout_fails_over_to_proxy_and_sets_sticky(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stalled direct stream exceeding MAX_ATTEMPT_WALL_SECONDS must abort and immediately
    succeed via proxy, marking proxy preferred for subsequent requests."""
    monkeypatch.setattr(hima, "_PREFER_PROXY_UNTIL", 0.0)
    monkeypatch.setattr(hima, "MAX_ATTEMPT_WALL_SECONDS", 0.05)

    t_vals = iter([100.0, 100.0, 100.10, 100.11, 100.12, 100.13, 100.14])
    monkeypatch.setattr(hima.time, "monotonic", lambda: next(t_vals, 100.20))

    routes_called: list[str] = []

    class _FakeResp:
        def __init__(self, route: str):
            self.route = route
            self.status_code = 200
            self.headers = {"Last-Modified": "Wed, 16 Dec 2026 08:11:00 GMT"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            if self.route == "direct":
                yield b"slow_chunk_1"
                yield b"slow_chunk_2"
            else:
                yield b"fast_proxy_payload"

    class _FakeClient:
        def __init__(self, route: str):
            self.route = route

        def stream(self, method: str, url: str):
            routes_called.append(self.route)
            return _FakeResp(self.route)

    monkeypatch.setattr(hima, "_client", lambda route: _FakeClient(route))

    data, hdrs = hima._http_get("https://example.test/seg.bz2")
    assert data == b"fast_proxy_payload"
    assert routes_called == ["direct", "proxy"]
    assert hima._PREFER_PROXY_UNTIL > 100.0


def test_schedule_native_himawari_l1b_includes_local_hour_18(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At 10:03Z (18:03 Asia/Taipei), [17:00, 18:00] local = 09:00Z must be scheduled."""
    fake_now = datetime(2026, 12, 16, 10, 3, tzinfo=timezone.utc)

    class _FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now if tz else fake_now.replace(tzinfo=None)

    monkeypatch.setattr(mbr, "datetime", _FakeDatetime)
    queued_hours: list[datetime] = []
    intra_called: list[bool] = []
    monkeypatch.setattr(hima, "prefetch_physical_hours", lambda hrs: queued_hours.extend(hrs))
    monkeypatch.setattr(hima, "prefetch_intra_hour_scans", lambda now=None: intra_called.append(True))

    cfg = {
        "stations": {
            "RCSS": {
                "satellite_product": "jaxa_himawari_l3_swr",
                "fallback_satellite_product": hima.NATIVE_PRODUCT,
                "settlement_timezone": "Asia/Taipei",
            }
        }
    }
    mbr._schedule_native_himawari_l1b_swr(cfg)
    assert datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc) in queued_hours
    assert intra_called == [True]
