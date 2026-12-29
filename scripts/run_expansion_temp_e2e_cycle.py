#!/usr/bin/env python3
"""Single-Writer End-to-End Closed-Loop Runtime Cycle for Expansion Temperature Markets.

Executes all 7 production stages sequentially in a single bounded-memory process (`OMP_NUM_THREADS=1`):
  1. Fresh L2 Check: Ensures official 5-min CLOB L2 archive is fresh (`<= 270s` old; refreshes if stale).
  2. Market Registry Sync: Syncs active & historical scopes into `/Users/xiong/weather_hot/expansion_temp_ssot.db`
     (plus one-time bootstrap of recently closed `D-1/D-2` Polymarket `lowest-temperature` contracts so
     official settlement truth reconciliation runs live from Day 1).
  3. Causal Daily Model Fit: Ensures today's strict `< today` rolling-60d 4-layer `Daily T_min` artifact
     is fitted and verified (`sign_violations == 0`).
  4. Track I Live Envelope Serving: Serves `P0_TMIN` & `P1_TMIN` envelopes across all active listed city-days.
  5. Track II Live Envelope Serving: Serves `P1_GISS` envelopes across all active `NASA GISS` contracts
     (`ERA5 2t_global` + 6-ensemble 15d global delta trajectory + causal EWMA `ERSSTv5` drift).
  6. Downstream Execution & Gateway Contract Bridge: Evaluates Shannon-entropy-braked Kelly hurdles,
     sub-hourly MADIS/ASOS soft-undercut guards, walks multi-level L2 books, validates exact
     `order_submission.build_place_order_payload` contracts, and records `SHADOW_FILLED` (or authorized
     live `ClobOrderServiceClient`) intents.
  7. Official Finality Truth & PnL Reconciliation + Monitor Sidecar Emit: Settles closed scopes on next-day
     first-routine-METAR / GISS release and atomically updates `expansion_temp_monitor_v1.json` & `.html`.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

import httpx

ROOT = Path(__file__).resolve().parents[1]
HOT = Path("/Users/xiong/weather_hot")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from archive_expansion_temp_l2_frames import (  # noqa: E402
    ARCHIVE_DIR as DEFAULT_L2_ARCHIVE_DIR,
    _candidate_proxies,
    archive_expansion_once,
    load_fleet_city_bindings,
    parse_lowest_temp_slug,
)
from bayes_basket_target.expansion_temp_pipeline import (  # noqa: E402
    DEFAULT_EXPANSION_SSOT_DB,
    DEFAULT_LANES_CONFIG_PATH,
    ensure_daily_tmin_causal_artifact,
    evaluate_and_execute_expansion_lanes,
    load_expansion_lanes_config,
    materialize_closed_truth_and_reconcile_pnl,
    open_expansion_ssot,
    serve_live_daily_tmin_envelopes,
    serve_live_macro_giss_envelopes,
    sync_registry_and_latest_books,
)
from bayes_basket_target.macro_giss_loti import (  # noqa: E402
    daily_anomalies_1951_1980_hundredths,
    parse_era5_climatepulse_csv,
)
from update_expansion_temp_monitor_sidecar import (  # noqa: E402
    DEFAULT_HTML_OUT,
    DEFAULT_JSON_OUT,
    ERA5_2T_URL,
    GISS_CACHE_DIR,
    GISS_URL,
    _fetch_text_cached,
    extract_global_ensemble_15d_trajectory_hundredths,
    write_monitor_sidecar,
)


def _seed_recent_closed_tmin_scopes_if_empty(
    ssot_conn: sqlite3.Connection,
    *,
    city_bindings: dict[str, dict[str, str]],
    now_utc: datetime,
) -> int:
    """Bootstrap recently settled `lowest-temperature` contracts once so truth finalization is exercised live."""
    truth_cnt = int(ssot_conn.execute("SELECT COUNT(*) FROM expansion_settlement_truth").fetchone()[0])
    if truth_cnt > 0:
        return 0

    seeded = 0
    rows_to_insert = []
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    for px in _candidate_proxies():
        try:
            with httpx.Client(
                proxy=px,
                trust_env=False,
                timeout=15.0,
                headers={"Accept": "application/json", "User-Agent": "weather-exp-e2e/1"},
            ) as cl:
                r = cl.get(
                    "https://gamma-api.polymarket.com/public-search",
                    params={"q": "lowest temperature in", "events_status": "closed", "limit_per_type": 40},
                )
                r.raise_for_status()
                events = (r.json() or {}).get("events") or []
                for ev in events:
                    slug = str(ev.get("slug") or "").strip().lower()
                    parsed = parse_lowest_temp_slug(slug)
                    if parsed is None:
                        continue
                    city_slug, ev_date = parsed
                    bind = city_bindings.get(city_slug)
                    if bind is None:
                        continue
                    mkts = ev.get("markets") or []
                    b_meta = []
                    for idx, m in enumerate(mkts):
                        lbl = str(m.get("groupItemTitle") or m.get("question") or "").strip()
                        raw_toks = m.get("clobTokenIds")
                        toks = json.loads(raw_toks) if isinstance(raw_toks, str) else (raw_toks or [])
                        if lbl and toks:
                            b_meta.append({
                                "bucket_index": idx,
                                "bucket": lbl,
                                "yes_token_id": str(toks[0]),
                                "tick_size": 0.01,
                            })
                    if len(b_meta) >= 5:
                        rows_to_insert.append((
                            "DAILY_TMIN",
                            bind["station_id"],
                            ev_date,
                            slug,
                            bind["settlement_timezone"],
                            bind["settlement_unit"],
                            json.dumps(b_meta, ensure_ascii=False),
                            now_iso,
                        ))
                break
        except Exception:
            continue

    if rows_to_insert:
        with ssot_conn:
            ssot_conn.executemany(
                """
                INSERT OR IGNORE INTO expansion_market_registry (
                    market_family, scope_id, event_key, event_slug,
                    settlement_timezone, settlement_unit, buckets_json, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
        seeded = len(rows_to_insert)
    return seeded


def run_e2e_cycle(
    *,
    ssot_db_path: Path = DEFAULT_EXPANSION_SSOT_DB,
    l2_archive_dir: Path = DEFAULT_L2_ARCHIVE_DIR,
    lanes_config_path: Path = DEFAULT_LANES_CONFIG_PATH,
    giss_cache_dir: Path = GISS_CACHE_DIR,
    monitor_json_out: Path = DEFAULT_JSON_OUT,
    monitor_html_out: Path = DEFAULT_HTML_OUT,
    skip_l2_refresh: bool = False,
) -> dict[str, Any]:
    t0 = time.time()
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    # 1) Refresh L2 archive if missing or older than 270 seconds
    l2_refreshed = False
    status_p = l2_archive_dir / "expansion_temp_latest_status.json"
    need_l2 = True
    if status_p.is_file():
        try:
            st_doc = json.loads(status_p.read_text(encoding="utf-8"))
            upd_s = str(st_doc.get("updated_at_utc") or "")
            if upd_s:
                age_s = (now_utc - datetime.fromisoformat(upd_s.replace("Z", "+00:00"))).total_seconds()
                need_l2 = age_s > 270.0
        except Exception:
            need_l2 = True
    if need_l2 and not skip_l2_refresh:
        archive_expansion_once(archive_dir=l2_archive_dir)
        l2_refreshed = True
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    city_bindings = load_fleet_city_bindings()
    all_stations_tz_unit: dict[str, tuple[str, str]] = {
        info["station_id"]: (info["settlement_timezone"], info["settlement_unit"])
        for info in city_bindings.values()
    }

    ssot_conn = open_expansion_ssot(ssot_db_path)
    try:
        # 2) Sync active + historical registry scopes & latest L2 books
        slot_utc, latest_books = sync_registry_and_latest_books(
            ssot_conn, l2_archive_dir=l2_archive_dir, now_iso=now_iso
        )
        seeded_closed = _seed_recent_closed_tmin_scopes_if_empty(
            ssot_conn, city_bindings=city_bindings, now_utc=now_utc
        )

        # Scope daily causal fit strictly to the registered DAILY_TMIN fleet cities (24 ICAO cities)
        tmin_stations = {
            str(r[0])
            for r in ssot_conn.execute(
                "SELECT DISTINCT scope_id FROM expansion_market_registry WHERE market_family='DAILY_TMIN'"
            ).fetchall()
        }
        stations_tz_unit = {
            st: tz_u for st, tz_u in all_stations_tz_unit.items() if (not tmin_stations or st in tmin_stations)
        }

        # 3) Fit or load today's strict `< today` rolling-60d causal Daily T_min artifact
        artifact = ensure_daily_tmin_causal_artifact(
            ssot_conn, stations_tz_unit=stations_tz_unit, now_utc=now_utc
        )

        # 4) Serve live Track I (`P0_TMIN` & `P1_TMIN`) envelopes
        n_tmin_env = serve_live_daily_tmin_envelopes(
            ssot_conn, latest_books=latest_books, artifact=artifact, now_utc=now_utc
        )

        # 5) Serve live Track II (`P1_GISS`) envelopes
        giss_text = _fetch_text_cached(GISS_URL, giss_cache_dir / "GLB.Ts+dSST.txt")
        era5_text = _fetch_text_cached(ERA5_2T_URL, giss_cache_dir / "era5_daily_series_2t_global.csv")
        anom_2t = daily_anomalies_1951_1980_hundredths(parse_era5_climatepulse_csv(era5_text))
        era5_latest = max(d for d in anom_2t if d <= now_utc.date() - timedelta(days=2))
        nwp_traj_01c, _nwp_meta = extract_global_ensemble_15d_trajectory_hundredths(
            as_of_utc=now_utc,
            era5_anchor_date=era5_latest,
            era5_anchor_anom_01c=anom_2t[era5_latest],
        )
        n_giss_env = serve_live_macro_giss_envelopes(
            ssot_conn,
            latest_books=latest_books,
            giss_text=giss_text,
            era5_2t_text=era5_text,
            nwp_traj_01c=nwp_traj_01c,
            now_utc=now_utc,
        )

        # 6) Downstream execution & production gateway contract bridge
        lanes_cfg = load_expansion_lanes_config(lanes_config_path)
        exec_res = evaluate_and_execute_expansion_lanes(
            ssot_conn,
            slot_utc=slot_utc or now_iso[:16] + "Z",
            latest_books=latest_books,
            lanes_config=lanes_cfg,
            now_utc=now_utc,
        )

        # 7) Finalize closed settlement truths & reconcile shadow/live PnL
        settle_res = materialize_closed_truth_and_reconcile_pnl(
            ssot_conn,
            now_utc=now_utc,
            lanes_config=lanes_cfg,
            giss_text=giss_text,
        )
    finally:
        ssot_conn.close()

    # 8) Atomically emit updated read-only monitor JSON & standalone HTML sidecars
    mon_payload = write_monitor_sidecar(
        json_out=monitor_json_out,
        html_out=monitor_html_out,
        expansion_ssot_db=ssot_db_path,
        lanes_config_path=lanes_config_path,
    )

    # 9) Best-effort hot-reinflate of `tmp/cal_dashboard.html` so open browser tabs live-sync every 5m
    board_reinflated = False
    board_target = ROOT / "tmp" / "cal_dashboard.html"
    if ssot_db_path == DEFAULT_EXPANSION_SSOT_DB and board_target.is_file():
        try:
            import subprocess  # noqa: PLC0415

            r_proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "calibration_dashboard.py"), "--reinflate", str(board_target)],
                capture_output=True,
                text=True,
                timeout=25.0,
                check=False,
            )
            board_reinflated = r_proc.returncode == 0
        except Exception:
            board_reinflated = False

    return {
        "ok": True,
        "ran_at_utc": now_iso,
        "slot_utc": slot_utc,
        "l2_refreshed_inline": l2_refreshed,
        "active_books": len(latest_books),
        "seeded_closed_scopes": seeded_closed,
        "artifact_key": artifact.get("artifact_key"),
        "trained_through_date": artifact.get("trained_through_date"),
        "n_closed_station_days": artifact.get("n_closed_station_days"),
        "sign_violations": artifact.get("sign_violations"),
        "tmin_envelopes_served": n_tmin_env,
        "giss_envelopes_served": n_giss_env,
        "execution": exec_res,
        "settlement": settle_res,
        "l2_slots_accumulated": mon_payload["l2_archiver"]["slots_accumulated"],
        "board_reinflated": board_reinflated,
        "elapsed_s": round(time.time() - t0, 3),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Run one complete E2E closed-loop cycle for expansion temperature lanes.")
    ap.add_argument("--ssot-db", type=Path, default=DEFAULT_EXPANSION_SSOT_DB)
    ap.add_argument("--l2-archive-dir", type=Path, default=DEFAULT_L2_ARCHIVE_DIR)
    ap.add_argument("--lanes-config", type=Path, default=DEFAULT_LANES_CONFIG_PATH)
    ap.add_argument("--skip-l2-refresh", action="store_true")
    args = ap.parse_args()

    res = run_e2e_cycle(
        ssot_db_path=args.ssot_db,
        l2_archive_dir=args.l2_archive_dir,
        lanes_config_path=args.lanes_config,
        skip_l2_refresh=args.skip_l2_refresh,
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
