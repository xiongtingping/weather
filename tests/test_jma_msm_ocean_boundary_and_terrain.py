"""Regression tests for the 2026-12-22 JMA_MSM 5km ocean/boundary & terrain fix.

Covers:
1. Signed regular lat-lon indexing in ``jma_msm_archive`` (no ``abs()`` western-boundary mirroring).
2. Explicit ``MIN_BOUNDARY_CELLS = 10`` lateral-boundary sponge guard rejecting ``ZSQD`` (col=1).
3. Charter-200-style retirement of broken ``JMA_MSM_POINT`` v1 cells (``ZSPD``, ``RKSI``, ``ZSQD``)
   across capture planning, ``runs_for``, ``lookup_complete_regional_point_tmax``, ``p0_ngr``,
   ``fit_p0_ngr`` records cache, and ``mos_native_shape``, while keeping ``RJTT``, ``RKPK``, ``RCSS`` active.
4. Hypsometric ``PRMSL/PRES`` elevation derivation for ``JMA_MSM_POINT`` in
   ``listing_forecast_f_terrain`` and ``data/runtime/listing_forecast_f_terrain_v1.json``.
"""

from __future__ import annotations

import json
import math
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import jma_msm_archive as msm  # noqa: E402
from bayes_basket_target import listing_forecast_f_terrain as terrain  # noqa: E402
from bayes_basket_target import mos_native_shape as shape  # noqa: E402
from bayes_basket_target import p0_ngr as NGR  # noqa: E402
from bayes_basket_target import regional_point_lane as lane  # noqa: E402
from bayes_basket_target.contracts import ContractError  # noqa: E402

# Verified JMA_MSM Section 3 grid geometry (481 x 505, N->S, W->E).
MSM_GEOM = {
    "ni": 481,
    "nj": 505,
    "first_lat": 47.6,
    "first_lon": 120.0,
    "di": 0.0625,
    "dj": 0.05,
    "j_scans_positively": 0,
    "i_scans_negatively": 0,
}


def test_grid_cell_index_uses_signed_bounds_and_never_mirrors_west_of_120e() -> None:
    """Points outside [22.4, 47.6]N x [120.0, 150.0]E fail closed instead of mirroring."""

    # West of 120.0E (previously abs(lon - 120.0) silently mirrored these east into the grid!)
    for lat, lon in (
        (36.362, 119.5),    # 0.5 deg west of boundary (ZBAA-side)
        (40.082, 116.603),  # ZBAA
        (31.146, 119.90),   # just west of 120E
        (48.0, 130.0),      # north of 47.6N
        (22.0, 130.0),      # south of 22.4N
        (35.0, 150.5),      # east of 150.0E
    ):
        with pytest.raises(ContractError, match="jma_msm_archive_station_outside_grid"):
            msm._grid_cell_index(lat, lon, **MSM_GEOM)


def test_min_boundary_cells_rejects_zsqd_and_all_four_edges() -> None:
    """MIN_BOUNDARY_CELLS=10 rejects ZSQD (col=1) and all 4 sponge edges while keeping interior cells."""

    assert msm.MIN_BOUNDARY_CELLS == 10

    # ZSQD (36.362N, 120.087E) -> row=225, col=1 (5.6 km from 120.0E western boundary)
    with pytest.raises(ContractError, match="jma_msm_archive_station_in_boundary_zone"):
        msm._grid_cell_index(36.362, 120.087, **MSM_GEOM)

    # Exact edge-of-sponge cells on all 4 sides must fail:
    # row=9 (north), row=495 (south), col=9 (west), col=471 (east)
    edge_points = (
        (47.6 - 9 * 0.05, 130.0),
        (47.6 - 495 * 0.05, 130.0),
        (35.0, 120.0 + 9 * 0.0625),
        (35.0, 120.0 + 471 * 0.0625),
    )
    for lat, lon in edge_points:
        with pytest.raises(ContractError, match="jma_msm_archive_station_in_boundary_zone"):
            msm._grid_cell_index(lat, lon, **MSM_GEOM)

    # First valid interior corners succeed
    r_nw, c_nw, _ = msm._grid_cell_index(47.6 - 10 * 0.05, 120.0 + 10 * 0.0625, **MSM_GEOM)
    assert (r_nw, c_nw) == (10, 10)
    r_se, c_se, _ = msm._grid_cell_index(47.6 - 494 * 0.05, 120.0 + 470 * 0.0625, **MSM_GEOM)
    assert (r_se, c_se) == (494, 470)

    # Verified healthy stations map to their exact grid cells
    assert msm._grid_cell_index(25.0697, 121.5525, **MSM_GEOM)[:2] == (451, 25)  # RCSS
    assert msm._grid_cell_index(35.553, 139.781, **MSM_GEOM)[:2] == (241, 316)   # RJTT
    assert msm._grid_cell_index(35.179, 128.938, **MSM_GEOM)[:2] == (248, 143)   # RKPK


def test_decode_cell_enforces_signed_and_boundary_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    """_decode_cell routes through _grid_cell_index and blocks both mirrored and sponge-zone coords."""

    geom = {**MSM_GEOM, "size": 481 * 505}
    fake_grid = [295.15] * geom["size"]
    monkeypatch.setattr(msm, "_decode_grid_message", lambda head, shared, group: (fake_grid, geom))

    val, label = msm._decode_cell(b"", {}, b"", 35.553, 139.781)
    assert val == pytest.approx(22.0, abs=1e-6)
    assert label.startswith("[241,316] 47.600N/120.000E")

    with pytest.raises(ContractError, match="jma_msm_archive_station_outside_grid"):
        msm._decode_cell(b"", {}, b"", 36.362, 119.5)

    with pytest.raises(ContractError, match="jma_msm_archive_station_in_boundary_zone"):
        msm._decode_cell(b"", {}, b"", 36.362, 120.087)


def _seed_msm_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    lane.ensure_schema(conn)
    base_curve = json.dumps({
        f"2026-12-19T{h:02d}:00:00Z": 14.0 + (h % 5) for h in range(15, 24)
    } | {
        f"2026-12-20T{h:02d}:00:00Z": 15.0 + (h % 6) for h in range(0, 15)
    })
    for idx, (st, ver, tmax) in enumerate((
        ("RJTT", "jma_msm_surface_nearest_cell_v1", 18.0),
        ("RKPK", "jma_msm_surface_nearest_cell_v1", 16.0),
        ("RCSS", "jma_msm_surface_nearest_cell_v1", 21.0),
        ("ZSPD", "jma_msm_surface_nearest_cell_v1", 14.0),
        ("RKSI", "jma_msm_surface_nearest_cell_v1", 12.0),
        ("ZSQD", "jma_msm_surface_nearest_cell_v1", 10.0),
        # Future v2 land-cell row for ZSPD must remain readable once deployed
        ("ZSPD", "jma_msm_surface_nearest_land_cell_v2", 19.5),
    )):
        run_init = "2026-12-19T12:00:00Z" if ver.endswith("_v1") else "2026-12-19T15:00:00Z"
        sha = f"{idx:064x}"
        conn.execute(
            f"INSERT INTO {lane.TABLE}("
            "regional_point_run_id, ensemble_system_id, station_id, target_local_date,"
            " settlement_timezone, run_init_utc, run_cycle_hour, lead_hours_to_local_day_start,"
            " forecast_tmax_c, remaining_peak_complete, hours_wanted, hours_covered,"
            " hourly_c_json, transport_provider_id, extraction_version, archive_query_at_utc,"
            " knowable_at_utc, source_url, schema_version, content_sha256"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"id-{idx}", "JMA_MSM_POINT", st, "2026-12-20", "Asia/Tokyo",
                run_init, 12, 4.0, tmax, 1, 16, 16, base_curve,
                "RISH_KYOTO_JMA_ARCHIVE", ver, "2026-12-19T18:00:00Z",
                "2026-12-19T18:00:00Z", "http://example.invalid/msm.bin",
                lane.SCHEMA_VERSION, sha,
            ),
        )
    conn.commit()
    return conn


def test_zspd_rksi_zsqd_v1_retired_across_capture_and_readers(tmp_path: Path) -> None:
    """All readers and planners skip ZSPD/RKSI/ZSQD v1 while keeping RJTT/RKPK/RCSS active."""

    conn = _seed_msm_db()
    as_of = "2026-12-20T00:00:00Z"

    # 1. runs_for skips v1 for ZSPD/RKSI/ZSQD, preserves v2 for ZSPD and v1 for RJTT/RKPK/RCSS
    for st in ("RJTT", "RKPK", "RCSS"):
        rows = lane.runs_for(conn, station_id=st, event_date="2026-12-20", as_of_utc=as_of)
        assert len(rows) == 1
    assert lane.runs_for(conn, station_id="RKSI", event_date="2026-12-20", as_of_utc=as_of) == []
    assert lane.runs_for(conn, station_id="ZSQD", event_date="2026-12-20", as_of_utc=as_of) == []
    zspd_rows = lane.runs_for(conn, station_id="ZSPD", event_date="2026-12-20", as_of_utc=as_of)
    assert [r["forecast_tmax_c"] for r in zspd_rows] == [19.5]

    # 2. lookup_complete_regional_point_tmax skips retired v1 rows
    assert lane.lookup_complete_regional_point_tmax(
        conn, system_id="JMA_MSM_POINT", station_id="ZSPD",
        target_local_date="2026-12-20", run_init_utc="2026-12-19T12:00:00Z",
    ) is None
    assert lane.lookup_complete_regional_point_tmax(
        conn, system_id="JMA_MSM_POINT", station_id="RJTT",
        target_local_date="2026-12-20", run_init_utc="2026-12-19T12:00:00Z",
    ) is not None

    # 3. plan_p1 skips ZSPD/RKSI/ZSQD under active v1 extraction version, keeps RJTT/RKPK/RCSS
    now = datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc)
    planned = lane.plan_p1(conn, product="MSM", now=now, stations=msm.CAPTURE_STATIONS, max_runs=4)
    planned_stations = {t["station_id"] for item in planned for t in item["targets"]}
    assert planned_stations == {"RCSS", "RJTT", "RKPK"}

    # 4. p0_ngr.apply_terrain drops retired MSM v1 for ZSPD/RKSI/ZSQD, keeps RJTT/RKPK/RCSS
    fake_terrain = {
        "schema": terrain.SCHEMA,
        "systems": {"JMA_MSM_POINT": {"RCSS": {"offset_c": 0.445}, "RJTT": {"offset_c": 0.013}}},
    }
    for bad_st in ("ZSPD", "RKSI", "ZSQD"):
        out = NGR.apply_terrain({"MSM": 15.0, "IFS_HRES": 18.0}, station_id=bad_st, terrain_table=fake_terrain)
        assert "MSM" not in out and out["IFS_HRES"] == 18.0
    out_rcss = NGR.apply_terrain({"MSM": 20.0, "IFS_HRES": 21.0}, station_id="RCSS", terrain_table=fake_terrain)
    assert out_rcss["MSM"] == pytest.approx(20.445)

    # 5. fit_p0_ngr._load_records_cache strips stale cached MSM for ZSPD/RKSI/ZSQD only
    sys.path.insert(0, str(ROOT / "scripts"))
    import fit_p0_ngr as fit_ngr  # noqa: PLC0415

    cache_path = tmp_path / "rec_cache.json"
    cache_path.write_text(json.dumps({
        "schema": "p0_ngr_records_cache_v1",
        "station_days": {
            "ZSPD|2026-12-15": {"y_c": 20.0, "records": [{"det": {"MSM": 14.0, "IFS_HRES": 19.5}, "det_ages": {"MSM": 5.0, "IFS_HRES": 6.0}}]},
            "RJTT|2026-12-15": {"y_c": 15.0, "records": [{"det": {"MSM": 14.8, "IFS_HRES": 15.1}, "det_ages": {"MSM": 5.0, "IFS_HRES": 6.0}}]},
        },
    }), encoding="utf-8")
    loaded = fit_ngr._load_records_cache(cache_path, min_keep_day="2026-12-01")
    assert "MSM" not in loaded["ZSPD|2026-12-15"]["records"][0]["det"]
    assert "MSM" not in loaded["ZSPD|2026-12-15"]["records"][0]["det_ages"]
    assert loaded["ZSPD|2026-12-15"]["records"][0]["det"]["IFS_HRES"] == 19.5
    assert loaded["RJTT|2026-12-15"]["records"][0]["det"]["MSM"] == 14.8

    # 6. mos_native_shape.extract_native_shape_from_conn filters retired v1 rows
    with pytest.raises(ContractError, match="MOS_NATIVE_SHAPE_UNAVAILABLE"):
        shape.extract_native_shape_from_conn(
            conn, station_id="RKSI", event_date="2026-12-20",
            settlement_timezone="Asia/Seoul", as_of_utc="2026-12-20T00:00:00Z",
            computed_at_utc="2026-12-20T00:00:00Z",
        )
    res_rjtt = shape.extract_native_shape_from_conn(
        conn, station_id="RJTT", event_date="2026-12-20",
        settlement_timezone="Asia/Tokyo", as_of_utc="2026-12-20T00:00:00Z",
        computed_at_utc="2026-12-20T00:00:00Z",
    )
    assert "MSM" in res_rjtt["systems_used"]


def test_msm_terrain_hypsometry_and_runtime_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """listing_forecast_f_terrain supports MSM hypsometry and runtime JSON has RCSS/RJTT/RKPK."""

    assert "MSM" in terrain.PRODUCTS

    # Verify model_heights("MSM", ...) filters out retired ZSPD/RKSI/ZSQD and forwards active points
    seen_points: dict[str, tuple[float, float]] = {}

    def _fake_hypso(*, run_init: datetime, points: dict[str, tuple[float, float]]):
        seen_points.update(points)
        return {
            st: {"cell_lat": lat, "cell_lon": lon, "height_m": 50.0, "source": "fake#hypso"}
            for st, (lat, lon) in points.items()
        }

    monkeypatch.setattr(msm, "fetch_hypsometric_elevations", _fake_hypso)
    all_pts = {s: (lat, lon) for s, lat, lon, _tz in msm.CAPTURE_STATIONS}
    heights = terrain.model_heights("MSM", datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc), all_pts)
    assert sorted(seen_points) == ["RCSS", "RJTT", "RKPK"]
    assert sorted(heights) == ["RCSS", "RJTT", "RKPK"]

    # Verify production runtime terrain JSON carries exact JMA_MSM_POINT entries
    tbl = terrain.read()
    assert tbl is not None
    msm_tbl = tbl["systems"].get("JMA_MSM_POINT")
    assert isinstance(msm_tbl, dict)
    assert sorted(msm_tbl.keys()) == ["RCSS", "RJTT", "RKPK"]
    for st in ("ZSPD", "RKSI", "ZSQD"):
        assert st not in msm_tbl
    lapse = float(tbl["lapse_rate_c_per_m"])
    for st, entry in msm_tbl.items():
        expected_offset = round(lapse * (float(entry["height_m"]) - float(entry["station_elevation_m"])), 3)
        assert entry["offset_c"] == pytest.approx(expected_offset, abs=1e-6)
    # RCSS (~60 m vs 8 m) and RKPK (~51 m vs 3 m) now receive positive L1 lapse corrections
    assert msm_tbl["RCSS"]["height_m"] > 45.0 and msm_tbl["RCSS"]["offset_c"] > 0.30
    assert msm_tbl["RKPK"]["height_m"] > 35.0 and msm_tbl["RKPK"]["offset_c"] > 0.25
    assert abs(msm_tbl["RJTT"]["offset_c"]) < 0.15
