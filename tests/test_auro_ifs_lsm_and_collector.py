"""Unit tests for Option B2: AURO_v100_IFS (NOAA_MLWP_AURO_IFS_025) collector,
native 0.25-deg terrain/lsm, and universal 0-DOF continuous L1_LSM_CONT_50_85 valve.

Covers:
1. Bit-exact HDF5 gzip + byte-shuffle float32 chunk decoding vs h5py reference + fill/range filter.
2. Truncated-file fail-closed guard (< 500 MB) in both ``fetch_mlwp_run_for_targets`` and ``run_published``.
3. S3 ``Last-Modified`` -> ``knowable_at_utc`` propagation in ``write_run`` (backfill within 24h,
   backfill >24h fallback to 11.0h, live max(query, last_modified)).
4. Continuous ``g(lsm) = clip((lsm - 0.50) / 0.35, 0, 1)^2`` valve in ``p0_ngr.det_lsm_weight``
   and ``apply_terrain`` (<=0.50 omitted, 0.50..0.85 attenuated via ``mae_eff = raw_m / sqrt(g)``,
   >=0.85 full weight).
5. Exact ``< 1e-12`` train-vs-serving parity between ``p0_ngr.det_features`` and
   ``fit_p0_ngr._loo_det_features`` with ``AURO_IFS`` across coastal and inland stations.
6. Runtime ``listing_forecast_f_terrain_v1.json`` integrity for ``NOAA_MLWP_AURO_IFS_025``
   (49/49 stations, valid ``land_fraction`` in [0, 1], exact lapse arithmetic).
"""

from __future__ import annotations

import io
import math
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import h5py
import httpx
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import listing_forecast_f_terrain as terrain  # noqa: E402
from bayes_basket_target import native_deterministic_point_archive as native  # noqa: E402
from bayes_basket_target import p0_ngr as NGR  # noqa: E402
from bayes_basket_target import regional_point_lane as lane  # noqa: E402


def _make_synthetic_mlwp_h5_bytes(arr_k: np.ndarray) -> bytes:
    """Create an in-memory HDF5 file matching AURO_v100_IFS t2 chunking (gzip + shuffle, float32)."""
    buf = io.BytesIO()
    with h5py.File(buf, "w") as h5:
        h5.create_dataset(
            "t2",
            data=arr_k.astype(np.float32),
            chunks=(1, arr_k.shape[1], arr_k.shape[2]),
            compression="gzip",
            compression_opts=4,
            shuffle=True,
        )
    return buf.getvalue()


def test_mlwp_decode_chunk_fast_bit_exact_vs_h5py() -> None:
    """_decode_mlwp_chunk_fast reproduces h5py gzip+shuffle float32 values bit-for-bit."""
    rng = np.random.default_rng(42)
    ref = (280.0 + rng.normal(0.0, 8.0, size=(3, 16, 32))).astype(np.float32)
    raw_h5 = _make_synthetic_mlwp_h5_bytes(ref)

    with h5py.File(io.BytesIO(raw_h5), "r") as h5:
        ds = h5["t2"]
        for k in range(3):
            info = ds.id.get_chunk_info_by_coord((k, 0, 0))
            chunk_bytes = raw_h5[info.byte_offset : info.byte_offset + info.size]
            decoded = native._decode_mlwp_chunk_fast(
                chunk_bytes,
                compressed=True,
                shuffled=True,
                shape=(16, 32),
            )
            np.testing.assert_array_equal(decoded, ref[k])


def test_mlwp_truncated_file_fails_closed_in_fetch_and_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Truncated < 500 MB S3 files return {} in fetch_mlwp_run_for_targets and False in run_published."""
    run_init = datetime(2026, 9, 19, 0, 0, tzinfo=timezone.utc)
    targets = [{
        "station_id": "ZUCK",
        "latitude": 29.719,
        "longitude": 106.642,
        "event_date": date(2026, 9, 20),
        "utc_offset_hours": 8,
        "settlement_timezone": "Asia/Shanghai",
    }]

    # 72 MB truncated file (observed in real S3 archive on 2026-09-19T00Z)
    res = native.fetch_mlwp_run_for_targets(
        product="AURO_IFS",
        run_init=run_init,
        targets=targets,
        header_fetcher=lambda _url: (b"truncated", 72_400_000, datetime(2026, 9, 19, 10, 0, tzinfo=timezone.utc)),
    )
    assert res == {}

    # run_published also refuses HEAD Content-Length < 500 MB
    class _FakeClient:
        def __init__(self, clen: int) -> None:
            self.clen = clen

        def head(self, url: str) -> httpx.Response:
            return httpx.Response(200, headers={"Content-Length": str(self.clen)}, request=httpx.Request("HEAD", url))

    monkeypatch.setattr(native, "_client_for", lambda _u: _FakeClient(72_400_000))
    assert native.run_published("AURO_IFS", run_init) is False

    monkeypatch.setattr(native, "_client_for", lambda _u: _FakeClient(2_750_000_000))
    assert native.run_published("AURO_IFS", run_init) is True


def test_mlwp_fetch_extracts_values_filters_fill_and_propagates_last_modified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end fetch_mlwp_run_for_targets decodes real HDF5 chunks and forwards S3 Last-Modified."""
    # Mini 10x16 grid covering 90N..87.75N, 0E..3.75E at 0.25 deg; steps 0..4 (f000..f024)
    arr = np.full((5, 10, 16), 295.15, dtype=np.float32)  # 22.0 C everywhere
    arr[2, 2, 4] = 300.15  # f012 at lat=89.5, lon=1.0 -> 27.0 C
    arr[3, 2, 4] = 301.65  # f018 at lat=89.5, lon=1.0 -> 28.5 C
    arr[4, 2, 4] = 999.0   # out-of-range fill value -> must be filtered out!
    raw_h5 = _make_synthetic_mlwp_h5_bytes(arr)
    lm_dt = datetime(2026, 12, 20, 10, 15, tzinfo=timezone.utc)

    # Lower min-file guard only for this tiny synthetic in-memory HDF5 test fixture
    monkeypatch.setattr(native, "MLWP_MIN_FILE_BYTES", 1024)
    monkeypatch.setattr(native, "MLWP_HEADER_BYTES", len(raw_h5))

    def _range_get(_url: str, headers=None, cap=None) -> bytes | None:  # noqa: ARG001
        rng = (headers or {}).get("Range", "")
        if rng.startswith("bytes="):
            lo_s, hi_s = rng[len("bytes="):].split("-")
            return raw_h5[int(lo_s) : int(hi_s) + 1]
        return raw_h5

    run_init = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
    targets = [{
        "station_id": "TEST",
        "latitude": 89.5,
        "longitude": 1.0,
        "event_date": date(2026, 12, 20),
        "utc_offset_hours": 0,
        "settlement_timezone": "UTC",
    }]
    out = native.fetch_mlwp_run_for_targets(
        product="AURO_IFS",
        run_init=run_init,
        targets=targets,
        header_fetcher=lambda _u: (raw_h5, len(raw_h5), lm_dt),
        range_fetcher=_range_get,
        land_resolver=lambda pts: {s: {"latitude": la, "longitude": lo, "moved": False} for s, (la, lo) in pts.items()},
    )
    entry = out[("TEST", "2026-12-20")]
    assert entry["hourly_c"] == {12: 27.0, 18: 28.5}  # f024 belongs to next day; fill filtered
    assert entry["knowable_at"] == lm_dt

    # Also verify default non-mocked ifs_0p25 land resolver works cleanly (no unpack/type error)
    out_default = native.fetch_mlwp_run_for_targets(
        product="AURO_IFS",
        run_init=run_init,
        targets=targets,
        header_fetcher=lambda _u: (raw_h5, len(raw_h5), lm_dt),
        range_fetcher=_range_get,
    )
    assert out_default[("TEST", "2026-12-20")]["hourly_c"] == {12: 27.0, 18: 28.5}


def test_write_run_knowable_at_override_backfill_and_live() -> None:
    """write_run uses exact S3 Last-Modified for backfill within 24h and falls back to 11.0h otherwise."""
    conn = sqlite3.connect(":memory:")
    lane.ensure_schema(conn)
    run_init = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
    query_now = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
    valid_lm = datetime(2026, 12, 20, 9, 45, tzinfo=timezone.utc)
    late_lm = datetime(2026, 12, 21, 1, 30, tzinfo=timezone.utc)  # >24h -> fallback 11.0h

    # 1. Backfill with valid S3 Last-Modified (< 24h)
    lane.write_run(
        conn, product="AURO_IFS", station_id="ZUCK", event_date=date(2026, 12, 21),
        settlement_timezone="Asia/Shanghai", run_init=run_init,
        hourly_c={12: 14.0, 18: 16.0, 24: 18.0, 30: 15.0}, hours_wanted=4,
        archive_query_at=query_now, source_url="https://example.invalid/auro.nc",
        backfill=True, knowable_at_override=valid_lm,
    )
    # 2. Backfill with >24h Last-Modified falls back to run_init + 11.0h
    lane.write_run(
        conn, product="AURO_IFS", station_id="ZUUU", event_date=date(2026, 12, 21),
        settlement_timezone="Asia/Shanghai", run_init=run_init,
        hourly_c={12: 12.0, 18: 14.0, 24: 16.0, 30: 13.0}, hours_wanted=4,
        archive_query_at=query_now, source_url="https://example.invalid/auro.nc",
        backfill=True, knowable_at_override=late_lm,
    )
    # 3. Live capture uses max(archive_query_at, last_modified) -> archive_query_at when query > lm
    live_query = datetime(2026, 12, 20, 10, 5, tzinfo=timezone.utc)
    lane.write_run(
        conn, product="AURO_IFS", station_id="MMMX", event_date=date(2026, 12, 21),
        settlement_timezone="America/Mexico_City", run_init=run_init,
        hourly_c={12: 18.0, 18: 22.0, 24: 24.0, 30: 19.0}, hours_wanted=4,
        archive_query_at=live_query, source_url="https://example.invalid/auro.nc",
        backfill=False, knowable_at_override=valid_lm,
    )
    conn.commit()
    got = dict(conn.execute(
        f"SELECT station_id, knowable_at_utc FROM {lane.TABLE} WHERE ensemble_system_id='NOAA_MLWP_AURO_IFS_025'"
    ).fetchall())
    assert got["ZUCK"] == "2026-12-20T09:45:00Z"
    assert got["ZUUU"] == "2026-12-20T11:00:00Z"
    assert got["MMMX"] == "2026-12-20T10:05:00Z"


def test_continuous_lsm_valve_and_train_serving_parity() -> None:
    """L1_LSM_CONT_50_85 omits lsm<=0.50, attenuates 0.50..0.85, keeps >=0.85, with <1e-12 parity."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import fit_p0_ngr as fit_ngr  # noqa: PLC0415

    fake_terrain = {
        "schema": terrain.SCHEMA,
        "systems": {
            "NOAA_MLWP_AURO_IFS_025": {
                "KLAX": {"offset_c": 0.50, "land_fraction": 0.4375},   # <= 0.50 -> g = 0.0 (omitted)
                "ZSPD": {"offset_c": -0.02, "land_fraction": 0.5703},  # 0.50 < lsm < 0.85 -> g = ((0.5703-0.5)/0.35)^2
                "ZUCK": {"offset_c": 0.25, "land_fraction": 1.0000},   # >= 0.85 -> g = 1.0
            },
        },
    }

    assert NGR.det_lsm_weight("AURO_IFS", "KLAX", fake_terrain) == 0.0
    g_zspd = NGR.det_lsm_weight("AURO_IFS", "ZSPD", fake_terrain)
    assert g_zspd == pytest.approx(((0.5703 - 0.50) / 0.35) ** 2, abs=1e-12)
    assert NGR.det_lsm_weight("AURO_IFS", "ZUCK", fake_terrain) == 1.0
    # Non-valve models always return 1.0
    assert NGR.det_lsm_weight("IFS_HRES", "KLAX", fake_terrain) == 1.0

    # apply_terrain omits AURO_IFS on KLAX (g==0), retains on ZSPD & ZUCK
    det_vals = {"AURO_IFS": 20.0, "IFS_HRES": 21.0, "GFS": 22.0, "ICON_GLOBAL": 21.5}
    l1_klax = NGR.apply_terrain(det_vals, station_id="KLAX", terrain_table=fake_terrain)
    assert "AURO_IFS" not in l1_klax and len(l1_klax) == 3
    l1_zspd = NGR.apply_terrain(det_vals, station_id="ZSPD", terrain_table=fake_terrain)
    assert l1_zspd["AURO_IFS"] == pytest.approx(19.98)

    # Verify exact < 1e-12 parity between p0_ngr.det_features and fit_p0_ngr._loo_det_features
    bias = {"AURO_IFS": 0.2, "IFS_HRES": 0.1, "GFS": -0.1, "ICON_GLOBAL": 0.0}
    st_mae = {p: {"ZSPD": 1.0, "ZUCK": 1.0, "KLAX": 1.0} for p in bias}
    ages = {"AURO_IFS": 10.0, "IFS_HRES": 6.0, "GFS": 5.0, "ICON_GLOBAL": 5.0}

    for st in ("KLAX", "ZSPD", "ZUCK"):
        F_srv, Z_srv = NGR.det_features(
            det_vals, bias,
            station_id=st, hours_to_settlement=18.0, terrain_table=fake_terrain,
            station_mae=st_mae, fleet_mae={p: 1.0 for p in bias},
            inv_mae_power=NGR.DET_INV_MAE_POWER, ages=ages,
        )
        rec = {"station": st, "day": "2026-12-15", "hours": 18.0, "det": det_vals}
        F_trn, Z_trn = fit_ngr._loo_det_features(
            rec, bias, terrain_table=fake_terrain,
            station_mae=st_mae, fleet_mae={p: 1.0 for p in bias},
            inv_mae_power=NGR.DET_INV_MAE_POWER, ages=ages,
        )
        assert abs(F_srv - F_trn) < 1e-12, f"{st}: F_srv={F_srv} vs F_trn={F_trn}"
        assert abs(Z_srv - Z_trn) < 1e-12, f"{st}: Z_srv={Z_srv} vs Z_trn={Z_trn}"

    # Verify ZSPD attenuation actually moves F_zspd closer to non-AURO models vs unattenuated ZUCK
    F_zspd, _ = NGR.det_features(
        {"AURO_IFS": 10.0, "IFS_HRES": 20.0, "GFS": 20.0, "ICON_GLOBAL": 20.0},
        {p: 0.0 for p in bias},
        station_id="ZSPD", hours_to_settlement=18.0, terrain_table=fake_terrain,
        station_mae=st_mae, inv_mae_power=2.0,
    )
    F_zuck, _ = NGR.det_features(
        {"AURO_IFS": 10.0, "IFS_HRES": 20.0, "GFS": 20.0, "ICON_GLOBAL": 20.0},
        {p: 0.0 for p in bias},
        station_id="ZUCK", hours_to_settlement=18.0, terrain_table=fake_terrain,
        station_mae=st_mae, inv_mae_power=2.0,
    )
    # At ZSPD g ≈ 0.04 -> AURO pulls F by only ~0.13 C vs ~2.5 C at ZUCK (g=1.0)
    assert F_zspd > 19.5 and F_zuck < 18.0


def test_runtime_terrain_json_has_auro_ifs_49_stations_and_land_fraction() -> None:
    """listing_forecast_f_terrain_v1.json carries NOAA_MLWP_AURO_IFS_025 for all 49 stations."""
    assert "AURO_IFS" in terrain.PRODUCTS
    assert "AURO_IFS" in NGR.DET_PRODUCTS
    tbl = terrain.read()
    assert tbl is not None
    auro_tbl = tbl["systems"].get("NOAA_MLWP_AURO_IFS_025")
    assert isinstance(auro_tbl, dict) and len(auro_tbl) == 49
    lapse = float(tbl["lapse_rate_c_per_m"])
    for st, entry in auro_tbl.items():
        lf = entry.get("land_fraction")
        assert isinstance(lf, (int, float)) and 0.0 <= float(lf) <= 1.0, f"{st}: bad lsm {lf}"
        expected_off = round(lapse * (float(entry["height_m"]) - float(entry["station_elevation_m"])), 3)
        assert entry["offset_c"] == pytest.approx(expected_off, abs=1e-6)
    # Verify known coastal cells trigger exact L1_LSM_CONT_50_85 behavior
    assert NGR.det_lsm_weight("AURO_IFS", "KLAX", tbl) == 0.0
    assert NGR.det_lsm_weight("AURO_IFS", "RJTT", tbl) == 0.0
    assert 0.0 < NGR.det_lsm_weight("AURO_IFS", "ZSPD", tbl) < 0.25
    assert NGR.det_lsm_weight("AURO_IFS", "ZUCK", tbl) == 1.0
    assert NGR.det_lsm_weight("AURO_IFS", "MMMX", tbl) == 1.0
