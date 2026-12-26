"""Production unit & fail-soft integration tests for `sat_kt_ring_extractor` + `sat_kt_ring_store`
and passive `kt_ring[8, 2]` wiring across all 5 live satellite radiation decoders."""
from __future__ import annotations

from datetime import datetime, timezone
import io
import sqlite3
import struct
import time
from pathlib import Path

import h5py
import numpy as np
import pytest
from scipy.io import netcdf_file

from bayes_basket_target import dwd_sis_radiation as dwd
from bayes_basket_target import himawari_l1b_radiation as hima
from bayes_basket_target import lsa_saf_iodc_radiation as lsa
from bayes_basket_target import sat_kt_ring_extractor as ktr
from bayes_basket_target import sat_kt_ring_store as kts


def _synthetic_grid(lat0: float, lon0: float, step: float = 0.025, half_deg: float = 2.0):
    lats = np.arange(lat0 - half_deg, lat0 + half_deg + 0.5 * step, step, dtype=np.float64)
    lons = np.arange(lon0 - half_deg, lon0 + half_deg + 0.5 * step, step, dtype=np.float64)
    lat2d, lon2d = np.meshgrid(lats, lons, indexing="ij")
    return lats, lons, lat2d, lon2d


def test_solar_zenith_gradient_cancellation_at_low_sun() -> None:
    lat0, lon0 = 51.505, 0.055  # EGLC
    dt_low_sun = datetime(2026, 10, 25, 15, 0, tzinfo=timezone.utc)
    lats, lons, lat2d, lon2d = _synthetic_grid(lat0, lon0, step=0.025, half_deg=2.0)
    ghi_clr, _ = ktr.clear_sky_ghi_ineichen_vec(lat2d, lon2d, dt_low_sun)
    mid_r = len(lats) // 2
    assert abs(float(ghi_clr[mid_r, -5] - ghi_clr[mid_r, 5])) > 10.0

    ext = ktr.extract_kt_ring_regular_latlon(
        0.92 * ghi_clr, lats, lons, station_lat=lat0, station_lon=lon0, dt_utc=dt_low_sun, half_box=1,
    )
    assert ext["kt_0"] == pytest.approx(0.92, abs=1e-3)
    assert ext["n_valid_cells"] == 16
    proj = ktr.project_upwind_kt_gradient(
        ext["kt_0"], ext["kt_ring_f64"], wind_dir_deg=270.0, wind_spd_ms=8.0, valid_mask=ext["valid_mask"],
    )
    assert abs(proj["delta_kt_40km"]) < 1e-3
    assert abs(proj["delta_kt_80km"]) < 1e-3


def test_approaching_cloud_wall_and_clearing_directionality() -> None:
    lat0, lon0 = 30.578, 103.947  # ZUUU
    dt_noon = datetime(2026, 11, 10, 5, 0, tzinfo=timezone.utc)
    lats, lons, lat2d, lon2d = _synthetic_grid(lat0, lon0, step=0.025, half_deg=2.0)
    ghi_clr, _ = ktr.clear_sky_ghi_ineichen_vec(lat2d, lon2d, dt_noon)

    swr_cloud_west = np.where(lon2d < (lon0 - 0.25), 0.25, 0.95) * ghi_clr
    ext = ktr.extract_kt_ring_regular_latlon(
        swr_cloud_west, lats, lons, station_lat=lat0, station_lon=lon0, dt_utc=dt_noon, half_box=1,
    )
    p_west = ktr.project_upwind_kt_gradient(ext["kt_0"], ext["kt_ring_f64"], 270.0, 7.0, valid_mask=ext["valid_mask"])
    assert p_west["delta_kt_40km"] < -0.50 and p_west["adv_delta_kt_40km"] < -0.40

    p_east = ktr.project_upwind_kt_gradient(ext["kt_0"], ext["kt_ring_f64"], 90.0, 7.0, valid_mask=ext["valid_mask"])
    assert abs(p_east["delta_kt_40km"]) < 0.05

    swr_clr_west = np.where(lon2d < (lon0 - 0.25), 0.95, 0.30) * ghi_clr
    ext2 = ktr.extract_kt_ring_regular_latlon(
        swr_clr_west, lats, lons, station_lat=lat0, station_lon=lon0, dt_utc=dt_noon, half_box=1,
    )
    p_clear = ktr.project_upwind_kt_gradient(ext2["kt_0"], ext2["kt_ring_f64"], 270.0, 7.0, valid_mask=ext2["valid_mask"])
    assert p_clear["delta_kt_40km"] > +0.50 and p_clear["adv_delta_kt_40km"] > +0.40


def test_fail_closed_calm_night_missing_and_masked_upwind() -> None:
    ring = np.full((8, 2), 0.40, dtype=np.float64)
    p_calm = ktr.project_upwind_kt_gradient(0.90, ring, 270.0, 0.8)
    assert p_calm["g_adv"] == 0.0 and p_calm["adv_delta_kt_40km"] == 0.0
    for kw in (
        dict(kt_0=None, kt_ring=ring, wind_dir_deg=270.0, wind_spd_ms=6.0),
        dict(kt_0=0.9, kt_ring=ring, wind_dir_deg=None, wind_spd_ms=6.0),
        dict(kt_0=0.9, kt_ring=ring, wind_dir_deg=270.0, wind_spd_ms=float("nan")),
    ):
        p = ktr.project_upwind_kt_gradient(**kw)
        assert p["adv_delta_kt_40km"] == 0.0 and p["adv_delta_kt_80km"] == 0.0

    vm = np.ones((8, 2), dtype=bool)
    vm[[5, 6, 7], :] = False
    p_mask = ktr.project_upwind_kt_gradient(0.90, ring, 270.0, 8.0, valid_mask=vm)
    assert p_mask["delta_kt_40km"] == 0.0 and p_mask["adv_delta_kt_40km"] == 0.0


def test_extract_kt_ring_himawari_hsd_end_to_end() -> None:
    """Explicit unit test for Himawari-9 1 km HSD segment extraction & cloud-wall gradient (per audit #109)."""
    seg_arr = np.full((1100, 11000), 250, dtype=np.uint16)  # low clear-sky albedo
    dt_ap = datetime(2026, 11, 15, 4, 0, tzinfo=timezone.utc)  # 12:00 CST at ZUUU
    lat0, lon0 = 30.578, 103.947
    # Inject bright cloud deck (high digital count -> high albedo -> low SWR) strictly west of ZUUU
    # ZUUU sits around col ~2400 in R10 full disk; darken west half of segment (smaller columns)
    def _inv(alb: float, la: float, lo: float, dt_u: datetime) -> float | None:
        return hima.invert_heliosat_swr("ZUUU", alb, la, lo, dt_u)

    # First verify uniform clear segment gives ~0 upwind gradient
    ext_u = ktr.extract_kt_ring_himawari_hsd(
        seg_arr, first_line=2201, coff=5500.5, loff=5500.5, cfac=40932549.0, lfac=40932549.0,
        gain=0.0005, const=0.0, c_prime=1.0, err_val=65535, out_val=65534, invert_swr_fn=_inv,
        station_lat=lat0, station_lon=lon0, dt_utc=dt_ap, elev_m=506.0, half_box=2,
    )
    assert ext_u["n_valid_cells"] == 16
    assert ext_u["kt_0"] is not None and 0.6 < ext_u["kt_0"] < 1.2
    p_u = ktr.project_upwind_kt_gradient(ext_u["kt_0"], ext_u["kt_ring_f64"], 270.0, 6.0, valid_mask=ext_u["valid_mask"])
    assert abs(p_u["delta_kt_40km"]) < 0.05

    # Compute ZUUU exact CGMS column so we paint bright clouds strictly west of ZUUU (~15 km west)
    import math
    phi, lam = math.radians(lat0), math.radians(lon0)
    phi_c = math.atan((1.0 - ktr.HIMA_E2) * math.tan(phi))
    rc = ktr.HIMA_R_POL_KM / math.sqrt(1.0 - ktr.HIMA_E2 * math.cos(phi_c) ** 2)
    sx = ktr.HIMA_R_SAT_KM - rc * math.cos(phi_c) * math.cos(lam - ktr.HIMA_SUB_LON_RAD)
    sy = -rc * math.cos(phi_c) * math.sin(lam - ktr.HIMA_SUB_LON_RAD)
    zuuu_col = int(round(5500.5 + math.degrees(math.atan(-sy / sx)) * (2.0 ** -16) * 40932549.0)) - 1
    seg_cloud = seg_arr.copy()
    seg_cloud[:, : max(0, zuuu_col - 15)] = 1500
    ext_c = ktr.extract_kt_ring_himawari_hsd(
        seg_cloud, first_line=2201, coff=5500.5, loff=5500.5, cfac=40932549.0, lfac=40932549.0,
        gain=0.0005, const=0.0, c_prime=1.0, err_val=65535, out_val=65534, invert_swr_fn=_inv,
        station_lat=lat0, station_lon=lon0, dt_utc=dt_ap, elev_m=506.0, half_box=2,
    )
    p_c = ktr.project_upwind_kt_gradient(ext_c["kt_0"], ext_c["kt_ring_f64"], 270.0, 6.0, valid_mask=ext_c["valid_mask"])
    assert p_c["delta_kt_40km"] < -0.30 and p_c["delta_kt_80km"] < -0.30


def test_compact_34byte_pack_and_sidecar_store_roundtrip_and_fail_soft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rng = np.random.default_rng(7)
    ring = rng.uniform(0.10, 1.05, size=(8, 2))
    ring[1, 0] = np.nan
    blob = ktr.pack_kt_ring_bytes(ring)
    assert len(blob) == 34
    out, vm = ktr.unpack_kt_ring_bytes(blob)
    assert not vm[1, 0] and int(vm.sum()) == 15
    assert np.nanmax(np.abs(out[vm] - ring[vm])) < 1e-3

    db_p = tmp_path / "sat_kt_ring_test.sqlite"
    n_wr = kts.record_kt_ring_batch_safe(
        [{
            "station_id": "EDDM",
            "scan_utc": datetime(2026, 12, 26, 11, 0, tzinfo=timezone.utc),
            "source_id": "DWD_OPENDATA_SIS_EA_V4",
            "kt_0": 0.88,
            "valid_mask_u16": ktr.encode_valid_mask_u16(vm),
            "packed_bytes": blob,
        }],
        db_path=db_p,
    )
    assert n_wr == 1
    con = sqlite3.connect(str(db_p))
    try:
        row = con.execute("SELECT station_id, scan_utc, source_id, kt_0, valid_mask_u16, length(kt_ring_blob) FROM sat_kt_ring_frames").fetchone()
        assert row == ("EDDM", "2026-12-26T11:00Z", "DWD_OPENDATA_SIS_EA_V4", pytest.approx(0.88), ktr.encode_valid_mask_u16(vm), 34)
    finally:
        con.close()

    # Verify PYTEST_CURRENT_TEST guard prevents default live DB pollution when db_path & env are unset
    monkeypatch.delenv(kts.ENV_DB_PATH_KEY, raising=False)
    assert kts.resolve_kt_ring_db_path() is None
    assert kts.record_kt_ring_batch_safe([{"station_id": "EDDM", "scan_utc": "2026-12-26T11:00Z", "source_id": "X", "kt_0": 0.5, "valid_mask_u16": 1, "packed_bytes": blob}]) == 0

    # Fail-soft guarantee: even if record_kt_ring_batch raises, safe wrapper returns 0 and never throws
    monkeypatch.setattr(kts, "record_kt_ring_batch", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("disk_boom")))
    assert kts.record_kt_ring_batch_safe([{"station_id": "EDDM", "scan_utc": "2026-12-26T11:00Z", "source_id": "X", "kt_0": 0.5, "valid_mask_u16": 1, "packed_bytes": blob}], db_path=db_p) == 0


def test_passive_hooks_dwd_ea_and_lsa_iodc_write_sidecar_and_survive_store_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_p = tmp_path / "passive_live.sqlite"
    monkeypatch.setenv(kts.ENV_DB_PATH_KEY, str(db_p))

    # 1) DWD SIS EAv4 synthetic NetCDF3 around EDDM (48.354, 11.786)
    lats = np.arange(46.5, 50.51, 0.05, dtype=np.float32)
    lons = np.arange(9.5, 14.01, 0.05, dtype=np.float32)
    ea_nc_p = tmp_path / "ea_synth.nc"
    with netcdf_file(str(ea_nc_p), "w") as nc:
        nc.createDimension("time", 1)
        nc.createDimension("lat", len(lats))
        nc.createDimension("lon", len(lons))
        vlat = nc.createVariable("lat", "f", ("lat",))
        vlon = nc.createVariable("lon", "f", ("lon",))
        vsis = nc.createVariable("SIS", "h", ("time", "lat", "lon"))
        vlat[:] = lats
        vlon[:] = lons
        vsis[:] = np.full((1, len(lats), len(lons)), 360, dtype=np.int16)
        vsis.scale_factor = 1.0
        vsis.add_offset = 0.0
        vsis._FillValue = -1
    nc_bytes = ea_nc_p.read_bytes()
    dt_noon = datetime(2026, 11, 15, 11, 0, tzinfo=timezone.utc)
    vals, _gm = dwd.decode_ea_v4_nc_bytes(nc_bytes, stations=("EDDM",), scan_utc=dt_noon)
    assert vals["EDDM"] == pytest.approx(360.0)

    # 2) LSA-SAF IODC synthetic NetCDF4/HDF5 around OPKC (24.907, 67.161)
    lats_i = np.arange(23.0, 27.01, 0.05, dtype=np.float32)
    lons_i = np.arange(65.0, 69.51, 0.05, dtype=np.float32)
    h5_buf = io.BytesIO()
    with h5py.File(h5_buf, "w") as hf:
        hf.create_dataset("lat", data=lats_i)
        hf.create_dataset("lon", data=lons_i)
        ds = hf.create_dataset("DSSF_TOT", data=np.full((1, len(lats_i), len(lons_i)), 5500, dtype=np.int16))
        ds.attrs["scale_factor"] = 0.1
        ds.attrs["add_offset"] = 0.0
        ds.attrs["_FillValue"] = -1
    dt_pk = datetime(2026, 11, 15, 7, 0, tzinfo=timezone.utc)
    vals_i, _gmi = lsa.decode_mdssftd_nc4_bytes(h5_buf.getvalue(), stations=("OPKC",), scan_utc=dt_pk)
    assert vals_i["OPKC"] == pytest.approx(550.0)

    con = sqlite3.connect(str(db_p))
    try:
        rows = con.execute("SELECT station_id, source_id, valid_mask_u16, length(kt_ring_blob) FROM sat_kt_ring_frames ORDER BY station_id").fetchall()
        assert len(rows) == 2
        assert rows[0][0] == "EDDM" and rows[0][2] == 65535 and rows[0][3] == 34
        assert rows[1][0] == "OPKC" and rows[1][2] == 65535 and rows[1][3] == 34
    finally:
        con.close()

    # Verify fail-soft: even if store raises, scalar decode succeeds with identical SWR!
    monkeypatch.setattr(kts, "record_kt_ring_batch_safe", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    vals_fs, _ = dwd.decode_ea_v4_nc_bytes(nc_bytes, stations=("EDDM",), scan_utc=dt_noon)
    vals_i_fs, _ = lsa.decode_mdssftd_nc4_bytes(h5_buf.getvalue(), stations=("OPKC",), scan_utc=dt_pk)
    assert vals_fs["EDDM"] == pytest.approx(360.0)
    assert vals_i_fs["OPKC"] == pytest.approx(550.0)


def test_latency_under_2ms_per_station() -> None:
    lat0, lon0 = 48.354, 11.786
    dt_noon = datetime(2026, 11, 15, 11, 0, tzinfo=timezone.utc)
    lats, lons, lat2d, _ = _synthetic_grid(lat0, lon0, step=0.025, half_deg=1.5)
    swr_2d = np.full(lat2d.shape, 350.0, dtype=np.float32)
    ktr.extract_kt_ring_regular_latlon(swr_2d, lats, lons, station_lat=lat0, station_lon=lon0, dt_utc=dt_noon)
    t0 = time.perf_counter()
    for _ in range(50):
        ext = ktr.extract_kt_ring_regular_latlon(swr_2d, lats, lons, station_lat=lat0, station_lon=lon0, dt_utc=dt_noon)
        ktr.project_upwind_kt_gradient(ext["kt_0"], ext["kt_ring_f64"], 250.0, 6.0, valid_mask=ext["valid_mask"])
    assert 1000.0 * (time.perf_counter() - t0) / 50.0 < 2.0
