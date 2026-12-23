"""Regression tests for Grid Fix 1+2+3:
1. _SAMPLING_CACHE isolation across models sharing md5GridSection (IFS_HRES vs AIFS).
2. Dual-threshold coastal mixed-cell stay rule (stay >= 0.30, relocate < 0.30 -> >= 0.50)
   on both regular grids (nearest_land_points) and unstructured grids (place_on_cells).
3. Unified ensemble land-mask resolver (ensemble_land_mask.resolve_ensemble_points)
   and ICON-EPS FR_LAND grid placement upgrade.
"""

from __future__ import annotations

import json
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import dwd_icon_eps_archive as icon_eps  # noqa: E402
from bayes_basket_target import ensemble_land_mask as elm  # noqa: E402
from bayes_basket_target import native_deterministic_point_archive as native  # noqa: E402
from bayes_basket_target import noaa_conus_archive as conus  # noqa: E402

NX, NY = 5, 5
STEP = 0.02


class _FakeEccodes:
    def codes_handle_new_from_message(self, _ctx, buf, _n):
        return bytes(buf)

    def codes_handle_delete(self, _h):
        return 0


def _install_multi_mask_grid(monkeypatch, masks_by_msg: dict[bytes, np.ndarray], *, identity: str = "same-0p25-md5"):
    lats = np.repeat(33.90 + STEP * np.arange(NY), NX)
    lons = np.tile(-118.42 + STEP * np.arange(NX), NY) % 360.0
    longs = {b"Nx": NX, b"alternativeRowScanning": 0, b"bitmapPresent": 0}

    def _array(_lib, handle, key):
        if key == b"latitudes":
            return lats
        if key == b"longitudes":
            return lons
        if key == b"values":
            return masks_by_msg[handle]
        raise KeyError(key)

    monkeypatch.setattr(conus, "_eccodes", lambda: _FakeEccodes())
    monkeypatch.setattr(conus.GridPointReader, "_long", staticmethod(lambda _l, _h, k: longs[k]))
    monkeypatch.setattr(conus.GridPointReader, "_array", staticmethod(_array))
    monkeypatch.setattr(conus.GridPointReader, "_grid_identity", staticmethod(lambda _l, _h: identity))
    monkeypatch.setattr(conus, "_SAMPLING_CACHE", {})
    return lats, lons


def test_sampling_cache_isolates_distinct_land_masks_sharing_md5_grid_section(monkeypatch):
    """IFS_HRES and AIFS share md5GridSection on 0.25 deg; neither may poison the other."""
    center = 2 * NX + 2
    east = 2 * NX + 3
    mask_a = np.ones(NX * NY, dtype=float)
    mask_a[center] = 0.10  # water in model A -> must relocate to east
    mask_b = np.ones(NX * NY, dtype=float)
    mask_b[center] = 0.90  # land in model B -> must stay

    msg_a, msg_b = b"GRIB_MASK_MODEL_A_7777", b"GRIB_MASK_MODEL_B_7777"
    lats, lons = _install_multi_mask_grid(monkeypatch, {msg_a: mask_a, msg_b: mask_b})
    pt = (float(lats[center]) + 0.001, float(lons[center]) - 360.0 + 0.002)

    [res_a] = conus.nearest_land_points(msg_a, [pt])
    [res_b] = conus.nearest_land_points(msg_b, [pt])
    assert res_a["moved"] is True
    assert res_a["latitude"] == pytest.approx(float(lats[east]))
    assert res_b["moved"] is False
    assert (res_b["latitude"], res_b["longitude"]) == pt


def test_dual_threshold_keeps_coastal_mixed_cell_and_moves_pure_water_to_0p50(monkeypatch):
    """Regular grid: lsm=0.44 stays; lsm=0.09 moves to >=0.50 (skipping 0.35 neighbor)."""
    center = 2 * NX + 2
    east = 2 * NX + 3
    west = 2 * NX + 1
    mask = np.full(NX * NY, 0.0, dtype=float)
    mask[center] = 0.44  # KLAX-like coastal mixed cell
    mask[east] = 1.00
    msg_coastal = b"GRIB_COASTAL_044_7777"

    mask_sea = np.full(NX * NY, 0.0, dtype=float)
    mask_sea[center] = 0.09  # WSSS-like pure sea cell
    mask_sea[east] = 0.35    # below 0.50 move target -> skipped
    mask_sea[west] = 0.70    # >= 0.50 move target -> selected
    msg_sea = b"GRIB_SEA_009_7777"

    lats, lons = _install_multi_mask_grid(monkeypatch, {msg_coastal: mask, msg_sea: mask_sea})
    pt = (float(lats[center]), float(lons[center]) - 360.0 + 0.001)  # slightly east of center

    [res_coast] = conus.nearest_land_points(msg_coastal, [pt])
    assert res_coast["moved"] is False
    assert (res_coast["latitude"], res_coast["longitude"]) == pt

    [res_sea] = conus.nearest_land_points(msg_sea, [pt])
    assert res_sea["moved"] is True
    assert res_sea["longitude"] == pytest.approx(float(lons[west]) - 360.0)


def test_place_on_cells_unstructured_dual_threshold():
    """ICON unstructured grid: FR_LAND=0.36 stays, FR_LAND=0.15 relocates to >=0.50."""
    lats = np.array([37.62, 37.62, 37.62, 37.68])
    lons = np.array([-122.37, -122.35, -122.40, -122.37])
    land = np.array([0.36, 0.15, 0.38, 0.85])
    placed = native.place_on_cells(
        {"COAST_MIX": (37.62, -122.37), "PURE_SEA": (37.62, -122.35)},
        latitudes=lats,
        longitudes=lons,
        land=land,
    )
    assert placed["COAST_MIX"]["moved"] is False
    assert placed["COAST_MIX"]["index"] == 0
    assert placed["COAST_MIX"]["stay_land_min"] == pytest.approx(conus.STAY_LAND_FRACTION_MIN)
    # PURE_SEA nearest is idx 1 (0.15 < 0.30); idx 0 (0.36) and idx 2 (0.38) are < 0.50;
    # must relocate to idx 3 (0.85 >= 0.50).
    assert placed["PURE_SEA"]["moved"] is True
    assert placed["PURE_SEA"]["index"] == 3


def test_icon_eps_grid_index_uses_fr_land_and_upgrades_legacy_cache(tmp_path, monkeypatch):
    """ICON-EPS _grid_index upgrades legacy raw-nearest station_points.json using FR_LAND."""
    n_pts = 4
    lats = [31.15, 31.15, 31.20, 31.25]
    lons = [121.80, 121.85, 121.80, 121.80]
    fr_land = [0.15, 1.00, 0.40, 0.90]
    grid_uuid = "a" * 32
    folder = tmp_path / grid_uuid / str(n_pts)
    folder.mkdir(parents=True)
    (folder / "clat.f64").write_bytes(struct.pack(f">{n_pts}d", *lats))
    (folder / "clon.f64").write_bytes(struct.pack(f">{n_pts}d", *lons))
    (folder / "fr_land.f64").write_bytes(struct.pack(f">{n_pts}d", *fr_land))
    # Legacy cache without stay_land_min pointing ZSPD to water cell 0
    (folder / "station_points.json").write_text(
        json.dumps({"point_count": n_pts, "stations": {"ZSPD": 0}}), encoding="utf-8"
    )

    monkeypatch.setattr(icon_eps, "GRID_POINT_COUNTS", frozenset({n_pts}))
    monkeypatch.setattr(
        icon_eps,
        "station_coordinates",
        lambda st: {"latitude": 31.146, "longitude": 121.800},
    )
    out = icon_eps._grid_index(
        client=None,
        library=None,
        run_init=datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc),
        grid_uuid=grid_uuid,
        station_ids=["ZSPD"],
        cache_dir=tmp_path,
        point_count=n_pts,
    )
    # Cell 0 has FR_LAND=0.15 < 0.30; must relocate to nearest >= 0.50 cell (idx 1, FR_LAND=1.00).
    assert out["ZSPD"] == 1
    saved = json.loads((folder / "station_points.json").read_text(encoding="utf-8"))
    assert saved["stay_land_min"] == pytest.approx(conus.STAY_LAND_FRACTION_MIN)
    assert saved["stations"]["ZSPD"] == 1


@pytest.mark.skipif(
    not (elm.LAND_MASK_DIR / "gefs_0p50.grib2").is_file(),
    reason="local cached ensemble land masks not present",
)
def test_cached_ensemble_land_masks_resolve_key_coastal_stations_without_network():
    pts = [
        ("KLAX", 33.93817, -118.38660),
        ("RJTT", 35.55300, 139.78100),
        ("WSSS", 1.36800, 103.98200),
        ("ZSPD", 31.14600, 121.80000),
        ("RKPK", 35.17900, 128.93800),
        ("CYYZ", 43.67900, -79.62900),
    ]
    # IFS 0.25: KLAX (0.44) & RJTT (0.41) stay; WSSS (0.09) moves to (1.50, 104.00)
    ifs_res = dict((st, (lat, lon)) for st, lat, lon in elm.resolve_ensemble_points("ifs_0p25", pts))
    assert ifs_res["KLAX"] == (33.93817, -118.38660)
    assert ifs_res["RJTT"] == (35.55300, 139.78100)
    assert ifs_res["WSSS"] == pytest.approx((1.5, 104.0))

    # GEFS 0.50: ZSPD, RKPK, CYYZ all relocate out of water onto land
    gefs_res = dict((st, (lat, lon)) for st, lat, lon in elm.resolve_ensemble_points("gefs_0p50", pts))
    assert gefs_res["ZSPD"] == pytest.approx((31.0, 121.5))
    assert gefs_res["RKPK"] == pytest.approx((35.5, 129.0))
    assert gefs_res["CYYZ"] == pytest.approx((43.5, -80.0))


def test_ukmo_land_cells_relocates_fixed_sst_ocean_and_preserves_lowland_and_snow(tmp_path):
    """Objective UKMO 10 km diurnal+orography detector:
      - Fixed-SST sea cell (orog=0, diurnal=0.0 K) relocates to nearest real-diurnal land cell (>=1.0 K),
        skipping smoothed-orography halo sea cells (orog=49 m, diurnal=0.125 K).
      - Lowland plains (orog=0 m, diurnal=11.75 K, e.g. ZGGG) stay in place.
      - Winter snow-isothermal upland (orog=188 m, diurnal=0.25 K, T<=274 K, e.g. UUWW) stays in place.
    """
    from datetime import datetime, timezone
    from bayes_basket_target import native_deterministic_point_archive as native

    stations = {
        "OCEAN_ST": (41.262, 28.740),
        "LOWLAND_ST": (23.392, 113.307),
        "SNOW_ST": (55.596, 37.268),
    }

    def fake_reader(url: str, pts, field_name: str):
        out = {}
        if field_name == "surface_altitude":
            for k, (lat, lon) in pts.items():
                if k == "OCEAN_ST":
                    out[k] = 0.0
                elif k == "LOWLAND_ST":
                    out[k] = 0.0
                elif k == "SNOW_ST":
                    out[k] = 188.0
                elif k.startswith("OCEAN_ST|-1|"):
                    # 1 step south: smoothed coastal sea halo (orog=49 m but still SST!)
                    out[k] = 49.0
                elif k == "OCEAN_ST|-2|+0":
                    # 2 steps south: real land cell!
                    out[k] = 87.0
                else:
                    out[k] = 0.0
        else:
            # 4 steps PT0000H, PT0006H, PT0012H, PT0018H
            step_h = 0
            for h in (0, 6, 12, 18):
                if f"PT{h:04d}H00M" in url:
                    step_h = h
                    break
            for k in pts:
                if k == "OCEAN_ST":
                    out[k] = 283.25  # fixed SST: diurnal = 0.0 K
                elif k == "LOWLAND_ST":
                    out[k] = 278.0 + (11.75 if step_h == 6 else 0.0)
                elif k == "SNOW_ST":
                    out[k] = 273.25 + (0.25 if step_h == 12 else 0.0)
                elif k == "OCEAN_ST|-2|+0":
                    out[k] = 280.0 + (5.75 if step_h == 12 else 0.0)
                else:
                    out[k] = 283.25 + (0.125 if step_h == 12 else 0.0)  # sea halo
        return out

    res = native.ukmo_land_cells(
        stations,
        run_init=datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc),
        cache_dir=tmp_path,
        step_reader=fake_reader,
    )
    assert res["OCEAN_ST"]["moved"] is True
    assert res["OCEAN_ST"]["orog_m"] == 87.0
    assert res["OCEAN_ST"]["diurnal_range_k"] == pytest.approx(5.75)
    assert res["LOWLAND_ST"]["moved"] is False
    assert res["SNOW_ST"]["moved"] is False

    # Second call must hit disk cache with zero step_reader calls!
    def fail_reader(*_args, **_kwargs):
        raise AssertionError("should have served from ukmo_10km_cells.json cache")

    res2 = native.ukmo_land_cells(stations, cache_dir=tmp_path, step_reader=fail_reader)
    assert res2 == res


@pytest.mark.skipif(
    not (elm.LAND_MASK_DIR / "gdps_0p15.grib2").is_file()
    or not (elm.LAND_MASK_DIR / "ukmo_10km_cells.json").is_file(),
    reason="local cached GDPS/UKMO native land masks not present",
)
def test_cached_gdps_and_ukmo_native_masks_fix_nzwn_ltfm_and_preserve_coastal_airports():
    from datetime import datetime, timezone
    from bayes_basket_target import listing_forecast_f_terrain as terrain, native_deterministic_point_archive as native

    assert native.SPECS["GDPS"].mask == "gdps_land"
    assert native.SPECS["UKMO_GLOBAL"].mask == "ukmo_10km_land"
    assert terrain.LAPSE_RATE_C_PER_M == pytest.approx(0.0085)

    # GDPS native 0.15 deg mask: NZWN (lwp=0.15) relocates onto land; RJTT/ZGSZ/WSSS stay in place
    gdps_mask = native.mask_message("GDPS", datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc))
    assert gdps_mask is not None
    gdps_pts = [
        ("NZWN", -41.331, 174.806),
        ("RJTT", 35.553, 139.781),
        ("ZGSZ", 22.639, 113.803),
        ("WSSS", 1.368, 103.982),
    ]
    placed = dict(zip([p[0] for p in gdps_pts], conus.nearest_land_points(gdps_mask, [(lat, lon) for _, lat, lon in gdps_pts])))
    assert placed["NZWN"]["moved"] is True
    assert placed["RJTT"]["moved"] is False
    assert placed["ZGSZ"]["moved"] is False
    assert placed["WSSS"]["moved"] is False

    # UKMO 10 km cached cells: LTFM/WSSS/ZSPD/RKSI relocated to real diurnal land (>=1.0 K); RJTT/ZGSZ stay
    ukmo = native.ukmo_land_cells({
        "LTFM": (41.262, 28.74),
        "RJTT": (35.553, 139.781),
        "ZGSZ": (22.639, 113.803),
        "WSSS": (1.368, 103.982),
    })
    assert ukmo["LTFM"]["moved"] is True and ukmo["LTFM"]["diurnal_range_k"] >= 1.0
    assert ukmo["WSSS"]["moved"] is True and ukmo["WSSS"]["diurnal_range_k"] >= 1.0
    assert ukmo["RJTT"]["moved"] is False
    assert ukmo["ZGSZ"]["moved"] is False

    # Runtime terrain table carries updated 0.0085 lapse rate and non-zero LTFM UKMO land elevation
    tbl = terrain.read()
    assert tbl is not None
    assert tbl["lapse_rate_c_per_m"] == pytest.approx(0.0085)
    assert tbl["systems"]["UKMO_GLOBAL_10KM_NATIVE_POINT"]["LTFM"]["height_m"] > 40.0
    assert tbl["systems"]["ECCC_GDPS_15KM_NATIVE_POINT"]["NZWN"]["height_m"] > 100.0


def test_gefs_multistation_capture_resolves_land_masks_without_name_error(monkeypatch):
    """Regression: capture_gefs_station_days must resolve per-station land masks via scopes (no stray station_id)."""
    from bayes_basket_target import noaa_gefs_archive as gefs

    resolved_calls: list[list[tuple[str, float, float]]] = []
    decoded_points: list[list[tuple[str, float, float]]] = []

    def fake_resolve(grid_id, points, *, run_init=None, cache_dir=None):
        assert grid_id == "gefs_0p50"
        pts = list(points)
        resolved_calls.append(pts)
        return [(st, lat + 0.5, lon - 0.5) for st, lat, lon in pts]

    def fake_download(**kwargs):
        return (
            b"FAKE_GRIB",
            {
                "member_id": kwargs["member_id"],
                "forecast_hour": kwargs["forecast_hour"],
                "object_key": "fake",
                "grib_url": "https://example.invalid/fake",
                "byte_start": 0,
                "byte_end": 8,
                "content_sha256": "0" * 64,
                "http_status": 206,
                "response_bytes": 9,
                "last_modified": "Tue, 22 Dec 2026 20:00:00 GMT",
            },
            9,
        )

    def fake_decode(message, points):
        pts = list(points)
        decoded_points.append(pts)
        return {st: 12.0 + 0.1 * idx for idx, (st, _lat, _lon) in enumerate(pts)}

    monkeypatch.setattr(elm, "resolve_ensemble_points", fake_resolve)
    monkeypatch.setattr(gefs, "_gefs_raw_store", lambda: None)
    monkeypatch.setattr(gefs, "_retained_fields", lambda: {})
    monkeypatch.setattr(gefs, "_download_gefs_field", fake_download)
    monkeypatch.setattr(gefs, "decode_nearest_temperatures_c", fake_decode)
    monkeypatch.setattr(gefs, "record_member_trajectories", lambda **kwargs: None)

    def _reg_rows(st: str) -> list[dict[str, object]]:
        return [
            {
                "station_id": st,
                "event_date": "2026-12-24",
                "settlement_unit": "C",
                "outcome": "10°C or below",
                "registry_json": json.dumps({"outcome": "10°C or below", "lower": None, "upper": 10}),
            },
            {
                "station_id": st,
                "event_date": "2026-12-24",
                "settlement_unit": "C",
                "outcome": "11°C",
                "registry_json": json.dumps({"outcome": "11°C", "lower": 11, "upper": 11}),
            },
            {
                "station_id": st,
                "event_date": "2026-12-24",
                "settlement_unit": "C",
                "outcome": "12°C or higher",
                "registry_json": json.dumps({"outcome": "12°C or higher", "lower": 12, "upper": None}),
            },
        ]

    result = gefs.capture_gefs_station_days(
        event_date="2026-12-24",
        station_scopes=[
            {
                "station_id": "ZSPD",
                "settlement_timezone": "Asia/Shanghai",
                "latitude": 31.146,
                "longitude": 121.800,
                "registry_rows": _reg_rows("ZSPD"),
            },
            {
                "station_id": "RKPK",
                "settlement_timezone": "Asia/Seoul",
                "latitude": 35.179,
                "longitude": 128.938,
                "registry_rows": _reg_rows("RKPK"),
            },
        ],
        archive_query_at_utc="2026-12-23T01:00:00Z",
        lead_days=2,
        run_cycle_hour=18,
    )
    assert result["station_ids"] == ["RKPK", "ZSPD"] or set(result["station_ids"]) == {"ZSPD", "RKPK"}
    assert len(resolved_calls) == 1
    assert decoded_points
    # Verify decoded points used relocated coordinates (+0.5, -0.5)
    sample_map = {st: (lat, lon) for st, lat, lon in decoded_points[0]}
    if "ZSPD" in sample_map:
        assert sample_map["ZSPD"] == pytest.approx((31.646, 121.300))
    if "RKPK" in sample_map:
        assert sample_map["RKPK"] == pytest.approx((35.679, 128.438))
