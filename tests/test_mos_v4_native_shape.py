"""Tests for p0_mos_bayes_v4: pure native rolling diurnal shape, dual base & contracts."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from bayes_basket_target import mos_bayes_activation as A
from bayes_basket_target import mos_bayes_materializer as M
from bayes_basket_target import mos_bayes_runtime as R
from bayes_basket_target import mos_model_snapshots as models
from bayes_basket_target import mos_native_shape as N
from bayes_basket_target import mos_prefix_acceptance as P
from bayes_basket_target import mos_production_sources as S
from bayes_basket_target import physical_source_receipts as weather
from bayes_basket_target.awc_observation_contract import AWC_ORIGIN_URL, RAW_OBJECT_KIND
from bayes_basket_target.contracts import ContractError, ProbabilityEnvelope, content_sha256
from bayes_basket_target.mos_increment_likelihood import GEOMETRY_VERSION
from bayes_basket_target.physical_increment_evidence import sealed, verify
from bayes_basket_target.regional_point_lane import DDL as REGIONAL_DDL, SYSTEM_IDS

DAY = '2026-10-10'
CUT = DAY + 'T10:10:00Z'
NOW = DAY + 'T10:12:00Z'
DECISION = DAY + 'T10:15:00Z'


def _awc_report(h: int, *, temp: int = 22) -> dict:
    raw = f'METAR ZUUU 10{h:02d}00Z 09005MPS 9999 BKN030 {temp:02d}/10 Q1013'
    stamp = f'{DAY}T{h:02d}:00:00Z'
    seen = f'{DAY}T{h:02d}:01:00Z'
    return {
        'station_id': 'ZUUU', 'event_date': DAY, 'settlement_timezone': 'UTC',
        'source_lane': 'AWC', 'report_type': 'METAR',
        'observation_id': f'obs-{h}', 'observed_at_utc': stamp,
        'first_seen_at_utc': seen, 'fetch_started_at_utc': stamp,
        'fetch_completed_at_utc': seen, 'parsed_at_utc': seen,
        'canonical_committed_at_utc': seen, 'origin_committed_at_utc': seen,
        'raw_text': raw, 'raw_object_sha256': hashlib.sha256(raw.encode()).hexdigest(),
        'raw_object_kind': RAW_OBJECT_KIND, 'origin_source_id': 'global_noaa_awc_relay',
        'origin_authority': 'NOAA/NWS Aviation Weather Center worldwide relay',
        'origin_url': AWC_ORIGIN_URL, 'origin_transport': 'official_awc_raw_metar_batch_direct',
        'source_poll_payload_sha256': '1' * 64, 'awc_source_receipt_sha256': '2' * 64,
        'origin_record_sha256': '3' * 64, 'origin_registry_sha256': '4' * 64,
        'origin_lineage_ok': True, 'correction_kind': 'NONE', 'correction_suspected': 0,
    }


def _hourly_curve_json(*, peak: float = 25.0, amplitude: float = 6.0) -> str:
    import math
    pts = {}
    for h in range(0, 25, 3):
        val = peak - amplitude * 0.5 * (1.0 - math.cos((h - 15) * math.pi / 12.0))
        stamp = (datetime.fromisoformat(f'{DAY}T00:00:00+00:00') + timedelta(hours=h)).strftime('%Y-%m-%dT%H:%M:%SZ')
        pts[stamp] = round(val, 2)
    return json.dumps(pts, sort_keys=True)


def test_native_shape_interpolation_asof_filtering_and_fail_closed():
    runs = [
        # Valid old run of IFS_HRES
        {
            'station_id': 'ZUUU', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['IFS_HRES'],
            'run_init_utc': DAY + 'T00:00:00Z',
            'knowable_at_utc': DAY + 'T03:00:00Z',
            'hourly_c_json': _hourly_curve_json(peak=28.0, amplitude=4.0),
            'content_sha256': 'a' * 64,
        },
        # Newer IFS_HRES run NOT YET KNOWABLE at CUT (after CUT) -> MUST BE IGNORED
        {
            'station_id': 'ZUUU', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['IFS_HRES'],
            'run_init_utc': DAY + 'T06:00:00Z',
            'knowable_at_utc': DAY + 'T10:15:00Z',
            'hourly_c_json': _hourly_curve_json(peak=10.0, amplitude=18.0),
            'content_sha256': 'b' * 64,
        },
        # Non-native relay -> MUST BE IGNORED even if knowable
        {
            'station_id': 'ZUUU', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['IFS9KM'],
            'run_init_utc': DAY + 'T06:00:00Z',
            'knowable_at_utc': DAY + 'T08:00:00Z',
            'hourly_c_json': _hourly_curve_json(peak=15.0, amplitude=12.0),
            'content_sha256': 'c' * 64,
        },
        # Valid GFS run knowable before CUT
        {
            'station_id': 'ZUUU', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['GFS'],
            'run_init_utc': DAY + 'T06:00:00Z',
            'knowable_at_utc': DAY + 'T09:55:00Z',
            'hourly_c_json': _hourly_curve_json(peak=26.0, amplitude=6.0),
            'content_sha256': 'd' * 64,
        },
    ]
    doc = N.build_native_shape_from_runs(
        runs,
        station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW,
        aggregation_mode=N.SHAPE_AGGREGATION_MEDIAN,
    )
    verify(doc, N.SCHEMA)
    assert doc['systems_used'] == ['GFS', 'IFS_HRES']
    assert doc['run_inits_by_system']['IFS_HRES'] == DAY + 'T00:00:00Z'
    assert doc['row_content_sha256s'] == ['a' * 64, 'd' * 64]
    assert len(doc['shape_c_24']) == 24
    assert max(doc['shape_c_24']) == pytest.approx(0.0, abs=1e-12)
    assert all(v <= 1e-12 for v in doc['shape_c_24'])
    N.validate_native_shape_evidence(
        doc, station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW,
    )

    with pytest.raises(ContractError, match='MOS_NATIVE_SHAPE_UNAVAILABLE'):
        N.build_native_shape_from_runs(
            runs,
            station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
            as_of_utc=DAY + 'T02:00:00Z', computed_at_utc=NOW,
        )

    # Ambiguous 25h DST day fails closed on strict live axis, succeeds only when offline flag allows it
    dst_day = '2026-11-01'
    dst_pts = {}
    for h in range(0, 25, 3):
        stamp = (datetime.fromisoformat(f'{dst_day}T05:00:00+00:00') + timedelta(hours=h)).strftime('%Y-%m-%dT%H:%M:%SZ')
        dst_pts[stamp] = 15.0 + (h % 12)
    with pytest.raises(ContractError, match='MOS_LEGACY_24H_AXIS_AMBIGUOUS'):
        N.interpolate_local_hourly_curve(
            json.dumps(dst_pts), event_date=dst_day, settlement_timezone='America/New_York',
        )
    dst_curve = N.interpolate_local_hourly_curve(
        json.dumps(dst_pts), event_date=dst_day, settlement_timezone='America/New_York', require_24h_axis=False,
    )
    assert dst_curve is not None and len(dst_curve) == 24


def test_p0_unmasked_mean_c():
    ref = {
        'ordered_buckets': ['20', '21', '22'],
        'bucket_intervals_c': {'20': [None, 20.5], '21': [20.5, 21.5], '22': [21.5, None]},
        'probabilities': {'20': 0.2, '21': 0.5, '22': 0.3},
    }
    # finite cells: 20 -> [19.5, 20.5] mid 20.0, 21 -> 21.0, 22 -> [21.5, 22.5] mid 22.0
    assert N.p0_unmasked_mean_c(ref) == pytest.approx(0.2 * 20.0 + 0.5 * 21.0 + 0.3 * 22.0)


def _setup_v4_chain(tmp_path: Path, monkeypatch, *, corrupt_om_temp: bool = True):
    clock = [DAY + 'T04:30:00Z']
    monkeypatch.setattr(weather, 'now_utc', lambda: clock[0])
    monkeypatch.setattr(models, 'now_utc', lambda: clock[0])
    monkeypatch.setattr(S, 'now_utc', lambda: NOW)
    monkeypatch.setattr(S, 'MIN_OUTPUT_FREE', 0)

    ws = weather.PhysicalSourceStore(tmp_path / 'weather', min_free_bytes=0)
    ms = models.ModelSnapshotStore(tmp_path / 'models', min_free_bytes=0)

    full_feats = ['sw', 'rh', 'dew', 'wind', 'tdev', 'rain', 'rmax', 'lowcloud', 'sunahead', 'phys']
    full_coef = [0.002, 0.01, 0.02, 0.03, 0.5, -0.2, 0.1, -0.3, 0.05, 1.0]
    mo_feats = ['rh', 'dew', 'wind', 'tdev', 'rain', 'rmax', 'lowcloud']
    mo_coef = [0.01, 0.02, 0.03, 0.5, -0.2, 0.1, -0.3]

    base_full_doc = {
        'schema': 'tmax_composite_shift_v1', 'version': 'nat-v4-test',
        'temperature_reference_mode': N.TEMPERATURE_REFERENCE_MODE_NATIVE,
        'fitted_at_utc': '2026-10-09T00:00:00Z', 'window': ['2024-11-01', '2026-10-08'],
        'features': ['sw', 'rh', 'dew', 'wind', 'tdev', 'rain', 'phys'],
        'phys': {'peak_hour': 15, 'fleet_c': 0.4, 'c': {'ZUUU': 0.5}},
        'by_hour': {
            str(h): {
                'features': full_feats if h == 10 else ['sw', 'rh', 'dew', 'wind', 'tdev', 'rain', 'phys'],
                'fleet_coef': full_coef if h == 10 else [0.002, 0.01, 0.02, 0.03, 0.5, -0.2, 1.0],
                'fleet_resid_sd_c': 0.8,
                'stations': {'ZUUU': {'coef': full_coef if h == 10 else [0.002, 0.01, 0.02, 0.03, 0.5, -0.2, 1.0], 'icpt_c': 0.1, 'resid_sd_c': 0.7}},
                'target_mode': 'remaining_nonneg' if h >= 12 else 'delta_tmax',
                't_df': 5.0,
            }
            for h in range(24)
        },
    }
    base_mo_doc = {
        'schema': 'tmax_composite_shift_v1', 'version': 'nat-mo-v4-test',
        'temperature_reference_mode': N.TEMPERATURE_REFERENCE_MODE_NATIVE,
        'mos_feature_set': 'metar_only_no_sat_v1',
        'fitted_at_utc': '2026-10-09T00:00:00Z', 'window': ['2024-11-01', '2026-10-08'],
        'features': ['rh', 'dew', 'wind', 'tdev', 'rain'],
        'phys': {'peak_hour': 15, 'fleet_c': 0.0, 'c': {'ZUUU': 0.0}},
        'by_hour': {
            str(h): {
                'features': mo_feats if h == 10 else ['rh', 'dew', 'wind', 'tdev', 'rain'],
                'fleet_coef': mo_coef if h == 10 else [0.01, 0.02, 0.03, 0.5, -0.2],
                'fleet_resid_sd_c': 0.9,
                'stations': {'ZUUU': {'coef': mo_coef if h == 10 else [0.01, 0.02, 0.03, 0.5, -0.2], 'icpt_c': 0.1, 'resid_sd_c': 0.85}},
                'target_mode': 'remaining_nonneg' if h >= 12 else 'delta_tmax',
                't_df': 5.0,
            }
            for h in range(24)
        },
    }
    om_base_doc = {k: v for k, v in base_full_doc.items() if k != 'temperature_reference_mode'}
    night_path = tmp_path / 'night.json'
    night_path.write_text(json.dumps({'schema': 'tmax_composite_night_icpt_v1', 'entries': {}}))
    bf_p = tmp_path / 'base_full.json'; bf_p.write_text(json.dumps(base_full_doc))
    bm_p = tmp_path / 'base_mo.json'; bm_p.write_text(json.dumps(base_mo_doc))
    bo_p = tmp_path / 'base_om.json'; bo_p.write_text(json.dumps(om_base_doc))
    full_cap = ms.capture(bf_p, night_path)
    mo_cap = ms.capture(bm_p, night_path)
    om_cap = ms.capture(bo_p, night_path)

    clock[0] = DAY + 'T05:00:00Z'
    point = {'latitude': 30.576, 'longitude': 103.95, 'settlement_timezone': 'UTC'}
    payload = {
        'timezone': 'GMT', 'utc_offset_seconds': 0,
        'hourly': {'time': [f'{DAY}T{h:02d}:00' for h in range(24)]},
        'hourly_units': {},
    }
    for field, (name, unit) in P.FORECAST_FIELDS.items():
        if corrupt_om_temp and field == 'temp_c':
            payload['hourly'][name] = [None] * 24
            payload['hourly_units'][name] = '°F'
        else:
            payload['hourly'][name] = [{'temp_c': 99.0, 'dew_c': 11.0, 'rh_pct': 60.0, 'wind_mps': 4.0, 'sw': 200.0}[field]] * 24
            payload['hourly_units'][name] = unit
    fc_raw = tmp_path / 'forecast.json'
    fc_raw.write_text(json.dumps(payload))
    fc_rec = ws.commit(
        fc_raw, source_id=S.FORECAST_SOURCE, remote_object_id='https://example.invalid/forecast',
        request_started_at_utc=clock[0], response_completed_at_utc=clock[0], decoded_at_utc=clock[0],
        quantity={'time_kind': 'hourly_series', 'sample_time_kind': 'interval_mean', 'step_seconds': 3600,
                  'valid_start_utc': DAY + 'T00:00:00Z', 'valid_end_utc': DAY + 'T23:00:00Z',
                  'forecast_vintage': 'previous_day1', 'target_local_date': DAY, 'settlement_timezone': 'UTC'},
        stations={'ZUUU': point}, decoded_values={'ZUUU': {}},
        decoder_version='raw_only', source_role='mos_hourly_forecast_reference', lineage_class='aggregator_republisher',
    )

    clock[0] = DAY + 'T10:05:00Z'
    sat_raw = tmp_path / 'sat.json'
    sat_raw.write_bytes(b'sat-v4-test')
    sat_recs = []
    for h in range(6, 11):
        sat_recs.append(ws.commit(
            sat_raw, source_id='JAXA_HIMAWARI_L3_SWR', remote_object_id=f'/sat/{h}.nc',
            request_started_at_utc=clock[0], response_completed_at_utc=clock[0], decoded_at_utc=clock[0],
            quantity={'time_kind': 'interval_mean', 'valid_start_utc': f'{DAY}T{h - 1:02d}:00:00Z',
                      'valid_end_utc': f'{DAY}T{h:02d}:00:00Z', 'variables': {'swr': P.SW_SPEC}},
            stations={'ZUUU': point}, decoded_values={'ZUUU': {'swr': 250.0 + h}},
            decoder_version='jaxa_ptree_swr_cell_v1',
        ))

    target_db = tmp_path / 'target.db'
    conn = sqlite3.connect(target_db)
    conn.executescript(REGIONAL_DDL)
    for prod, sid_key in (('GFS', SYSTEM_IDS['GFS']), ('IFS_HRES', SYSTEM_IDS['IFS_HRES'])):
        hjson = _hourly_curve_json(peak=27.0 if prod == 'GFS' else 25.0, amplitude=5.0)
        csha = hashlib.sha256((prod + hjson).encode()).hexdigest()
        conn.execute(
            'INSERT INTO calibration_regional_point_run ('
            'regional_point_run_id,ensemble_system_id,station_id,target_local_date,'
            'settlement_timezone,run_init_utc,run_cycle_hour,lead_hours_to_local_day_start,'
            'forecast_tmax_c,remaining_peak_complete,hours_wanted,hours_covered,'
            'hourly_c_json,transport_provider_id,extraction_version,archive_query_at_utc,'
            'knowable_at_utc,source_url,schema_version,content_sha256'
            ') VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                f'run-{prod}', sid_key, 'ZUUU', DAY, 'UTC',
                DAY + 'T00:00:00Z', 0, 0.0, 26.0, 1, 24, 9, hjson,
                'TEST', 'v1', DAY + 'T03:00:00Z', DAY + 'T03:00:00Z',
                'https://example.invalid', 'regional_point_run_v1', csha,
            ),
        )
    conn.commit()
    conn.close()

    awc = {
        'schema': 'bayes_basket_target_pr12_awc_ingress_evidence_v4', 'as_of_utc': NOW,
        'source_read_only': True, 'source_query_only': True,
        'station_timezones': {'ZUUU': 'UTC'}, 'rows': [_awc_report(h) for h in range(11)],
        'station_day_halts': [], 'station_day_reviews': [], 'extraction_gaps': [],
    }
    awc = {**awc, 'receipt_sha256': content_sha256(awc)}

    axis = {'20': [None, 20.5], '21': [20.5, 21.5], '22': [21.5, None]}
    root = ProbabilityEnvelope.from_mapping({
        'stage': 'P0', 'checkpoint_id': 'root-v4', 'station_id': 'ZUUU',
        'event_date': DAY, 'settlement_timezone': 'UTC',
        'decision_at_utc': DAY + 'T04:00:00Z', 'fresh_until_utc': DAY + 'T23:59:00Z',
        'bucket_ordinals': {'20': 0, '21': 1, '22': 2},
        'probabilities': {'20': 0.2, '21': 0.5, '22': 0.3},
        'posterior_version': 'calibrated_native_cross_ensemble_p0_v36',
        'posterior_sha256': 'a' * 64, 'bridge_sha256': 'b' * 64,
        'lineage': {'bucket_intervals_c_json': json.dumps(axis)},
    })
    row = {k: v for k, v in root.to_dict().items() if k not in {'bucket_ordinals', 'probabilities', 'lineage'}}
    row.update({k + '_json': json.dumps(root.to_dict()[k]) for k in ('bucket_ordinals', 'probabilities', 'lineage')})
    row.update(state='COMMITTED', created_at=DAY + 'T04:01:00Z', content_sha256=root.content_sha256)

    return {
        'ws': ws, 'ms': ms, 'cache': tmp_path / 'cache',
        'full_pair': full_cap['snapshot']['pair_sha256'],
        'full_src': full_cap['snapshot']['sources']['base'],
        'mo_pair': mo_cap['snapshot']['pair_sha256'],
        'mo_src': mo_cap['snapshot']['sources']['base'],
        'om_pair': om_cap['snapshot']['pair_sha256'],
        'fc_key': fc_rec['fact']['fact_key_sha256'],
        'swr_keys': [r['fact']['fact_key_sha256'] for r in sat_recs],
        'awc': awc, 'target_db': target_db, 'root': root, 'row': row,
    }


def test_v4_prefix_does_not_read_om_temperature_and_captures_from_target_db(tmp_path, monkeypatch):
    env = _setup_v4_chain(tmp_path, monkeypatch, corrupt_om_temp=True)
    req = {
        'schema': S.REQUEST_SCHEMA, 'as_of_utc': CUT,
        'model_pair_key': env['full_pair'], 'metar_only_model_pair_key': env['mo_pair'],
        'satellite_product': S.NATIVE_PRODUCT,
        'target_db': str(env['target_db']), 'archive_db': str(tmp_path / 'unused-archive.db'),
        'allow_network': False, 'p0_row': env['row'], 'awc_evidence': env['awc'],
    }
    res = S.capture_production_scope(
        req, weather_store=env['ws'], model_store=env['ms'], cache_root=env['cache'],
    )
    assert res['state'] == 'READY_CANDIDATE', res
    px = res['prefix']
    assert px['temperature_reference_mode'] == N.TEMPERATURE_REFERENCE_MODE_NATIVE
    assert px['native_shape_systems_used'] == ['GFS', 'IFS_HRES']
    assert px['p0_unmasked_mean_c'] == pytest.approx(21.1)
    assert px['forecast_tmax_c'] == pytest.approx(21.1)
    # tdev at H=10 uses obs(22.0) - (21.1 + shape[10])
    shape = res['native_shape_evidence']['shape_c_24']
    assert px['features']['tdev'] == pytest.approx(22.0 - (21.1 + shape[10]))

    # Missing native shape when native base is bound -> WAITING_EVIDENCE
    empty_db = tmp_path / 'empty.db'
    c = sqlite3.connect(empty_db); c.executescript(REGIONAL_DDL); c.close()
    res_wait = S.capture_production_scope(
        {**req, 'target_db': str(empty_db)},
        weather_store=env['ws'], model_store=env['ms'], cache_root=tmp_path / 'cache2',
    )
    assert res_wait['state'] == 'WAITING_EVIDENCE'
    assert res_wait['reasons'] == ['MOS_NATIVE_SHAPE_UNAVAILABLE']

    # Mixed OM vs native between full and METAR-only base models -> fail closed
    res_mixed = S.capture_production_scope(
        {**req, 'metar_only_model_pair_key': env['om_pair']},
        weather_store=env['ws'], model_store=env['ms'], cache_root=tmp_path / 'cache3',
    )
    assert res_mixed['state'] == 'WAITING_EVIDENCE'
    assert res_mixed['reasons'] == ['MOS_SOURCE_TEMPERATURE_REFERENCE_MODE_MISMATCH']


def test_v4_prefix_rejects_om_without_native_shape_or_vice_versa(tmp_path, monkeypatch):
    env = _setup_v4_chain(tmp_path, monkeypatch, corrupt_om_temp=False)
    ref = S.reference_from_envelope(env['root'].to_dict(), committed_at_utc=DAY + 'T04:01:00Z')[0]
    res_need = P.accept_prefix(
        ref, model_store=env['ms'], model_key=env['full_pair'], weather_store=env['ws'],
        forecast_key=env['fc_key'], swr_keys=env['swr_keys'], awc_evidence=env['awc'],
        as_of_utc=CUT, hour=10, computed_at_utc=NOW,
    )
    assert res_need['state'] == 'WAITING_EVIDENCE'
    assert res_need['reasons'] == ['MOS_NATIVE_SHAPE_REQUIRED']

    shape_doc = N.extract_native_shape_from_conn(
        sqlite3.connect(env['target_db']),
        station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW,
    )
    res_unexpected = P.accept_prefix(
        ref, model_store=env['ms'], model_key=env['om_pair'], weather_store=env['ws'],
        forecast_key=env['fc_key'], swr_keys=env['swr_keys'], awc_evidence=env['awc'],
        as_of_utc=CUT, hour=10, computed_at_utc=NOW, native_shape_evidence=shape_doc,
    )
    assert res_unexpected['state'] == 'WAITING_EVIDENCE'
    assert res_unexpected['reasons'] == ['MOS_NATIVE_SHAPE_UNEXPECTED_FOR_OM_MODEL']


def test_v4_materializer_dual_base_and_execution_verification(tmp_path, monkeypatch):
    env = _setup_v4_chain(tmp_path, monkeypatch, corrupt_om_temp=True)
    entry = {
        'likelihood': {
            'intercept_c': 0.1, 'residual_slope': 0.5, 'prior_offset_slope': 0.7,
            'noise_sd_c': 0.3, 'station_sd_scale': 0.6, 't_df': 5.0,
        },
        'hurdle': {
            'intercept': 0.0, 'logit_slope': 1.0, 'cool_slope': 0.2,
            'hours_since_peak_slope': 0.05, 'headroom_slope': -0.2, 'rem_rise_slope': -0.2,
        },
    }
    v4_art = sealed({
        'schema': M.ARTIFACT_SCHEMA_V4,
        'model_id': 'v4-test',
        'temperature_reference_mode': N.TEMPERATURE_REFERENCE_MODE_NATIVE,
        'parameters_by_hour': {str(h): entry for h in range(24)},
        'metar_only_parameters_by_hour': {str(h): entry for h in range(24)},
        'frozen_base_raw_sha256': env['full_src']['raw_sha256'],
        'frozen_base_content_sha256': env['full_src']['document_sha256'],
        'metar_only_base_raw_sha256': env['mo_src']['raw_sha256'],
        'metar_only_base_content_sha256': env['mo_src']['document_sha256'],
        'geometry_version': GEOMETRY_VERSION,
        'probability_floor': 0.001, 'delta_kind': 'mos_total',
        'mos_variant': M.MODE, 'temperature_unit': 'degC',
        'source_audit_content_sha256': '3' * 64,
        'available_at_utc': DAY + 'T07:00:00Z',
        'activation': {
            'mode': 'explicit_user_override', 'charter': 285,
            'authorized_at_utc': DAY + 'T06:00:00Z',
            'authorization_text': M.AUTHORIZATION_TEXT,
            'formal_oos_rows': 0,
        },
    })

    # FULL_SAT_MOS capture & materialize
    req = {
        'schema': S.REQUEST_SCHEMA, 'as_of_utc': CUT,
        'model_pair_key': env['full_pair'], 'metar_only_model_pair_key': env['mo_pair'],
        'satellite_product': S.NATIVE_PRODUCT,
        'target_db': str(env['target_db']), 'archive_db': str(tmp_path / 'unused-archive.db'),
        'allow_network': False, 'p0_row': env['row'], 'awc_evidence': env['awc'],
    }
    res_full = S.capture_production_scope(
        req, weather_store=env['ws'], model_store=env['ms'], cache_root=env['cache'],
    )
    proof = sealed({
        'schema': M.HARD_BOUND_SCHEMA, 'station_id': 'ZUUU', 'event_date': DAY,
        'settlement_timezone': 'UTC', 'p0_root_content_sha256': env['root'].content_sha256,
        'as_of_utc': DECISION, 'hard_bound_c': 20.5, 'excluded_buckets': ['20'],
        'canonical_bounds_content_sha256': '4' * 64, 'canonical_observation_content_sha256': '5' * 64,
    })
    facts = {
        'canonical_observation_event_id': 'obs-10', 'canonical_observation_sha256': '5' * 64,
        'canonical_observation_committed_at': DAY + 'T10:05:00Z', 'source_lane': 'AWC',
        'report_type': 'METAR', 'hard_bound_id': 'bound-10', 'reported_high_c': '20.5',
    }
    env_full = M.materialize_mos_bayes(
        env['root'], res_full['prefix'], v4_art,
        decision_at_utc=DECISION, root_committed_at_utc=DAY + 'T04:01:00Z',
        excluded_buckets=['20'], hard_bound_proof=proof, observation_evidence_lineage=facts,
    )
    assert env_full.lineage['mos_bayes_temperature_reference_mode'] == N.TEMPERATURE_REFERENCE_MODE_NATIVE
    assert env_full.lineage['mos_bayes_native_shape_systems'] == 'GFS,IFS_HRES'
    assert env_full.lineage['mos_bayes_evidence_mode'] == 'FULL_SAT_MOS'
    M.assert_mos_execution_evidence(env_full.lineage, envelope=env_full, p0_root=env['root'])

    # METAR_ONLY_NO_SAT fallback (empty swr_keys triggers METAR_ONLY)
    res_mo = S.capture_production_scope(
        {**req, 'satellite_product': None},
        weather_store=env['ws'], model_store=env['ms'], cache_root=tmp_path / 'cache_mo',
    )
    assert res_mo['state'] == 'READY_CANDIDATE'
    assert res_mo['satellite_selection']['mode'] == 'NO_SATELLITE_METAR_ONLY'
    env_mo = M.materialize_mos_bayes(
        env['root'], res_mo['prefix'], v4_art,
        decision_at_utc=DECISION, root_committed_at_utc=DAY + 'T04:01:00Z',
        excluded_buckets=['20'], hard_bound_proof=proof, observation_evidence_lineage=facts,
    )
    assert env_mo.lineage['mos_bayes_evidence_mode'] == 'METAR_ONLY_NO_SAT'
    M.assert_mos_execution_evidence(env_mo.lineage, envelope=env_mo, p0_root=env['root'])

    # Mismatched P0 centre in prefix must fail closed
    bad_prefix = sealed({k: v for k, v in res_full['prefix'].items() if k != 'content_sha256'} | {'forecast_tmax_c': 25.0})
    with pytest.raises(ContractError, match='p0_centre_mismatch'):
        M.materialize_mos_bayes(
            env['root'], bad_prefix, v4_art,
            decision_at_utc=DECISION, root_committed_at_utc=DAY + 'T04:01:00Z',
            excluded_buckets=['20'], hard_bound_proof=proof, observation_evidence_lineage=facts,
        )


def test_real_v4_activation_package_and_production_config():
    from bayes_basket_target import mos_base_model_reference as B
    from bayes_basket_target.contracts import P0_MOS_POSTERIOR_VERSION

    cfg = R.load_config()
    assert cfg['posterior_version'] == P0_MOS_POSTERIOR_VERSION
    pkg = A.load_activation_package(
        A.DEFAULT_V10_ARTIFACT, A.DEFAULT_V10_AUDIT,
        expected_artifact_sha256=cfg['artifact_content_sha256'],
    )
    art = pkg['artifact']
    assert art['schema'] == M.ARTIFACT_SCHEMA_V10
    assert art['temperature_reference_mode'] == N.TEMPERATURE_REFERENCE_MODE_NATIVE
    assert art['rmax_observation_scope'] == B.RMAX_SCOPE_ALL_SETTLING
    assert art['shape_aggregation_mode'] == N.SHAPE_AGGREGATION_SKILL_AGE
    assert art['yday_err_scale'] == pytest.approx(0.25)
    assert art['allow_sat_lag_hours'] == 2
    assert 'spread_sd_scale' in art['parameters_by_hour']['12']['likelihood']
    assert 'sky_forcing_slope' in art['parameters_by_hour']['12']['likelihood']
    assert art['parameters_by_hour']['12']['likelihood']['sky_forcing_slope'] >= 0.0
    assert art['parameters_by_hour']['18']['likelihood']['sky_forcing_slope'] == 0.0
    assert 'ZUUU' in art['station_parameters_by_hour']
    assert 'ZUUU' in art['station_metar_only_parameters_by_hour']
    assert pkg['source_audit']['frozen_base_reference']['source_pair_sha256'] == cfg['model_pair_key']
    assert pkg['source_audit']['metar_only_base_reference']['source_pair_sha256'] == cfg['metar_only_model_pair_key']
    # Verify historical v9 package still loads cleanly alongside v10
    v9_pkg = A.load_activation_package(A.DEFAULT_V9_ARTIFACT, A.DEFAULT_V9_AUDIT)
    assert v9_pkg['artifact']['schema'] == M.ARTIFACT_SCHEMA_V9


def test_v9_nat_roll_v2_skill_age_spread_and_yday_sql_fix(tmp_path, monkeypatch):
    from bayes_basket_target import mos_base_model_reference as B
    from bayes_basket_target import mos_increment_likelihood as L

    # 1) Nat_Roll v2 prefers GFS_HOURLY over GFS, includes ARPEGE, weights by 1/MAE^2 * age, outputs shape_spread_c_24
    runs = [
        {
            'station_id': 'ZUUU', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['GFS'],
            'run_init_utc': DAY + 'T00:00:00Z', 'knowable_at_utc': DAY + 'T04:00:00Z',
            'hourly_c_json': _hourly_curve_json(peak=26.0, amplitude=10.0), 'content_sha256': '1' * 64,
        },
        {
            'station_id': 'ZUUU', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['GFS_HOURLY'],
            'run_init_utc': DAY + 'T06:00:00Z', 'knowable_at_utc': DAY + 'T09:00:00Z',
            'hourly_c_json': _hourly_curve_json(peak=25.0, amplitude=4.0), 'content_sha256': '2' * 64,
        },
        {
            'station_id': 'ZUUU', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['ARPEGE'],
            'run_init_utc': DAY + 'T00:00:00Z', 'knowable_at_utc': DAY + 'T05:00:00Z',
            'hourly_c_json': _hourly_curve_json(peak=24.0, amplitude=8.0), 'content_sha256': '3' * 64,
        },
    ]
    skill = {'fleet': {'GFS_HOURLY': 0.8, 'ARPEGE': 1.2}, 'stations': {'ZUUU': {'GFS_HOURLY': 0.7, 'ARPEGE': 1.4}}}
    doc_v2 = N.build_native_shape_from_runs(
        runs, station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW,
        aggregation_mode=N.SHAPE_AGGREGATION_SKILL_AGE, skill_mae=skill,
    )
    verify(doc_v2, N.SCHEMA_V2)
    assert doc_v2['systems_used'] == ['ARPEGE', 'GFS_HOURLY']  # GFS dropped when GFS_HOURLY present
    assert doc_v2['weights_by_system']['GFS_HOURLY'] > doc_v2['weights_by_system']['ARPEGE']
    assert doc_v2['shape_spread_c_24'][6] > 0.5
    N.validate_native_shape_evidence(
        doc_v2, station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW,
    )

    # 2) Student-t v4 spread_sd_scale widens effective_noise_sd_c when shape_spread_c > 0
    geom = L.finite_geometry(['20', '21', '22'], {'20': [None, 20.5], '21': [20.5, 21.5], '22': [21.5, None]})
    lik_v4 = L.StudentTIncrementLikelihood.from_mapping({
        'intercept_c': 0.0, 'residual_slope': 0.5, 'prior_offset_slope': 0.8,
        'noise_sd_c': 0.3, 'station_sd_scale': 0.5, 't_df': 8.0, 'spread_sd_scale': 0.6,
    })
    r0 = L.update_v3([0.2, 0.6, 0.2], geom, delta_c=0.4, reference_forecast_c=21.0,
                     likelihood=lik_v4, station_resid_sd_c=0.8, shape_spread_c=0.0)
    r1 = L.update_v3([0.2, 0.6, 0.2], geom, delta_c=0.4, reference_forecast_c=21.0,
                     likelihood=lik_v4, station_resid_sd_c=0.8, shape_spread_c=1.5)
    assert r0['schema'] == L.SCHEMA_V4 and r1['schema'] == L.SCHEMA_V4
    assert r1['effective_noise_sd_c'] > r0['effective_noise_sd_c']
    assert r1['shape_spread_c'] == pytest.approx(1.5)

    # 3) Real SQLite schema for yday_err_c (lineage_json carries bucket_intervals_c_json) + yday_err_scale=0.25
    env = _setup_v4_chain(tmp_path, monkeypatch, corrupt_om_temp=True)
    prev_day = '2026-10-09'
    arch_db = tmp_path / 'archive.db'
    ac = sqlite3.connect(arch_db)
    ac.execute('CREATE TABLE reported_trajectory_canonical_station_day_bounds (station_id TEXT, event_date TEXT, observed_max_c REAL)')
    ac.execute('INSERT INTO reported_trajectory_canonical_station_day_bounds VALUES (?, ?, ?)', ('ZUUU', prev_day, 24.0))
    ac.commit(); ac.close()

    tc = sqlite3.connect(env['target_db'])
    tc.execute(
        'CREATE TABLE IF NOT EXISTS basket_probability_envelope ('
        'station_id TEXT, event_date TEXT, stage TEXT, state TEXT, decision_at_utc TEXT,'
        ' bucket_ordinals_json TEXT, probabilities_json TEXT, lineage_json TEXT)'
    )
    tc.execute(
        'INSERT INTO basket_probability_envelope VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        (
            'ZUUU', prev_day, 'P0', 'COMMITTED', prev_day + 'T12:00:00Z',
            json.dumps({'20': 0, '21': 1, '22': 2}),
            json.dumps({'20': 0.0, '21': 1.0, '22': 0.0}),
            json.dumps({'bucket_intervals_c_json': json.dumps({'20': [None, 20.5], '21': [20.5, 21.5], '22': [21.5, None]})}),
        ),
    )
    tc.commit(); tc.close()

    base_v9 = {
        'schema': 'tmax_composite_shift_v1', 'version': 'nat-v9-test',
        'temperature_reference_mode': N.TEMPERATURE_REFERENCE_MODE_NATIVE,
        'rmax_observation_scope': B.RMAX_SCOPE_ALL_SETTLING,
        'shape_aggregation_mode': N.SHAPE_AGGREGATION_SKILL_AGE,
        'yday_err_scale': 0.25,
        'fitted_at_utc': '2026-10-09T00:00:00Z', 'window': ['2024-11-01', '2026-10-08'],
        'features': ['sw', 'rh', 'dew', 'wind', 'tdev', 'rain', 'yday_err', 'phys'],
        'phys': {'peak_hour': 15, 'first_hour': 6, 'fleet_c': 0.1, 'c': {'ZUUU': 0.1}},
        'by_hour': {
            str(h): {
                'features': ['sw', 'rh', 'dew', 'wind', 'tdev', 'rain', 'yday_err', 'phys'],
                'fleet_coef': [0.002, 0.01, 0.02, 0.03, 0.5, -0.2, 0.4, 1.0],
                'fleet_resid_sd_c': 0.85,
                'stations': {'ZUUU': {'icpt_c': 0.1, 'coef': [0.002, 0.01, 0.02, 0.03, 0.5, -0.2, 0.4, 1.0], 'resid_sd_c': 0.85}},
            } for h in range(24)
        },
    }
    b9_path = tmp_path / 'base_v9.json'
    b9_path.write_text(json.dumps(base_v9))
    night_path = tmp_path / 'night_v9.json'
    night_path.write_text(json.dumps({'schema': 'tmax_composite_night_icpt_v1', 'entries': {}}))
    v9_pair = env['ms'].capture(b9_path, night_path)['snapshot']['pair_sha256']
    cap = S.capture_production_scope(
        {
            'schema': S.REQUEST_SCHEMA, 'as_of_utc': CUT,
            'model_pair_key': v9_pair, 'satellite_product': S.NATIVE_PRODUCT,
            'target_db': str(env['target_db']), 'archive_db': str(arch_db),
            'allow_network': False, 'p0_row': env['row'], 'awc_evidence': env['awc'],
        },
        weather_store=env['ws'], model_store=env['ms'], cache_root=tmp_path / 'cache_v9',
    )
    assert cap['state'] == 'READY_CANDIDATE', cap
    # Yesterday obs=24.0, P0 mu=21.0 -> raw yday_err=3.0 -> scaled by 0.25 = 0.75!
    assert cap['prefix']['features']['yday_err'] == pytest.approx(0.75, abs=1e-6)
    assert cap['prefix']['shape_aggregation_mode'] == N.SHAPE_AGGREGATION_SKILL_AGE
    assert cap['prefix']['shape_spread_c'] >= 0.0


def test_late_evening_partial_run_does_not_evict_complete_diurnal_curve():
    # Early run covers full day 06..23 local; late evening run covers only 20..23 local.
    full_hourly = {
        f'2026-11-28T{h:02d}:00:00Z': 10.0 + 6.0 * (1.0 - abs(h - 20) / 14.0)
        for h in range(6, 24)
    }
    full_hourly['2026-11-29T00:00:00Z'] = 15.0
    full_hourly['2026-11-29T03:00:00Z'] = 12.0
    partial_hourly = {
        '2026-11-29T00:00:00Z': 15.0,
        '2026-11-29T03:00:00Z': 12.0,
    }
    runs = [
        {
            'station_id': 'KAUS', 'target_local_date': '2026-11-28',
            'ensemble_system_id': 'NOAA_GFS_025_HOURLY_NATIVE_POINT',
            'run_init_utc': '2026-11-28T12:00:00Z',
            'knowable_at_utc': '2026-11-28T16:30:00Z',
            'hourly_c_json': json.dumps(full_hourly),
            'content_sha256': 'a' * 64,
        },
        {
            'station_id': 'KAUS', 'target_local_date': '2026-11-28',
            'ensemble_system_id': 'NOAA_GFS_025_HOURLY_NATIVE_POINT',
            'run_init_utc': '2026-11-29T00:00:00Z',
            'knowable_at_utc': '2026-11-29T04:40:00Z',
            'hourly_c_json': json.dumps(partial_hourly),
            'content_sha256': 'b' * 64,
        },
    ]
    ev = N.build_native_shape_from_runs(
        runs, station_id='KAUS', event_date='2026-11-28',
        settlement_timezone='America/Chicago',
        as_of_utc='2026-11-29T05:20:00Z', computed_at_utc='2026-11-29T05:20:05Z',
        aggregation_mode=N.SHAPE_AGGREGATION_SKILL_AGE,
    )
    assert ev['systems_used'] == ['GFS_HOURLY']
    assert ev['run_inits_by_system']['GFS_HOURLY'] == '2026-11-28T12:00:00Z'


def test_v7_fog_features_and_station_likelihood_override_preserve_other_stations(tmp_path, monkeypatch):
    from bayes_basket_target import station_day_board as sdb

    env = _setup_v4_chain(tmp_path, monkeypatch, corrupt_om_temp=True)
    # Build v7 base docs with lowcloud_drop and sw_jump at H=10
    v7_full_feats = ['sw', 'rh', 'dew', 'wind', 'tdev', 'rain', 'lowcloud_drop', 'sw_jump', 'phys']
    v7_full_coef = [0.002, 0.01, 0.02, 0.03, 0.5, -0.2, 0.8, 0.15, 1.0]
    v7_mo_feats = ['rh', 'dew', 'wind', 'tdev', 'rain', 'lowcloud_drop']
    v7_mo_coef = [0.01, 0.02, 0.03, 0.5, -0.2, 0.8]

    base_full_v7 = {
        'schema': 'tmax_composite_shift_v1', 'version': 'nat-v7-test',
        'temperature_reference_mode': N.TEMPERATURE_REFERENCE_MODE_NATIVE,
        'fitted_at_utc': '2026-10-09T00:00:00Z', 'window': ['2024-11-01', '2026-10-08'],
        'features': ['sw', 'rh', 'dew', 'wind', 'tdev', 'rain', 'phys'],
        'phys': {'peak_hour': 15, 'fleet_c': 0.4, 'c': {'ZUUU': 0.5}},
        'by_hour': {
            str(h): {
                'features': v7_full_feats if h == 10 else ['sw', 'rh', 'dew', 'wind', 'tdev', 'rain', 'phys'],
                'fleet_coef': v7_full_coef if h == 10 else [0.002, 0.01, 0.02, 0.03, 0.5, -0.2, 1.0],
                'fleet_resid_sd_c': 0.8,
                'stations': {'ZUUU': {'coef': v7_full_coef if h == 10 else [0.002, 0.01, 0.02, 0.03, 0.5, -0.2, 1.0], 'icpt_c': 0.1, 'resid_sd_c': 0.7}},
                'target_mode': 'delta_tmax',
                't_df': 5.0,
            }
            for h in range(24)
        },
    }
    base_mo_v7 = {
        'schema': 'tmax_composite_shift_v1', 'version': 'nat-mo-v7-test',
        'temperature_reference_mode': N.TEMPERATURE_REFERENCE_MODE_NATIVE,
        'mos_feature_set': 'metar_only_no_sat_v1',
        'fitted_at_utc': '2026-10-09T00:00:00Z', 'window': ['2024-11-01', '2026-10-08'],
        'features': ['rh', 'dew', 'wind', 'tdev', 'rain'],
        'phys': {'peak_hour': 15, 'fleet_c': 0.0, 'c': {'ZUUU': 0.0}},
        'by_hour': {
            str(h): {
                'features': v7_mo_feats if h == 10 else ['rh', 'dew', 'wind', 'tdev', 'rain'],
                'fleet_coef': v7_mo_coef if h == 10 else [0.01, 0.02, 0.03, 0.5, -0.2],
                'fleet_resid_sd_c': 0.9,
                'stations': {'ZUUU': {'coef': v7_mo_coef if h == 10 else [0.01, 0.02, 0.03, 0.5, -0.2], 'icpt_c': 0.1, 'resid_sd_c': 0.85}},
                'target_mode': 'delta_tmax',
                't_df': 5.0,
            }
            for h in range(24)
        },
    }
    night_p = tmp_path / 'night_v7.json'
    night_p.write_text(json.dumps({'schema': 'tmax_composite_night_icpt_v1', 'entries': {}}))
    bf_p = tmp_path / 'bf_v7.json'; bf_p.write_text(json.dumps(base_full_v7))
    bm_p = tmp_path / 'bm_v7.json'; bm_p.write_text(json.dumps(base_mo_v7))
    full_cap = env['ms'].capture(bf_p, night_p)
    mo_cap = env['ms'].capture(bm_p, night_p)

    # Make 07Z overcast (OVC010 -> 1.0) and 10Z scattered (FEW030 -> 1.5/8 = 0.1875) -> lowcloud_drop = +0.8125
    rows_awc = []
    for h in range(11):
        rep = _awc_report(h)
        if h == 7:
            raw = f'METAR ZUUU 10{h:02d}00Z 09005MPS 4000 OVC010 18/16 Q1013'
            rep = {**rep, 'raw_text': raw, 'raw_object_sha256': hashlib.sha256(raw.encode()).hexdigest()}
        elif h == 10:
            raw = f'METAR ZUUU 10{h:02d}00Z 09005MPS 9999 FEW030 22/10 Q1013'
            rep = {**rep, 'raw_text': raw, 'raw_object_sha256': hashlib.sha256(raw.encode()).hexdigest()}
        rows_awc.append(rep)
    awc_fog = {**env['awc'], 'rows': rows_awc}
    awc_fog['receipt_sha256'] = content_sha256({k: v for k, v in awc_fog.items() if k != 'receipt_sha256'})

    req = {
        'schema': S.REQUEST_SCHEMA, 'as_of_utc': CUT,
        'model_pair_key': full_cap['snapshot']['pair_sha256'],
        'metar_only_model_pair_key': mo_cap['snapshot']['pair_sha256'],
        'satellite_product': S.NATIVE_PRODUCT,
        'target_db': str(env['target_db']), 'archive_db': str(tmp_path / 'unused-archive.db'),
        'allow_network': False, 'p0_row': env['row'], 'awc_evidence': awc_fog,
    }
    res = S.capture_production_scope(
        req, weather_store=env['ws'], model_store=env['ms'], cache_root=tmp_path / 'cache_v7',
    )
    assert res['state'] == 'READY_CANDIDATE', res
    px = res['prefix']
    # Sat SWR at h=9 is 259.0, h=10 is 260.0 -> sw_jump = +0.01; lowcloud_drop = 1.0 - 0.1875 = 0.8125
    assert px['features']['lowcloud_drop'] == pytest.approx(0.8125, abs=1e-6)
    assert px['features']['sw_jump'] == pytest.approx(0.01, abs=1e-6)

    # Verify board._composite_at computes exact same lowcloud_drop and sw_jump
    shape = res['native_shape_evidence']['shape_c_24']
    by_h_board = {}
    for h in range(11):
        lc_f = 1.0 if h == 7 else (0.1875 if h == 10 else 0.75)
        t_v = 18.0 if h == 7 else 22.0
        td_v = 16.0 if h == 7 else 10.0
        by_h_board[h] = {
            'hour': h,
            'obs': {'temp_c': t_v, 'dew_c': td_v, 'rh_pct': 50.0, 'wind_mps': 5.0, 'precip': False, 'low_cloud_frac': lc_f},
            'forecast': {'temp_c_p0': 21.1 + shape[h], 'dew_c_d1': 11.0, 'rh_pct_d1': 60.0, 'wind_mps_d1': 4.0, 'sw_d1': 200.0},
            'sat_sw_wm2': (250.0 + h) if 6 <= h <= 10 else None,
        }
    for h in range(11, 24):
        by_h_board[h] = {'hour': h, 'obs': None, 'forecast': {'temp_c_p0': 21.1 + shape[h], 'sw_d1': 200.0}, 'sat_sw_wm2': None}
    comp = sdb._composite_at(by_h_board, 'ZUUU', base_full_v7, 10, temp_fc_key='temp_c_p0')
    assert comp is not None
    assert comp['x']['lowcloud_drop'] == pytest.approx(round(0.8125, 2))
    assert comp['x']['sw_jump'] == pytest.approx(0.01)

    fleet_entry = {
        'likelihood': {'intercept_c': 0.0, 'residual_slope': 0.5, 'prior_offset_slope': 0.7, 'noise_sd_c': 0.4, 'station_sd_scale': 0.6, 't_df': 6.0},
        'hurdle': {'intercept': 0.0, 'logit_slope': 1.0, 'cool_slope': 0.1, 'hours_since_peak_slope': 0.05, 'headroom_slope': -0.2, 'rem_rise_slope': -0.2},
    }
    zuuu_entry = {
        'likelihood': {'intercept_c': 0.35, 'residual_slope': 0.85, 'prior_offset_slope': 0.9, 'noise_sd_c': 0.25, 'station_sd_scale': 0.5, 't_df': 4.5},
        'hurdle': {'intercept': -0.2, 'logit_slope': 1.1, 'cool_slope': 0.3, 'hours_since_peak_slope': 0.1, 'headroom_slope': -0.4, 'rem_rise_slope': -0.3},
    }
    v7_art = sealed({
        'schema': M.ARTIFACT_SCHEMA_V7,
        'model_id': 'v7-test',
        'temperature_reference_mode': N.TEMPERATURE_REFERENCE_MODE_NATIVE,
        'parameters_by_hour': {str(h): fleet_entry for h in range(24)},
        'metar_only_parameters_by_hour': {str(h): fleet_entry for h in range(24)},
        'station_parameters_by_hour': {'ZUUU': {str(h): zuuu_entry for h in range(24)}},
        'station_metar_only_parameters_by_hour': {'ZUUU': {str(h): zuuu_entry for h in range(24)}},
        'frozen_base_raw_sha256': full_cap['snapshot']['sources']['base']['raw_sha256'],
        'frozen_base_content_sha256': full_cap['snapshot']['sources']['base']['document_sha256'],
        'metar_only_base_raw_sha256': mo_cap['snapshot']['sources']['base']['raw_sha256'],
        'metar_only_base_content_sha256': mo_cap['snapshot']['sources']['base']['document_sha256'],
        'geometry_version': GEOMETRY_VERSION,
        'probability_floor': 0.001, 'delta_kind': 'mos_total',
        'mos_variant': M.MODE, 'temperature_unit': 'degC',
        'source_audit_content_sha256': '3' * 64,
        'available_at_utc': DAY + 'T07:00:00Z',
        'activation': {
            'mode': 'explicit_user_override', 'charter': 285,
            'authorized_at_utc': DAY + 'T06:00:00Z',
            'authorization_text': M.AUTHORIZATION_TEXT,
            'formal_oos_rows': 0,
        },
    })
    assert M.select_likelihood_parameters(v7_art, 10, evidence_mode='FULL_SAT_MOS', station_id='ZUUU') == zuuu_entry
    assert M.select_likelihood_parameters(v7_art, 10, evidence_mode='FULL_SAT_MOS', station_id='RCSS') == fleet_entry

    proof = sealed({
        'schema': M.HARD_BOUND_SCHEMA, 'station_id': 'ZUUU', 'event_date': DAY,
        'settlement_timezone': 'UTC', 'p0_root_content_sha256': env['root'].content_sha256,
        'as_of_utc': DECISION, 'hard_bound_c': 20.5, 'excluded_buckets': ['20'],
        'canonical_bounds_content_sha256': '4' * 64, 'canonical_observation_content_sha256': '5' * 64,
    })
    facts = {
        'canonical_observation_event_id': 'obs-10', 'canonical_observation_sha256': '5' * 64,
        'canonical_observation_committed_at': DAY + 'T10:05:00Z', 'source_lane': 'AWC',
        'report_type': 'METAR', 'hard_bound_id': 'bound-10', 'reported_high_c': '20.5',
    }
    env_v7 = M.materialize_mos_bayes(
        env['root'], px, v7_art,
        decision_at_utc=DECISION, root_committed_at_utc=DAY + 'T04:01:00Z',
        excluded_buckets=['20'], hard_bound_proof=proof, observation_evidence_lineage=facts,
    )
    rcpt = json.loads(env_v7.lineage['mos_bayes_update_json'])
    assert rcpt['math_receipt']['likelihood_parameters'] == zuuu_entry['likelihood']
    M.assert_mos_execution_evidence(env_v7.lineage, envelope=env_v7, p0_root=env['root'])


def test_p0_open_bucket_untruncated_ngr_mu_c_and_legacy_fallback():
    """Open-ended top bucket (e.g. LIMC 2026-12-12: true_mu=10.33C vs truncated 8.94C at p_top=0.98)
    must resolve to exact continuous p0_ngr_json['mu_c'], while legacy references without
    p0_ngr_mu_c fall back bit-identically to p0_discrete_mean_c.
    """
    from bayes_basket_target.contracts import ProbabilityEnvelope
    from bayes_basket_target.physical_increment_evidence import freeze_p0_reference

    ordered = ['<=6°C', '7°C', '8°C', '>=9°C']
    intervals = {'<=6°C': [None, 6.5], '7°C': [6.5, 7.5], '8°C': [7.5, 8.5], '>=9°C': [8.5, None]}
    probs = {'<=6°C': 0.001, '7°C': 0.004, '8°C': 0.015, '>=9°C': 0.980}

    # 1) Legacy synthetic reference without p0_ngr_mu_c -> identical to p0_discrete_mean_c (~8.973C)
    ref_legacy = {'ordered_buckets': ordered, 'bucket_intervals_c': intervals, 'probabilities': probs}
    disc_mu = N.p0_discrete_mean_c(ref_legacy)
    assert disc_mu == pytest.approx(0.001 * 6.0 + 0.004 * 7.0 + 0.015 * 8.0 + 0.980 * 9.0)
    assert N.p0_unmasked_mean_c(ref_legacy) == pytest.approx(disc_mu)

    # 2) Direct p0_ngr_mu_c and lineage.p0_ngr_json both return exact untruncated 10.33C (0.00C error)
    assert N.p0_unmasked_mean_c({**ref_legacy, 'p0_ngr_mu_c': 10.33}) == pytest.approx(10.33)
    assert N.p0_unmasked_mean_c({
        **ref_legacy,
        'lineage': {'p0_ngr_json': json.dumps({'rule': 'p0_ngr_v11', 'mu_c': 10.33})},
    }) == pytest.approx(10.33)

    # 3) freeze_p0_reference extracts p0_ngr_mu_c when present and omits it when absent
    def _make_row(extra_lineage: dict) -> tuple[ProbabilityEnvelope, dict]:
        lin = {'bucket_intervals_c_json': json.dumps(intervals), **extra_lineage}
        env = ProbabilityEnvelope.from_mapping({
            'stage': 'P0', 'checkpoint_id': 'p0-open-test', 'station_id': 'LIMC',
            'event_date': '2026-12-12', 'settlement_timezone': 'Europe/Rome',
            'decision_at_utc': '2026-12-11T10:00:00Z', 'fresh_until_utc': '2026-12-12T23:00:00Z',
            'posterior_version': 'calibrated_native_cross_ensemble_p0_v37',
            'posterior_sha256': 'a' * 64, 'bridge_sha256': 'b' * 64,
            'bucket_ordinals': {b: i for i, b in enumerate(ordered)},
            'probabilities': probs, 'lineage': lin,
        })
        raw = env.to_dict()
        row = {k: v for k, v in raw.items() if k not in {'schema', 'bucket_ordinals', 'probabilities', 'lineage'}}
        row.update({k + '_json': json.dumps(raw[k], sort_keys=True, separators=(',', ':')) for k in ('bucket_ordinals', 'probabilities', 'lineage')})
        row.update(state='COMMITTED', created_at='2026-12-11T10:01:00Z', content_sha256=env.content_sha256)
        return env, row

    _, row_no_ngr = _make_row({})
    frozen_no_ngr = freeze_p0_reference(row_no_ngr)
    assert 'p0_ngr_mu_c' not in frozen_no_ngr
    assert N.p0_unmasked_mean_c(frozen_no_ngr) == pytest.approx(disc_mu)

    env_ngr, row_ngr = _make_row({'p0_ngr_json': json.dumps({'rule': 'p0_ngr_v11', 'mu_c': 10.33})})
    frozen_ngr = freeze_p0_reference(row_ngr)
    assert frozen_ngr['p0_ngr_mu_c'] == pytest.approx(10.33)
    assert N.p0_unmasked_mean_c(frozen_ngr) == pytest.approx(10.33)
    assert N.p0_unmasked_mean_c(M._root_reference(env_ngr, '2026-12-11T10:01:00Z')) == pytest.approx(10.33)


def test_materializer_enforces_untruncated_p0_mu_and_accepts_legacy_committed_receipts(tmp_path: Path, monkeypatch):
    """New P1 materialization strictly enforces untruncated p0_ngr_mu_c, while
    assert_mos_execution_evidence stays backward-compatible with historical receipts
    that were committed under the legacy discrete finite_geometry mean.
    """
    env = _setup_v4_chain(tmp_path, monkeypatch, corrupt_om_temp=True)
    base_root = env['root']
    # Build a P0 root carrying an untruncated continuous p0_ngr_json['mu_c'] = 22.85 (vs discrete 21.10)
    raw_root = base_root.to_dict()
    raw_root['lineage'] = {**raw_root['lineage'], 'p0_ngr_json': json.dumps({'rule': 'p0_ngr_v11', 'mu_c': 22.85})}
    ngr_root = ProbabilityEnvelope.from_mapping(raw_root)
    committed = DAY + 'T04:01:00Z'
    ngr_ref = M._root_reference(ngr_root, committed)
    assert N.p0_discrete_mean_c(ngr_ref) == pytest.approx(21.1)
    assert N.p0_unmasked_mean_c(ngr_ref) == pytest.approx(22.85)

    ngr_row = {k: v for k, v in ngr_root.to_dict().items() if k not in {'bucket_ordinals', 'probabilities', 'lineage'}}
    ngr_row.update({k + '_json': json.dumps(ngr_root.to_dict()[k]) for k in ('bucket_ordinals', 'probabilities', 'lineage')})
    ngr_row.update(state='COMMITTED', created_at=committed, content_sha256=ngr_root.content_sha256)

    # Full production scope capture -> prefix carries untruncated forecast_tmax_c = 22.85
    req = {
        'schema': S.REQUEST_SCHEMA, 'as_of_utc': CUT,
        'model_pair_key': env['full_pair'], 'metar_only_model_pair_key': env['mo_pair'],
        'satellite_product': S.NATIVE_PRODUCT,
        'target_db': str(env['target_db']), 'archive_db': str(tmp_path / 'unused-archive.db'),
        'allow_network': False, 'p0_row': ngr_row, 'awc_evidence': env['awc'],
    }
    res = S.capture_production_scope(
        req, weather_store=env['ws'], model_store=env['ms'], cache_root=env['cache'],
    )
    assert res['state'] == 'READY_CANDIDATE'
    px = res['prefix']
    assert px['forecast_tmax_c'] == pytest.approx(22.85)
    assert px['p0_unmasked_mean_c'] == pytest.approx(22.85)

    v3_entry = {
        'likelihood': {'intercept_c': 0.0, 'residual_slope': 0.5, 'prior_offset_slope': 0.7, 'noise_sd_c': 0.4, 'station_sd_scale': 0.6, 't_df': 6.0},
        'hurdle': {'intercept': 0.0, 'logit_slope': 1.0, 'cool_slope': 0.1, 'hours_since_peak_slope': 0.05, 'headroom_slope': -0.2, 'rem_rise_slope': -0.2},
    }
    v4_art = sealed({
        'schema': M.ARTIFACT_SCHEMA_V4, 'model_id': 'v4-open-bucket-test',
        'temperature_reference_mode': N.TEMPERATURE_REFERENCE_MODE_NATIVE,
        'parameters_by_hour': {str(h): v3_entry for h in range(24)},
        'metar_only_parameters_by_hour': {str(h): v3_entry for h in range(24)},
        'frozen_base_raw_sha256': env['full_src']['raw_sha256'],
        'frozen_base_content_sha256': env['full_src']['document_sha256'],
        'metar_only_base_raw_sha256': env['mo_src']['raw_sha256'],
        'metar_only_base_content_sha256': env['mo_src']['document_sha256'],
        'geometry_version': GEOMETRY_VERSION,
        'probability_floor': 0.001, 'delta_kind': 'mos_total',
        'mos_variant': M.MODE, 'temperature_unit': 'degC',
        'source_audit_content_sha256': '3' * 64,
        'available_at_utc': DAY + 'T07:00:00Z',
        'activation': {
            'mode': 'explicit_user_override', 'charter': 285,
            'authorized_at_utc': DAY + 'T06:00:00Z',
            'authorization_text': M.AUTHORIZATION_TEXT,
            'formal_oos_rows': 0,
        },
    })
    proof = sealed({
        'schema': M.HARD_BOUND_SCHEMA, 'station_id': 'ZUUU', 'event_date': DAY,
        'settlement_timezone': 'UTC', 'p0_root_content_sha256': ngr_root.content_sha256,
        'as_of_utc': DECISION, 'hard_bound_c': 20.5, 'excluded_buckets': ['20'],
        'canonical_bounds_content_sha256': '4' * 64, 'canonical_observation_content_sha256': '5' * 64,
    })
    facts = {
        'canonical_observation_event_id': 'obs-10', 'canonical_observation_sha256': '5' * 64,
        'canonical_observation_committed_at': DAY + 'T10:05:00Z', 'source_lane': 'AWC',
        'report_type': 'METAR', 'hard_bound_id': 'bound-10', 'reported_high_c': '20.5',
    }
    # 1) New materialization rejects truncated discrete forecast_tmax_c=21.10!
    bad_px = {k: v for k, v in px.items() if k != 'content_sha256'}
    bad_px['forecast_tmax_c'] = 21.1
    with pytest.raises(ContractError, match='mos_materializer_p0_centre_mismatch'):
        M.materialize_mos_bayes(
            ngr_root, sealed(bad_px), v4_art,
            decision_at_utc=DECISION, root_committed_at_utc=committed,
            excluded_buckets=['20'], hard_bound_proof=proof, observation_evidence_lineage=facts,
        )

    # 2) New materialization succeeds with untruncated 22.85 and passes assert_mos_execution_evidence
    p1_new = M.materialize_mos_bayes(
        ngr_root, px, v4_art,
        decision_at_utc=DECISION, root_committed_at_utc=committed,
        excluded_buckets=['20'], hard_bound_proof=proof, observation_evidence_lineage=facts,
    )
    assert json.loads(p1_new.lineage['mos_bayes_update_json'])['forecast_tmax_c'] == pytest.approx(22.85)
    M.assert_mos_execution_evidence(p1_new.lineage, envelope=p1_new, p0_root=ngr_root)

    # 3) Historical committed receipt (forecast_tmax_c = legacy discrete 21.10 on the same ngr_root)
    #    is STILL accepted by assert_mos_execution_evidence for strict backward compatibility!
    rcpt_old = json.loads(p1_new.lineage['mos_bayes_update_json'])
    rcpt_old_body = {k: v for k, v in rcpt_old.items() if k != 'content_sha256'}
    rcpt_old_body['forecast_tmax_c'] = 21.1
    from bayes_basket_target.mos_increment_likelihood import (
        HurdleBoundaryParameters, StudentTIncrementLikelihood, finite_geometry, update_v3,
    )
    geom = rcpt_old_body['geometry']
    ordered_b = geom['ordered_buckets']
    mr_old = rcpt_old_body['math_receipt']
    replay_legacy = update_v3(
        [ngr_root.probabilities[k] for k in ordered_b],
        finite_geometry(ordered_b, geom['bucket_intervals_c']),
        delta_c=rcpt_old_body['delta_total_c'],
        reference_forecast_c=21.1,
        likelihood=StudentTIncrementLikelihood.from_mapping(mr_old['likelihood_parameters']),
        hurdle=HurdleBoundaryParameters.from_mapping(mr_old['hurdle_parameters']),
        station_resid_sd_c=mr_old['station_resid_sd_c'],
        hard_bound_c=mr_old['hard_bound_c'],
        cooling_from_peak_c=mr_old['cooling_from_peak_c'],
        hours_since_peak=mr_old['hours_since_peak'],
        excluded=mr_old['excluded_indices'],
        floor=mr_old['probability_floor'],
    )
    rcpt_old_body['math_receipt'] = replay_legacy
    rcpt_old_sealed = sealed(rcpt_old_body)
    legacy_lineage = {
        **p1_new.lineage,
        'mos_bayes_update_json': json.dumps(rcpt_old_sealed, sort_keys=True, separators=(',', ':')),
        'mos_bayes_receipt_sha256': rcpt_old_sealed['content_sha256'],
    }
    M.assert_mos_execution_evidence(legacy_lineage, p0_root=ngr_root)


def test_delta_stitch_v2_default_s4b_s1b_s5a_and_v1_backward_compat():
    import math
    import numpy as np

    def _curve_json(hours, fn):
        pts = {}
        for h in hours:
            stamp = (datetime.fromisoformat(f'{DAY}T00:00:00+00:00') + timedelta(hours=h)).strftime('%Y-%m-%dT%H:%M:%SZ')
            pts[stamp] = round(float(fn(h)), 4)
        return json.dumps(pts, sort_keys=True)

    # 1) Default aggregation_mode is SKILL_AGE_DELTA_STITCH_V2 (S4b + S1b 3h x0.50 + S5A)
    # Model A (1h GFS_HOURLY): covers 8..23 (missing 0..7), peaks at h=14
    # Model B (3h IFS_HRES): covers 0..24, peaks at h=16 (creates peak disagreement Delta_flat > 0)
    fn_1h = lambda h: 25.0 - 6.0 * 0.5 * (1.0 - math.cos((h - 14.0) * math.pi / 12.0))
    fn_3h = lambda h: 24.0 - 8.0 * 0.5 * (1.0 - math.cos((h - 16.0) * math.pi / 12.0))
    runs = [
        {
            'station_id': 'ZUUU', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['GFS_HOURLY'],
            'run_init_utc': DAY + 'T06:00:00Z', 'knowable_at_utc': DAY + 'T09:00:00Z',
            'hourly_c_json': _curve_json(range(8, 24), fn_1h),
            'content_sha256': '1' * 64,
        },
        {
            'station_id': 'ZUUU', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['IFS_HRES'],
            'run_init_utc': DAY + 'T06:00:00Z', 'knowable_at_utc': DAY + 'T09:00:00Z',
            'hourly_c_json': _curve_json(range(0, 25, 3), fn_3h),
            'content_sha256': '2' * 64,
        },
    ]
    # Equal MAE and identical run_init -> S1b 3h penalty x0.50 gives GFS_HOURLY 2/3, IFS_HRES 1/3!
    equal_skill = {'fleet': {'GFS_HOURLY': 1.0, 'IFS_HRES': 1.0}, 'stations': {}}
    doc_def = N.build_native_shape_from_runs(
        runs, station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW, skill_mae=equal_skill,
    )
    verify(doc_def, N.SCHEMA_V2)
    assert doc_def['shape_aggregation_mode'] == N.SHAPE_AGGREGATION_DELTA_STITCH_V2
    assert doc_def['weights_by_system']['GFS_HOURLY'] == pytest.approx(2.0 / 3.0, abs=1e-5)
    assert doc_def['weights_by_system']['IFS_HRES'] == pytest.approx(1.0 / 3.0, abs=1e-5)

    # S4b: morning 0..7 slope must follow IFS_HRES (ONLY model covering 0..7), ZERO flat-line clamp!
    sh_v2 = np.asarray(doc_def['shape_c_24'], dtype=float)
    ifs_curve = np.asarray(
        N.interpolate_local_hourly_curve(runs[1]['hourly_c_24'] if 'hourly_c_24' in runs[1] else runs[1]['hourly_c_json'],
                                         event_date=DAY, settlement_timezone='UTC'),
        dtype=float,
    )
    ifs_sh = ifs_curve - float(np.max(ifs_curve))
    for h in range(1, 8):
        assert (sh_v2[h] - sh_v2[h - 1]) == pytest.approx(ifs_sh[h] - ifs_sh[h - 1], abs=1e-12)

    # S5A: unrezeroed conditional deficit -> max(sh_v2) < 0 when models disagree on peak hour (14 vs 16)
    assert float(np.max(sh_v2)) < -0.02
    assert float(np.max(sh_v2)) >= -3.0
    assert all(v <= 1e-9 for v in sh_v2)
    N.validate_native_shape_evidence(
        doc_def, station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW,
    )

    # 2) Validation bounds: reject max > 1e-9 or max < -3.0 on V2, and keep strict abs(max) <= 1e-9 on V1
    bad_hi = {k: v for k, v in doc_def.items() if k != 'content_sha256'}
    bad_hi['shape_c_24'] = [x - float(np.max(sh_v2)) + 0.05 for x in sh_v2]
    with pytest.raises(ContractError, match='MOS_NATIVE_SHAPE_VECTOR_INVALID'):
        N.validate_native_shape_evidence(
            sealed(bad_hi), station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
            as_of_utc=CUT, computed_at_utc=NOW,
        )
    bad_lo = {k: v for k, v in doc_def.items() if k != 'content_sha256'}
    bad_lo['shape_c_24'] = [x - 3.5 for x in sh_v2]
    with pytest.raises(ContractError, match='MOS_NATIVE_SHAPE_VECTOR_INVALID'):
        N.validate_native_shape_evidence(
            sealed(bad_lo), station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
            as_of_utc=CUT, computed_at_utc=NOW,
        )

    doc_v1 = N.build_native_shape_from_runs(
        runs, station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW,
        aggregation_mode=N.SHAPE_AGGREGATION_SKILL_AGE, skill_mae=equal_skill,
    )
    assert doc_v1['shape_aggregation_mode'] == N.SHAPE_AGGREGATION_SKILL_AGE
    assert doc_v1['weights_by_system']['GFS_HOURLY'] == pytest.approx(0.5, abs=1e-5)
    assert max(doc_v1['shape_c_24']) == pytest.approx(0.0, abs=1e-12)
    N.validate_native_shape_evidence(
        doc_v1, station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW,
    )
    # V1 must still reject non-zero max
    bad_v1 = {k: v for k, v in doc_v1.items() if k != 'content_sha256'}
    bad_v1['shape_c_24'] = [x - 0.1 for x in doc_v1['shape_c_24']]
    with pytest.raises(ContractError, match='MOS_NATIVE_SHAPE_VECTOR_INVALID'):
        N.validate_native_shape_evidence(
            sealed(bad_v1), station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
            as_of_utc=CUT, computed_at_utc=NOW,
        )

    # 3) Edge fallback: single partial model (no model covers 0..7) & predawn cold-front physical cap (max <= 0)
    single_partial = [runs[0]]
    doc_single = N.build_native_shape_from_runs(
        single_partial, station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW, skill_mae=equal_skill,
    )
    assert all(math.isfinite(x) for x in doc_single['shape_c_24'])
    assert max(doc_single['shape_c_24']) == pytest.approx(0.0, abs=1e-12)
    N.validate_native_shape_evidence(
        doc_single, station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW,
    )

    # Predawn cold front: early 3h model sees warm midnight (h=0 -> 20C, h=12 -> 12C),
    # later 1h model starts at h=8 (h=8..23 cooling 12C -> 8C) -> cap keeps shape <= 0
    runs_cf = [
        {
            'station_id': 'ZUUU', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['GFS_HOURLY'],
            'run_init_utc': DAY + 'T06:00:00Z', 'knowable_at_utc': DAY + 'T09:00:00Z',
            'hourly_c_json': _curve_json(range(8, 24), lambda h: 12.0 - 0.25 * (h - 8)),
            'content_sha256': '3' * 64,
        },
        {
            'station_id': 'ZUUU', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['IFS_HRES'],
            'run_init_utc': DAY + 'T00:00:00Z', 'knowable_at_utc': DAY + 'T04:00:00Z',
            'hourly_c_json': _curve_json(range(0, 25, 3), lambda h: 20.0 - 0.8 * min(h, 10) - 0.25 * max(0, h - 10)),
            'content_sha256': '4' * 64,
        },
    ]
    doc_cf = N.build_native_shape_from_runs(
        runs_cf, station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW, skill_mae=equal_skill,
    )
    assert all(v <= 1e-9 for v in doc_cf['shape_c_24'])
    assert max(doc_cf['shape_c_24']) == pytest.approx(0.0, abs=1e-12)
    N.validate_native_shape_evidence(
        doc_cf, station_id='ZUUU', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=CUT, computed_at_utc=NOW,
    )


def test_native_shape_weights_and_curve_are_wallclock_invariant_inside_age_cap():
    """Advancing as_of_utc while all runs stay within SHAPE_AGE_CAP_HOURS must
    produce bit-for-bit identical shape_c_24 (zero ULP wobble across 60s P1 dedup)."""
    import math
    def _curve_json(hrs, fn):
        return json.dumps({f'{DAY}T{h:02d}:00:00Z': round(float(fn(h)), 4) for h in hrs if h < 24})

    runs = [
        {
            'station_id': 'EGLC', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['IFS_HRES'],
            'run_init_utc': DAY + 'T00:00:00Z', 'knowable_at_utc': DAY + 'T04:00:00Z',
            'hourly_c_json': _curve_json(range(0, 24, 3), lambda h: 8.0 + 4.5 * math.sin(math.pi * max(0, h - 5) / 14.0)),
            'content_sha256': 'a' * 64,
        },
        {
            'station_id': 'EGLC', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['GFS_HOURLY'],
            'run_init_utc': DAY + 'T03:00:00Z', 'knowable_at_utc': DAY + 'T06:00:00Z',
            'hourly_c_json': _curve_json(range(0, 24), lambda h: 7.5 + 5.1 * math.sin(math.pi * max(0, h - 5) / 14.0)),
            'content_sha256': 'b' * 64,
        },
        {
            'station_id': 'EGLC', 'target_local_date': DAY,
            'ensemble_system_id': SYSTEM_IDS['ICON_GLOBAL'],
            'run_init_utc': DAY + 'T06:00:00Z', 'knowable_at_utc': DAY + 'T08:00:00Z',
            'hourly_c_json': _curve_json(range(0, 24), lambda h: 8.2 + 4.8 * math.sin(math.pi * max(0, h - 5) / 14.0)),
            'content_sha256': 'c' * 64,
        },
    ]
    skill = {'default_mae_c': 1.0, 'by_product_mae_c': {'IFS_HRES': 0.71, 'GFS_HOURLY': 0.89, 'ICON_GLOBAL': 0.83}}
    t1 = DAY + 'T11:21:21.838472Z'
    t2 = DAY + 'T11:22:22.650665Z'
    t3 = DAY + 'T14:59:59.123456Z'
    d1 = N.build_native_shape_from_runs(
        runs, station_id='EGLC', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=t1, computed_at_utc=t1,
        aggregation_mode=N.SHAPE_AGGREGATION_DELTA_STITCH_V3, skill_mae=skill,
    )
    d2 = N.build_native_shape_from_runs(
        runs, station_id='EGLC', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=t2, computed_at_utc=t2,
        aggregation_mode=N.SHAPE_AGGREGATION_DELTA_STITCH_V3, skill_mae=skill,
    )
    d3 = N.build_native_shape_from_runs(
        runs, station_id='EGLC', event_date=DAY, settlement_timezone='UTC',
        as_of_utc=t3, computed_at_utc=t3,
        aggregation_mode=N.SHAPE_AGGREGATION_DELTA_STITCH_V3, skill_mae=skill,
    )
    assert d1['shape_c_24'] == d2['shape_c_24'] == d3['shape_c_24']
    assert d1['shape_spread_c_24'] == d2['shape_spread_c_24'] == d3['shape_spread_c_24']
    assert d1['weights_by_system'] == d2['weights_by_system'] == d3['weights_by_system']



