"""Golden test suite for bayes_basket_target.gfs025_upper_air_live_stream.

Covers:
  1. .idx parsing & exact HTTP Range byte-span slicing (open-ended last record & cap fail-closed)
  2. GCS -> AWS automatic failover & clean None on dual 404
  3. strict-as-of causal anti-leakage (future runs & late-arriving non-backdated runs)
  4. Complete L0 -> L1 -> L2 (dead-700m rejection) -> L3 neutral degradation state machine
  5. Real end-to-end numerical parity (< 1e-6 vs 2yr cold DB) + 0 GRIB residue + idempotent re-entry
  6. AST zero single-station hardcoding & default hot sidecar path isolation (never SSOT)
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile

import pytest

from bayes_basket_target import gfs025_upper_air_live_stream as gfs_live

ROOT = Path(__file__).resolve().parents[1]
COLD_2YR_DB = Path("/Volumes/weather_data/weather_cold/gfs025_upper_air_2yr.db")


def test_idx_parsing_and_range_slicing() -> None:
    sample_idx = "\n".join([
        "1:0:d=2026121900:HGT:1000 mb:24 hour fcst:",
        "102:150000:d=2026121900:TMP:925 mb:24 hour fcst:",
        "103:510000:d=2026121900:RH:925 mb:24 hour fcst:",
        "140:900000:d=2026121900:TMP:850 mb:24 hour fcst:",
        "141:1265000:d=2026121900:UGRD:850 mb:24 hour fcst:",
        "210:2100000:d=2026121900:TMP:700 mb:24 hour fcst:",
        "211:2455000:d=2026121900:VGRD:700 mb:24 hour fcst:",
        "742:99800000:d=2026121900:HPBL:surface:24 hour fcst:",
    ])
    spans = gfs_live.parse_gfs_idx_core_spans(sample_idx)
    assert set(spans.keys()) == {"t925", "t850", "t700", "blh"}
    assert spans["t925"] == (150000, 360000)
    assert spans["t850"] == (900000, 365000)
    assert spans["t700"] == (2100000, 355000)
    assert spans["blh"] == (99800000, None)
    assert gfs_live.format_byte_range(*spans["t925"]) == "bytes=150000-509999"
    assert gfs_live.format_byte_range(*spans["blh"]) == "bytes=99800000-"
    with pytest.raises(ValueError):
        gfs_live.format_byte_range(100, 0)


def test_response_cap_fail_closed() -> None:
    def oversized_getter(url: str, headers: dict[str, str] | None) -> tuple[int, bytes]:
        return 206, b"X" * 1024

    p_urls = gfs_live.gfs_step_urls(datetime(2026, 12, 19, 0, tzinfo=timezone.utc), 24)
    with pytest.raises(OSError, match="fetch_failed"):
        gfs_live.fetch_bytes_with_failover(
            oversized_getter, p_urls, cap_bytes=512, attempts=1, backoff_s=0.0
        )


def test_gcs_to_aws_automatic_failover() -> None:
    calls: list[str] = []

    def failover_getter(url: str, headers: dict[str, str] | None) -> tuple[int, bytes]:
        calls.append(url)
        if "storage.googleapis.com" in url:
            return 503, b"service unavailable"
        if "amazonaws.com" in url:
            return 206, b"VALID_AWS_SLICE"
        return 404, b""

    p_urls = gfs_live.gfs_step_urls(datetime(2026, 12, 19, 0, tzinfo=timezone.utc), 24)
    data, prov, used_url, events = gfs_live.fetch_bytes_with_failover(
        failover_getter, p_urls, headers={"Range": "bytes=0-14"}, attempts=2, backoff_s=0.0
    )
    assert data == b"VALID_AWS_SLICE"
    assert prov == gfs_live.PROVIDER_AWS
    assert "amazonaws.com" in used_url
    assert any("GCS_NOAA_NODD:http_503->failover" in e for e in events)
    assert len(calls) == 2


def test_dual_cloud_404_returns_none_cleanly() -> None:
    def all_404(url: str, headers: dict[str, str] | None) -> tuple[int, bytes]:
        return 404, b"not found"

    p_urls = gfs_live.gfs_step_urls(datetime(2026, 12, 19, 0, tzinfo=timezone.utc), 24)
    data, _prov, _url, events = gfs_live.fetch_bytes_with_failover(
        all_404, p_urls, attempts=1, backoff_s=0.0
    )
    assert data is None
    assert len(events) >= 1


def test_strict_as_of_anti_leakage(tmp_path: Path) -> None:
    db = tmp_path / "asof_test.db"
    con = gfs_live.init_sidecar_db(db)
    rows = [
        ("KDEN", "2026-12-18T00:00:00Z", "2026-12-19T18:00:00Z", 42, "2026-12-18T04:00:00Z",
         gfs_live.PROVIDER_GCS, 5.0, 2.0, -5.0, 450.0, gfs_live.PROVENANCE, "2026-12-18T03:55:00Z"),
        ("KDEN", "2026-12-18T12:00:00Z", "2026-12-19T18:00:00Z", 30, "2026-12-18T20:30:00Z",
         gfs_live.PROVIDER_AWS, 8.0, 5.0, -2.0, 1600.0, gfs_live.PROVENANCE, "2026-12-18T20:30:00Z"),
    ]
    con.executemany(
        """INSERT INTO gfs025_upper_air_live
           (station_id, run_utc, valid_utc, lead_h, published_at_utc, source_provider,
            t925_c, t850_c, t700_c, blh_m, provenance, ingested_at_utc)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    con.commit()
    con.close()

    p_early = gfs_live.query_asof_upper_air_profile(
        db, station_id="KDEN", local_date="2026-12-19",
        decision_utc="2026-12-18T18:00:00Z", settlement_timezone="America/Denver", elev_m=1656.0,
    )
    assert p_early.run_utc == "2026-12-18T00:00:00Z"
    assert p_early.blh_pk_m == 450.0
    assert p_early.source_provider == gfs_live.PROVIDER_GCS
    assert p_early.state == gfs_live.STATE_L0_NATIVE_OK

    p_too_early = gfs_live.query_asof_upper_air_profile(
        db, station_id="KDEN", local_date="2026-12-19",
        decision_utc="2026-12-18T03:59:59Z", settlement_timezone="America/Denver", elev_m=1656.0,
    )
    assert p_too_early.state == gfs_live.STATE_L3_NEUTRAL_DEGRADED
    assert p_too_early.blh_pk_m == 700.0
    assert p_too_early.g_deep == 0.5

    p_after = gfs_live.query_asof_upper_air_profile(
        db, station_id="KDEN", local_date="2026-12-19",
        decision_utc="2026-12-19T12:00:00Z", settlement_timezone="America/Denver", elev_m=1656.0,
    )
    assert p_after.run_utc == "2026-12-18T12:00:00Z"
    assert p_after.blh_pk_m == 1600.0
    assert p_after.source_provider == gfs_live.PROVIDER_AWS


def test_l0_l1_l2_l3_degradation_state_machine(tmp_path: Path) -> None:
    db = tmp_path / "degrade_test.db"
    con = gfs_live.init_sidecar_db(db)
    con.execute(
        """INSERT INTO gfs025_upper_air_live
           (station_id, run_utc, valid_utc, lead_h, published_at_utc, source_provider,
            t925_c, t850_c, t700_c, blh_m, provenance, ingested_at_utc)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("EDDM", "2026-12-17T00:00:00Z", "2026-12-19T12:00:00Z", 60, "2026-12-17T04:00:00Z",
         gfs_live.PROVIDER_GCS, 2.0, 0.0, -8.0, 380.0, gfs_live.PROVENANCE, "2026-12-17T04:00:00Z"),
    )
    con.commit()
    con.close()

    p_l1 = gfs_live.query_asof_upper_air_profile(
        db, station_id="EDDM", local_date="2026-12-19",
        decision_utc="2026-12-19T05:00:00Z", settlement_timezone="Europe/Berlin", elev_m=453.0,
    )
    assert p_l1.state == gfs_live.STATE_L1_NATIVE_PRIOR_RUN
    assert p_l1.alert_level == "ALERT_RED"
    assert p_l1.blh_pk_m == 380.0

    p_l2 = gfs_live.query_asof_upper_air_profile(
        db, station_id="LEMD", local_date="2026-12-19",
        decision_utc="2026-12-19T05:00:00Z", settlement_timezone="Europe/Madrid", elev_m=609.0,
        legacy_fallback={"blh_pk_m": 1250.0, "t925_c": 10.0, "t850_c": 5.0, "t700_c": -4.0},
    )
    assert p_l2.state == gfs_live.STATE_L2_FALLBACK_LEGACY_UA
    assert p_l2.alert_level == "ALERT_ORANGE"
    assert p_l2.blh_pk_m == 1250.0
    assert 0.0 < p_l2.g_deep < 1.0

    p_dead = gfs_live.query_asof_upper_air_profile(
        db, station_id="LEMD", local_date="2026-12-19",
        decision_utc="2026-12-19T05:00:00Z", settlement_timezone="Europe/Madrid", elev_m=609.0,
        legacy_fallback={"blh_pk_m": 700.0, "t925_c": 10.0, "t850_c": 5.0, "t700_c": -4.0},
    )
    assert p_dead.state == gfs_live.STATE_L3_NEUTRAL_DEGRADED
    assert p_dead.alert_level == "ALERT_RED"
    assert p_dead.blh_pk_m == 700.0
    assert p_dead.g_deep == 0.5
    x8, x10 = gfs_live.compute_safe_neutral_xsc8_xsc10(p_dead.blh_pk_m, low_obs=0.0, rem=1.0)
    assert x8 == 0.0 and x10 == 0.0


@pytest.mark.skipif(not COLD_2YR_DB.is_file(), reason="External 2yr GFS cold DB not mounted")
def test_real_overlap_parity_zero_grib_residue_and_idempotency(tmp_path: Path) -> None:
    db = tmp_path / "parity_sidecar.db"
    run_dt = datetime(2026, 12, 17, 0, 0, tzinfo=timezone.utc)

    def _list_grib(root_d: Path) -> set[str]:
        found = set()
        for pat in ("*.grb", "*.grb2", "*.grib", "*.grib2"):
            for p in root_d.glob(pat):
                found.add(str(p))
        return found

    sys_tmp = Path(tempfile.gettempdir())
    before_tmp = _list_grib(sys_tmp)
    before_sb = _list_grib(tmp_path)

    rec1 = gfs_live.ingest_gfs_run_incremental(
        db, run_dt, steps=(24,), workers=4,
        historical_asof_mode=True,
        seed_cells_from_cold_db=COLD_2YR_DB,
        prune_retention_days=None,
    )
    assert rec1.status == "OK"
    assert rec1.steps_ok == 1
    assert rec1.rows_written == 49
    assert rec1.published_at_utc == "2026-12-17T04:00:00Z"
    assert _list_grib(sys_tmp) - before_tmp == set()
    assert _list_grib(tmp_path) - before_sb == set()

    con_new = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con_old = sqlite3.connect(f"file:{COLD_2YR_DB}?mode=ro", uri=True)
    try:
        new_map = {
            r[0]: r[1:]
            for r in con_new.execute(
                "SELECT station_id, t925_c, t850_c, t700_c, blh_m FROM gfs025_upper_air_live "
                "WHERE run_utc='2026-12-17T00:00:00Z' AND lead_h=24"
            ).fetchall()
        }
        old_map = {
            r[0]: r[1:]
            for r in con_old.execute(
                "SELECT station_id, t925_c, t850_c, t700_c, blh_m FROM gfs025_upper_air "
                "WHERE run_init_utc='2026-12-17T00:00:00Z' AND forecast_hour=24"
            ).fetchall()
        }
    finally:
        con_new.close()
        con_old.close()

    assert len(new_map) == 49
    assert set(new_map.keys()) == set(old_map.keys())
    max_abs_diff = 0.0
    for st in new_map:
        for v_new, v_old in zip(new_map[st], old_map[st]):
            max_abs_diff = max(max_abs_diff, abs(float(v_new) - float(v_old)))
    assert max_abs_diff < 1e-6

    rec2 = gfs_live.ingest_gfs_run_incremental(
        db, run_dt, steps=(24,), workers=4,
        historical_asof_mode=True,
        seed_cells_from_cold_db=COLD_2YR_DB,
        prune_retention_days=None,
    )
    assert rec2.status == "OK_IDEMPOTENT_SKIP"
    assert rec2.skipped_idempotent is True
    assert rec2.rows_written == 0


def test_zero_station_hardcoding_and_non_ssot_isolation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    mod_path = ROOT / "bayes_basket_target" / "gfs025_upper_air_live_stream.py"
    tree = ast.parse(mod_path.read_text())
    canonical_49 = set(gfs_live.load_canonical_49_stations())
    hits = [
        (getattr(n, "lineno", 0), n.value)
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in canonical_49
    ]
    assert hits == []
    # Default live DB MUST be an isolated sidecar, NEVER the main SSOT DB
    assert gfs_live.DEFAULT_LIVE_DB.name == "gfs025_upper_air_live.db"
    assert gfs_live.DEFAULT_LIVE_DB != gfs_live.SSOT_RO_DB
    custom = tmp_path / "override_gfs.db"
    monkeypatch.setenv("PM_GFS025_LIVE_DB", str(custom))
    assert gfs_live.default_live_db_path() == custom


def test_daemon_non_ssot_hook_and_cli_compile() -> None:
    daemon_src = (ROOT / "scripts" / "weather_basket_yes_daemon.py").read_text()
    ast.parse(daemon_src)
    assert "GFS025_UPPER_AIR_CHECK_SEC" in daemon_src
    assert "gfs025_upper_air_executor" in daemon_src
    assert "gfs025_upper_air_live_stream.refresh_latest_gfs025_sidecar" in daemon_src
    assert '"gfs025_upper_air_executor"' in daemon_src

    cli_src = (ROOT / "scripts" / "fetch_gfs025_upper_air_live.py").read_text()
    ast.parse(cli_src)
    assert "refresh_latest_gfs025_sidecar" in cli_src


def test_hpbl_first_packet_cold_start_no_kelvin_race(tmp_path: Path) -> None:
    """Regression guard: cold Idx49Decoder receiving HPBL:surface [m] before TMP [K] must never hit
    a Kelvin range assertion and must derive the bit-exact same idx49 as TMP-first cold start."""
    run_dt = datetime(2026, 12, 17, 0, 0, tzinfo=timezone.utc)
    pool = gfs_live.build_http_pool(maxsize=4)
    getter = gfs_live.make_urllib3_getter(pool)
    try:
        db = tmp_path / "cold_hpbl_first.db"
        con = gfs_live.init_sidecar_db(db)
        try:
            stations, grid_pts = gfs_live.resolve_or_load_station_grid_cells(
                con,
                getter,
                run_dt,
                seed_from_cold_db=COLD_2YR_DB if COLD_2YR_DB.is_file() else None,
            )
        finally:
            con.close()
        p_urls = gfs_live.gfs_step_urls(run_dt, 24)
        idx_urls = tuple((p, u + ".idx") for p, u in p_urls)
        idx_raw, _, _, _ = gfs_live.fetch_bytes_with_failover(
            getter, idx_urls, cap_bytes=gfs_live.MAX_INDEX_BYTES
        )
        assert idx_raw is not None
        spans = gfs_live.parse_gfs_idx_core_spans(idx_raw.decode("utf-8", "replace"))
        assert "blh" in spans and "t850" in spans
        hpbl_rng = gfs_live.format_byte_range(*spans["blh"])
        tmp_rng = gfs_live.format_byte_range(*spans["t850"])
        hpbl_msg, _, _, _ = gfs_live.fetch_bytes_with_failover(
            getter, p_urls, headers={"Range": hpbl_rng}, cap_bytes=gfs_live.MAX_MESSAGE_BYTES
        )
        tmp_msg, _, _, _ = gfs_live.fetch_bytes_with_failover(
            getter, p_urls, headers={"Range": tmp_rng}, cap_bytes=gfs_live.MAX_MESSAGE_BYTES
        )
        assert hpbl_msg is not None and tmp_msg is not None
    finally:
        pool.clear()

    dec_hpbl_first = gfs_live.Idx49Decoder(stations, grid_pts)
    blh_vals_1 = dec_hpbl_first.decode_49(hpbl_msg)
    t850_vals_1 = dec_hpbl_first.decode_49(tmp_msg)

    dec_tmp_first = gfs_live.Idx49Decoder(stations, grid_pts)
    t850_vals_2 = dec_tmp_first.decode_49(tmp_msg)
    blh_vals_2 = dec_tmp_first.decode_49(hpbl_msg)

    assert len(blh_vals_1) == 49
    assert all(v >= 0.0 for v in blh_vals_1)
    assert dec_hpbl_first._idx49 == dec_tmp_first._idx49
    assert blh_vals_1 == blh_vals_2
    assert t850_vals_1 == t850_vals_2


def test_mos_prefix_acceptance_enables_gfs_upper_air_for_v36_and_all_v31_plus_profiles() -> None:
    """P0 Regression guard: mos_prefix_acceptance must NEVER silently skip GFS upper-air
    lookup for v36 (or any future v31+ supported feature profile)."""
    from bayes_basket_target import seb_bayes_p1 as seb_p1

    src = (ROOT / "bayes_basket_target" / "mos_prefix_acceptance.py").read_text(encoding="utf-8")
    ast.parse(src)
    assert "SUPPORTED_FEATURE_PROFILES" in src
    assert "eff_seb_fp not in _pre_v31_fps" in src
    pre_v31 = {
        seb_p1.FEATURE_PROFILE_LEGACY_V28,
        seb_p1.FEATURE_PROFILE_V29_SMOOTH_W1BCD,
        seb_p1.FEATURE_PROFILE_V30_P3D_PURE_NO_GPM,
    }
    assert seb_p1.FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1 in seb_p1.SUPPORTED_FEATURE_PROFILES
    assert seb_p1.FEATURE_PROFILE_V36_WN3_T4_ABC_EF_S1B_K1 not in pre_v31
    assert seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1 not in pre_v31
    assert seb_p1.FEATURE_PROFILE_V35_WN3_T4_ABC_S1B_K1 not in pre_v31



