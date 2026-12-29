"""Read-only, model-specific MOS prefix acceptance for research evidence.

The result cannot authorize P1, OOS, or trading. It separates historical source
availability from today's calculation. Missing features are never filled with
zero. The supplied AWC export is a whole-prefix export, not a selected list of
reports; its original receipt remains the parent of every derived value.
"""
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import math
import time as monotonic_clock
from zoneinfo import ZoneInfo

from .contracts import ContractError, content_sha256
from .physical_increment_evidence import (COLLECTION_CLASS, REFERENCE_SCHEMA, aggregate_interval_mean,
                                           instant, number, sealed, sha, verify)
from .physical_source_receipts import _clone, _memory, _read_json, validate_record
from .mos_effective_model import resolve_effective_model
from .mos_forecast_reference import FORECAST_FIELDS, hourly_axis, read_forecast as _forecast
from .mos_native_shape import (
    TEMPERATURE_REFERENCE_MODE_NATIVE,
    TEMPERATURE_REFERENCE_MODE_OM,
    TEMPERATURE_REFERENCE_MODES,
    p0_curve_anchor_c,
    p0_unmasked_mean_c,
    validate_native_shape_evidence,
)
from .awc_meteorology import (
    cooling_rounding_uncertainty_c,
    decode_full_metar_16cat,
    decode_metar_physics,
    extract_canonical_report_dew,
    extract_canonical_report_rh,
    extract_canonical_report_temperature,
    summarize_settling_temperature_trajectory,
)
from .awc_observation_contract import official_origin_lineage_ok, RAW_OBJECT_KIND
from .mos_satellite_reference_capture import SOURCE_IDS as SATELLITE_SOURCE_IDS, DECODER_VERSION as SATELLITE_DECODER, ENDPOINT as SATELLITE_ENDPOINT
from .settlement_basis import report_settles
from .awc_station_day_bounds import station_atlas_coords
from .dirty_metar_guard import evaluate_station_day_dirty_metar_guard

SCHEMA = 'mos_complete_prefix_acceptance_v3'
SW_SPEC = {'unit': 'W m-2', 'statistic': 'surface_downwelling_shortwave_interval_mean'}
SUPPORTED_SWR = {
    ('JAXA_HIMAWARI_L3_SWR', 'official_native', 'jaxa_ptree_swr_cell_v1'),
    ('NOAA_GOES_ABI_L2_DSRF', 'official_native', 'noaa_goes_abi_l2_dsrf_box_v1'),
    ('NOAA_GOES_ABI_L2_DSRF', 'official_native', 'noaa_goes_abi_l2_dsrf_6scan_mean_v1'),
    ('DWD_OPENDATA_SIS_EA_V4', 'official_native', 'dwd_sis_ea_v4_10min_mean_v1'),
    ('DWD_OPENDATA_SIS_FD_V3', 'official_native', 'dwd_sis_fd_v3_15min_mean_v1'),
    ('EUMETSAT_LSA_SAF_IODC_MDSSFTD', 'official_native', 'lsa_saf_iodc_mdssftd_15min_mean_v1'),
    ('NOAA_HIMAWARI9_L1B_HELIOSAT', 'official_native', 'himawari_l1b_b02_heliosat_3scan_mean_v1'),
    ('NOAA_HIMAWARI9_L1B_HELIOSAT', 'official_native', 'himawari_l1b_b02_heliosat_6scan_mean_v1'),
}
SUPPORTED_SWR.update((source,'aggregator_republisher',SATELLITE_DECODER) for source in SATELLITE_SOURCE_IDS.values())
MAX_SWR_RAW_BYTES = 512 * 1024**2
MAX_SECONDS = 90


def _stamp(t): return t.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')




SATELLITE_FEATURES = frozenset({'sw', 'phys', 'sunahead', 'sat_sw_abs', 'sw_jump', 'phys_pers', 'sw_ratio_anom'})
CLOUD_FORECAST_FEATURES = frozenset({'cloud_surplus_sw', 'obsc_clear'})


def prefix_plan(effective):
    """Declare dependencies including the old algorithm's upfront SW gates."""
    H = effective['hour']; names = effective['features']; peak = effective['phys']['peak_hour']
    all_names = set(names) | set(effective.get('sky_features') or ())
    uses_sat = bool(all_names & SATELLITE_FEATURES)
    span = list(range(6, min(H, 17) + 1)) if (uses_sat and H > 6) else []
    first = 6 if H >= 9 else 0
    # rain and rmax are statistics over the matched reports in the complete
    # raw export. An empty slot (e.g. local 00:00 before an ASOS :53 report)
    # is not a report of zero rain or a fabricated temperature.
    reports = set()
    if 'lowcloud' in all_names: reports.add(H)
    swfc = (set(range(6, peak + 1)) | set(span)) if uses_sat else set()
    observed = set(span)
    if 'sunahead' in all_names:
        swfc.update(range(6, 18)); observed.update(range(6, min(H,17)+1))
    if all_names & {'cloud_surplus_sw', 'obsc_clear', 'bowen_wet'}:
        swfc.update(range(6, 16))
    return {'swr_observed_hour_endings': sorted(observed), 'swr_composite_mean_hours':span,
            'swr_forecast_hour_endings': sorted(swfc),
            'required_report_hours': sorted(reports), 'latest_pair_search_hours': list(range(first, H + 1)),
            'full_day_forecast_temperature_required': True,
            'report_set_semantics': 'COMPLETE_RAW_EXPORT_MATCHED_REPORTS_ONLY',
            'forecast_timestamp_semantics': 'INSTANT_EXCEPT_SWR_PRECEDING_HOUR_MEAN',
            'p0_role': 'DAILY_PRIOR_NO_HOURLY_CURVE_OR_SHARED_RUN_REQUIRED'}




def awc_prefix(evidence, *, station, event_date, zone, cutoff, computed_at):
    """Recheck UTC instants after the v4 export's SQL text cutoff.

    AWC remains a separate physical reference, including at ASOS stations.
    Corrections known at cutoff are conservatively withheld for review. A
    later correction cannot erase an earlier prefix in this offline replay.
    """
    evidence = _clone(evidence)
    if evidence.get('schema') != 'bayes_basket_target_pr12_awc_ingress_evidence_v4': raise ContractError('MOS_AWC_V4_REQUIRED')
    expected = sha(evidence.get('receipt_sha256'))
    if content_sha256({k:v for k,v in evidence.items() if k != 'receipt_sha256'}) != expected:
        raise ContractError('MOS_AWC_EXPORT_HASH_INVALID')
    if evidence.get('source_read_only') is not True or evidence.get('source_query_only') is not True:
        raise ContractError('MOS_AWC_EXPORT_READ_CONTRACT_INVALID')
    if instant(evidence['as_of_utc']) < cutoff or instant(evidence['as_of_utc']) > computed_at:
        raise ContractError('MOS_AWC_EXPORT_CUTOFF_INVALID')
    # The original exporter uses textual SQL comparisons. Read beyond the
    # cutoff's whole second, then apply instant comparisons here, so mixed
    # millisecond/microsecond formatting cannot silently omit a boundary row.
    if instant(evidence['as_of_utc']) < cutoff.replace(microsecond=0)+timedelta(seconds=1):
        raise ContractError('MOS_AWC_EXPORT_BOUNDARY_MARGIN_REQUIRED')
    if evidence.get('station_timezones',{}).get(station) != zone:
        raise ContractError('MOS_AWC_TIMEZONE_MISMATCH')
    for gap in evidence.get('extraction_gaps',[]):
        if gap.get('station_id') == station: raise ContractError('MOS_AWC_EXPORT_HAS_GAPS')
    if evidence.get('read_skipped_day_scopes'):
        raise ContractError('MOS_AWC_SKIPPED_EXPORT_NOT_COMPLETE_PREFIX')
    for scope in evidence.get('truncated_day_scopes',[]):
        if scope.get('station_id') == station and scope.get('event_date') == event_date:
            raise ContractError('MOS_AWC_TRUNCATED_DAY_PREFIX')
    asof_reviews = []
    for review in evidence.get('station_day_reviews', []):
        if review.get('station_id') == station and review.get('event_date') == event_date:
            if 'reviewed_at' not in review:
                raise ContractError('MOS_AWC_REVIEW_CLOCK_NOT_BOUND')
            reviewed_at = instant(review['reviewed_at'])
            if reviewed_at <= cutoff:
                asof_reviews.append((reviewed_at, str(review.get('review_id') or ''), review))
    asof_reviews.sort(key=lambda item: (item[0], item[1]))
    latest_review_by_trigger = {}
    for _, _, review in asof_reviews:
        decision = str(review.get('decision') or '').strip().upper()
        trig = str(review.get('triggering_observation_id') or '').strip()
        if decision not in {'CLEAR_REFERENCE_ONLY', 'CLEAR_WITH_REPLACEMENT', 'QUARANTINE_STATION_DAY'} or not trig:
            raise ContractError('MOS_AWC_REVIEW_ADAPTER_REQUIRED')
        latest_review_by_trigger[trig] = review
    if any(
        str(rev.get('decision') or '').strip().upper() not in {'CLEAR_REFERENCE_ONLY', 'CLEAR_WITH_REPLACEMENT'}
        for rev in latest_review_by_trigger.values()
    ):
        raise ContractError('MOS_AWC_REVIEW_ADAPTER_REQUIRED')
    cleared_triggers = set(latest_review_by_trigger.keys())
    for halt in evidence.get('station_day_halts',[]):
        if halt.get('station_id') == station and halt.get('event_date') == event_date:
            if 'created_at' not in halt: raise ContractError('MOS_AWC_HALT_CLOCK_NOT_BOUND')
            if instant(halt['created_at']) <= cutoff:
                if str(halt.get('reason_code') or '') == 'manual_review_quarantine_station_day':
                    raise ContractError('MOS_AWC_HALT_HISTORY_REQUIRES_REVIEW')
                trig = str(halt.get('triggering_observation_id') or '').strip()
                if not trig or trig not in cleared_triggers:
                    raise ContractError('MOS_AWC_HALT_HISTORY_REQUIRES_REVIEW')
    rows = evidence.get('rows')
    if not isinstance(rows,list) or len(rows)>512: raise ContractError('MOS_AWC_PREFIX_ROW_CAP')
    selected = []; identities = set(); excluded = {'future_valid':0, 'late_source':0}
    for r in rows:
        if (r['station_id'],r['event_date']) != (station,event_date): continue
        if r['settlement_timezone'] != zone or r['source_lane'] != 'AWC': raise ContractError('MOS_AWC_SCOPE_MISMATCH')
        at = instant(r['observed_at_utc'])
        if at > cutoff: excluded['future_valid'] += 1; continue
        clocks = {k:instant(r[k]) for k in ('first_seen_at_utc','parsed_at_utc','fetch_started_at_utc',
                  'fetch_completed_at_utc','canonical_committed_at_utc','origin_committed_at_utc')}
        available = max(clocks['canonical_committed_at_utc'],clocks['origin_committed_at_utc'])
        if available > cutoff: excluded['late_source'] += 1; continue
        if not (clocks['fetch_started_at_utc'] <= clocks['first_seen_at_utc'] <= clocks['fetch_completed_at_utc'] <= clocks['canonical_committed_at_utc']
                and clocks['first_seen_at_utc'] <= clocks['parsed_at_utc'] <= clocks['canonical_committed_at_utc']):
            raise ContractError('MOS_AWC_SOURCE_CLOCK_INVALID')
        if r.get('origin_lineage_ok') is not True: raise ContractError('MOS_AWC_ORIGIN_NOT_BOUND')
        if (r.get('raw_object_kind') != RAW_OBJECT_KIND or not official_origin_lineage_ok(**{
                k:r.get(k) for k in ('origin_source_id','origin_url','origin_transport','origin_authority')})):
            raise ContractError('MOS_AWC_OFFICIAL_ORIGIN_NOT_BOUND')
        if r.get('origin_authority_binding') is not None:
            raise ContractError('MOS_AWC_LEGACY_AUTHORITY_BINDING_REQUIRES_ADAPTER')
        for k in ('source_poll_payload_sha256','awc_source_receipt_sha256','origin_record_sha256','origin_registry_sha256'): sha(r[k])
        decoded = decode_metar_physics(r['raw_text'])
        if decoded['raw_sha256'] != r['raw_object_sha256']: raise ContractError('MOS_AWC_RAW_HASH_INVALID')
        if decoded['station_id'] != station or decoded['raw_observation_stamp'] != at.strftime('%d%H%MZ'):
            raise ContractError('MOS_AWC_RAW_SCOPE_MISMATCH')
        if at.astimezone(ZoneInfo(zone)).date().isoformat() != event_date: raise ContractError('MOS_AWC_EVENT_DATE_MISMATCH')
        raw_head = str(r.get('raw_text') or '').strip().split()[:1]
        is_speci = (str(r.get('report_type') or '').strip().upper() == 'SPECI') or (raw_head == ['SPECI'])
        eff_type = 'SPECI' if is_speci else 'METAR'
        if r.get('policy_excluded') is True or not report_settles(station, event_date, eff_type):
            excluded['policy_excluded'] = excluded.get('policy_excluded', 0) + 1
            continue
        if (decoded['correction_in_body'] or r.get('correction_kind') != 'NONE' or r.get('correction_suspected') != 0):
            if str(r.get('observation_id') or '') not in cleared_triggers:
                raise ContractError('MOS_AWC_CORRECTION_REVIEW_REQUIRED')
        if decoded['report_is_nil']: raise ContractError('MOS_AWC_NIL_REPORT')
        if r['observation_id'] in identities: raise ContractError('MOS_AWC_DUPLICATE_REPORT')
        identities.add(r['observation_id'])
        selected.append({'valid_at':at,'source_available_at':available,'observation_id':r['observation_id'],
                         'report_type':eff_type,
                         'raw_sha256':decoded['raw_sha256'],'values':decoded['values'],
                         'raw_text':r['raw_text'],
                         'full_metar_16cat':decode_full_metar_16cat(r['raw_text']),
                         'weather_tokens':list(decoded.get('weather_tokens') or ()),
                         'decoded_content_sha256':decoded['content_sha256'],
                         '_committed_at':clocks['canonical_committed_at_utc']})
    # Same report slot with conflicting bodies resolves by publication order (later commit wins);
    # equal commit timestamps with differing bodies still fail closed.
    by_slot = {}
    for item in sorted(selected, key=lambda r: (r['valid_at'], r['_committed_at'], r['observation_id'])):
        valid_at = item['valid_at']
        prev = by_slot.get(valid_at)
        if prev is None:
            by_slot[valid_at] = item
            continue
        if prev['raw_sha256'] == item['raw_sha256']:
            continue
        if item['_committed_at'] > prev['_committed_at']:
            by_slot[valid_at] = item
            excluded['superseded_slot'] = excluded.get('superseded_slot', 0) + 1
        else:
            raise ContractError('MOS_AWC_SLOT_CONFLICT')
    # Mechanism A: filter isolated pending/quarantined needle spikes before
    # trajectory running_max_c / cooling_from_peak_c computation. Zero-op on clean days.
    guard_rows = []
    for item in by_slot.values():
        t_val, is_sub = extract_canonical_report_temperature(item)
        if t_val is None:
            continue
        guard_rows.append({
            'observation_id': item['observation_id'],
            'report_type': item['report_type'],
            'valid_at': item['valid_at'],
            'committed_at': item['_committed_at'],
            'precise_c': float(t_val),
            'resolution_c': 0.1 if is_sub else 1.0,
            'raw_text': item['raw_text'],
        })
    spike_excluded_ids: set[str] = set()
    if len(guard_rows) >= 2:
        st_lat, st_lon = station_atlas_coords(station)
        guard_res = evaluate_station_day_dirty_metar_guard(
            guard_rows,
            settlement_timezone=zone,
            latitude=st_lat,
            longitude=st_lon,
        )
        spike_excluded_ids = set(guard_res.get('excluded_spike_obs_ids') or ())
        if spike_excluded_ids:
            excluded['dirty_metar_spike'] = excluded.get('dirty_metar_spike', 0) + len(spike_excluded_ids)
    cleaned = [
        {k: v for k, v in item.items() if k not in {'_committed_at', 'report_type'}}
        for item in by_slot.values()
        if item['observation_id'] not in spike_excluded_ids
    ]
    return sorted(cleaned,key=lambda r:(r['valid_at'],r['observation_id'])), expected, excluded


def match_hours(reports, axis, H):
    """Match reports to local hourly slots after filtering arrival/valid clocks.

    Routine hourly METARs across the 49-station fleet arrive at :00 (CN/Asia/EU),
    :50-:56 (EU/US ASOS), or :40-:45 (MMMX), never 30 minutes early. Half-hour
    (:30) reports belong to the preceding hour (delta = +1800s for h-1) and must
    not be stolen by hour h (delta = -1800s) before h:00 arrives, which otherwise
    advances evidence_hour/tau prematurely and triggers false peak lock-in.
    """
    found = {}
    for r in reports:
        # axis has been proven a unique 24h local grid.
        hour = int((r['valid_at'] - axis[0]).total_seconds() // 3600)
        if 0 <= hour <= H and 0.0 <= (r['valid_at'] - axis[hour]).total_seconds() <= 600.0:
            found[hour] = r
    for h in range(H+1):
        if h in found: continue
        eligible = [
            r for r in reports
            if -1500.0 <= (r['valid_at'] - axis[h]).total_seconds() <= 1800.0
        ]
        near = min(eligible, key=lambda r: abs((r['valid_at'] - axis[h]).total_seconds()), default=None)
        if near is not None:
            found[h] = near
    return found


def accept_prefix(reference, *, model_store, model_key, weather_store, forecast_key, swr_keys,
                  awc_evidence, as_of_utc, hour, computed_at_utc, m18_yday_evidence=None, base_model_reference=None,
                  native_shape_evidence=None, yday_err_c=None, upper_air_evidence=None,
                  sat_lag_hours_override=None, continuous_obs_clock=False, seb_feature_profile='legacy_v28',
                  gfs_upper_air_profile=None):
    """Load raw-bound sources; return READY_CANDIDATE or a concrete WAITING reason.

    Even READY establishes only this prefix's evidence/arithmetic. Historical
    model-training/OOS admission and P0-likelihood calibration remain separate.
    M18 can use an explicitly declared formal-truth bundle; legacy fits without
    that definition wait rather than receiving a changed numeric input.
    """
    _memory(); verify(reference,REFERENCE_SCHEMA)
    cutoff,computed = instant(as_of_utc),instant(computed_at_utc)
    if not cutoff <= computed <= instant(datetime.now(timezone.utc).isoformat()): raise ContractError('MOS_PREFIX_COMPUTATION_CLOCK_INVALID')
    if instant(reference['committed_at_utc']) > cutoff: raise ContractError('MOS_P0_NOT_AVAILABLE_AS_OF')
    station,day,zone = reference['station_id'],reference['event_date'],reference['settlement_timezone']
    if isinstance(hour,bool) or not isinstance(hour,int) or not 0<=hour<=23: raise ContractError('MOS_HOUR_INVALID')
    base_result = {'schema':SCHEMA,'station_id':station,'event_date':day,'hour':hour,'as_of_utc':as_of_utc,
                   'computed_at_utc':computed_at_utc,'p0_reference_content_sha256':reference['content_sha256'],
                   'collection_class':COLLECTION_CLASS,'formal_oos_eligible':False,'serving_eligible':False,
                   'model_training_asof_verified':False,'canonical_observation_winner':False,
                   'complete_prefix_verified':False,'physical_calculation_verified':False,
                   'authority':'OFFLINE_SOURCE_REPLAY_CANDIDATE_NOT_HISTORICALLY_SERVED'}
    details = {}
    started = monotonic_clock.monotonic()
    def guard():
        _memory()
        if monotonic_clock.monotonic()-started > MAX_SECONDS: raise ContractError('MOS_PREFIX_DEADLINE')
    try:
        guard()
        axis = hourly_axis(day,zone)
        if not axis[hour]<=cutoff or cutoff-axis[hour]>timedelta(hours=3): raise ContractError('MOS_CUTOFF_HOUR_MISMATCH')
        details['evidence_age_seconds']=(cutoff-axis[hour]).total_seconds()
        receipt,docs = model_store.documents(model_key,as_of_utc=as_of_utc)
        from .mos_base_model_reference import (
            RMAX_OBSERVATION_SCOPES, RMAX_SCOPE_ALL_SETTLING, RMAX_SCOPE_HOURLY,
            resolve_base_model_reference,
        )
        if base_model_reference is not None:
            if base_model_reference['source_pair_sha256']!=model_key:raise ContractError('MOS_BASE_SOURCE_PAIR_MISMATCH')
            effective=resolve_base_model_reference(base_model_reference,model_store=model_store,station=station,event_date=day,
                                                  hour=hour,as_of_utc=as_of_utc,computed_at_utc=computed_at_utc)
        else:
            effective = resolve_effective_model(docs['base'],docs['night'],station,day,hour)
        if (docs['base'].get('schema') != 'tmax_composite_shift_v1'
                or docs['night'].get('schema') != 'tmax_composite_night_icpt_v1'):
            raise ContractError('MOS_EFFECTIVE_MODEL_SCHEMA_NOT_BOUND')
        rmax_scope = docs['base'].get('rmax_observation_scope', RMAX_SCOPE_HOURLY)
        if not isinstance(rmax_scope, str) or rmax_scope not in RMAX_OBSERVATION_SCOPES:
            raise ContractError('MOS_RMAX_OBSERVATION_SCOPE_INVALID')
        if (base_model_reference is not None
                and base_model_reference.get('rmax_observation_scope', RMAX_SCOPE_HOURLY) != rmax_scope):
            raise ContractError('MOS_BASE_REFERENCE_RMAX_SCOPE_MISMATCH')
        allow_sat_lag_hours = docs['base'].get('allow_sat_lag_hours', 0)
        if isinstance(allow_sat_lag_hours, bool) or not isinstance(allow_sat_lag_hours, int) or not 0 <= allow_sat_lag_hours <= 2:
            raise ContractError('MOS_SAT_LAG_HOURS_INVALID')
        if (base_model_reference is not None
                and base_model_reference.get('allow_sat_lag_hours', 0) != allow_sat_lag_hours):
            raise ContractError('MOS_BASE_REFERENCE_SAT_LAG_MISMATCH')
        if sat_lag_hours_override is not None:
            if isinstance(sat_lag_hours_override, bool) or not isinstance(sat_lag_hours_override, int) or not 0 <= sat_lag_hours_override <= 3:
                raise ContractError('MOS_SAT_LAG_HOURS_INVALID')
            effective_sat_lag_hours = sat_lag_hours_override if allow_sat_lag_hours > 0 else 0
        else:
            effective_sat_lag_hours = allow_sat_lag_hours
        temp_ref_mode = docs['base'].get('temperature_reference_mode', TEMPERATURE_REFERENCE_MODE_OM)
        if not isinstance(temp_ref_mode, str) or temp_ref_mode not in TEMPERATURE_REFERENCE_MODES:
            raise ContractError('MOS_TEMPERATURE_REFERENCE_MODE_INVALID')
        if temp_ref_mode == TEMPERATURE_REFERENCE_MODE_NATIVE:
            if native_shape_evidence is None:
                raise ContractError('MOS_NATIVE_SHAPE_REQUIRED')
            native_shape = validate_native_shape_evidence(
                native_shape_evidence,
                station_id=station,
                event_date=day,
                settlement_timezone=zone,
                as_of_utc=as_of_utc,
                computed_at_utc=computed_at_utc,
            )
            mu_p0_c = p0_curve_anchor_c(
                reference,
                shape_aggregation_mode=native_shape.get('shape_aggregation_mode'),
            )
        else:
            if native_shape_evidence is not None:
                raise ContractError('MOS_NATIVE_SHAPE_UNEXPECTED_FOR_OM_MODEL')
            native_shape = None
            mu_p0_c = None
        details['model_snapshot_content_sha256'] = receipt['snapshot']['content_sha256']
        if m18_yday_evidence is not None:
            from .mos_yday_error_bundle import DEFINITION, validate_yday_bundle
            if effective['m18_state'] != 'WAITING_YDAY': raise ContractError('MOS_M18_BUNDLE_NOT_APPLICABLE')
            entry=docs['night']['entries'][effective['selected_entry_key']]
            if entry['ar'].get('yday_error_definition') != DEFINITION:
                raise ContractError('MOS_M18_INPUT_DEFINITION_NOT_BOUND')
            evidence=validate_yday_bundle(m18_yday_evidence,weather_store=weather_store,station_id=station,
                                           event_date=day,settlement_timezone=zone,as_of_utc=as_of_utc,
                                           computed_at_utc=computed_at_utc)
            effective=resolve_effective_model(docs['base'],docs['night'],station,day,hour,
                                              yday_error_c=evidence['yday_error_c'])
            details['m18_yday_evidence']=evidence
        details['effective_model'] = effective; details['plan'] = plan = prefix_plan(effective)
        if effective['missing']: raise ContractError(effective['missing'][0])
        if instant(effective['base_fitted_at_utc']) > cutoff: raise ContractError('MOS_EFFECTIVE_FIT_NOT_BOUND')
        all_feature_names = set(effective['features']) | set(effective.get('sky_features') or ())
        if temp_ref_mode == TEMPERATURE_REFERENCE_MODE_NATIVE:
            req_fields = ('dew_c', 'rh_pct', 'wind_mps', 'sw')
            if all_feature_names & CLOUD_FORECAST_FEATURES:
                req_fields = req_fields + ('cloud_pct',)
            fc, forecast = _forecast(
                weather_store, forecast_key, station, day, zone, axis, cutoff,
                required_fields=req_fields,
                optional_fields=('temp_c', 'cloud_pct'),
            )
            for h_idx in range(24):
                if fc[h_idx].get('temp_c') is not None:
                    fc[h_idx]['om_temp_c'] = fc[h_idx]['temp_c']
                fc[h_idx]['temp_c'] = mu_p0_c + native_shape['shape_c_24'][h_idx]
            details['temperature_reference_mode'] = TEMPERATURE_REFERENCE_MODE_NATIVE
            details['native_shape_content_sha256'] = native_shape['content_sha256']
            details['native_shape_systems_used'] = list(native_shape['systems_used'])
            details['p0_unmasked_mean_c'] = mu_p0_c
            if 'shape_spread_c_24' in native_shape:
                details['shape_spread_c'] = number(native_shape['shape_spread_c_24'][hour])
                details['shape_aggregation_mode'] = native_shape['shape_aggregation_mode']
        else:
            fc, forecast = _forecast(weather_store,forecast_key,station,day,zone,axis,cutoff)
        if m18_yday_evidence is not None:
            point={k:number(forecast['fact']['facts']['stations'][station][k]) for k in ('latitude','longitude')}
            if evidence['forecast_station_point']!=point: raise ContractError('MOS_M18_FORECAST_STATION_POINT_MISMATCH')
        guard()
        details['forecast_fact_content_sha256'] = forecast['fact']['content_sha256']
        reports,export_sha,excluded = awc_prefix(awc_evidence,station=station,event_date=day,zone=zone,cutoff=cutoff,computed_at=computed)
        subhourly_span = (
            timedelta(hours=1) - timedelta(microseconds=1)
            if rmax_scope == RMAX_SCOPE_ALL_SETTLING
            else timedelta(minutes=30)
        )
        ceiling=min(cutoff,axis[hour]+subhourly_span)
        reports=[r for r in reports if r['valid_at']<=ceiling]
        details['observation_valid_ceiling_utc']=_stamp(ceiling)
        matched = match_hours(reports,axis,hour)
        details['awc_export_receipt_sha256'] = export_sha; details['excluded_reports'] = excluded
        if len(swr_keys)>48 or len(set(swr_keys))!=len(swr_keys): raise ContractError('MOS_SWR_RECORD_CAP_OR_DUPLICATE')
        intervals = []; raw_bytes = 0
        for key in swr_keys:
            guard()
            rec = weather_store.load(key,verify_raw=False); validate_record(rec)
            raw_bytes += rec['fact']['facts']['source_object_bytes']
            if raw_bytes > MAX_SWR_RAW_BYTES: raise ContractError('MOS_SWR_CUMULATIVE_RAW_BYTE_CAP')
            rec = weather_store.load(key); validate_record(rec)
            guard()
            f = rec['fact']['facts']; q = f['quantity']
            if (f['source_id'],f['lineage_class'],f['decoder_version']) not in SUPPORTED_SWR:
                raise ContractError('MOS_SWR_SOURCE_DECODER_NOT_ADMITTED')
            if f['source_id'] in SATELLITE_SOURCE_IDS.values():
                product=q.get('product');query=q.get('request_query')
                if (SATELLITE_SOURCE_IDS.get(product)!=f['source_id'] or q.get('request_endpoint')!=SATELLITE_ENDPOINT
                        or not isinstance(query,dict) or query.get('models')!=product or query.get('timezone')!='UTC'
                        or query.get('hourly')!='shortwave_radiation'):
                    raise ContractError('MOS_SWR_SATELLITE_PRODUCT_NOT_BOUND')
            if f['source_role'] != 'physical_observation_reference' or q.get('time_kind') != 'interval_mean' or q.get('variables',{}).get('swr') != SW_SPEC:
                raise ContractError('MOS_SWR_QUANTITY_MISMATCH')
            if station not in f['stations'] or station not in f['decoded_values']: raise ContractError('MOS_SWR_STATION_MISMATCH')
            for k in ('latitude','longitude'):
                if f['stations'][station][k] != forecast['fact']['facts']['stations'][station][k]: raise ContractError('MOS_SWR_COORDINATE_MISMATCH')
            observed_swr = number(f['decoded_values'][station]['swr'])
            if not 0 <= observed_swr <= 2000: raise ContractError('MOS_SWR_VALUE_INVALID')
            intervals.append({'variable':'swr','unit':'W m-2','time_kind':'interval_mean',
                              'valid_start_utc':q['valid_start_utc'],'valid_end_utc':q['valid_end_utc'],
                              'available_at_utc':rec['commit']['observed_durable_at_utc'],
                              'value':observed_swr,'fact_content_sha256':rec['fact']['content_sha256']})
        swobs = {}; swproof = {}
        sat_target_end = max(plan['swr_observed_hour_endings']) if plan['swr_observed_hour_endings'] else None
        sat_min_end = max(5, sat_target_end - effective_sat_lag_hours) if (sat_target_end is not None and effective_sat_lag_hours > 0) else sat_target_end
        for h in plan['swr_observed_hour_endings']:
            try:
                end_dt = axis[h]
                start_dt = end_dt - timedelta(hours=1)
                if end_dt.minute == 30 and end_dt.second == 0 and end_dt.microsecond == 0:
                    try:
                        mean = aggregate_interval_mean(intervals,variable='swr',unit='W m-2',start_utc=_stamp(start_dt),
                                                       end_utc=_stamp(end_dt),as_of_utc=as_of_utc)
                    except ContractError as exc:
                        if str(exc) not in {'physical_interval_partial_overlap', 'physical_interval_incomplete'}:
                            raise
                        half = timedelta(minutes=30)
                        m0 = aggregate_interval_mean(intervals,variable='swr',unit='W m-2',start_utc=_stamp(start_dt-half),
                                                     end_utc=_stamp(start_dt+half),as_of_utc=as_of_utc)
                        m1 = aggregate_interval_mean(intervals,variable='swr',unit='W m-2',start_utc=_stamp(end_dt-half),
                                                     end_utc=_stamp(end_dt+half),as_of_utc=as_of_utc)
                        mean = {
                            'schema': 'physical_half_hour_interpolated_interval_mean_v1',
                            'variable': 'swr',
                            'unit': 'W m-2',
                            'time_kind': 'interval_mean',
                            'valid_start_utc': _stamp(start_dt),
                            'valid_end_utc': _stamp(end_dt),
                            'value': 0.5 * (m0['value'] + m1['value']),
                            'input_fact_sha256s': list(m0['input_fact_sha256s']) + list(m1['input_fact_sha256s']),
                        }
                else:
                    mean = aggregate_interval_mean(intervals,variable='swr',unit='W m-2',start_utc=_stamp(start_dt),
                                                   end_utc=_stamp(end_dt),as_of_utc=as_of_utc)
            except ContractError:
                if effective_sat_lag_hours > 0 and sat_min_end is not None and h > sat_min_end and (h == 6 or (h - 1) in swobs):
                    break
                raise
            swobs[h] = mean['value']; swproof[str(h)] = mean
        if allow_sat_lag_hours > 0 and sat_target_end is not None:
            if swobs:
                details['swr_observed_through_hour'] = max(swobs)
                details['swr_lag_hours'] = sat_target_end - max(swobs)
            elif hour == 6 and effective_sat_lag_hours > 0:
                details['swr_lag_hours'] = 1
        for h in plan['swr_forecast_hour_endings']:
            if fc[h]['sw'] is None: raise ContractError('MOS_FORECAST_SWR_PREFIX_INCOMPLETE')
        for h in plan['required_report_hours']:
            if h not in matched: raise ContractError('MOS_REPORT_PREFIX_INCOMPLETE')
        def _canonical_obs_val(rep, field):
            if field == 'temp_c':
                tv, _ = extract_canonical_report_temperature(rep)
                return tv
            if field == 'dew_c':
                return extract_canonical_report_dew(rep)
            if field == 'rh_pct':
                return extract_canonical_report_rh(rep)
            return rep['values'].get(field)

        names = effective['features']; x = {}; used = {}; first = 6 if hour>=9 else 0
        for n,field in (('rh','rh_pct'),('dew','dew_c'),('wind','wind_mps'),('tdev','temp_c')):
            if n not in names: continue
            found = next((h for h in range(hour,first-1,-1) if h in matched and _canonical_obs_val(matched[h], field) is not None and fc[h][field] is not None),None)
            if found is None: raise ContractError('MOS_LATEST_PAIR_MISSING_'+n.upper())
            x[n] = number(_canonical_obs_val(matched[found], field))-number(fc[found][field]); used[n] = found
        if 'rh' in x: x['rh'] = max(-20.,min(20.,x['rh']))
        span = [h for h in plan['swr_composite_mean_hours'] if h in swobs] if allow_sat_lag_hours > 0 else plan['swr_composite_mean_hours']
        if 'sw' in names:
            x['sw'] = max(-300.,min(300.,sum(swobs[h]-fc[h]['sw'] for h in span)/len(span))) if span else 0.
        if 'rain' in names:
            values = [
                matched[h]['values']['precip_reported_in_body']
                for h in range(first, hour + 1)
                if h in matched and matched[h]['values']['precip_reported_in_body'] is not None
            ]
            x['rain'] = float(sum(values))
        if 'lowcloud' in names:
            found_lc = next(
                (h for h in range(hour, first - 1, -1)
                 if h in matched and matched[h]['values']['mos_low_cloud_proxy'] is not None),
                None,
            )
            if found_lc is not None:
                x['lowcloud'] = matched[found_lc]['values']['mos_low_cloud_proxy']
                used['lowcloud'] = found_lc
            else:
                x['lowcloud'] = 0.0
        temps = [r['temp_c'] for r in fc]
        if any(v is None for v in temps): raise ContractError('MOS_FORECAST_DAILY_MAX_INCOMPLETE')
        latest_report = None
        cooling_uncertainty_c = 0.0
        cooling_is_subdegree = False
        if rmax_scope == RMAX_SCOPE_ALL_SETTLING:
            traj = summarize_settling_temperature_trajectory(
                reports,
                ref_time=None if continuous_obs_clock else axis[hour],
            )
            running_max_c = traj['running_max_c']
            peak_report = traj['peak_report']
            peak_temp = traj['peak_temp_c']
            latest_report = traj['latest_report']
            latest_temp = traj['latest_temp_c']
            cooling_from_peak_c = traj['cooling_from_peak_c']
            cooling_uncertainty_c = traj['cooling_uncertainty_c']
            cooling_is_subdegree = traj['cooling_is_subdegree']
            hours_since_peak = traj['hours_since_peak']
            if peak_report is not None and latest_report is not None:
                running_max_report_binding = {
                    'raw_sha256': peak_report['raw_sha256'],
                    'observation_id': peak_report['observation_id'],
                    'source_available_at_utc': _stamp(peak_report['source_available_at']),
                    'valid_at_utc': _stamp(peak_report['valid_at']),
                    'temp_c': peak_temp,
                    'is_subdegree': traj['peak_is_subdegree'],
                }
                latest_report_binding = {
                    'raw_sha256': latest_report['raw_sha256'],
                    'observation_id': latest_report['observation_id'],
                    'source_available_at_utc': _stamp(latest_report['source_available_at']),
                    'valid_at_utc': _stamp(latest_report['valid_at']),
                    'temp_c': latest_temp,
                    'is_subdegree': traj['latest_is_subdegree'],
                }
            else:
                running_max_report_binding = None
                latest_report_binding = None
            if 'rmax' in names:
                matched_seen = [_canonical_obs_val(matched[h], 'temp_c') for h in range(hour+1) if h in matched]
                if not matched_seen or any(v is None for v in matched_seen) or running_max_c is None:
                    raise ContractError('MOS_RUNNING_MAX_PREFIX_INCOMPLETE')
                x['rmax'] = running_max_c - max(temps)
            extra_rmax_details = {
                'report_set_semantics': 'COMPLETE_RAW_EXPORT_ALL_SETTLING_REPORTS_FOR_RMAX_AND_TRAJECTORY',
                'rmax_observation_scope': RMAX_SCOPE_ALL_SETTLING,
                'running_max_report_binding': running_max_report_binding,
                'latest_report_binding': latest_report_binding,
                'all_settling_report_count': traj['report_count'],
                'cooling_is_subdegree': cooling_is_subdegree,
                'cooling_uncertainty_c': cooling_uncertainty_c,
            }
        else:
            temp_pairs = []
            for h in range(hour+1):
                if h in matched:
                    tv, is_sub = extract_canonical_report_temperature(matched[h])
                    if tv is not None:
                        temp_pairs.append((h, number(tv), is_sub))
            if temp_pairs:
                running_max_c = max(t for _, t, _ in temp_pairs)
                peak_h, _, peak_sub = max(((h, t, sub) for h, t, sub in temp_pairs if t >= running_max_c - 1e-9), key=lambda item: item[0])
                latest_sub = temp_pairs[-1][2]
                cooling_from_peak_c = max(0.0, running_max_c - temp_pairs[-1][1])
                cooling_is_subdegree = bool(peak_sub and latest_sub)
                cooling_uncertainty_c = float(cooling_rounding_uncertainty_c(peak_sub, latest_sub))
                hours_since_peak = float(max(0, hour - peak_h))
            else:
                running_max_c = None
                cooling_from_peak_c = 0.0
                hours_since_peak = 0.0
            if 'rmax' in names:
                seen = [_canonical_obs_val(matched[h], 'temp_c') for h in range(hour+1) if h in matched]
                if not seen or any(v is None for v in seen): raise ContractError('MOS_RUNNING_MAX_PREFIX_INCOMPLETE')
                x['rmax'] = max(seen)-max(temps)
            extra_rmax_details = {
                'report_set_semantics': 'COMPLETE_RAW_EXPORT_MATCHED_REPORTS_ONLY',
                'cooling_is_subdegree': cooling_is_subdegree,
                'cooling_uncertainty_c': cooling_uncertainty_c,
            }
        if 'phys' in names:
            peak = effective['phys']['peak_hour']; future = sum(fc[h]['sw'] for h in range(6,peak+1))
            mixed = sum(swobs[h] if (hour>6 and h in swobs and h<=min(hour,17)) else fc[h]['sw'] for h in range(6,peak+1))
            x['phys'] = 0. if hour<=6 else effective['phys']['station_c']*(math.sqrt(max(.0036*mixed,0.))-math.sqrt(max(.0036*future,0.)))
        if 'sunahead' in names:
            k = next((h for h in range(min(hour,17),5,-1) if h in swobs and fc[h]['sw']>50),None)
            x['sunahead'] = 0. if k is None else (min(max(swobs[k]/fc[k]['sw'],0.),1.5)-1.)*sum(fc[h]['sw'] for h in range(max(6,hour+1),18))*.0036
        if 'slope_obs' in names or 'slope_anom' in names:
            t_h = _canonical_obs_val(matched[hour], 'temp_c') if hour in matched else None
            t_07 = _canonical_obs_val(matched[7], 'temp_c') if 7 in matched else None
            s_obs = max(-10.0, min(20.0, number(t_h) - number(t_07))) if (t_h is not None and t_07 is not None) else 0.0
            if 'slope_obs' in names:
                x['slope_obs'] = s_obs
            if 'slope_anom' in names:
                fc_h = fc[hour]['temp_c'] if 0 <= hour < len(fc) else None
                fc_07 = fc[7]['temp_c'] if 7 < len(fc) else None
                if s_obs != 0.0 and fc_h is not None and fc_07 is not None:
                    x['slope_anom'] = max(-10.0, min(10.0, s_obs - (number(fc_h) - number(fc_07))))
                else:
                    x['slope_anom'] = 0.0
        if 'dew_dep' in names:
            t_h = _canonical_obs_val(matched[hour], 'temp_c') if hour in matched else None
            td_h = _canonical_obs_val(matched[hour], 'dew_c') if hour in matched else None
            x['dew_dep'] = max(0.0, min(25.0, number(t_h) - number(td_h))) if (t_h is not None and td_h is not None) else 0.0
        if 'yday_err' in names:
            yday_scale = number(docs['base'].get('yday_err_scale', 1.0))
            if not 0.0 <= yday_scale <= 1.0:
                raise ContractError('MOS_YDAY_ERR_SCALE_INVALID')
            x['yday_err'] = (
                max(-6.0, min(6.0, number(yday_err_c))) * yday_scale
                if yday_err_c is not None
                else 0.0
            )
        if 'sat_sw_abs' in names:
            sw_vals = [swobs[h] for h in span if h in swobs and swobs[h] is not None]
            x['sat_sw_abs'] = max(0.0, min(10.0, (sum(sw_vals) / len(sw_vals)) / 100.0)) if sw_vals else 0.0
        if 'lowcloud_drop' in names:
            lc_h = matched[hour]['values']['mos_low_cloud_proxy'] if hour in matched else None
            lc_07 = matched[7]['values']['mos_low_cloud_proxy'] if 7 in matched else None
            x['lowcloud_drop'] = max(-1.0, min(1.0, number(lc_07) - number(lc_h))) if (lc_h is not None and lc_07 is not None) else 0.0
        if 'sw_jump' in all_feature_names:
            sat_end_h = max(swobs) if (allow_sat_lag_hours > 0 and swobs) else hour
            sw_h = swobs.get(sat_end_h)
            sw_prev = swobs.get(sat_end_h - 1)
            x['sw_jump'] = max(-5.0, min(8.0, (number(sw_h) - number(sw_prev)) / 100.0)) if (sw_h is not None and sw_prev is not None) else 0.0
        if 'dew_chg' in all_feature_names:
            d_h = _canonical_obs_val(matched[hour], 'dew_c') if hour in matched else None
            d_07 = _canonical_obs_val(matched[7], 'dew_c') if 7 in matched else None
            x['dew_chg'] = max(-12.0, min(12.0, number(d_h) - number(d_07))) if (d_h is not None and d_07 is not None) else 0.0
        if 'wind_chg' in all_feature_names:
            w_h = matched[hour]['values']['wind_mps'] if hour in matched else None
            w_07 = matched[7]['values']['wind_mps'] if 7 in matched else None
            x['wind_chg'] = max(-15.0, min(15.0, number(w_h) - number(w_07))) if (w_h is not None and w_07 is not None) else 0.0
        if 'phys_pers' in all_feature_names or 'sw_ratio_anom' in all_feature_names:
            peak = effective['phys']['peak_hour']
            if 'sw_ratio_anom' in all_feature_names:
                obs_sum = sum(swobs[h] for h in span if h in swobs and fc[h]['sw'] is not None)
                fc_sum = sum(fc[h]['sw'] for h in span if h in swobs and fc[h]['sw'] is not None)
                x['sw_ratio_anom'] = max(-1.0, min(0.8, (obs_sum - fc_sum) / max(fc_sum, 150.0))) if (hour > 6 and fc_sum >= 60.0) else 0.0
            if 'phys_pers' in all_feature_names:
                obs_end = max((h for h in swobs if h <= peak), default=None)
                if hour <= 6 or obs_end is None:
                    x['phys_pers'] = 0.0
                else:
                    rec_o = sum(swobs[h] for h in range(max(6, obs_end - 1), obs_end + 1) if h in swobs and fc[h]['sw'] is not None)
                    rec_f = sum(fc[h]['sw'] for h in range(max(6, obs_end - 1), obs_end + 1) if h in swobs and fc[h]['sw'] is not None)
                    rel_anom = max(-0.85, min(0.60, rec_o / rec_f - 1.0)) if rec_f >= 50.0 else 0.0
                    q_fc = 0.0
                    q_proj = 0.0
                    for h_p in range(6, peak + 1):
                        f_val = number(fc[h_p]['sw']) if fc[h_p]['sw'] is not None else 0.0
                        q_fc += f_val
                        if h_p <= obs_end and h_p in swobs:
                            q_proj += swobs[h_p]
                        elif h_p > obs_end:
                            q_proj += max(0.0, f_val * (1.0 + (0.65 ** (h_p - obs_end)) * rel_anom))
                        else:
                            q_proj += f_val
                    raw_pers = effective['phys']['station_c'] * (math.sqrt(max(0.0036 * q_proj, 0.0)) - math.sqrt(max(0.0036 * q_fc, 0.0)))
                    x['phys_pers'] = max(-8.0, min(8.0, raw_pers))
        if all_feature_names & {'cloud_surplus_sw', 'mid_cloud_obs', 'obsc_clear', 'bowen_wet'}:
            sw_day_vals = [number(fc[h_s]['sw']) for h_s in range(6, 16) if fc[h_s]['sw'] is not None]
            sw_day_scale = max(0.2, min(1.8, sum(sw_day_vals) / 3000.0)) if sw_day_vals else 0.5
            if 'mid_cloud_obs' in all_feature_names:
                co = matched[hour]['values'].get('mos_eff_cloud_proxy') if hour in matched else None
                lo = matched[hour]['values'].get('mos_low_cloud_proxy') if hour in matched else None
                x['mid_cloud_obs'] = max(0.0, min(1.0, max(0.0, number(co) - number(lo or 0.0)))) if (7 <= hour <= 17 and co is not None) else 0.0
            if 'cloud_surplus_sw' in all_feature_names:
                surps = []
                if 7 <= hour <= 17:
                    for h_c in range(max(6, hour - 3), min(hour, 17) + 1):
                        if h_c not in matched:
                            continue
                        co = matched[h_c]['values'].get('mos_eff_cloud_proxy')
                        cf_pct = fc[h_c].get('cloud_pct')
                        if co is not None and cf_pct is not None:
                            surps.append(max(0.0, number(co) - number(cf_pct) / 100.0))
                x['cloud_surplus_sw'] = max(0.0, min(1.8, (sum(surps) / len(surps)) * sw_day_scale)) if surps else 0.0
            if 'obsc_clear' in all_feature_names:
                ob_vals = []
                if 7 <= hour <= 17:
                    for h_o in range(max(6, hour - 2), min(hour, 17) + 1):
                        if h_o not in matched:
                            continue
                        ob = matched[h_o]['values'].get('optical_obscuration_proxy')
                        if ob is not None:
                            cf_pct = fc[h_o].get('cloud_pct')
                            cf_frac = number(cf_pct) / 100.0 if cf_pct is not None else 0.5
                            ob_vals.append(number(ob) * (1.0 - 0.6 * cf_frac))
                x['obsc_clear'] = max(0.0, min(1.8, (sum(ob_vals) / len(ob_vals)) * sw_day_scale)) if ob_vals else 0.0
            if 'bowen_wet' in all_feature_names:
                wet_vals = []
                if 7 <= hour <= 16:
                    for h_w in range(6, min(hour, 17) + 1):
                        if h_w not in matched:
                            continue
                        pr = matched[h_w]['values'].get('precip_reported_in_body')
                        if pr is not None:
                            wet_vals.append(1.0 if pr else 0.0)
                x['bowen_wet'] = max(0.0, min(1.8, (sum(wet_vals) / len(wet_vals)) * sw_day_scale)) if wet_vals else 0.0
        sky_forcing_c = 0.0
        if effective.get('sky_features'):
            raw_sky = sum(k * number(x[n]) for n, k in zip(effective['sky_features'], effective['sky_coefficients']))
            if not math.isfinite(raw_sky):
                raise ContractError('MOS_SKY_FORCING_NONFINITE')
            sky_forcing_c = round(max(-5.0, min(5.0, raw_sky)), 4)
            details['sky_forcing_c'] = sky_forcing_c
        if allow_sat_lag_hours > 0:
            details['allow_sat_lag_hours'] = allow_sat_lag_hours
        target_mode = effective.get('target_mode', 'delta_tmax')
        if target_mode not in {'delta_tmax', 'remaining_nonneg'}:
            raise ContractError('MOS_TARGET_MODE_INVALID')
        linear_total = effective['station_bias_c']+sum(k*number(x[n]) for n,k in zip(names,effective['coefficients']))
        if target_mode == 'remaining_nonneg':
            if 'rmax' not in x:
                raise ContractError('MOS_REMAINING_NONNEG_REQUIRES_RMAX')
            total = number(x['rmax']) + max(0.0, linear_total)
        else:
            total = linear_total
        if not math.isfinite(total): raise ContractError('MOS_COMPOSITE_NONFINITE')
        from .seb_bayes_p1 import (
            FEATURE_PROFILE_LEGACY_V28,
            FEATURE_PROFILE_V29_SMOOTH_W1BCD,
            FEATURE_PROFILE_V30_P3D_PURE_NO_GPM,
            SUPPORTED_FEATURE_PROFILES,
            build_live_seb_state,
            resolve_obs_local_hour,
        )
        ua_series_verified = None
        yday_ua_series_verified = None
        if upper_air_evidence is not None:
            if not isinstance(upper_air_evidence, dict) or not isinstance(upper_air_evidence.get('series'), dict):
                raise ContractError('MOS_UPPER_AIR_EVIDENCE_INVALID')
            ua_rec = upper_air_evidence.get('receipt') or {}
            if not isinstance(ua_rec, dict) or ua_rec.get('state') != 'RESOLVED':
                raise ContractError('MOS_UPPER_AIR_RECEIPT_INVALID')
            if instant(ua_rec['version_captured_at_utc']) > cutoff:
                raise ContractError('MOS_UPPER_AIR_NOT_AVAILABLE_AS_OF')
            ua_series_verified = upper_air_evidence['series']
            details['upper_air_receipt'] = ua_rec
            yday_raw = upper_air_evidence.get('yday_series')
            yday_rec = upper_air_evidence.get('yday_receipt')
            if (
                isinstance(yday_raw, dict)
                and isinstance(yday_rec, dict)
                and yday_rec.get('state') == 'RESOLVED'
                and yday_rec.get('version_captured_at_utc')
                and instant(yday_rec['version_captured_at_utc']) <= cutoff
            ):
                yday_ua_series_verified = yday_raw
        eff_seb_fp = str(seb_feature_profile or 'legacy_v28')
        gfs_ua_profile_doc = dict(gfs_upper_air_profile) if isinstance(gfs_upper_air_profile, Mapping) else None
        _pre_v31_fps = {
            FEATURE_PROFILE_LEGACY_V28,
            FEATURE_PROFILE_V29_SMOOTH_W1BCD,
            FEATURE_PROFILE_V30_P3D_PURE_NO_GPM,
        }
        if (
            eff_seb_fp in SUPPORTED_FEATURE_PROFILES
            and eff_seb_fp not in _pre_v31_fps
            and gfs_ua_profile_doc is None
        ):
            legacy_ua_fb = None
            if isinstance(ua_series_verified, Mapping):
                try:
                    blh_arr = ua_series_verified.get('blh_m') or ()
                    t925_arr = ua_series_verified.get('t925_c') or ()
                    t850_arr = ua_series_verified.get('t850_c') or ()
                    t700_arr = ua_series_verified.get('t700_c') or ()
                    day_idxs = [
                        k for k in range(9, min(19, len(blh_arr)))
                        if blh_arr[k] is not None and math.isfinite(float(blh_arr[k]))
                    ]
                    if day_idxs:
                        k_pk = max(day_idxs, key=lambda k: float(blh_arr[k]))
                        if k_pk < len(t925_arr) and k_pk < len(t850_arr) and k_pk < len(t700_arr):
                            legacy_ua_fb = {
                                'blh_pk_m': blh_arr[k_pk],
                                't925_c': t925_arr[k_pk],
                                't850_c': t850_arr[k_pk],
                                't700_c': t700_arr[k_pk],
                            }
                except Exception:
                    legacy_ua_fb = None
            try:
                from .gfs025_upper_air_live_stream import query_asof_upper_air_profile
                _gfs_prof = query_asof_upper_air_profile(
                    station_id=station,
                    local_date=day,
                    decision_utc=as_of_utc,
                    settlement_timezone=zone,
                    legacy_fallback=legacy_ua_fb,
                )
                gfs_ua_profile_doc = {
                    'state': _gfs_prof.state,
                    'g_deep': _gfs_prof.g_deep,
                    'blh_pk_m': _gfs_prof.blh_pk_m,
                    'dtdz_k_per_km': _gfs_prof.dtdz_k_per_km,
                    't925_c': _gfs_prof.t925_c,
                    't850_c': _gfs_prof.t850_c,
                    't700_c': _gfs_prof.t700_c,
                    'run_utc': _gfs_prof.run_utc,
                    'published_at_utc': _gfs_prof.published_at_utc,
                    'source_provider': _gfs_prof.source_provider,
                    'run_age_hours': _gfs_prof.run_age_hours,
                    'alert_level': _gfs_prof.alert_level,
                    'detail': _gfs_prof.detail,
                }
            except Exception as _gfs_exc:
                gfs_ua_profile_doc = {
                    'state': 'L3_NEUTRAL_DEGRADED',
                    'g_deep': 0.5,
                    'blh_pk_m': 700.0,
                    'dtdz_k_per_km': None,
                    't925_c': None,
                    't850_c': None,
                    't700_c': None,
                    'run_utc': None,
                    'published_at_utc': None,
                    'source_provider': None,
                    'run_age_hours': None,
                    'alert_level': 'ALERT_RED',
                    'detail': f'sidecar_query_exception:{type(_gfs_exc).__name__}',
                }
        latest_seb_report = (
            latest_report
            if (rmax_scope == RMAX_SCOPE_ALL_SETTLING and latest_report is not None)
            else None
        )
        latest_seb_local_hour = resolve_obs_local_hour(
            hour,
            axis[hour],
            latest_seb_report,
            continuous_obs_clock=bool(continuous_obs_clock),
        )
        if latest_seb_report is not None and isinstance(latest_seb_report.get('valid_at'), datetime):
            details['latest_report_age_seconds'] = round((cutoff - latest_seb_report['valid_at']).total_seconds(), 2)
        as_of_seb_local_hour = (
            float(hour) + max(0.0, min(0.92, (cutoff - axis[hour]).total_seconds() / 3600.0 - 0.133333))
            if (rmax_scope == RMAX_SCOPE_ALL_SETTLING and not continuous_obs_clock)
            else None
        )
        seb_physical_state = build_live_seb_state(
            station_id=station,
            event_date=day,
            tz_name=zone,
            hour=hour,
            c_nat_24h=temps,
            matched_reports=matched,
            forecast_by_hour=fc,
            swobs_by_hour=swobs,
            running_max_c=running_max_c,
            cooling_from_peak_c=cooling_from_peak_c,
            hours_since_peak=hours_since_peak,
            cooling_uncertainty_c=cooling_uncertainty_c,
            yday_err_c=number(yday_err_c) if yday_err_c is not None else 0.0,
            shape_spread_c=number(details.get('shape_spread_c', 0.5)),
            upper_air_24h=ua_series_verified,
            yday_upper_air_24h=yday_ua_series_verified,
            latest_report=latest_seb_report,
            latest_local_hour=latest_seb_local_hour,
            as_of_local_hour=as_of_seb_local_hour,
            all_settling_reports=reports if rmax_scope == RMAX_SCOPE_ALL_SETTLING else None,
            continuous_obs_clock=bool(continuous_obs_clock),
            feature_profile=eff_seb_fp,
            gfs_upper_air_profile=gfs_ua_profile_doc,
            _include_gear_history=False,
        )
        _obs_utc_v37_1 = (
            latest_seb_report['valid_at']
            if (latest_seb_report is not None and isinstance(latest_seb_report.get('valid_at'), datetime))
            else cutoff
        )
        try:
            from . import sat_kt_ring_store as _kt_ring_store_v37_1
            _kt_ring_store_v37_1.hydrate_v37_1_live_state_ro_safe(
                seb_physical_state,
                station_id=station,
                obs_utc=_obs_utc_v37_1,
            )
        except Exception:
            pass
        try:
            from . import fast4_nwp_live_lookup as _fast4_nwp_v37_2
            _fast4_nwp_v37_2.hydrate_v37_2_live_state_ro_safe(
                seb_physical_state,
                station_id=station,
                target_local_date=str(day),
                obs_utc=_obs_utc_v37_1,
                timezone_name=str(zone),
                rmax_c=running_max_c,
                reports=reports,
                fast4_mode="fut",
            )
        except Exception:
            pass
        guard()
        details.update(features={n:x[n] for n in names},latest_pair_hours=used,swr_evidence=swproof,
                       unmatched_report_hours=[h for h in range(hour+1) if h not in matched],
                       report_bindings={str(h):{'raw_sha256':r['raw_sha256'],'observation_id':r['observation_id'],
                                        'source_available_at_utc':_stamp(r['source_available_at']),'valid_at_utc':_stamp(r['valid_at'])}
                                        for h,r in matched.items()},
                       running_max_c=running_max_c,
                       cooling_from_peak_c=cooling_from_peak_c,
                       hours_since_peak=hours_since_peak,
                       station_resid_sd_c=effective.get('station_resid_sd_c'),
                       forecast_tmax_c=(mu_p0_c if temp_ref_mode == TEMPERATURE_REFERENCE_MODE_NATIVE else max(temps)),delta_total_c=round(total,2),delta_unrounded_c=total,
                       seb_physical_state=seb_physical_state,
                       **extra_rmax_details)
        return sealed({**base_result,**details,'state':'READY_CANDIDATE','reasons':[],
                       'complete_prefix_verified':True,'physical_calculation_verified':True})
    except ContractError as exc:
        return sealed({**base_result,**details,'state':'WAITING_EVIDENCE','reasons':[str(exc)]})
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError) as exc:
        return sealed({**base_result,**details,'state':'WAITING_EVIDENCE','reasons':['MOS_SOURCE_SCHEMA_INVALID:'+type(exc).__name__]})
