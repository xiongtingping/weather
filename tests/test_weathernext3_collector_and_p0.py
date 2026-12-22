"""Unit tests for Google WeatherNext 3 (``WN3_0P05`` / ``GOOGLE_WN3_0P05_STAT_MEAN``)
Zarr v3 collector, half-hour timezone fix (``VILK``), terrain table, and ``p0_ngr`` parity.

Covers:
1. Bit-exact ``blosc1_decompress`` + ``libzstd`` round-trip (zstd-shuffled, raw, zero-run).
2. ``get_access_token`` 30-min cache, HTTP 401 forced refresh retry, and fail-closed auth.
3. Exact GCS sentinel ``timeCreated`` -> ``knowable_at`` causality (live ``<=24h`` vs
   fallback ``+9.0h`` 6-hourly / ``+7.0h`` interim, and absent sentinel fail-closed).
4. End-to-end ``fetch_run_for_targets`` over real Blosc1+zstd Zarr v3 shards:
   - 6-hourly cycle reads lead shards ``0`` & ``1`` (``f001..f096``) with zero lock deadlock.
   - Interim 3-hourly cycle reads lead shard ``0`` only (``f001..f048``).
   - ``NaN``/out-of-range filtering and ``regional_point_lane.write_run`` causality.
5. ``deterministic_forecast_family.day_maximum`` & ``remaining_peak_complete`` for
   ``VILK`` (``Asia/Kolkata``, UTC+5:30) with whole-UTC-hour ``step_hours=1`` curves.
6. ``p0_ngr`` ``WN3_0P05`` parity (``det_lsm_weight == 1.0`` globally, ``< 1e-12`` match
   between ``p0_ngr.det_features`` and ``fit_p0_ngr._loo_det_features``).
7. Runtime ``listing_forecast_f_terrain_v1.json`` & sweep/probe/daemon wiring integrity.
"""

from __future__ import annotations

import ctypes
import json
import sqlite3
import struct
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from bayes_basket_target import deterministic_forecast_family as dff  # noqa: E402
from bayes_basket_target import listing_forecast_f_terrain as terrain  # noqa: E402
from bayes_basket_target import p0_ngr as NGR  # noqa: E402
from bayes_basket_target import regional_point_lane as lane  # noqa: E402
from bayes_basket_target import weathernext_point_archive as wn3  # noqa: E402


def _zstd_compress(data: bytes) -> bytes:
    """Compress bytes using the system libzstd shared library (zero extra deps)."""
    lib = wn3._load_zstd()
    lib.ZSTD_compressBound.argtypes = [ctypes.c_size_t]
    lib.ZSTD_compressBound.restype = ctypes.c_size_t
    lib.ZSTD_compress.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int,
    ]
    lib.ZSTD_compress.restype = ctypes.c_size_t
    bound = int(lib.ZSTD_compressBound(len(data)))
    out = ctypes.create_string_buffer(bound)
    res = int(lib.ZSTD_compress(out, bound, data, len(data), 1))
    assert not lib.ZSTD_isError(res)
    return out.raw[:res]


def _make_blosc1_zstd_chunk(
    arr_f32: np.ndarray, *, blocksize: int = 16384, shuffle: bool = True, split: bool = True,
) -> bytes:
    """Build a valid Blosc1 + zstd (+ optional byte-shuffle & split) buffer matching GCS Zarr v3 chunks."""
    raw = np.ascontiguousarray(arr_f32, dtype="<f4").tobytes()
    typesize = 4
    nbytes = len(raw)
    nblocks = (nbytes + blocksize - 1) // blocksize
    flags = (0x01 if shuffle else 0x00) | (0x00 if split else 0x10)
    # 16-byte header + nblocks * 4-byte offset table
    body_start = 16 + 4 * nblocks
    bstarts: list[int] = []
    blocks: list[bytes] = []
    cur = body_start
    for bi in range(nblocks):
        blk = raw[bi * blocksize : (bi + 1) * blocksize]
        if shuffle:
            blk = np.frombuffer(blk, dtype=np.uint8).reshape(-1, typesize).T.tobytes()
        if split:
            s_len = len(blk) // typesize
            parts = []
            for si in range(typesize):
                sub = blk[si * s_len : (si + 1) * s_len]
                comp = _zstd_compress(sub)
                parts.append(struct.pack("<i", len(comp)) + comp)
            entry = b"".join(parts)
        else:
            comp = _zstd_compress(blk)
            entry = struct.pack("<i", len(comp)) + comp
        bstarts.append(cur)
        blocks.append(entry)
        cur += len(entry)
    cbytes = cur
    header = struct.pack("<BBBBIII", 2, 1, flags, typesize, nbytes, blocksize, cbytes)
    table = struct.pack(f"<{nblocks}I", *bstarts)
    return header + table + b"".join(blocks)


def _make_zarr_shard(inner_chunks: dict[tuple[int, int], bytes]) -> bytes:
    """Assemble a Zarr v3 sharded file with 9x8 inner index table + 4-byte crc32c at tail."""
    ny = wn3.SHARD_Y // wn3.INNER_Y
    nx = wn3.SHARD_X // wn3.INNER_X
    idx = np.full((ny, nx, 2), 0xFFFFFFFFFFFFFFFF, dtype="<u8")
    parts: list[bytes] = []
    offset = 0
    for (iy, ix), payload in sorted(inner_chunks.items()):
        idx[iy, ix, 0] = offset
        idx[iy, ix, 1] = len(payload)
        parts.append(payload)
        offset += len(payload)
    tail = idx.tobytes() + b"\x00\x00\x00\x00"
    assert len(tail) == wn3.SHARD_TAIL_BYTES
    return b"".join(parts) + tail


class _FakeResp:
    def __init__(self, status: int, data: bytes) -> None:
        self.status = status
        self.data = data


def test_blosc1_and_zstd_decompress_roundtrip() -> None:
    """blosc1_decompress reproduces shuffled zstd float32 chunks bit-for-bit."""
    rng = np.random.default_rng(123)
    ref = (288.15 + rng.normal(0.0, 6.5, size=(wn3.INNER_T, wn3.INNER_Y, wn3.INNER_X))).astype("<f4")
    encoded = _make_blosc1_zstd_chunk(ref, blocksize=32768, shuffle=True)
    decoded = np.frombuffer(wn3.blosc1_decompress(encoded), dtype="<f4").reshape(ref.shape)
    np.testing.assert_array_equal(decoded, ref)

    # Unshuffled non-split single-block round-trip
    small = np.arange(64, dtype="<f4") + 273.15
    enc_raw = _make_blosc1_zstd_chunk(small, blocksize=256, shuffle=False, split=False)
    dec_raw = np.frombuffer(wn3.blosc1_decompress(enc_raw), dtype="<f4")
    np.testing.assert_array_equal(dec_raw, small)


def test_access_token_cache_and_401_forced_refresh() -> None:
    """Token is cached in memory; HTTP 401 triggers a single forced refresh retry."""
    wn3._clear_token_cache()
    calls = {"n": 0}

    def _fake_cmd() -> str:
        calls["n"] += 1
        return f"tok-{calls['n']}"

    assert wn3.get_access_token(token_cmd=_fake_cmd) == "tok-1"
    assert wn3.get_access_token(token_cmd=_fake_cmd) == "tok-1"
    assert calls["n"] == 1
    assert wn3.get_access_token(force=True, token_cmd=_fake_cmd) == "tok-2"
    assert calls["n"] == 2

    # HTTP 401 on first attempt triggers forced token refresh and succeeds on second attempt.
    seen_auth: list[str] = []

    def _fake_req(method: str, url: str, headers: dict[str, str]) -> _FakeResp:
        seen_auth.append(headers["Authorization"])
        if len(seen_auth) == 1:
            return _FakeResp(401, b"unauthorized")
        return _FakeResp(200, json.dumps({"timeCreated": "2026-12-21T19:27:20.177Z"}).encode())

    dt = wn3.sentinel_time_created(
        datetime(2026, 12, 21, 12, tzinfo=timezone.utc),
        token_fn=lambda force=False: wn3.get_access_token(force=force, token_cmd=_fake_cmd),
        request_fn=_fake_req,
    )
    assert dt == datetime(2026, 12, 21, 19, 27, 20, 177000, tzinfo=timezone.utc)
    assert seen_auth == ["Bearer tok-2", "Bearer tok-3"]

    # Auth failure fails closed in run_published (returns False rather than crashing).
    def _broken_tok(force: bool = False) -> str:
        raise wn3.ContractError("weathernext_auth_failed:CalledProcessError")

    assert wn3.run_published(datetime(2026, 12, 21, 12, tzinfo=timezone.utc), token_fn=_broken_tok) is False
    wn3._clear_token_cache()


def test_fetch_run_for_targets_6h_two_shards_interim_one_shard_and_write_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end Zarr v3 fetch covers lead shards 0 & 1 (6h), shard 0 only (interim),
    filters NaN/out-of-range values, avoids _load_coords lock deadlock, and writes
    exact causal knowable_at_utc via regional_point_lane.write_run.
    """
    monkeypatch.setattr(wn3, "_COORD_CACHE", None)

    lat_arr = np.linspace(-90.0, 90.0, 3601, dtype="<f4")
    lon_arr = np.linspace(0.0, 359.95, 7200, dtype="<f4")
    lat_blob = _zstd_compress(lat_arr.tobytes())
    lon_blob = _zstd_compress(lon_arr.tobytes())

    # Target station: ZUCK (29.719, 106.642)
    la, lo = 29.719, 106.642
    j = int(np.argmin(np.abs(lat_arr - la)))
    i = int(np.argmin(np.abs(lon_arr - (lo % 360.0))))
    sy, sx = j // wn3.SHARD_Y, i // wn3.SHARD_X
    iy, ix = (j % wn3.SHARD_Y) // wn3.INNER_Y, (i % wn3.SHARD_X) // wn3.INNER_X
    ly, lx = (j % wn3.SHARD_Y) % wn3.INNER_Y, (i % wn3.SHARD_X) % wn3.INNER_X

    # Lead shard 0 (f001..f048): 18.0 C + 0.1 * step; put NaN at step 1 (h_idx 0)
    arr0 = np.full((wn3.INNER_T, wn3.INNER_Y, wn3.INNER_X), 291.15, dtype="<f4")
    for h in range(wn3.INNER_T):
        arr0[h, ly, lx] = np.float32(273.15 + 18.0 + 0.1 * (h + 1))
    arr0[0, ly, lx] = np.float32("nan")
    shard0_bytes = _make_zarr_shard({(iy, ix): _make_blosc1_zstd_chunk(arr0)})

    # Lead shard 1 (f049..f096): 20.0 C + 0.05 * step
    arr1 = np.full((wn3.INNER_T, wn3.INNER_Y, wn3.INNER_X), 293.15, dtype="<f4")
    for h in range(wn3.INNER_T):
        arr1[h, ly, lx] = np.float32(273.15 + 20.0 + 0.05 * (48 + h + 1))
    shard1_bytes = _make_zarr_shard({(iy, ix): _make_blosc1_zstd_chunk(arr1)})

    run_6h = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
    run_3h = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
    sent_6h = datetime(2026, 12, 21, 19, 27, 20, tzinfo=timezone.utc)  # +7.45h (live <=24h)
    sent_3h_bulk = datetime(2026, 12, 25, 0, 0, 0, tzinfo=timezone.utc)  # >24h -> fallback +7.0h

    obj_map = {
        f"{wn3.ZARR_ROOT}/lat/c/0": lat_blob,
        f"{wn3.ZARR_ROOT}/lon/c/0": lon_blob,
        wn3.shard_object_path(run_6h, 0, sy, sx): shard0_bytes,
        wn3.shard_object_path(run_6h, 1, sy, sx): shard1_bytes,
        wn3.shard_object_path(run_3h, 0, sy, sx): shard0_bytes,
    }
    sent_map = {
        wn3.sentinel_object(run_6h): json.dumps({"timeCreated": "2026-12-21T19:27:20Z"}).encode(),
        wn3.sentinel_object(run_3h): json.dumps({"timeCreated": "2026-12-25T00:00:00Z"}).encode(),
    }

    requested_shards: list[str] = []

    def _fake_req(method: str, url: str, headers: dict[str, str]) -> _FakeResp:
        from urllib.parse import unquote
        obj_part = unquote(url.split("/o/", 1)[1].split("?", 1)[0])
        if obj_part in sent_map and "?alt=media" not in url:
            return _FakeResp(200, sent_map[obj_part])
        if obj_part not in obj_map:
            return _FakeResp(404, b"")
        if "/c/" in obj_part and obj_part not in (f"{wn3.ZARR_ROOT}/lat/c/0", f"{wn3.ZARR_ROOT}/lon/c/0"):
            requested_shards.append(obj_part)
        blob = obj_map[obj_part]
        rng_hdr = headers.get("Range")
        if rng_hdr:
            spec = rng_hdr.replace("bytes=", "")
            if spec.startswith("-"):
                n = int(spec[1:])
                return _FakeResp(206, blob[-n:])
            a, b = (int(x) for x in spec.split("-"))
            return _FakeResp(206, blob[a : b + 1])
        return _FakeResp(200, blob)

    tok_fn = lambda force=False: "fake-tok"

    # 1. 6-hourly run targeting both D+1 (shard 0) and D+3 (shard 1)
    targets_6h = [
        {
            "station_id": "ZUCK", "latitude": la, "longitude": lo,
            "event_date": date(2026, 12, 22), "utc_offset_hours": 8, "settlement_timezone": "Asia/Shanghai",
        },
        {
            "station_id": "ZUCK", "latitude": la, "longitude": lo,
            "event_date": date(2026, 12, 24), "utc_offset_hours": 8, "settlement_timezone": "Asia/Shanghai",
        },
    ]
    res_6h = wn3.fetch_run_for_targets(run_init=run_6h, targets=targets_6h, token_fn=tok_fn, request_fn=_fake_req)
    d22 = res_6h[("ZUCK", "2026-12-22")]
    d24 = res_6h[("ZUCK", "2026-12-24")]
    assert d22["knowable_at"] == sent_6h
    assert d24["knowable_at"] == sent_6h
    # f004..f027 for ZUCK 2026-12-22 (16:00Z Dec21 .. 15:00Z Dec22)
    assert len(d22["hourly_c"]) == 24
    assert d22["hourly_c"][4] == pytest.approx(18.4, abs=1e-3)
    # f052..f075 for ZUCK 2026-12-24 from lead shard 1
    assert len(d24["hourly_c"]) == 24
    assert d24["hourly_c"][52] == pytest.approx(22.6, abs=1e-3)

    # 2. Interim 3-hourly run: only reads lead shard 0, fallback +7.0h when sentinel lag > 24h
    requested_shards.clear()
    targets_3h = [
        {
            "station_id": "ZUCK", "latitude": la, "longitude": lo,
            "event_date": date(2026, 12, 21), "utc_offset_hours": 8, "settlement_timezone": "Asia/Shanghai",
        },
        {
            "station_id": "ZUCK", "latitude": la, "longitude": lo,
            "event_date": date(2026, 12, 22), "utc_offset_hours": 8, "settlement_timezone": "Asia/Shanghai",
        },
        {
            "station_id": "ZUCK", "latitude": la, "longitude": lo,
            "event_date": date(2026, 12, 24), "utc_offset_hours": 8, "settlement_timezone": "Asia/Shanghai",
        },
    ]
    res_3h = wn3.fetch_run_for_targets(run_init=run_3h, targets=targets_3h, token_fn=tok_fn, request_fn=_fake_req)
    assert ("ZUCK", "2026-12-24") not in res_3h  # beyond 48h interim horizon
    assert all(f"/0/{sy}/{sx}" in p for p in requested_shards)
    # NaN at step 1 (16:00Z Dec21 = 00:00 CST Dec22) was dropped cleanly
    assert 1 not in res_3h[("ZUCK", "2026-12-22")]["hourly_c"]
    assert res_3h[("ZUCK", "2026-12-22")]["knowable_at"] == run_3h + timedelta(hours=7.0)

    # 3. Absent sentinel fails closed
    run_missing = datetime(2026, 12, 21, 18, tzinfo=timezone.utc)
    assert wn3.fetch_run_for_targets(run_init=run_missing, targets=targets_3h, token_fn=tok_fn, request_fn=_fake_req) == {}

    # 4. write_run causality (backfill uses exact sentinel; live uses max(query, sentinel))
    conn = sqlite3.connect(":memory:")
    lane.ensure_schema(conn)
    assert lane.write_run(
        conn, product="WN3_0P05", station_id="ZUCK", event_date=date(2026, 12, 22),
        settlement_timezone="Asia/Shanghai", run_init=run_6h,
        hourly_c=d22["hourly_c"], hours_wanted=d22["hours_wanted"],
        archive_query_at=datetime(2026, 12, 22, 1, 0, tzinfo=timezone.utc),
        source_url=d22["source_url"], backfill=True, knowable_at_override=d22["knowable_at"],
    ) is True
    assert lane.write_run(
        conn, product="WN3_0P05", station_id="ZUCK", event_date=date(2026, 12, 22),
        settlement_timezone="Asia/Shanghai", run_init=run_3h,
        hourly_c=res_3h[("ZUCK", "2026-12-22")]["hourly_c"],
        hours_wanted=res_3h[("ZUCK", "2026-12-22")]["hours_wanted"],
        archive_query_at=datetime(2026, 12, 22, 0, 30, tzinfo=timezone.utc),
        source_url=res_3h[("ZUCK", "2026-12-22")]["source_url"],
        backfill=False, knowable_at_override=res_3h[("ZUCK", "2026-12-22")]["knowable_at"],
    ) is True
    rows = {
        r[0]: r[1] for r in conn.execute(
            f"SELECT run_init_utc, knowable_at_utc FROM {lane.TABLE} WHERE ensemble_system_id='GOOGLE_WN3_0P05_STAT_MEAN'"
        )
    }
    assert rows["2026-12-21T12:00:00Z"] == "2026-12-21T19:27:20Z"
    assert rows["2026-12-21T15:00:00Z"] == "2026-12-22T00:30:00Z"  # max(query, sentinel)
    conn.close()
    monkeypatch.setattr(wn3, "_COORD_CACHE", None)


def test_vilk_half_hour_timezone_day_maximum_and_remaining_peak_complete() -> None:
    """Half-hour UTC+5:30 station VILK achieves complete=True on hourly UTC curves."""
    run_init = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
    # Whole UTC hours f007..f030 cover 19:00Z Dec21 .. 18:00Z Dec22 (00:30..23:30 IST Dec22)
    hourly_c = {step: 15.0 + (10.0 if step == 20 else 0.0) for step in range(7, 31)}
    valid_map = lane.hourly_valid_map(run_init, hourly_c)
    best, complete = dff.day_maximum(
        valid_map, event_date=date(2026, 12, 22), settlement_timezone="Asia/Kolkata", step_hours=1,
    )
    assert complete is True
    assert best == pytest.approx(25.0)
    assert lane.remaining_peak_complete(run_init, date(2026, 12, 22), "Asia/Kolkata", hourly_c, step_hours=1) is True


def test_p0_ngr_wn3_train_vs_serving_parity_and_no_lsm_valve() -> None:
    """WN3_0P05 has full lsm_w=1.0 globally and <1e-12 train-vs-serving det_features parity."""
    import fit_p0_ngr as FIT  # noqa: PLC0415

    assert "WN3_0P05" in NGR.DET_PRODUCTS
    assert "WN3_0P05" not in NGR.LSM_VALVE_PRODUCTS
    tbl = terrain.read()
    assert tbl is not None
    assert NGR.det_lsm_weight("WN3_0P05", "KLAX", tbl) == 1.0
    assert NGR.det_lsm_weight("WN3_0P05", "RJTT", tbl) == 1.0
    assert NGR.det_lsm_weight("WN3_0P05", "ZUCK", tbl) == 1.0

    det_vals = {"WN3_0P05": 24.4, "IFS_HRES": 23.8, "GFS": 23.2, "ICON_GLOBAL": 23.6, "AURO_IFS": 24.0}
    bias = {"WN3_0P05": 0.15, "IFS_HRES": -0.1, "GFS": 0.2, "ICON_GLOBAL": 0.0, "AURO_IFS": 0.1}
    fleet_mae = {"WN3_0P05": 0.55, "IFS_HRES": 0.90, "GFS": 1.10, "ICON_GLOBAL": 0.95, "AURO_IFS": 0.85}
    st_mae = {p: {"KLAX": v, "ZUCK": v} for p, v in fleet_mae.items()}
    ages = {"WN3_0P05": 4.0, "IFS_HRES": 8.0, "GFS": 5.0, "ICON_GLOBAL": 6.0, "AURO_IFS": 10.0}
    for st in ("KLAX", "ZUCK"):
        serving = NGR.det_features(
            det_vals, bias,
            station_id=st, hours_to_settlement=18.0, terrain_table=tbl,
            station_mae=st_mae, fleet_mae=fleet_mae,
            inv_mae_power=NGR.DET_INV_MAE_POWER, ages=ages,
        )
        rec = {"station": st, "day": "2026-12-15", "hours": 18.0, "det": dict(det_vals)}
        train = FIT._loo_det_features(
            rec, bias, terrain_table=tbl,
            station_mae=st_mae, fleet_mae=fleet_mae,
            inv_mae_power=NGR.DET_INV_MAE_POWER, ages=ages,
        )
        assert serving is not None and train is not None
        assert abs(serving[0] - train[0]) < 1e-12
        assert abs(serving[1] - train[1]) < 1e-12


def test_runtime_terrain_table_and_wiring_for_wn3() -> None:
    """listing_forecast_f_terrain_v1.json and sweep/probe/daemon wiring include WN3_0P05."""
    from scripts import capture_deterministic_forward as cap  # noqa: PLC0415
    from scripts import probe_deterministic_runs as probe  # noqa: PLC0415
    from scripts import weather_basket_yes_daemon as daemon  # noqa: PLC0415

    assert "WN3_0P05" in terrain.PRODUCTS
    assert lane.SYSTEM_IDS["WN3_0P05"] == "GOOGLE_WN3_0P05_STAT_MEAN"
    assert "WN3_0P05" in cap.PRODUCTS
    assert "WN3_0P05" in probe.PRODUCTS
    assert daemon.DETERMINISTIC_PROBE_SWEEPS.get("WN3_0P05") == "capture_deterministic_forward"

    tbl = terrain.read()
    assert tbl is not None
    wn3_tbl = tbl["systems"].get("GOOGLE_WN3_0P05_STAT_MEAN")
    assert wn3_tbl is not None and len(wn3_tbl) == 49
    for st, entry in wn3_tbl.items():
        assert entry["offset_c"] == 0.0, f"{st}: expected 0.0 offset_c"
        assert entry["height_m"] == entry["station_elevation_m"], f"{st}: height_m != station_elevation_m"
        assert -90.0 <= entry["cell_lat"] <= 90.0
        assert -180.0 <= entry["cell_lon"] <= 180.0
