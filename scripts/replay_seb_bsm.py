"""Closed-day, read-only paired replay against issued MOS v10 envelopes.

Run with .venv/bin/python -m scripts.replay_seb_bsm --start YYYY-MM-DD --end YYYY-MM-DD --output path.json.
Use retained production receipts or reconstruct the METAR-only prefix from bounded as-of archives.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
from dataclasses import asdict
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from zoneinfo import ZoneInfo

import numpy as np

from bayes_basket_target.forecast_precip_asof import resolve_precip_hourly_as_of
from bayes_basket_target.canonical_contract import FORMAL_TRUTH_LANES_SQL
from bayes_basket_target.contracts import ContractError, ProbabilityEnvelope
from bayes_basket_target.mos_forecast_reference import hourly_axis, read_forecast
from bayes_basket_target.mos_increment_likelihood import finite_geometry
from bayes_basket_target.mos_native_shape import validate_native_shape_evidence
from bayes_basket_target.mos_prefix_acceptance import awc_prefix
from bayes_basket_target.physical_increment_evidence import instant, number, verify
from bayes_basket_target.physical_source_receipts import PhysicalSourceStore, _memory
from bayes_basket_target.seb_bsm import (
    HourlyForecast, ObservationFrame, PriorConfig, SEBBSMEngine, TerrainArchetype, build_preset_profile,
)
from bayes_basket_target.seb_bsm.gates_regimes import ALL_REGIME_KEYS
from bayes_basket_target.seb_bsm.terrain_profiles import load_terrain_profiles_json
from bayes_basket_target.seb_bsm.l2_swr import match_l2_swr, match_l2_swr_with_time
from bayes_basket_target.seb_bsm.seb_physics import interpolate_hourly_forecast
from bayes_basket_target.seb_bsm.upper_air import load_upper_air_as_of
from bayes_basket_target.station_day_board import _solar_elevation_deg
from bayes_basket_target.station_day_ladder import settled_rung

REGIME_KEYS = ALL_REGIME_KEYS

ROOT = Path(__file__).resolve().parents[1]
STORE = PhysicalSourceStore(ROOT / 'data/physical_increment_evidence')
LIMIT_BYTES = 4 * 1024**2
ARCTYPES = ROOT / 'config/stations/station_archetypes_and_regimes_v1.json'
PROFILES_V2_2 = ROOT / 'config/stations/seb_bsm_station_profiles_v2_2.json'
HEIGHTS = ROOT / 'data/runtime/listing_forecast_f_terrain_v1.json'
CHECKPOINT = re.compile(rb'"checkpoint_id":"(p1_mos_[0-9a-f]+)"')
P0_NGR_RULE_RE = re.compile(r'^p0_ngr_v(\d+)(?:_\d+)*$')


def is_supported_p0_ngr_rule(rule) -> bool:
    """Accept p0_ngr_v10+ (including v17, v17_4, v18...) while failing closed on legacy/invalid rules."""
    if not isinstance(rule, str):
        return False
    match = P0_NGR_RULE_RE.match(rule.strip())
    return match is not None and int(match.group(1)) >= 10


def require(condition, reason):
    if not condition:
        raise ContractError(reason)


def bounded_json(path):
    with path.open('rb') as f:
        data = f.read(LIMIT_BYTES + 1)
    require(len(data) <= LIMIT_BYTES, 'input_byte_cap')
    return json.loads(data)


def readonly(filename):
    require(sqlite3.sqlite_version_info >= (3, 51, 3), 'sqlite_version')
    conn = sqlite3.connect((ROOT / 'data' / filename).resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    conn.execute('PRAGMA mmap_size=0')
    conn.execute('PRAGMA cache_size=-4096')
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, LIMIT_BYTES)
    return conn


def receipt_index(issued=None):
    evidence_dir = ROOT / 'data/mos_bayes_production/evidence'
    if issued is None:
        index = {}
        with os.scandir(evidence_dir) as entries:
            for n, entry in enumerate(entries):
                require(n < 40000, 'receipt_directory_cap')
                if not entry.name.endswith('.json'):
                    continue
                try:
                    with open(entry.path, 'rb') as f:
                        head = f.read(8192)
                except FileNotFoundError:
                    continue
                match = CHECKPOINT.search(head)
                if match:
                    index[match[1].decode()] = Path(entry.path)
        return index

    # Check SSD O(1) checkpoint index first (with identical 8KB CHECKPOINT header verification)
    found, remaining = {}, []
    cp_idx_path = Path.home() / 'weather_hot' / 'mos_evidence_checkpoint_index.jsonl'
    cp_map = {}
    if cp_idx_path.is_file():
        try:
            with cp_idx_path.open('rb') as fh:
                for raw in fh:
                    if not raw.endswith(b'\n'):
                        continue
                    try:
                        rec = json.loads(raw)
                    except ValueError:
                        continue
                    cp, fname = rec.get('cp'), rec.get('file')
                    if isinstance(cp, str) and isinstance(fname, str) and fname.endswith('.json'):
                        cp_map[cp] = fname
        except OSError:
            cp_map = {}
    for row in issued:
        key = row['checkpoint_id']
        fname = cp_map.get(key)
        if fname:
            cand = evidence_dir / fname
            try:
                with cand.open('rb') as f:
                    match = CHECKPOINT.search(f.read(8192))
                if match and match[1].decode() == key:
                    found[key] = cand
                    continue
            except OSError:
                pass
        remaining.append(row)
    if not remaining:
        return found

    # Fast mtime-indexed lookup for targeted checkpoints (identical verification via CHECKPOINT header).
    entries = []
    with os.scandir(evidence_dir) as files:
        for n, f in enumerate(files):
            require(n < 65536, 'receipt_directory_cap')
            if f.name.endswith('.json'):
                try:
                    entries.append((f.stat().st_mtime, Path(f.path)))
                except FileNotFoundError:
                    continue
    entries.sort()
    times = [t for t, _ in entries]
    headers = {}
    for row in remaining:
        key = row['checkpoint_id']
        candidates = {}
        for field in ('decision_at_utc', 'created_at'):
            ts = instant(row[field]).timestamp()
            pos = bisect_left(times, ts)
            for t, path in entries[max(0, pos - 16):pos + 16]:
                candidates[path] = min(abs(t - ts), candidates.get(path, float('inf')))
        for path in sorted(candidates, key=candidates.get):
            if path not in headers:
                try:
                    with path.open('rb') as f:
                        match = CHECKPOINT.search(f.read(8192))
                except FileNotFoundError:
                    match = None
                headers[path] = match[1].decode() if match else None
            if headers[path] == key:
                found[key] = path
                break
    return found


@lru_cache(maxsize=256)
def night_normal(archive, station, day, zone):
    # Recent seasonal baseline using reports actually committed before the target day.
    start = hourly_axis(day, zone)[0]
    earlier = start - timedelta(days=30)
    minima = defaultdict(dict)
    rows = archive.execute(
        'SELECT valid_at,reported_temperature_c,canonical_committed_at FROM reported_trajectory_observations '
        "WHERE station_id=? AND source_lane='awc' AND report_type='METAR' AND correction_suspected=0 "
        'AND valid_at>=? AND valid_at<? ORDER BY valid_at LIMIT 8193',
        (station, earlier.strftime('%Y-%m-%dT%H:%M:%S'), start.strftime('%Y-%m-%dT%H:%M:%S')),
    )
    for i, r in enumerate(rows):
        require(i < 8192, 'night_history_cap')
        at = instant(r['valid_at']).astimezone(ZoneInfo(zone))
        if at.hour <= 8 and instant(r['canonical_committed_at']) < start:
            h = minima[at.date()]
            h[at.hour] = min(h.get(at.hour, math.inf), number(r['reported_temperature_c']))
    valid = [min(hours.values()) for hours in minima.values() if len(hours) >= 6]
    require(len(valid) >= 10, 'insufficient_pre_day_night_history')
    return float(np.mean(valid)), len(valid)


@lru_cache(maxsize=256)
def previous_day_rain(conn, station, day, zone):
    axis = hourly_axis(day, zone)
    cutoff = (axis[0] - timedelta(microseconds=1)).isoformat()
    _, receipt = resolve_precip_hourly_as_of(conn, station_id=station, local_date=day, cutoff_utc=cutoff)
    require(receipt['state'] == 'RESOLVED', 'no_rain_version_by_previous_day_end')
    row = conn.execute(
        'SELECT hourly_precip_mm_json FROM calibration_station_forecast_precip_hourly_version '
        "WHERE station_id=? AND local_date=? AND settlement_timezone=? AND capture_mode='forward' "
        "AND source_id='OPEN_METEO_MODEL_FORECAST' AND content_sha256=?",
        (station, day, zone, receipt['content_sha256']),
    ).fetchone()
    require(row is not None, 'rain_version_scope_mismatch')
    values = json.loads(row[0])
    require(set(values) == {f'{h:02}' for h in range(24)}, 'incomplete_rain_axis')
    rain = [number(values[f'{h:02}']) for h in range(24)]
    require(min(rain) >= 0, 'negative_forecast_rain')
    return rain, receipt['content_sha256']


@lru_cache(maxsize=1)
def _causal_station_profiles():
    if not PROFILES_V2_2.is_file():
        return None, {}
    raw = bounded_json(PROFILES_V2_2)
    built = raw.get('metadata', {}).get('built_at_utc')
    built_at = instant(built) if built else None
    return built_at, load_terrain_profiles_json(PROFILES_V2_2)


def preset(station, meta, elev, *, cut=None):
    built_at, calibrated = _causal_station_profiles()
    if station in calibrated and (cut is None or (built_at is not None and built_at <= cut)):
        return calibrated[station]
    group = meta['archetype']
    if station in ('KDEN', 'KBKF', 'ZBAA'):
        kind = 'PIEDMONT_FOEHN'
    elif group.startswith('G1'):
        kind = 'BASIN_VALLEY'
    elif meta['coastal_sea_breeze'] or group.startswith('G2'):
        kind = 'COASTAL_MARINE'
    elif elev >= 1100 or group.startswith('G3') or abs(meta['latitude']) <= 18:
        kind = 'TROPICAL_HIGHLAND'
    else:
        kind = 'OPEN_PLAIN'
    return build_preset_profile(station, TerrainArchetype(kind), meta['latitude'], elev)


def ladder_probabilities(samples, geom, proof, *, tail_eps: float = 0.004):
    ordered = geom['ordered_buckets']
    edges = [geom['bucket_intervals_c'][k][1] for k in ordered[:-1]]
    require(geom['bucket_intervals_c'][ordered[0]][0] is None
            and geom['bucket_intervals_c'][ordered[-1]][1] is None, 'open_tails_required')
    require(np.isfinite(samples).all() and len(samples) > 0, 'invalid_mc_samples')
    idx = np.searchsorted(edges, np.maximum(samples, number(proof['hard_bound_c'])), side='right')
    # Apply the identical production (including boundary epsilon) hard exclusion.
    excluded = proof['excluded_buckets']
    require(excluded == ordered[:len(excluded)] and len(excluded) < len(ordered), 'invalid_exclusions')
    n_excl = len(excluded)
    p = np.bincount(np.maximum(idx, n_excl), minlength=len(ordered)) / len(samples)
    # Only mix tiny heavy-tail protection onto live buckets (>= n_excl); eliminated buckets stay exact 0.0.
    n_live = len(ordered) - n_excl
    if tail_eps > 0.0 and n_live > 1:
        decay = 0.5 ** np.arange(n_live, dtype=float)
        decay /= decay.sum()
        p = p.copy()
        p[:n_excl] = 0.0
        p[n_excl:] = (1.0 - tail_eps) * p[n_excl:] + tail_eps * decay
    return p


def scores(probs, i, centers):
    p = np.asarray(probs, dtype=float)
    require(np.isfinite(p).all() and min(p) >= 0 and abs(p.sum()-1) < 1e-7, 'invalid_vector')
    dif = np.cumsum(p)[:-1] - (np.arange(len(p)-1) >= i)
    return {'logloss': -math.log(max(1e-12, p[i])), 'crps_c': float(np.dot(np.diff(centers), dif*dif)),
            'zero_hit': bool(p[i] == 0)}


_FORECAST_CACHE = {}


def cached_read_forecast(key, station, day, zone, axis, cut):
    ck = (key, station, day, zone)
    hit = _FORECAST_CACHE.get(ck)
    if hit is not None and cut >= hit[0]:
        return hit[1], hit[2]
    fc, rec = read_forecast(STORE, key, station, day, zone, axis, cut,
                            required_fields=('dew_c', 'rh_pct', 'sw', 'cloud_pct'))
    if len(_FORECAST_CACHE) > 256:
        _FORECAST_CACHE.clear()
    _FORECAST_CACHE[ck] = (cut, fc, rec)
    return fc, rec


def retained_inputs(doc):
    env, s = doc['envelope'], doc['source']
    station, day, zone = env['station_id'], env['event_date'], env['settlement_timezone']
    prefix, req = s['prefix'], s['prefix_request']
    cut = instant(prefix['as_of_utc'])
    axis = hourly_axis(day, zone)
    ceiling = instant(prefix['observation_valid_ceiling_utc'])
    require(prefix['complete_prefix_verified'] and cut <= instant(env['decision_at_utc'])
            and ceiling <= cut and instant(s['reference']['committed_at_utc']) <= cut, 'prefix_cutoff')
    shape = validate_native_shape_evidence(s['native_shape_evidence'], station_id=station, event_date=day,
            settlement_timezone=zone, as_of_utc=prefix['as_of_utc'], computed_at_utc=s['computed_at_utc'])
    fc, rec = cached_read_forecast(s['forecast_key'], station, day, zone, axis, cut)
    require(rec['fact']['content_sha256'] == prefix['forecast_fact_content_sha256'], 'forecast_identity')
    rows, _, _ = awc_prefix(req['awc_evidence'], station=station, event_date=day, zone=zone, cutoff=cut,
                            computed_at=instant(prefix['computed_at_utc']))
    raw = {r['observation_id']:r['raw_text'] for r in req['awc_evidence']['rows']}
    rows = [r for r in rows if r['valid_at'] <= ceiling]
    require(rows and len(rows) == prefix['all_settling_report_count'], 'observation_prefix_mismatch')
    sat = {}
    manifest = s.get('satellite_manifest') or {}
    if prefix['swr_evidence']:
        clocks = manifest.get('observed_durable_at_utc', [])
        if isinstance(clocks,str): clocks=[clocks]
        # Republisher manifests can hold a single fact with all hours. Use its durable commit too.
        if not clocks:
            clocks=[STORE.load(k,verify_raw=False)['commit']['observed_durable_at_utc'] for k in req['swr_keys']]
        require(clocks and all(instant(t)<=cut for t in clocks), 'late_satellite')
        for v in prefix['swr_evidence'].values():
            end=instant(v['valid_end_utc'])
            require(end<=cut and v['unit']=='W m-2' and v['time_kind']=='interval_mean', 'invalid_satellite_interval')
            sat[end]=number(v['value'])
    return env, prefix['forecast_tmax_c'], shape, fc, rows, raw, sat, doc['hard_bound_reference']


@lru_cache(maxsize=3)
def day_export(station, day, zone):
    from bayes_basket_target.mos_production_sources import DEFAULT_PROJECTION, _awc_child
    midnight = hourly_axis(day,zone)[0]
    # Export a closed day once. awc_prefix checks every real arrival clock again at each cutoff.
    stamp = lambda at: at.isoformat(timespec='milliseconds').replace('+00:00','Z')
    return _awc_child(dict(archive_db=str(ROOT/'data/archive.db'),projection=bounded_json(DEFAULT_PROJECTION),
        station_id=station,day_start_utc=stamp(midnight),
        export_as_of_utc=stamp(midnight+timedelta(days=1,seconds=1))))


@lru_cache(maxsize=1)
def native_db():
    from bayes_basket_target.regional_point_store import attach_regional_point_store
    db=readonly('bayes_basket_target_ssot.db')
    db.execute('PRAGMA query_only=OFF')  # allow TEMP view; both database files remain mode=ro
    attach_regional_point_store(db,read_only=True,required=True)
    db.execute('PRAGMA query_only=ON')
    return db


@lru_cache(maxsize=1)
def skill_table():
    from bayes_basket_target.mos_native_shape import DEFAULT_SKILL_PATH,load_shape_skill_mae
    return instant(bounded_json(DEFAULT_SKILL_PATH)['fitted_at_utc']),load_shape_skill_mae()


def reconstruct_inputs(conn, key, meta):
    """Recover METAR-only hours from durable source archives when a short-lived receipt was pruned."""
    from bayes_basket_target.mos_bayes_runtime import _envelope
    from bayes_basket_target.mos_native_shape import extract_native_shape_from_conn
    from bayes_basket_target.mos_production_sources import _cache_path
    from bayes_basket_target.station_registry import station_coordinates

    row=conn.execute('SELECT * FROM basket_probability_envelope WHERE checkpoint_id=?',(key,)).fetchone()
    require(row is not None,'missing_envelope')
    # Inspect the small unexpanded mode before fetching any shared lineage documents.
    compact=json.loads(row['lineage_json'])
    require(compact['mos_bayes_evidence_mode']=='METAR_ONLY_NO_SAT','full_sat_receipt_not_retained')
    env=_envelope(conn,row).to_dict()
    line=env['lineage']
    update=json.loads(line['mos_bayes_update_json'])
    cut=instant(update['prefix_as_of_utc'])
    station,day,zone=env['station_id'],env['event_date'],env['settlement_timezone']
    require(cut<=instant(env['decision_at_utc']) and instant(update['root_committed_at_utc'])<=cut,
            'replay_root_after_cut')
    previous_day_rain(conn,station,day,zone)
    axis=hourly_axis(day,zone)
    hour=update['evidence_hour']
    scope={'station_id':station,'event_date':day,'settlement_timezone':zone,'station':{
        **{k:v for k,v in station_coordinates(station).items() if k in ('latitude','longitude')},
        'settlement_timezone':zone}}
    ptr=bounded_json(_cache_path(ROOT/'data/mos_bayes_production/sources',scope,'d1'))
    verify(ptr,'mos_production_source_cache_v1')
    require(ptr['scope']==scope and ptr['state']=='CAPTURED','missing_d1_binding')
    fc,_=cached_read_forecast(ptr['fact_key'],station,day,zone,axis,cut)
    skill_at,skill=skill_table()
    require(skill and skill_at<=cut,'shape_skill_arrived_after_cut')
    db=native_db()
    shape=extract_native_shape_from_conn(db,station_id=station,event_date=day,settlement_timezone=zone,
          as_of_utc=update['prefix_as_of_utc'],computed_at_utc=update['prefix_computed_at_utc'],
          aggregation_mode=update['shape_aggregation_mode'],skill_mae=skill)
    require(shape['systems_used']==update['native_shape_systems_used'] and
            abs(shape['shape_spread_c_24'][hour]-update['math_receipt']['shape_spread_c'])<1e-5,
            'replayed_shape_differs_from_served')
    # An archived query after the historical cut cannot substantiate actual arrival.
    for row_sha in shape['row_content_sha256s']:
        origin=db.execute('SELECT archive_query_at_utc FROM calibration_regional_point_run WHERE content_sha256=?',
                          (row_sha,)).fetchone()
        require(origin and instant(origin[0])<=cut,'shape_archive_after_cut')
    exp=day_export(station,day,zone)
    reports,_,_=awc_prefix(exp,station=station,event_date=day,zone=zone,cutoff=cut,computed_at=instant(exp['as_of_utc']))
    ceiling=min(cut,axis[hour]+timedelta(minutes=30))
    reports=[r for r in reports if r['valid_at']<=ceiling]
    require(reports,'empty_awc_prefix')
    raw={r['observation_id']:r['raw_text'] for r in exp['rows']}
    return env,update['forecast_tmax_c'],shape,fc,reports,raw,{},update['hard_bound_proof']


def predict(inputs, conn, archive, meta, elevation, *, diagnose=False, upper_air=None, l2_swr_scans=None):
    env, tmax, shape, fc, rows, raw, sat, proof = inputs
    station, day, zone = env['station_id'], env['event_date'], env['settlement_timezone']
    axis = hourly_axis(day, zone)
    ngr = json.loads(env['lineage']['p0_ngr_json'])
    require(is_supported_p0_ngr_rule(ngr.get('rule')), 'p0_version')
    decision_cut = instant(env['decision_at_utc'])
    terrain = preset(station, meta, elevation, cut=decision_cut)
    rain, rain_sha = previous_day_rain(conn, station, day, zone)
    normal, n_nights = night_normal(archive, station, day, zone)
    lat, lon = meta['latitude'], meta['longitude']
    solar = [_solar_elevation_deg(lat, lon, at) for at in axis]
    setting = [h + solar[h]/(solar[h]-solar[h+1]) for h in range(12,23) if solar[h]>=0>solar[h+1]]
    require(len(setting)==1, 'sunset_outside_axis')
    if upper_air is None:
        upper_air = load_upper_air_as_of(station, day, cutoff_utc=instant(env['decision_at_utc']))
    ua_h = (upper_air or {}).get('hourly') or {}
    t850_arr = ua_h.get('t850_c') or [None] * 24
    t700_arr = ua_h.get('t700_c') or [None] * 24
    t925_arr = ua_h.get('t925_c') or [None] * 24
    blh_arr = ua_h.get('blh_m') or [None] * 24
    forecasts = [HourlyForecast(h,solar[h],number(tmax)+number(shape['shape_c_24'][h]),
                    number(f['sw']),number(f['cloud_pct']),number(f['rh_pct']),number(f['dew_c']),rain[h],
                    d1_t850_c=t850_arr[h], d1_t700_c=t700_arr[h], d1_t925_c=t925_arr[h], d1_blh_m=blh_arr[h])
                 for h,f in enumerate(fc)]
    dedicated = ngr.get('station_dedicated') or {}
    # The reclaim term only applies to cold-pool stations with a fitted intercept.
    prior = PriorConfig(station_id=station,rad_z=number(ngr['radiation_standardised']),
                        c0_intercept=number(dedicated.get('c0',0.0)), prior_sigma_c=number(ngr['sd_c']),
                        clim_tmin_c=normal,sunset_hour=setting[0])
    engine = SEBBSMEngine(
        prior,
        forecasts,
        terrain,
        mc_samples=20000,
        random_seed=42,
        event_month=int(day[5:7]),
    )
    timeline = []
    l2_fill_count = 0
    last_low_cloud_pct = None
    for row in rows:
        v, at = row['values'], row['valid_at']
        raw_body = raw[row['observation_id']]
        # End-aligned mean of the latest fully elapsed clock hour.
        end = at.replace(minute=0, second=0, microsecond=0)
        sat_val = sat.get(end)
        sat_src = 'L3' if sat_val is not None else None
        sat_ref_h = None
        if sat_val is not None:
            # fc[h]['sw'] is the preceding-hour mean [h-1, h], matching L3 valid_end_utc = end.
            sat_ref_h = max(0.0, min(23.0, (end - axis[0]).total_seconds() / 3600.0))
        elif l2_swr_scans:
            l2_hit = match_l2_swr_with_time(l2_swr_scans, at)
            if l2_hit is not None:
                l2_dt, sat_val = l2_hit
                sat_src = 'L2_10m'
                l2_fill_count += 1
                # Instantaneous 10m scan at t_scan aligns with preceding-hour mean centered at h - 0.5 -> h = t_scan + 0.5.
                sat_ref_h = max(0.0, min(23.0, (l2_dt - axis[0]).total_seconds() / 3600.0 + 0.5))
        frame = ObservationFrame((at-axis[0]).total_seconds()/3600,number(v['temp_c']),number(v['dew_c']),
                  number(v['rh_pct']),sat_rad_wm2=sat_val,raw_metar=raw_body,sat_ref_hour=sat_ref_h)
        # The issuer uses body temperatures (whole degrees) for this AWC prefix.
        # METAR precipitation is occurrence only. Pass the actual weather codes, never invented mm.
        require(v['wind_mps'] is not None, 'incomplete_wind_visibility_cloud')
        frame.wind_speed_mps = number(v['wind_mps'])
        frame.wind_dir_deg = v['wind_direction_deg']
        frame.wind_gust_mps = v['wind_gust_mps']
        frame.vis_m = number(v['visibility_m']) if v['visibility_m'] is not None else 10000.0
        if v['mos_low_cloud_proxy'] is not None:
            frame.low_cloud_pct = 100 * number(v['mos_low_cloud_proxy'])
            last_low_cloud_pct = frame.low_cloud_pct
        elif last_low_cloud_pct is not None:
            frame.low_cloud_pct = last_low_cloud_pct
        else:
            frame.low_cloud_pct = float(interpolate_hourly_forecast(forecasts, frame.local_hour).d1_cloud_total_pct)
        output = engine.step(frame, bucket_range=range(0), diagnose_cap=diagnose and row is rows[-1])
        if diagnose:
            fc_now = interpolate_hourly_forecast(forecasts, frame.local_hour)
            wx_str = ' '.join(frame.wx_phenomena) if frame.wx_phenomena else (frame.cloud_code or '')
            timeline.append({
                'h': round(frame.local_hour, 2),
                't': round(frame.temp_obs_c, 1),
                'td': round(frame.dewpoint_obs_c, 1),
                'vis': int(round(frame.vis_m)),
                'wx': wx_str,
                'qnh': round(frame.qnh_hpa, 1) if frame.qnh_hpa is not None else None,
                'ev': output.expected_tmax_c,
                'med': output.median_tmax_c,
                'dom': output.dominant_regime,
                'g': [
                    int(output.gates.gate1_advective_ignition),
                    int(output.gates.gate2_cloud_breakup),
                    int(output.gates.gate3_mist_to_haze_dry),
                    int(output.gates.gate4_cold_precip_cap),
                    int(output.gates.gate5_marine_outflow_cap),
                    int(output.gates.gate6_snow_melt_pin_cap),
                    int(output.gates.gate7_foehn_dryline_ignition),
                    int(output.gates.gate8_nocturnal_warm_surge),
                    int(output.gates.gate9_predawn_max_lock),
                    int(output.gates.gate10_heat_dome_superheat),
                    int(output.gates.gate11_arctic_low_sun_lw_lock),
                ],
                'r': [round(output.regime_weights.get(k, 0.0), 3) for k in REGIME_KEYS],
                'inv': round(output.seb_state.inversion_strength_c, 2),
                'sn': round(output.seb_state.sn_shortwave_drive, 2),
                'da': round(output.seb_state.da_advection_drive, 2),
                'net': round(output.seb_state.net_sensible_anom_cph, 2),
                't850': round(fc_now.d1_t850_c, 1) if fc_now.d1_t850_c is not None else None,
                't925': round(fc_now.d1_t925_c, 1) if fc_now.d1_t925_c is not None else None,
                'blh': int(round(fc_now.d1_blh_m)) if fc_now.d1_blh_m is not None else None,
                'sw': round(sat_val, 0) if sat_val is not None else None,
                'sw_src': sat_src,
            })
    ordered = sorted(env['bucket_ordinals'],key=env['bucket_ordinals'].get)
    geom = finite_geometry(ordered,json.loads(env['lineage']['bucket_intervals_c_json']))
    pred = ladder_probabilities(engine.tmax_samples_c,geom,proof)
    trace = {}
    if diagnose:
        gates = asdict(output.gates)
        trace = {'last_report_hour': frame.local_hour, 'last_temp_c': frame.temp_obs_c,
                 'running_high_c': max(o.temp_obs_c for o in engine.obs_history),
                 'prior_sigma_c': prior.prior_sigma_c, 'ev_c': output.expected_tmax_c,
                 'p10_c': output.p10_tmax_c, 'p90_c': output.p90_tmax_c, 'median_c':output.median_tmax_c,
                 'cutoff_hour': output.cutoff_hour, 'dominant_regime': output.dominant_regime,
                 'regime_weights': output.regime_weights, 'gates': gates,
                 'applicable_gates': list(engine.applicable_gates),
                 'applicable_regimes': list(engine.applicable_regimes),
                 'active_gates': list(engine.active_gates),
                 'active_regimes': list(engine.active_regimes),
                 'dormant_gates': list(engine.dormant_gates),
                 'dormant_regimes': list(engine.dormant_regimes),
                 'climate': {
                     'koppen': terrain.koppen_code,
                     'climate_group': terrain.climate_group,
                     'label_zh': terrain.climate_label_zh,
                     'hemisphere': terrain.hemisphere,
                 },
                 'terrain_tags': list(terrain.terrain_tags),
                 'month_context': dict(engine.month_climate_context),
                 'seb_flux': asdict(output.seb_state), 'timeline': timeline,
                 'upper_air_active': bool(upper_air), 'inversion_ref_level': terrain.inversion_ref_level,
                 'l2_swr_fill_count': l2_fill_count,
                 'uncapped_p': ladder_probabilities(engine.uncapped_samples_c,geom,proof).tolist()}
    return geom, pred, {**trace, 'rain_sha256':rain_sha,'night_days':n_nights,'night_normal_c':normal,
                         'terrain':terrain.archetype,'sat_hours_in_receipt':len(sat),
                         'sat_report_matches':sum(r['valid_at'].replace(minute=0,second=0,microsecond=0) in sat for r in rows)}


def latest_truth(conn,station,day,zone):
    row = conn.execute('SELECT * FROM calibration_station_daily_high_truth WHERE station_id=? AND local_date=? '
                       f'AND source_lane IN {FORMAL_TRUTH_LANES_SQL} ORDER BY revision_no DESC LIMIT 1',
                       (station,day)).fetchone()
    require(row and row['qc_status']=='ACCEPTED' and row['authority_scope']=='FORMAL_NATIVE_ELIGIBLE'
            and row['settlement_timezone']==zone and row['timestamps_complete'], 'no_accepted_formal_truth')
    return row


def summarize(rows):
    if not rows: return {'n':0}
    result = {'n':len(rows),'stations':len({r['station'] for r in rows}),
              'station_days':len({(r['station'],r['day']) for r in rows})}
    for key in ('mos','seb'):
        result[key] = {m:float(np.mean([r[key][m] for r in rows])) for m in ('logloss','crps_c')}
        result[key]['zero_hits'] = sum(r[key]['zero_hit'] for r in rows)
    return result


def run(start,end, *, index=None, station_id=None):
    require(start<=end and (end-start).days<31,'window_exceeds_31_days')
    archetypes=bounded_json(ARCTYPES)
    require(station_id is None or station_id in archetypes["stations"], "unknown_station")
    heights=bounded_json(HEIGHTS)
    conn,archive=readonly('bayes_basket_target_ssot.db'),readonly('archive.db')
    now=datetime.now(timezone.utc)
    rows=[]; gaps=Counter(); candidates=0; closed_scopes=0; no_v10=0
    selected_scopes=[]
    all_issued=[]
    for di in range((end-start).days+1):
        day=(start+timedelta(days=di)).isoformat()
        for station,meta in sorted(archetypes['stations'].items()):
            if station_id and station != station_id: continue
            zone=meta['settlement_timezone']
            if day >= now.astimezone(ZoneInfo(zone)).date().isoformat(): continue
            closed_scopes+=1
            issued=conn.execute("SELECT checkpoint_id,content_sha256,decision_at_utc,created_at,settlement_timezone "
                "FROM basket_probability_envelope INDEXED BY basket_probability_envelope_publisher_scope_idx WHERE station_id=? AND event_date=? AND stage='P1' AND "
                "posterior_version='p0_mos_bayes_v10' AND state='COMMITTED' ORDER BY decision_at_utc,checkpoint_id",
                (station,day))
            hourly={}
            for p in issued:
                local=instant(p['decision_at_utc']).astimezone(ZoneInfo(zone))
                if local.date().isoformat()==day:
                    require(p['settlement_timezone']==zone,'settlement_timezone_conflict')
                    # Latest historical issuance within each hour, selected before looking at outcome or inputs.
                    hourly[local.hour]=p
            no_v10+=24-len(hourly)
            if hourly:
                selected_scopes.append((day, station, meta, zone, hourly))
                all_issued.extend(hourly.values())
    idx=receipt_index(all_issued) if index is None else index
    for day, station, meta, zone, hourly in selected_scopes:
        if True:
            for h,p in sorted(hourly.items()):
                _memory()
                candidates+=1
                key=p['checkpoint_id'];path=idx.get(key)
                try:
                    if path is not None and path.is_file():
                        doc=bounded_json(path)
                        verify(doc,'mos_bayes_runtime_result_v1')
                        inputs=retained_inputs(doc)
                        env=inputs[0]
                        evidence_id=doc['content_sha256']
                        source_kind='retained_runtime_receipt'
                    else:
                        inputs=reconstruct_inputs(conn,key,meta)
                        env=inputs[0]
                        evidence_id=env['lineage']['mos_bayes_receipt_sha256']
                        source_kind='asof_reconstruction'
                    require(ProbabilityEnvelope.from_mapping(env).content_sha256==p['content_sha256']
                            and env['checkpoint_id']==key,'ssot_envelope_mismatch')
                    update=json.loads(env['lineage']['mos_bayes_update_json'])
                    cut=instant(update['prefix_as_of_utc'])
                    require(instant(archetypes['built_at_utc'])<=cut and instant(heights['built_at_utc'])<=cut,
                            'terrain_metadata_after_cut')
                    elevs={number(v[station]['station_elevation_m']) for v in heights['systems'].values()
                           if station in v and v[station].get('station_elevation_m') is not None}
                    require(len(elevs)==1,'station_elevation_unbound')
                    geom, pred, audit = predict(inputs,conn,archive,meta,elevs.pop(),diagnose=station_id is not None)
                    truth=latest_truth(conn,station,day,zone)
                    ordered=geom['ordered_buckets']
                    axis=[(k,i,*geom['bucket_intervals_c'][k]) for i,k in enumerate(ordered)]
                    win=settled_rung(axis,truth['official_tmax_c'])
                    require(win in ordered,'truth_out_of_support')
                    centers=(np.array(geom['slo'])+np.array(geom['shi']))/2
                    baseline=[env['probabilities'][k] for k in ordered]
                    winner=ordered.index(win)
                    rows.append(dict(station=station,day=day,hour=h,cutoff_utc=cut.isoformat(),
                        issued_at_utc=p['decision_at_utc'],committed_at_utc=p['created_at'],checkpoint=key,
                        evidence_sha256=evidence_id,input_kind=source_kind,truth_sha256=truth['content_sha256'],
                        truth_c=truth['official_tmax_c'],winner=win,ladder=axis,mos_p=baseline,seb_p=pred.tolist(),
                        mode=env['lineage']['mos_bayes_evidence_mode'],mos=scores(baseline,winner,centers),
                        seb=scores(pred,winner,centers),**audit))
                except FileNotFoundError:
                    gaps['receipt_or_source_object_pruned']+=1
                except ContractError as e:
                    gaps[str(e)]+=1
    conn.close();archive.close()
    require(len(rows)+sum(gaps.values())==candidates,'comparison_count_mismatch')
    return dict(start=str(start),end=str(end),checked_at_utc=now.isoformat(),closed_station_days=closed_scopes,
                hours_without_v10=no_v10,issued_station_hours=candidates,excluded=dict(gaps),paired=summarize(rows),
                by_hour={h:summarize([r for r in rows if r['hour']==h]) for h in range(24)},
                by_mode={m:summarize([r for r in rows if r['mode']==m]) for m in sorted({r['mode'] for r in rows})},
                station_filter=station_id,rain_policy='latest_forward_version_at_previous_local_day_end',rows=rows)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--start',required=True,type=date.fromisoformat)
    p.add_argument('--end',required=True,type=date.fromisoformat)
    p.add_argument('--output',required=True,type=Path)
    p.add_argument('--station',help='Limit the replay to one station and include regime and cap diagnostics')
    a=p.parse_args()
    result=run(a.start,a.end,station_id=a.station)
    payload=json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2).encode()
    require(len(payload)<64*1024**2 and shutil.disk_usage(a.output.parent).free>len(payload)+512*1024**2,
            'output_capacity')
    with tempfile.NamedTemporaryFile(dir=a.output.parent,delete=False) as f:
        try:
            f.write(payload);f.flush();os.fsync(f.fileno());os.replace(f.name,a.output)
        finally:
            Path(f.name).unlink(missing_ok=True)
    print({k:v for k,v in result.items() if k not in ('rows','by_hour','by_mode')},flush=True)


if __name__=='__main__':
    main()
