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


def test_fetch_frame_isolates_single_segment_transient_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transient network failure on S0910 (NZWN) must not abort East Asia S0210/S0310."""
    import bz2

    scan_dt = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)
    fake_bz2 = bz2.compress(b"dummy")

    def _fake_fetcher(url: str, *, max_bytes: int = 0):
        if "_S0910." in url:
            raise RuntimeError("himawari_l1b_http_503")
        return fake_bz2, {"last-modified": "Thu, 17 Dec 2026 03:11:00 GMT"}

    def _fake_decode(raw_bytes: bytes, *, stations, scan_utc):
        return (
            {s: 320.0 for s in stations},
            {s: {"latitude": 31.1, "longitude": 121.8} for s in stations},
        )

    monkeypatch.setattr(hima, "decode_hsd_segment", _fake_decode)
    res = hima.fetch_frame(scan_dt, stations=("ZBAA", "ZSPD", "NZWN"), fetcher=_fake_fetcher)
    assert res["values"]["ZBAA"] == 320.0
    assert res["values"]["ZSPD"] == 320.0
    assert "NZWN" not in res["values"]
    assert res["failed_segments"] == ["S0910"]
    assert res["missing_segments"] == []


def test_fetch_frame_raises_when_all_daytime_segments_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When every daytime segment fails transiently, fetch_frame must still raise."""
    scan_dt = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)

    def _always_fail(url: str, *, max_bytes: int = 0):
        raise RuntimeError("himawari_l1b_fetch_failed:TimeoutError")

    with pytest.raises(RuntimeError, match="himawari_l1b_fetch_failed"):
        hima.fetch_frame(scan_dt, stations=("ZBAA", "ZSPD"), fetcher=_always_fail)


def test_capture_hour_preserves_decoded_frames_on_partial_slot_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transient RuntimeError on one scan must preserve all other newly decoded frames
    and return waiting_frames rather than aborting and discarding decoded scans."""
    hour_start = datetime(2026, 12, 17, 2, 0, tzinfo=timezone.utc)
    fake_now = datetime(2026, 12, 17, 3, 3, tzinfo=timezone.utc)

    class _FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now if tz else fake_now.replace(tzinfo=None)

    monkeypatch.setattr(hima, "datetime", _FakeDatetime)
    monkeypatch.setattr(hima, "CACHE_PATH", tmp_path / "himawari_l1b.json")

    def _fake_fetch_frame(dt_utc: datetime, *, stations, fetcher=None):
        if dt_utc.minute == 20:
            raise RuntimeError("transient_timeout_0220Z")
        return {
            "scan_utc": hima._scan_key(dt_utc),
            "segments": [{"segment": "S0310"}],
            "missing_segments": [],
            "failed_segments": [],
            "request_started_at_utc": "2026-12-17T03:02:40Z",
            "response_completed_at_utc": "2026-12-17T03:02:50Z",
            "values": {s: 350.0 for s in stations},
            "grid_meta": {s: {"latitude": 31.1, "longitude": 121.8} for s in stations},
        }

    monkeypatch.setattr(hima, "fetch_frame", _fake_fetch_frame)
    res = hima.capture_physical_hour(hour_start, stations=("ZSPD",), store=SimpleNamespace())
    assert res is not None
    assert res["status"] == "waiting_frames"
    assert res["missing_scans"] == ["2026-12-17T02:20Z"]
    assert len(res["newly_decoded_frames"]) == 5
    assert "2026-12-17T02:50Z" in res["newly_decoded_frames"]


def test_capture_hour_partial_segment_grace_waits_then_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When a lagging S3 segment (e.g. S0410/S0910) is 404 right at :02:45Z, wait up to
    PARTIAL_SEGMENT_GRACE (90s) with partial frames saved; after 90s commit so East Asia
    is never stalled."""
    hour_start = datetime(2026, 12, 17, 1, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(hima, "CACHE_PATH", tmp_path / "himawari_l1b.json")

    cached = {
        f"2026-12-17T01:{m:02d}Z": {"ZSPD": 200.0, "RPLL": 500.0}
        for m in (0, 10, 20, 30, 40)
    }

    def _fake_fetch_partial(dt_utc: datetime, *, stations, fetcher=None):
        return {
            "scan_utc": hima._scan_key(dt_utc),
            "segments": [{"segment": "S0310"}],
            "missing_segments": ["S0410"],
            "failed_segments": [],
            "request_started_at_utc": "2026-12-17T02:02:40Z",
            "response_completed_at_utc": "2026-12-17T02:02:45Z",
            "values": {"ZSPD": 210.0},
            "grid_meta": {"ZSPD": {"latitude": 31.1, "longitude": 121.8}},
        }

    monkeypatch.setattr(hima, "fetch_frame", _fake_fetch_partial)

    # 1) Within 90s grace (02:02:45Z): wait and preserve partial frame
    early_now = datetime(2026, 12, 17, 2, 2, 45, tzinfo=timezone.utc)

    class _EarlyDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return early_now if tz else early_now.replace(tzinfo=None)

    monkeypatch.setattr(hima, "datetime", _EarlyDatetime)
    res_wait = hima.capture_physical_hour(
        hour_start, stations=("ZSPD", "RPLL"), store=SimpleNamespace(), cached_frames=cached
    )
    assert res_wait is not None
    assert res_wait["status"] == "waiting_frames"
    assert res_wait["newly_decoded_frames"]["2026-12-17T01:50Z"] == {"ZSPD": 210.0}

    # 2) Past 90s grace (02:04:30Z): commit cleanly using 6 frames for ZSPD & 5 cached frames for RPLL
    late_now = datetime(2026, 12, 17, 2, 4, 30, tzinfo=timezone.utc)

    class _LateDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return late_now if tz else late_now.replace(tzinfo=None)

    monkeypatch.setattr(hima, "datetime", _LateDatetime)
    committed = []

    class _FakeStore:
        def commit(self, *args, **kwargs):
            committed.append(kwargs)
            return {"fact": {"fact_key_sha256": "cafebabe"}}

    res_commit = hima.capture_physical_hour(
        hour_start, stations=("ZSPD", "RPLL"), store=_FakeStore(), cached_frames=cached
    )
    assert res_commit is not None
    assert res_commit["status"] == "committed"
    assert res_commit["values"]["ZSPD"] == round((200.0 * 5 + 210.0) / 6.0, 2)
    assert res_commit["values"]["RPLL"] == 500.0
    assert len(committed) == 1


def test_capture_hour_cached_partial_scan_does_not_stall_25min_when_lagging_seg_404s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When East Asia stations are already cached for :50Z and only a lagging segment
    (e.g. NZWN S0910) keeps returning 404 past PARTIAL_SEGMENT_GRACE (90s), commit
    immediately using cached East Asia values instead of stalling 25 minutes."""
    hour_start = datetime(2026, 12, 17, 1, 0, tzinfo=timezone.utc)
    late_now = datetime(2026, 12, 17, 2, 4, 30, tzinfo=timezone.utc)

    class _LateDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return late_now if tz else late_now.replace(tzinfo=None)

    monkeypatch.setattr(hima, "datetime", _LateDatetime)
    monkeypatch.setattr(hima, "CACHE_PATH", tmp_path / "himawari_l1b.json")

    cached = {
        f"2026-12-17T01:{m:02d}Z": {"ZSPD": 200.0, "NZWN": 800.0}
        for m in (0, 10, 20, 30, 40)
    }
    cached["2026-12-17T01:50Z"] = {"ZSPD": 260.0}  # ZSPD already cached; NZWN still missing

    def _always_404(dt_utc: datetime, *, stations, fetcher=None):
        assert stations == ("NZWN",)
        raise FileNotFoundError("s0910_still_404")

    monkeypatch.setattr(hima, "fetch_frame", _always_404)
    committed = []

    class _FakeStore:
        def commit(self, *args, **kwargs):
            committed.append(kwargs)
            return {"fact": {"fact_key_sha256": "feedface"}}

    res = hima.capture_physical_hour(
        hour_start, stations=("ZSPD", "NZWN"), store=_FakeStore(), cached_frames=cached
    )
    assert res is not None
    assert res["status"] == "committed"
    assert res["values"]["ZSPD"] == 210.0  # (200*5 + 260) / 6
    assert res["values"]["NZWN"] == 800.0  # 5/6 cached frames
    assert len(committed) == 1


def test_proxy_sticky_and_connect_timeout_bounds() -> None:
    """Proxy stickiness must cover >=3 10-minute scans and connect timeout must stay bounded."""
    assert hima.PROXY_STICKY_SECONDS >= 1800.0
    assert hima.CONNECT_TIMEOUT_SECONDS <= 12.0
