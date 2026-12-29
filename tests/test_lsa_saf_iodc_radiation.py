"""Unit tests for native EUMETSAT LSA SAF IODC MDSSFTD radiation."""
from __future__ import annotations

from datetime import datetime, timezone
import io
from pathlib import Path

import h5py
import numpy as np

from bayes_basket_target import lsa_saf_iodc_radiation as iodc
from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import mos_prefix_acceptance as mpa
from bayes_basket_target import mos_production_sources as mps
from bayes_basket_target.physical_source_receipts import PhysicalSourceStore


def _make_nc4_bytes(lats: np.ndarray, lons: np.ndarray, dssf_raw: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with h5py.File(buf, "w") as f:
        f.create_dataset("lat", data=lats.astype(np.float32))
        f.create_dataset("lon", data=lons.astype(np.float32))
        ds = f.create_dataset("DSSF_TOT", data=dssf_raw[np.newaxis, :, :].astype(np.int16))
        ds.attrs["scale_factor"] = np.float64(0.1)
        ds.attrs["_FillValue"] = np.int16(-1)
    return buf.getvalue()


def test_decode_iodc_and_capture_physical_hour(tmp_path: Path):
    lats = np.linspace(-80.0, 80.0, 161)
    lons = np.linspace(-40.0, 120.0, 161)
    frame_vals = {0: 6000, 15: 6200, 30: 6400, 45: 6600}  # scale 0.1 -> 600..660 W/m2
    blobs = {}
    for m, rv in frame_vals.items():
        grid = np.full((len(lats), len(lons)), rv, dtype=np.int16)
        # Mask exact WSSS pixel to test 3x3 valid neighborhood fallback
        i_ws = int(np.argmin(np.abs(lats - 1.37)))
        j_ws = int(np.argmin(np.abs(lons - 103.98)))
        grid[i_ws, j_ws] = -1
        blobs[f"2026120607{m:02d}"] = _make_nc4_bytes(lats, lons, grid)

    def fake_fetcher(url: str, *, max_bytes=0):
        for stamp, blob in blobs.items():
            if stamp in url:
                return blob, {"last-modified": "Sun, 06 Dec 2026 08:15:00 GMT"}
        raise FileNotFoundError(url)

    store = PhysicalSourceStore(tmp_path / "phys")
    res = iodc.capture_physical_hour(
        datetime(2026, 12, 6, 7, 0, tzinfo=timezone.utc),
        store=store,
        fetcher=fake_fetcher,
    )
    assert res is not None and res["status"] == "committed"
    assert set(res["decoded_values"]) == set(iodc.ALL_STATIONS)
    for sid in iodc.ALL_STATIONS:
        assert res["decoded_values"][sid] == 630.0
    facts = res["record"]["fact"]["facts"]
    assert (facts["source_id"], facts["lineage_class"], facts["decoder_version"]) == mps.NATIVE_IODC_SOURCE
    assert mps.NATIVE_IODC_SOURCE in mpa.SUPPORTED_SWR


def test_production_config_all_49_stations_are_native():
    cfg_path = Path(__file__).resolve().parents[1] / "config/trading/mos_bayes_production_v1.json"
    loaded = mbr.load_config(cfg_path)
    stations = loaded["stations"]
    assert len(stations) == 48
    assert "KBKF" not in stations and "KDEN" in stations
    for sid, sc in stations.items():
        assert sc["satellite_product"] in mps.NATIVE_SOURCES, f"{sid} not native: {sc}"
    for sid in iodc.PRIMARY_STATIONS:
        assert stations[sid]["satellite_product"] == iodc.NATIVE_PRODUCT
        expected_fb = "dwd_sis_ea_v4" if sid in ("LLBG", "OEJN") else "eumetsat_lsa_saf_iodc"
        assert stations[sid]["fallback_satellite_product"] == expected_fb
    for sid in iodc.APAC_FALLBACK_STATIONS:
        assert stations[sid]["satellite_product"] == "himawari_l1b_heliosat_v1"
        assert stations[sid]["fallback_satellite_product"] == iodc.NATIVE_PRODUCT
    for sid in iodc.EMEA_FALLBACK_STATIONS:
        assert stations[sid]["satellite_product"] == "dwd_sis_ea_v4"
        assert stations[sid]["fallback_satellite_product"] == iodc.NATIVE_PRODUCT


def test_resident_production_writer_uses_4gib_rss_budget_and_ui_resets_daytab(monkeypatch):
    from bayes_basket_target import dwd_sis_radiation as dwd_sis
    from bayes_basket_target import himawari_l1b_radiation as hima

    monkeypatch.delenv("PM_TARGET_PRODUCTION_WRITER", raising=False)
    for mod in (iodc, dwd_sis, hima):
        assert mod._rss_limit_bytes() == 1024 ** 3
    monkeypatch.setenv("PM_TARGET_PRODUCTION_WRITER", "1")
    for mod in (iodc, dwd_sis, hima):
        assert mod._rss_limit_bytes() == 4 * 1024 ** 3

    js_path = Path(__file__).resolve().parents[1] / "scripts/dashboard_assets/app_04_calibration_charts.js"
    js_src = js_path.read_text(encoding="utf-8")
    idx = js_src.index("function sdSwitchStation(")
    switch_body = js_src[idx : idx + 900]
    assert "SD.dayTab = null;" in switch_body


def test_intra_hour_prefetch_and_parallel_capture_parameters(monkeypatch):
    from datetime import timedelta
    import queue as _q
    from bayes_basket_target import dwd_sis_radiation as dwd_sis
    from bayes_basket_target import himawari_l1b_radiation as hima

    # Verify tightened retry cooldowns & concurrency constants
    assert iodc.FRAME_FETCH_CONCURRENCY == 4
    assert iodc.PUBLISH_AFTER_FRAME == timedelta(minutes=18)
    assert iodc.PUBLISH_AFTER_HOUR_START == timedelta(minutes=63)
    assert iodc.MISS_RETRY_SECONDS == 25.0
    assert hima.FRAME_FETCH_CONCURRENCY == 3
    assert hima.PUBLISH_AFTER_HOUR_START == timedelta(minutes=62, seconds=30)
    assert hima.MISS_RETRY_SECONDS == 25.0
    assert dwd_sis.MISS_RETRY_SECONDS == 25.0
    assert dwd_sis.MAX_DOWNLOAD_WALL_SECONDS == 120.0

    # Verify IODC intra-hour 15-min scan prefetch queues published pre-:45 frames at priority tier 1
    fake_iodc_q = _q.PriorityQueue()
    monkeypatch.setattr(iodc, "_QUEUE", fake_iodc_q)
    monkeypatch.setattr(iodc, "_PENDING_SCANS", set())
    monkeypatch.setattr(iodc, "_MISSES", {})
    monkeypatch.setattr(iodc, "has_credentials", lambda: True)
    monkeypatch.setattr(iodc, "_load_state", lambda: iodc._empty_state())
    monkeypatch.setattr(iodc, "_ensure_worker", lambda: None)

    # At 07:38Z (South Asia midday) with +18m publish lag: 07:00 and 07:15 are eligible; 07:30/07:45 are not
    queued_i = iodc.prefetch_intra_hour_scans(datetime(2026, 12, 10, 7, 38, tzinfo=timezone.utc))
    assert queued_i == ["2026-12-10T07:00Z", "2026-12-10T07:15Z"]
    i_items = []
    while not fake_iodc_q.empty():
        i_items.append(fake_iodc_q.get_nowait())
    assert all(it[0] == 1 and it[3] == "SCAN" for it in i_items)

    # Verify Himawari intra-hour scan prefetch queues only published pre-:50 scans at priority tier 1
    fake_q = _q.PriorityQueue()
    monkeypatch.setattr(hima, "_QUEUE", fake_q)
    monkeypatch.setattr(hima, "_PENDING_SCANS", set())
    monkeypatch.setattr(hima, "_MISSES", {})
    monkeypatch.setattr(hima, "_load_state", lambda: {"schema": hima.CACHE_SCHEMA, "hours": {}, "frames": {}, "committed": []})
    monkeypatch.setattr(hima, "_ensure_worker", lambda: None)

    queued_h = hima.prefetch_intra_hour_scans(datetime(2026, 12, 10, 3, 35, tzinfo=timezone.utc))
    # At 03:35Z with +12m30s publish lag: 03:00, 03:10, 03:20 are eligible; 03:30/03:40/03:50 are not
    assert queued_h == ["2026-12-10T03:00Z", "2026-12-10T03:10Z", "2026-12-10T03:20Z"]
    items = []
    while not fake_q.empty():
        items.append(fake_q.get_nowait())
    assert all(it[0] == 1 and it[3] == "SCAN" for it in items)

    # Verify DWD EAv4 intra-hour prefetch skips pure night and queues published daylight scans at tier 1
    fake_dwd_q = _q.PriorityQueue()
    monkeypatch.setattr(dwd_sis, "_PENDING_SCANS", set())
    monkeypatch.setattr(dwd_sis, "_MISSES", {})
    monkeypatch.setattr(dwd_sis, "_load_state", lambda: dwd_sis._empty_state())
    monkeypatch.setattr(dwd_sis, "_ensure_worker", lambda prod: fake_dwd_q)

    # At 11:45Z (European midday) with +19m publish lag: 11:00, 11:10, 11:20 are eligible
    queued_d = dwd_sis.prefetch_intra_hour_scans(
        dwd_sis.NATIVE_EA_PRODUCT, datetime(2026, 12, 10, 11, 45, tzinfo=timezone.utc)
    )
    assert queued_d == ["2026-12-10T11:00Z", "2026-12-10T11:10Z", "2026-12-10T11:20Z"]
    d_items = []
    while not fake_dwd_q.empty():
        d_items.append(fake_dwd_q.get_nowait())
    assert all(it[0] == 1 and it[3] == "SCAN" for it in d_items)


def test_iodc_overdue_partial_hour_solar_scaling_and_transient_error_preservation(tmp_path: Path):
    lats = np.linspace(-80.0, 80.0, 161)
    lons = np.linspace(-40.0, 120.0, 161)
    start = datetime(2026, 12, 6, 6, 0, tzinfo=timezone.utc)  # OPKC 11:00..11:45 PKT rising sun
    c_op = iodc.station_coordinates("OPKC")
    lat_op, lon_op = float(c_op["latitude"]), float(c_op["longitude"])
    elev_op = iodc._station_elevation_m("OPKC")

    # Build 2 surviving morning frames (:00, :15) at constant Kt = 0.85
    blobs = {}
    for m in (0, 15):
        g_m = iodc._clear_sky_ghi_ineichen_at(lat_op, lon_op, start.replace(minute=m), elevation_m=elev_op)
        raw_v = int(round(0.85 * g_m * 10.0))
        blobs[f"2026120606{m:02d}"] = _make_nc4_bytes(lats, lons, np.full((len(lats), len(lons)), raw_v, dtype=np.int16))

    # 1) Transient IOError on :30/:45 must NOT discard decoded :00/:15 frames and must NOT scale prematurely
    def transient_err_fetcher(url: str, *, max_bytes=0):
        for stamp, blob in blobs.items():
            if stamp in url:
                return blob, {"last-modified": "Sun, 06 Dec 2026 07:15:00 GMT"}
        raise IOError("lsa_saf_iodc_fetch_failed:ReadTimeout")

    store = PhysicalSourceStore(tmp_path / "phys")
    res_err = iodc.capture_physical_hour(start, stations=("OPKC",), store=store, fetcher=transient_err_fetcher)
    assert res_err is not None and res_err["status"] == "waiting_frames"
    assert len(res_err["newly_decoded_frames"]) == 2

    # 2) Permanent upstream 404 on :30/:45 past overdue cutoff scales by 4-slot clear-sky GHI ratio
    def missing_404_fetcher(url: str, *, max_bytes=0):
        for stamp, blob in blobs.items():
            if stamp in url:
                return blob, {"last-modified": "Sun, 06 Dec 2026 07:15:00 GMT"}
        raise FileNotFoundError(url)

    res_ok = iodc.capture_physical_hour(start, stations=("OPKC",), store=store, fetcher=missing_404_fetcher)
    assert res_ok is not None and res_ok["status"] == "committed"
    expected_full_4slot = 0.85 * (
        sum(
            iodc._clear_sky_ghi_ineichen_at(lat_op, lon_op, start.replace(minute=m), elevation_m=elev_op)
            for m in iodc.FRAME_MINUTES
        )
        / 4.0
    )
    assert abs(res_ok["decoded_values"]["OPKC"] - expected_full_4slot) <= 1.0
    assert res_ok["record"]["fact"]["facts"]["quantity"]["sampling_definition"] == (
        "hourly_solar_scaled_partial_15min_mdssftd_00_to_45"
    )



