from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from bayes_basket_target import goes_surface_radiation as goes
from bayes_basket_target import himawari_l1b_radiation as hima
from bayes_basket_target.station_registry import station_coordinates


def test_goes_sunrise_transition_hour_counts_below_horizon_and_low_sun_fill_as_zero(monkeypatch) -> None:
    """CYYZ 2026-12-08T12:00Z has 4 below-horizon frames + 2 low-sun frames (0.18 deg, 1.70 deg)."""
    c = station_coordinates("CYYZ")
    lat, lon = float(c["latitude"]), float(c["longitude"])
    start = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    scans = [
        (start.replace(minute=m), f"ABI-L2-DSRF/2026/342/12/scan_{m:02d}.nc", 1000)
        for m in goes.FRAME_MINUTES
    ]
    monkeypatch.setattr(goes, "_list_hour_scans", lambda bucket, dt, prod: scans)

    called_minutes: list[int] = []

    def fake_read(bucket, key, size, lat_a, lon_a, *, allow_low_sun_fill_zero=False):
        minute = int(key.split("_")[-1].split(".")[0])
        called_minutes.append(minute)
        assert allow_low_sun_fill_zero is True
        if minute == 40:
            # Simulates NOAA _FillValue at 0.18 deg elevation -> returns 0.0 when allowed
            return {
                "bucket": bucket,
                "s3_key": key,
                "s3_object_bytes": size,
                "grid_row": 100,
                "grid_column": 200,
                "valid_pixels": 0,
                "swr_wm2": 0.0,
                "request_started_at_utc": "2026-12-08T13:05:00.000000Z",
                "response_completed_at_utc": "2026-12-08T13:05:01.000000Z",
            }
        return {
            "bucket": bucket,
            "s3_key": key,
            "s3_object_bytes": size,
            "grid_row": 100,
            "grid_column": 200,
            "valid_pixels": 25,
            "swr_wm2": 18.0,
            "request_started_at_utc": "2026-12-08T13:05:00.000000Z",
            "response_completed_at_utc": "2026-12-08T13:05:01.000000Z",
        }

    monkeypatch.setattr(goes, "_read_dsr_scan_key", fake_read)
    res = goes._read_dsr_hour_with_meta(lat, lon, start)
    assert res is not None
    assert res["scan_count"] == 6
    # Below-horizon frames (0, 10, 20, 30) skip S3 read and contribute 0.0
    assert sorted(called_minutes) == [40, 50]
    assert res["swr_wm2"] == 3.0  # (0 + 0 + 0 + 0 + 0 + 18.0) / 6
    assert res["grid_row"] == 100 and res["grid_column"] == 200


def test_goes_midday_missing_scans_still_fail_closed(monkeypatch) -> None:
    """Midday high-sun hours (> 5 deg) must never fill zero on missing/unreadable scans."""
    c = station_coordinates("CYYZ")
    lat, lon = float(c["latitude"]), float(c["longitude"])
    start = datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)  # local noon
    scans = [
        (start.replace(minute=m), f"ABI-L2-DSRF/2026/342/17/scan_{m:02d}.nc", 1000)
        for m in goes.FRAME_MINUTES
    ]
    monkeypatch.setattr(goes, "_list_hour_scans", lambda bucket, dt, prod: scans)

    def fake_read(bucket, key, size, lat_a, lon_a, *, allow_low_sun_fill_zero=False):
        assert allow_low_sun_fill_zero is False
        return None

    monkeypatch.setattr(goes, "_read_dsr_scan_key", fake_read)
    assert goes._read_dsr_hour_with_meta(lat, lon, start) is None


def test_nzwn_routed_to_himawari_l1b_fallback() -> None:
    assert "NZWN" in hima.EAST_ASIA_STATIONS
    assert "NZWN" in hima.SEG_STATIONS["S0910"]
    cfg = json.loads(Path("config/trading/mos_bayes_production_v1.json").read_text())
    nzwn = cfg["stations"]["NZWN"]
    assert nzwn["satellite_product"] == "himawari_l1b_heliosat_v1"
    assert nzwn["fallback_satellite_product"] == "noaa_goes_abi_l2_dsrf"
    assert nzwn["satellite_publication_grace_minutes"]["himawari_l1b_heliosat_v1"] == 16
    for sa in ("SAEZ", "SBGR"):
        assert cfg["stations"][sa]["satellite_product"] == "noaa_goes_abi_l2_dsrf"
        assert cfg["stations"][sa]["fallback_satellite_product"] == "dwd_sis_fd_v3"


def test_goes_shared_block_cache_and_scan_list_cache_and_parallel_chunk_prefetch(monkeypatch) -> None:
    import io
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    import h5py
    import numpy as np

    assert goes.PHYSICAL_WORKER_COUNT == 4
    assert goes.SCAN_FETCH_WORKERS == 3
    goes.clear_shared_caches()

    # Build a synthetic chunked HDF5 (>128 KiB so distinct chunks sit in distinct 16 KiB blocks)
    buf = io.BytesIO()
    with h5py.File(buf, "w") as f:
        proj = f.create_dataset("goes_imager_projection", data=np.int32(0))
        proj.attrs["semi_major_axis"] = np.array([6378137.0])
        proj.attrs["semi_minor_axis"] = np.array([6356752.31414])
        proj.attrs["perspective_point_height"] = np.array([35786023.0])
        proj.attrs["longitude_of_projection_origin"] = np.array([-75.0])
        x = f.create_dataset("x", data=np.arange(256, dtype=np.int16))
        x.attrs["add_offset"] = np.array([-0.151844])
        x.attrs["scale_factor"] = np.array([0.0012])
        y = f.create_dataset("y", data=np.arange(256, dtype=np.int16))
        y.attrs["add_offset"] = np.array([0.151844])
        y.attrs["scale_factor"] = np.array([-0.0012])
        arr = np.full((256, 256), 4000, dtype=np.uint16)
        ds = f.create_dataset("DSR", data=arr, chunks=(64, 64))
        ds.attrs["_FillValue"] = np.array([65535], dtype=np.uint16)
        ds.attrs["scale_factor"] = np.array([0.1])
        ds.attrs["add_offset"] = np.array([0.0])
    raw_bytes = buf.getvalue()
    assert len(raw_bytes) > 6 * goes.BLOCK

    range_calls: list[str] = []
    list_calls: list[str] = []
    in_flight = 0
    max_in_flight = 0
    stat_lock = threading.Lock()

    class FakeResp:
        def __init__(self, *, content: bytes = b"", text: str = ""):
            self.content = content
            self.text = text

    xml_body = (
        "<ListBucketResult>"
        + "".join(
            f"<Contents><Key>ABI-L2-DSRF/2026/343/18/OR_ABI-L2-DSRF-M6_G19_s202634318{m:02d}000.nc</Key>"
            f"<Size>{len(raw_bytes)}</Size></Contents>"
            for m in goes.FRAME_MINUTES
        )
        + "</ListBucketResult>"
    )

    def fake_get(url: str, headers: dict[str, str] | None = None):
        nonlocal in_flight, max_in_flight
        if "list-type=2" in url:
            with stat_lock:
                list_calls.append(url)
            return FakeResp(text=xml_body)
        rng = (headers or {}).get("Range", "")
        lo_s, hi_s = rng.replace("bytes=", "").split("-")
        lo, hi = int(lo_s), int(hi_s)
        with stat_lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            range_calls.append(rng)
        try:
            time.sleep(0.04)
            return FakeResp(content=raw_bytes[lo:hi + 1])
        finally:
            with stat_lock:
                in_flight -= 1

    monkeypatch.setattr(goes, "_get", fake_get)

    hr = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)
    # 1) _list_hour_scans TTL cache serves subsequent stations with 0 extra S3 calls
    s1 = goes._list_hour_scans("noaa-goes19", hr, goes.PRODUCT)
    s2 = goes._list_hour_scans("noaa-goes19", hr, goes.PRODUCT)
    assert len(s1) == 6 and s1 == s2 and len(list_calls) == 1

    # 2) First station populates shared metadata + chunk blocks; nearby station hits cache
    key0 = s1[0][1]
    res1 = goes._read_dsr_scan_key("noaa-goes19", key0, len(raw_bytes), 33.6, -84.4)
    assert res1 is not None and res1["swr_wm2"] == 400.0
    calls_after_first = len(range_calls)
    assert calls_after_first >= 1

    res2 = goes._read_dsr_scan_key("noaa-goes19", key0, len(raw_bytes), 33.6, -84.4)
    assert res2 is not None and res2["swr_wm2"] == 400.0
    assert len(range_calls) == calls_after_first  # 100% cache hit

    # 3) Distinct chunk prefetches across 4 threads run in parallel outside h5py phil
    goes.clear_shared_caches()
    # Warm metadata on a fresh key first, then hit 4 distinct chunks concurrently
    meta_only_key = s1[1][1]
    _ = goes._read_dsr_scan_key("noaa-goes19", meta_only_key, len(raw_bytes), 33.6, -84.4)
    with stat_lock:
        max_in_flight = 0
    coords = [(45.0, -75.0), (10.0, -75.0), (30.0, -105.0), (-20.0, -50.0)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        outs = list(pool.map(lambda ll: goes._read_dsr_scan_key("noaa-goes19", meta_only_key, len(raw_bytes), ll[0], ll[1]), coords))
    assert all(o is not None and o["swr_wm2"] == 400.0 for o in outs)
    assert max_in_flight >= 2, f"Expected parallel Range I/O outside h5py phil, got max_in_flight={max_in_flight}"
    goes.clear_shared_caches()


def test_goes_skipped_earlier_scan_commits_immediately_once_50_scan_live(monkeypatch) -> None:
    """When an earlier scan (e.g. :20Z) is skipped but :50Z is live (>=4 scans), commit without waiting 81m."""
    c = station_coordinates("KAUS")
    lat, lon = float(c["latitude"]), float(c["longitude"])
    start = datetime(2026, 12, 28, 19, 0, tzinfo=timezone.utc)
    fake_now = datetime(2026, 12, 28, 20, 8, tzinfo=timezone.utc)  # +68m (< +81m overdue)

    class _FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now if tz else fake_now.replace(tzinfo=None)

    monkeypatch.setattr(goes, "datetime", _FakeDatetime)
    scans = [
        (start.replace(minute=m, second=21), f"ABI-L2-DSRF/2026/362/19/scan_{m:02d}.nc", 1000)
        for m in (0, 10, 30, 40, 50)
    ]
    monkeypatch.setattr(goes, "_list_hour_scans", lambda bucket, dt, prod: scans)
    monkeypatch.setattr(
        goes,
        "_read_dsr_scan_key",
        lambda bucket, key, size, lat_a, lon_a, *, allow_low_sun_fill_zero=False: {
            "bucket": bucket,
            "s3_key": key,
            "s3_object_bytes": size,
            "grid_row": 100,
            "grid_column": 200,
            "valid_pixels": 25,
            "swr_wm2": 500.0,
            "request_started_at_utc": "2026-12-28T20:08:00.000000Z",
            "response_completed_at_utc": "2026-12-28T20:08:01.000000Z",
        },
    )
    res = goes._read_dsr_hour_with_meta(lat, lon, start)
    assert res is not None
    assert res["scan_count"] == 5
    assert res["swr_wm2"] == 500.0
    assert res["sampling_definition"] == "hourly_mean_of_6_abi_l2_dsrf_00_to_50_5x5_box"

    # Missing :50Z scan inside publish window still waits
    scans_no_final = [s for s in scans if s[0].minute != 50]
    monkeypatch.setattr(goes, "_list_hour_scans", lambda bucket, dt, prod: scans_no_final)
    assert goes._read_dsr_hour_with_meta(lat, lon, start) is None


def test_goes_overdue_partial_hour_solar_geometry_scaling_and_fail_closed_guard(monkeypatch) -> None:
    """Reproduces 2026-12-28 GOES-19 L2 gap (1 scan in 20Z, 3 scans in 21Z):
    - Inside publish window (<81m): waits (returns None).
    - Past publish window (>=81m): scales measured scan(s) by 6-slot clear-sky GHI ratio.
    - Sunset twilight (mean_slot_el <= 5 deg, e.g. KLGA 21Z) commits 0.0; high-sun 0-pixel fails closed.
    """
    c_aus = station_coordinates("KAUS")
    lat_aus, lon_aus = float(c_aus["latitude"]), float(c_aus["longitude"])
    start_21 = datetime(2026, 12, 28, 21, 0, tzinfo=timezone.utc)
    scans_21 = [
        (start_21.replace(minute=m, second=21), f"ABI-L2-DSRF/2026/362/21/scan_{m:02d}.nc", 1000)
        for m in (30, 40, 50)
    ]
    monkeypatch.setattr(goes, "_list_hour_scans", lambda bucket, dt, prod: scans_21)

    # Simulate constant Kt = 0.80 on the surviving :30, :40, :50 scans
    def _kt80_read(bucket, key, size, lat_a, lon_a, *, allow_low_sun_fill_zero=False):
        m = int(key.split("_")[-1].split(".")[0])
        sdt = start_21.replace(minute=m, second=21)
        g_clr = goes._clear_sky_ghi_simple(lat_a, lon_a, sdt.replace(minute=m + 5, second=21))
        return {
            "bucket": bucket,
            "s3_key": key,
            "s3_object_bytes": size,
            "grid_row": 120,
            "grid_column": 240,
            "valid_pixels": 25,
            "swr_wm2": round(0.80 * g_clr, 1),
            "request_started_at_utc": "2026-12-28T23:00:00.000000Z",
            "response_completed_at_utc": "2026-12-28T23:00:01.000000Z",
        }

    monkeypatch.setattr(goes, "_read_dsr_scan_key", _kt80_read)

    # 1) Before overdue cutoff (+70m): still waits
    early_now = datetime(2026, 12, 28, 22, 10, tzinfo=timezone.utc)

    class _EarlyDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return early_now if tz else early_now.replace(tzinfo=None)

    monkeypatch.setattr(goes, "datetime", _EarlyDT)
    assert goes._read_dsr_hour_with_meta(lat_aus, lon_aus, start_21) is None

    # 2) Past overdue cutoff (+120m): recovers true 6-slot Kt=0.80 hourly mean (higher than raw :30..:50 mean!)
    late_now = datetime(2026, 12, 28, 23, 0, tzinfo=timezone.utc)

    class _LateDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return late_now if tz else late_now.replace(tzinfo=None)

    monkeypatch.setattr(goes, "datetime", _LateDT)
    res_aus = goes._read_dsr_hour_with_meta(lat_aus, lon_aus, start_21)
    assert res_aus is not None
    assert res_aus["scan_count"] == 3
    assert res_aus["sampling_definition"] == "hourly_solar_scaled_partial_abi_l2_dsrf_5x5_box"
    raw_late_mean = sum(r["swr_wm2"] for r in res_aus["scans"]) / 3.0
    expected_full_6slot = 0.80 * (
        sum(goes._clear_sky_ghi_simple(lat_aus, lon_aus, start_21.replace(minute=m + 5)) for m in goes.FRAME_MINUTES)
        / 6.0
    )
    assert res_aus["swr_wm2"] > raw_late_mean + 20.0
    assert abs(res_aus["swr_wm2"] - expected_full_6slot) <= 1.0

    # 3) KLGA sunset twilight at 21Z (all 6 slots el <= 4.01 deg, :30..:50 below horizon): commits 0.0
    c_lga = station_coordinates("KLGA")
    res_lga = goes._read_dsr_hour_with_meta(float(c_lga["latitude"]), float(c_lga["longitude"]), start_21)
    assert res_lga is not None
    assert res_lga["swr_wm2"] == 0.0

    # 4) High-sun hour with 0 valid_pixels (e.g. 2 pre-dawn frames + 4 failed daytime frames) MUST fail closed
    start_sunrise_high = datetime(2026, 6, 21, 10, 0, tzinfo=timezone.utc)  # KLGA summer 06:00-07:00 EDT (mean el > 10 deg)
    scans_mixed = [
        (start_sunrise_high.replace(minute=0), "ABI-L2-DSRF/2026/172/10/scan_00.nc", 1000),
    ]
    monkeypatch.setattr(goes, "_list_hour_scans", lambda bucket, dt, prod: scans_mixed)
    monkeypatch.setattr(
        goes,
        "_read_dsr_scan_key",
        lambda bucket, key, size, lat_a, lon_a, *, allow_low_sun_fill_zero=False: {
            "bucket": bucket,
            "s3_key": key,
            "s3_object_bytes": 0,
            "grid_row": 0,
            "grid_column": 0,
            "valid_pixels": 0,
            "swr_wm2": 0.0,
            "request_started_at_utc": "2026-06-21T12:00:00.000000Z",
            "response_completed_at_utc": "2026-06-21T12:00:01.000000Z",
        },
    )
    assert goes._read_dsr_hour_with_meta(float(c_lga["latitude"]), float(c_lga["longitude"]), start_sunrise_high) is None


def test_evening_metar_only_degraded_station_wakes_immediately_on_satellite_recovery(tmp_path, monkeypatch) -> None:
    """An evening (>=18h local) station degraded to METAR_ONLY_NO_SAT must wake immediately
    when its missing daytime satellite fact lands, whereas healthy FULL_SAT_MOS evening stations do not."""
    import threading
    from bayes_basket_target import mos_bayes_runtime as M

    monkeypatch.setattr(M, "RUNTIME", tmp_path)
    r = object.__new__(M.ResidentMOS)
    r.config = {
        "stations": {
            "KLGA": {"settlement_timezone": "America/New_York"},
            "SAEZ": {"settlement_timezone": "America/Argentina/Buenos_Aires"},
        }
    }
    r.ready = {}
    r.pending = {}
    r.last = {"KLGA": 1000.0, "SAEZ": 1000.0}
    r.last_attempt = {"KLGA": 1000.0, "SAEZ": 1000.0}
    r.errors = {}
    r.retry_after = {}
    r._seed_order = {}
    r._obs_woken = set()
    r._rerun_after_pending = set()
    r._past_peak_frozen = {}
    r._metar_only_degraded = {("KLGA", "2026-12-28")}
    r._wake_event = threading.Event()
    r.lock = threading.Lock()

    evening_utc = datetime(2026, 12, 29, 1, 30, tzinfo=timezone.utc)  # 20:30 EST (2026-12-28), 22:30 ART
    assert r.notify_satellite_updated(["SAEZ"], only_active_daytime=True, now_utc_dt=evening_utc) == 0
    assert r.notify_satellite_updated(["KLGA"], only_active_daytime=True, now_utc_dt=evening_utc) == 1
    assert "KLGA" in r._obs_woken


def test_goes_dual_satellite_cross_bucket_failover_and_limb_rejection(tmp_path, monkeypatch) -> None:
    """When primary GOES-19 has a complete overdue L2 outage, Americas stations (e.g. KDEN/KLGA)
    automatically fail over to sibling GOES-18 while keeping official NOAA_GOES_ABI_L2_DSRF schema;
    far-west NZWN on GOES-18 never queries GOES-19 past the Earth limb."""
    from bayes_basket_target.physical_source_receipts import PhysicalSourceStore

    c_den = station_coordinates("KDEN")
    lat_den, lon_den = float(c_den["latitude"]), float(c_den["longitude"])
    c_nz = station_coordinates("NZWN")
    assert goes._goes_bucket_covers(goes.BUCKET_WEST, lat_den, lon_den) is True
    assert goes._goes_bucket_covers(goes.BUCKET_EAST, float(c_nz["latitude"]), float(c_nz["longitude"])) is False

    start = datetime(2026, 12, 28, 19, 0, tzinfo=timezone.utc)
    scans_18 = [
        (start.replace(minute=m, second=15), f"ABI-L2-DSRF/2026/362/19/g18_{m:02d}.nc", 1200)
        for m in goes.FRAME_MINUTES
    ]
    buckets_queried: list[str] = []

    def _fake_list(bucket: str, dt: datetime, prod: str):
        buckets_queried.append(bucket)
        return [] if bucket == goes.BUCKET_EAST else scans_18

    monkeypatch.setattr(goes, "_list_hour_scans", _fake_list)
    monkeypatch.setattr(
        goes,
        "_read_dsr_scan_key",
        lambda bucket, key, size, lat_a, lon_a, **kw: {
            "bucket": bucket,
            "s3_key": key,
            "s3_object_bytes": size,
            "grid_row": 150,
            "grid_column": 300,
            "valid_pixels": 25,
            "swr_wm2": 480.0,
            "request_started_at_utc": "2026-12-28T20:30:00.000000Z",
            "response_completed_at_utc": "2026-12-28T20:30:01.000000Z",
        },
    )

    # 1) Inside normal publish window (+70m < +81m): does NOT switch away from primary GOES-19 yet
    early_now = datetime(2026, 12, 28, 20, 10, tzinfo=timezone.utc)

    class _EarlyDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return early_now if tz else early_now.replace(tzinfo=None)

    monkeypatch.setattr(goes, "datetime", _EarlyDT)
    assert goes._read_dsr_hour_with_meta(lat_den, lon_den, start, station="KDEN") is None
    assert buckets_queried == [goes.BUCKET_EAST]

    # 2) Past overdue cutoff (+90m >= +81m): fails over to GOES-18 and commits valid official fact
    buckets_queried.clear()
    late_now = datetime(2026, 12, 28, 20, 30, 5, tzinfo=timezone.utc)

    class _LateDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return late_now if tz else late_now.replace(tzinfo=None)

    monkeypatch.setattr(goes, "datetime", _LateDT)
    store = PhysicalSourceStore(tmp_path / "phys")
    rec = goes.capture_physical_dsr_hour("KDEN", lat_den, lon_den, start, store=store)
    assert rec is not None
    assert buckets_queried == [goes.BUCKET_EAST, goes.BUCKET_WEST]
    facts = rec["fact"]["facts"]
    assert facts["source_id"] == goes.NATIVE_SOURCE_ID
    assert facts["decoded_values"]["KDEN"]["swr"] == 480.0
    assert "noaa-goes18" in facts["remote_object_id"]
    assert facts["stations"]["KDEN"]["grid_id"] == "NOAA_noaa-goes18_ABI_L2_DSRF_2KM"

    # 3) NZWN overdue outage on GOES-18 never queries GOES-19 past Earth limb
    buckets_queried.clear()
    monkeypatch.setattr(goes, "_list_hour_scans", lambda bucket, dt, prod: (buckets_queried.append(bucket) or []))
    assert goes._read_dsr_hour_with_meta(float(c_nz["latitude"]), float(c_nz["longitude"]), start, station="NZWN") is None
    assert buckets_queried == [goes.BUCKET_WEST]


def test_goes_sticky_proxy_failover_and_elevation_calibration(monkeypatch) -> None:
    """Verify GOES sticky proxy failover avoids repeated direct timeouts, and high-elevation
    stations (KDEN 1656m, MMMX 2224m) use altitude-corrected clear-sky GHI."""
    monkeypatch.setattr(goes, "_PREFER_PROXY_UNTIL", 0.0)
    monkeypatch.setattr(goes.time, "sleep", lambda _s: None)
    routes: list[str] = []

    class _Resp:
        status_code = 200
        content = b"ok"
        text = "ok"

    class _Client:
        def __init__(self, route: str):
            self.route = route

        def get(self, url: str, headers=None):
            routes.append(self.route)
            if self.route == "direct":
                raise IOError("direct_reset")
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(goes, "_client", lambda route: _Client(route))
    r1 = goes._get("https://noaa-goes19.s3.amazonaws.com/test")
    assert r1.content == b"ok"
    assert routes == ["direct", "proxy"]
    assert goes._PREFER_PROXY_UNTIL > 0.0

    # Second call while sticky goes straight to proxy without touching broken direct route
    routes.clear()
    r2 = goes._get("https://noaa-goes19.s3.amazonaws.com/test2")
    assert r2.content == b"ok"
    assert routes == ["proxy"]

    # Verify station elevation lookup & altitude clear-sky GHI enhancement
    elev_den = goes._station_elevation_m("KDEN")
    elev_mex = goes._station_elevation_m("MMMX")
    assert elev_den > 1500.0 and elev_mex > 2000.0
    noon_den = datetime(2026, 12, 28, 19, 0, tzinfo=timezone.utc)
    g_sea = goes._clear_sky_ghi_simple(39.856, -104.674, noon_den, elevation_m=0.0)
    g_den = goes._clear_sky_ghi_simple(39.856, -104.674, noon_den, elevation_m=elev_den)
    assert g_den > g_sea + 15.0


def test_jaxa_curl_connect_timeout_and_http_proxytunnel(monkeypatch) -> None:
    """Verify JAXA FTPS _curl enforces bounded --connect-timeout and passes -p (--proxytunnel)
    when retrying over an HTTP proxy."""
    from bayes_basket_target import jaxa_ptree_radiation as jaxa

    cmds: list[list[str]] = []

    class _Proc:
        def __init__(self, rc: int):
            self.returncode = rc
            self.stdout = b""
            self.stderr = b"ssl_err"

    def _fake_run(cmd, **kw):
        cmds.append(list(cmd))
        return _Proc(35 if "--noproxy" in cmd else 0)

    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1082")
    monkeypatch.setattr(jaxa.subprocess, "run", _fake_run)
    res = jaxa._curl("--list-only", "ftps://ftp.ptree.jaxa.jp/pub/", timeout=30)
    assert res.returncode == 0
    assert len(cmds) == 2
    assert "--connect-timeout" in cmds[0] and "--noproxy" in cmds[0]
    assert "--connect-timeout" in cmds[1] and "-p" in cmds[1]



