"""Unit tests for native DWD Open Data SIS radiation (EAv4 10-min + FDv3 15-min)."""
from __future__ import annotations

import bz2
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path

import numpy as np
from scipy.io import netcdf_file

from bayes_basket_target import dwd_sis_radiation as dwd
from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import mos_prefix_acceptance as mpa
from bayes_basket_target import mos_production_sources as mps
from bayes_basket_target.physical_source_receipts import PhysicalSourceStore


def _make_nc3_bytes(lats: np.ndarray, lons: np.ndarray, sis_2d: np.ndarray) -> bytes:
    buf = io.BytesIO()
    f = netcdf_file(buf, "w", version=1)
    f.createDimension("time", None)
    f.createDimension("lat", len(lats))
    f.createDimension("lon", len(lons))
    v_lat = f.createVariable("lat", "f", ("lat",))
    v_lat[:] = lats.astype(np.float32)
    v_lon = f.createVariable("lon", "f", ("lon",))
    v_lon[:] = lons.astype(np.float32)
    v_sis = f.createVariable("SIS", "h", ("time", "lat", "lon"))
    v_sis._FillValue = np.int16(-1)
    v_sis[0, :, :] = sis_2d.astype(np.int16)
    f.flush()
    data = buf.getvalue()
    f.close()
    return data


def test_decode_ea_v4_and_capture_physical_hour(tmp_path: Path):
    lats = np.linspace(-38.0, 65.0, 207)
    lons = np.linspace(-20.0, 60.0, 161)
    frame_vals = {0: 400, 10: 420, 20: 440, 30: 460, 40: 480, 50: 500}
    blobs = {}
    for m, val in frame_vals.items():
        grid = np.full((len(lats), len(lons)), val, dtype=np.int16)
        blobs[f"2026120611{m:02d}"] = bz2.compress(_make_nc3_bytes(lats, lons, grid))

    def fake_fetcher(url: str, headers=None, *, max_bytes=0):
        for stamp, blob in blobs.items():
            if stamp in url:
                return blob, {"last-modified": "Sun, 06 Dec 2026 12:15:00 GMT"}
        raise FileNotFoundError(url)

    store = PhysicalSourceStore(tmp_path / "phys")
    res = dwd.capture_physical_hour(
        dwd.NATIVE_EA_PRODUCT,
        datetime(2026, 12, 6, 11, 0, tzinfo=timezone.utc),
        store=store,
        fetcher=fake_fetcher,
    )
    assert res is not None and res["status"] == "committed"
    assert len(res["decoded_values"]) == 14
    for sid in dwd.EA_STATIONS:
        assert res["decoded_values"][sid] == 450.0
    rec = res["record"]
    facts = rec["fact"]["facts"]
    assert (facts["source_id"], facts["lineage_class"], facts["decoder_version"]) == mps.NATIVE_DWD_EA_SOURCE
    assert mps.NATIVE_DWD_EA_SOURCE in mpa.SUPPORTED_SWR


def test_fetch_fd_frame_range_and_capture_physical_hour(tmp_path: Path):
    lats = np.linspace(-65.0, 65.0, 261)
    lons = np.linspace(-65.0, 65.0, 261)
    frame_vals = {0: 200, 15: 240, 30: 280, 45: 320}
    blobs = {}
    for m, val in frame_vals.items():
        grid = np.full((len(lats), len(lons)), val, dtype=np.int16)
        blobs[f"2026120612{m:02d}"] = _make_nc3_bytes(lats, lons, grid)

    def fake_range_fetcher(url: str, headers=None, *, max_bytes=0):
        blob = None
        for stamp, b in blobs.items():
            if stamp in url:
                blob = b
                break
        if blob is None:
            raise FileNotFoundError(url)
        rng = (headers or {}).get("Range", "")
        if rng.startswith("bytes="):
            lo_s, hi_s = rng[6:].split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            return blob[lo:hi + 1], {"last-modified": "Sun, 06 Dec 2026 15:10:00 GMT"}
        return blob, {}

    store = PhysicalSourceStore(tmp_path / "phys")
    res = dwd.capture_physical_hour(
        dwd.NATIVE_FD_PRODUCT,
        datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
        store=store,
        fetcher=fake_range_fetcher,
    )
    assert res is not None and res["status"] == "committed"
    assert set(res["decoded_values"]) == {"SAEZ", "SBGR"}
    assert res["decoded_values"]["SAEZ"] == 260.0
    assert res["decoded_values"]["SBGR"] == 260.0
    rec = res["record"]
    facts = rec["fact"]["facts"]
    assert (facts["source_id"], facts["lineage_class"], facts["decoder_version"]) == mps.NATIVE_DWD_FD_SOURCE
    assert mps.NATIVE_DWD_FD_SOURCE in mpa.SUPPORTED_SWR


def test_production_config_has_16_dwd_native_stations_with_fallbacks():
    from bayes_basket_target import lsa_saf_iodc_radiation as iodc

    cfg_path = Path(__file__).resolve().parents[1] / "config/trading/mos_bayes_production_v1.json"
    loaded = mbr.load_config(cfg_path)
    stations = loaded["stations"]
    for sid in dwd.EA_STATIONS:
        if sid in iodc.PRIMARY_STATIONS:
            assert stations[sid]["satellite_product"] == iodc.NATIVE_PRODUCT
            assert stations[sid]["fallback_satellite_product"] == dwd.NATIVE_EA_PRODUCT
            continue
        assert stations[sid]["satellite_product"] == dwd.NATIVE_EA_PRODUCT
        expected_fb = iodc.NATIVE_PRODUCT if sid in iodc.EMEA_FALLBACK_STATIONS else "dwd_sis_europe_africa_v4"
        assert stations[sid]["fallback_satellite_product"] == expected_fb
    for sid in dwd.FD_STATIONS:
        assert stations[sid]["satellite_product"] == "noaa_goes_abi_l2_dsrf"
        assert stations[sid]["fallback_satellite_product"] == dwd.NATIVE_FD_PRODUCT


def test_ea_single_frame_ioerror_still_commits_with_5_of_6_frames(tmp_path: Path):
    lats = np.linspace(-38.0, 65.0, 207)
    lons = np.linspace(-20.0, 60.0, 161)
    frame_vals = {0: 400, 10: 420, 20: 440, 30: 460, 40: 480}  # 50 fails with IOError
    blobs = {}
    for m, val in frame_vals.items():
        grid = np.full((len(lats), len(lons)), val, dtype=np.int16)
        blobs[f"2026120611{m:02d}"] = bz2.compress(_make_nc3_bytes(lats, lons, grid))

    def flaky_fetcher(url: str, headers=None, *, max_bytes=0):
        if "202612061150" in url:
            raise IOError("dwd_sis_fetch_failed:ReadTimeout")
        for stamp, blob in blobs.items():
            if stamp in url:
                return blob, {"last-modified": "Sun, 06 Dec 2026 12:15:00 GMT"}
        raise FileNotFoundError(url)

    store = PhysicalSourceStore(tmp_path / "phys")
    res = dwd.capture_physical_hour(
        dwd.NATIVE_EA_PRODUCT,
        datetime(2026, 12, 6, 11, 0, tzinfo=timezone.utc),
        store=store,
        fetcher=flaky_fetcher,
    )
    assert res is not None and res["status"] == "committed"
    assert len(res["newly_decoded_frames"]) == 5
    for sid in dwd.EA_STATIONS:
        assert res["decoded_values"][sid] == 440.0


def test_ea_partial_error_preserves_newly_decoded_frames(tmp_path: Path):
    lats = np.linspace(-38.0, 65.0, 207)
    lons = np.linspace(-20.0, 60.0, 161)
    frame_vals = {0: 300, 10: 320, 20: 340}  # only 3 frames (< min_valid_frames=4)
    blobs = {}
    for m, val in frame_vals.items():
        grid = np.full((len(lats), len(lons)), val, dtype=np.int16)
        blobs[f"2026120611{m:02d}"] = bz2.compress(_make_nc3_bytes(lats, lons, grid))

    def half_failing_fetcher(url: str, headers=None, *, max_bytes=0):
        for stamp, blob in blobs.items():
            if stamp in url:
                return blob, {"last-modified": "Sun, 06 Dec 2026 12:15:00 GMT"}
        raise IOError("dwd_sis_fetch_failed:ReadTimeout")

    store = PhysicalSourceStore(tmp_path / "phys")
    res = dwd.capture_physical_hour(
        dwd.NATIVE_EA_PRODUCT,
        datetime(2026, 12, 6, 11, 0, tzinfo=timezone.utc),
        store=store,
        fetcher=half_failing_fetcher,
    )
    assert res is not None and res["status"] == "partial_error"
    assert len(res["newly_decoded_frames"]) == 3
    assert len(res["failed_stamps"]) == 3


def test_dwd_ea_3x3_coastal_fill_fallback_and_overdue_partial_solar_scaling(tmp_path: Path):
    lats = np.linspace(-38.0, 65.0, 207)
    lons = np.linspace(-20.0, 60.0, 161)
    start = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)  # LEMD morning rising sun
    c_mad = dwd.station_coordinates("LEMD")
    lat_mad, lon_mad = float(c_mad["latitude"]), float(c_mad["longitude"])
    elev_mad = dwd._station_elevation_m("LEMD")
    assert elev_mad > 500.0

    # Mask exact LEMD pixel (-1 _FillValue) so 3x3 neighborhood fallback is also exercised
    i_m = int(np.argmin(np.abs(lats - lat_mad)))
    j_m = int(np.argmin(np.abs(lons - lon_mad)))
    blobs = {}
    for m in (0, 10):
        g_m = dwd._clear_sky_ghi_ineichen_at(lat_mad, lon_mad, start.replace(minute=m), elevation_m=elev_mad)
        grid = np.full((len(lats), len(lons)), int(round(0.80 * g_m)), dtype=np.int16)
        grid[i_m, j_m] = -1
        blobs[f"2026120609{m:02d}"] = bz2.compress(_make_nc3_bytes(lats, lons, grid))

    def missing_404_fetcher(url: str, headers=None, *, max_bytes=0):
        for stamp, blob in blobs.items():
            if stamp in url:
                return blob, {"last-modified": "Sun, 06 Dec 2026 10:15:00 GMT"}
        raise FileNotFoundError(url)

    store = PhysicalSourceStore(tmp_path / "phys")
    res = dwd.capture_physical_hour(dwd.NATIVE_EA_PRODUCT, start, store=store, fetcher=missing_404_fetcher)
    assert res is not None and res["status"] == "committed"
    expected_full_6slot = 0.80 * (
        sum(
            dwd._clear_sky_ghi_ineichen_at(lat_mad, lon_mad, start.replace(minute=m), elevation_m=elev_mad)
            for m in (0, 10, 20, 30, 40, 50)
        )
        / 6.0
    )
    assert abs(res["decoded_values"]["LEMD"] - expected_full_6slot) <= 2.0
    assert res["record"]["fact"]["facts"]["quantity"]["sampling_definition"].startswith("hourly_solar_scaled_partial_")

