"""Pure P0-rooted MOS P1 envelope construction under explicit user authority.

No database I/O, calibration, legacy posterior reads, or source arrival inference.
The producer verifies raw sources; this boundary verifies the complete receipt,
the frozen model identity, typed override authority, and canonical hard facts.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime,timedelta,timezone
import json
import math
import re
from zoneinfo import ZoneInfo

from .contracts import (ContractError,ProbabilityEnvelope,P0_MOS_POSTERIOR_VERSION,
                        assert_mintable_freshness_window,content_sha256)
from .et_history import assert_event_day_started
from .physical_increment_evidence import freeze_p0_reference,instant,number,sealed,sha,verify
from .physical_source_receipts import _clone,_memory
from .mos_increment_likelihood import (
    finite_geometry, IncrementLikelihood, StudentTIncrementLikelihood, HurdleBoundaryParameters,
    update, update_v3, GEOMETRY_VERSION, SCHEMA as MATH_SCHEMA, SCHEMA_V3 as MATH_SCHEMA_V3,
    SCHEMA_V4 as MATH_SCHEMA_V4, SCHEMA_V5 as MATH_SCHEMA_V5,
)
from .mos_base_model_reference import RMAX_SCOPE_ALL_SETTLING
from .mos_native_shape import (
    SHAPE_AGGREGATION_SKILL_AGE, SHAPE_AGGREGATION_SKILL_MODES, TEMPERATURE_REFERENCE_MODE_NATIVE,
    p0_curve_anchor_c, p0_discrete_mean_c, p0_unmasked_mean_c,
)
from .metar_trajectory import hard_bound_excluded_buckets
from .dirty_metar_guard import blend_soft_floor_probability_vectors
from . import seb_bayes_p1 as _seb_p1

MATH_SCHEMA_SEB = 'seb_bayes_p1_math_receipt_v1'

ARTIFACT_SCHEMA='mos_bayes_production_likelihood_v1'
ARTIFACT_SCHEMA_V2='mos_bayes_production_likelihood_v2'
ARTIFACT_SCHEMA_V3='mos_bayes_production_likelihood_v3'
ARTIFACT_SCHEMA_V4='mos_bayes_production_likelihood_v4'
ARTIFACT_SCHEMA_V5='mos_bayes_production_likelihood_v5'
ARTIFACT_SCHEMA_V6='mos_bayes_production_likelihood_v6'
ARTIFACT_SCHEMA_V7='mos_bayes_production_likelihood_v7'
ARTIFACT_SCHEMA_V8='mos_bayes_production_likelihood_v8'
ARTIFACT_SCHEMA_V9='mos_bayes_production_likelihood_v9'
ARTIFACT_SCHEMA_V10='mos_bayes_production_likelihood_v10'
ARTIFACT_SCHEMA_V11='mos_bayes_production_likelihood_v11'
SLICE_SCHEMA_V11='mos_bayes_likelihood_artifact_slice_v11'
PREFIX_SCHEMA='mos_complete_prefix_acceptance_v3'
EFFECTIVE_SCHEMA='mos_base_only_effective_model_v1'
HARD_BOUND_SCHEMA='mos_canonical_hard_bound_reference_v1'
RECEIPT_SCHEMA='mos_bayes_production_materialization_receipt_v1'
MODE='FROZEN_BASE_ONLY'
AUTHORIZATION_TEXT='将生产概率切换至：P0＋MOS 的贝叶斯更新，下线p1（p1降级为观测和旁证）'
PROBABILITY_FLOOR=1e-3
MAX_EVIDENCE_AGE_SECONDS=3*3600
PHASES=('00_08','09_13','14_17','18_23')
HOURS_STR=tuple(str(h) for h in range(24))
REGIME_KEYS_V11=('00_08','9','10','11','12','13','14','15','16','17','18_23')
LIKELIHOOD_VECTOR_FIELDS_V11=(
    'intercept_c','residual_slope','prior_offset_slope','noise_sd_c',
    'station_sd_scale','t_df','spread_sd_scale','sky_forcing_slope',
)
HURDLE_VECTOR_FIELDS_V11=(
    'intercept','logit_slope','cool_slope','hours_since_peak_slope',
    'headroom_slope','rem_rise_slope',
)
VECTOR_FIELDS_V11=LIKELIHOOD_VECTOR_FIELDS_V11+HURDLE_VECTOR_FIELDS_V11
ARTIFACT_FIELDS=frozenset({'schema','model_id','parameters_by_phase','frozen_base_raw_sha256',
                         'frozen_base_content_sha256','geometry_version','probability_floor','delta_kind',
                         'mos_variant','temperature_unit','activation','available_at_utc',
                         'source_audit_content_sha256','content_sha256'})
ARTIFACT_FIELDS_V2=frozenset({'schema','model_id','parameters_by_hour','frozen_base_raw_sha256',
                            'frozen_base_content_sha256','geometry_version','probability_floor','delta_kind',
                            'mos_variant','temperature_unit','activation','available_at_utc',
                            'source_audit_content_sha256','content_sha256'})
ARTIFACT_FIELDS_V3=frozenset({'schema','model_id','parameters_by_hour','metar_only_parameters_by_hour',
                            'frozen_base_raw_sha256','frozen_base_content_sha256',
                            'metar_only_base_raw_sha256','metar_only_base_content_sha256',
                            'geometry_version','probability_floor','delta_kind',
                            'mos_variant','temperature_unit','activation','available_at_utc',
                            'source_audit_content_sha256','content_sha256'})
ARTIFACT_FIELDS_V4=ARTIFACT_FIELDS_V3|{'temperature_reference_mode'}
ARTIFACT_FIELDS_V5=ARTIFACT_FIELDS_V4
ARTIFACT_FIELDS_V6=ARTIFACT_FIELDS_V4|{'rmax_observation_scope'}
ARTIFACT_FIELDS_V7=ARTIFACT_FIELDS_V5|{'station_parameters_by_hour','station_metar_only_parameters_by_hour'}
ARTIFACT_FIELDS_V8=ARTIFACT_FIELDS_V7|{'rmax_observation_scope'}
ARTIFACT_FIELDS_V9=ARTIFACT_FIELDS_V8|{'shape_aggregation_mode','yday_err_scale'}
ARTIFACT_FIELDS_V10=ARTIFACT_FIELDS_V9|{'allow_sat_lag_hours'}
ARTIFACT_FIELDS_V11=(ARTIFACT_FIELDS_V10-{'parameters_by_hour','metar_only_parameters_by_hour',
    'station_parameters_by_hour','station_metar_only_parameters_by_hour'})|{
    'regime_keys','vector_fields','parameters_by_regime','metar_only_parameters_by_regime',
    'station_parameters_by_regime','station_metar_only_parameters_by_regime'}
SLICE_FIELDS_V11=frozenset({'schema','model_id','artifact_content_sha256','source_audit_content_sha256',
    'available_at_utc','activation','station_id','evidence_hour','evidence_mode','parameter_source',
    'selected_parameters','frozen_base_raw_sha256','frozen_base_content_sha256',
    'metar_only_base_raw_sha256','metar_only_base_content_sha256','temperature_reference_mode',
    'rmax_observation_scope','shape_aggregation_mode','yday_err_scale','allow_sat_lag_hours',
    'geometry_version','probability_floor','delta_kind','mos_variant','temperature_unit','content_sha256'})
ACTIVATION_FIELDS=frozenset({'mode','charter','authorized_at_utc','authorization_text','formal_oos_rows'})
HARD_BOUND_FIELDS=frozenset({'schema','station_id','event_date','settlement_timezone','p0_root_content_sha256',
                           'as_of_utc','hard_bound_c','excluded_buckets','canonical_bounds_content_sha256',
                           'canonical_observation_content_sha256','content_sha256'})
OBSERVATION_FIELDS=frozenset({'canonical_observation_event_id','canonical_observation_sha256',
    'canonical_observation_committed_at','settlement_timezone','source_lane','report_type','hard_bound_id',
    'metar_trajectory_proof_sha256','truth_observation_revision_content_sha256','truth_observation_revision_no',
    'reported_high_c','reported_high_bucket','reported_high_ordinal','reported_high_advanced',
    'metar_trajectory_running_high_c','metar_trajectory_hard_bound_c','p1_state_refresh_of_checkpoint_id'})
SATELLITE_LINEAGE_FIELDS=frozenset({
    'mos_satellite_source_mode','mos_satellite_primary_product','mos_satellite_selected_product',
    'mos_satellite_selected_source_id','mos_satellite_lineage_class','mos_satellite_fallback_reason'})
SATELLITE_SOURCE_MODES=frozenset({
    'PRIMARY_NATIVE','PRIMARY_REPUBLISHER','FALLBACK_NATIVE','FALLBACK_REPUBLISHER','PRE_DAWN_NO_SATELLITE','NO_SATELLITE_METAR_ONLY',
})


def _stamp(value):return value.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00','Z')


def phase(hour):
    if isinstance(hour,bool) or not isinstance(hour,int) or not 0<=hour<=23:raise ContractError('mos_materializer_hour_invalid')
    return '00_08' if hour<=8 else '09_13' if hour<=13 else '14_17' if hour<=17 else '18_23'


def regime_key_v11(hour):
    if isinstance(hour,bool) or not isinstance(hour,int) or not 0<=hour<=23:raise ContractError('mos_materializer_hour_invalid')
    return '00_08' if hour<=8 else '18_23' if hour>=18 else str(hour)


def pack_entry_v11(entry):
    _strict(entry,('likelihood','hurdle'),'mos_materializer_v3_entry_fields_invalid')
    lik=StudentTIncrementLikelihood.from_mapping(entry['likelihood'])
    hur=HurdleBoundaryParameters.from_mapping(entry['hurdle'])
    return [
        round(float(lik.intercept_c),6),round(float(lik.residual_slope),6),
        round(float(lik.prior_offset_slope),6),round(float(lik.noise_sd_c),6),
        round(float(lik.station_sd_scale),6),round(float(lik.t_df),6),
        round(float(lik.spread_sd_scale),6),round(float(lik.sky_forcing_slope),6),
        round(float(hur.intercept),6),round(float(hur.logit_slope),6),
        round(float(hur.cool_slope),6),round(float(hur.hours_since_peak_slope),6),
        round(float(hur.headroom_slope),6),round(float(hur.rem_rise_slope),6),
    ]


def unpack_entry_v11(vec):
    if not isinstance(vec,(list,tuple)) or len(vec)!=len(VECTOR_FIELDS_V11):
        raise ContractError('mos_materializer_v11_vector_invalid')
    vals=[number(v) for v in vec]
    lik_map=dict(zip(LIKELIHOOD_VECTOR_FIELDS_V11,vals[:len(LIKELIHOOD_VECTOR_FIELDS_V11)]))
    hur_map=dict(zip(HURDLE_VECTOR_FIELDS_V11,vals[len(LIKELIHOOD_VECTOR_FIELDS_V11):]))
    StudentTIncrementLikelihood.from_mapping(lik_map)
    HurdleBoundaryParameters.from_mapping(hur_map)
    return {'likelihood':lik_map,'hurdle':hur_map}


def _json(doc):return json.dumps(doc,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


def _strict(value,fields,reason):
    if not isinstance(value,Mapping) or len(value)!=len(fields) or set(value)!=set(fields):raise ContractError(reason)


def validate_likelihood_artifact(artifact, *, decision_at_utc):
    """Validate the explicit-override production artifact shape (v1..v4)."""
    try:
        _memory()
        doc=_clone(artifact)
        schema=doc.get('schema') if isinstance(doc,Mapping) else None
        uses_v3_math=schema in {ARTIFACT_SCHEMA_V3,ARTIFACT_SCHEMA_V4,ARTIFACT_SCHEMA_V5,ARTIFACT_SCHEMA_V6,ARTIFACT_SCHEMA_V7,ARTIFACT_SCHEMA_V8,ARTIFACT_SCHEMA_V9,ARTIFACT_SCHEMA_V10,ARTIFACT_SCHEMA_V11}
        if schema==ARTIFACT_SCHEMA_V11:
            _strict(doc,ARTIFACT_FIELDS_V11,'mos_materializer_artifact_fields_invalid');verify(doc,ARTIFACT_SCHEMA_V11)
        elif schema==ARTIFACT_SCHEMA_V10:
            _strict(doc,ARTIFACT_FIELDS_V10,'mos_materializer_artifact_fields_invalid');verify(doc,ARTIFACT_SCHEMA_V10)
        elif schema==ARTIFACT_SCHEMA_V9:
            _strict(doc,ARTIFACT_FIELDS_V9,'mos_materializer_artifact_fields_invalid');verify(doc,ARTIFACT_SCHEMA_V9)
        elif schema==ARTIFACT_SCHEMA_V8:
            _strict(doc,ARTIFACT_FIELDS_V8,'mos_materializer_artifact_fields_invalid');verify(doc,ARTIFACT_SCHEMA_V8)
        elif schema==ARTIFACT_SCHEMA_V7:
            _strict(doc,ARTIFACT_FIELDS_V7,'mos_materializer_artifact_fields_invalid');verify(doc,ARTIFACT_SCHEMA_V7)
        elif schema==ARTIFACT_SCHEMA_V6:
            _strict(doc,ARTIFACT_FIELDS_V6,'mos_materializer_artifact_fields_invalid');verify(doc,ARTIFACT_SCHEMA_V6)
        elif schema==ARTIFACT_SCHEMA_V5:
            _strict(doc,ARTIFACT_FIELDS_V5,'mos_materializer_artifact_fields_invalid');verify(doc,ARTIFACT_SCHEMA_V5)
        elif schema==ARTIFACT_SCHEMA_V4:
            _strict(doc,ARTIFACT_FIELDS_V4,'mos_materializer_artifact_fields_invalid');verify(doc,ARTIFACT_SCHEMA_V4)
        elif schema==ARTIFACT_SCHEMA_V3:
            _strict(doc,ARTIFACT_FIELDS_V3,'mos_materializer_artifact_fields_invalid');verify(doc,ARTIFACT_SCHEMA_V3)
        elif schema==ARTIFACT_SCHEMA_V2:
            _strict(doc,ARTIFACT_FIELDS_V2,'mos_materializer_artifact_fields_invalid');verify(doc,ARTIFACT_SCHEMA_V2)
        else:
            _strict(doc,ARTIFACT_FIELDS,'mos_materializer_artifact_fields_invalid');verify(doc,ARTIFACT_SCHEMA)
        if not isinstance(doc['model_id'],str) or not 0<len(doc['model_id'])<=256:raise ContractError('mos_materializer_model_id_invalid')
        sha_fields=('frozen_base_raw_sha256','frozen_base_content_sha256','source_audit_content_sha256')
        if uses_v3_math:
            sha_fields+=('metar_only_base_raw_sha256','metar_only_base_content_sha256')
        for k in sha_fields:sha(doc[k])
        if (doc['geometry_version']!=GEOMETRY_VERSION or number(doc['probability_floor'])!=PROBABILITY_FLOOR
                or doc['delta_kind']!='mos_total' or doc['mos_variant']!=MODE or doc['temperature_unit']!='degC'):
            raise ContractError('mos_materializer_artifact_definition_invalid')
        if schema in {ARTIFACT_SCHEMA_V4,ARTIFACT_SCHEMA_V5,ARTIFACT_SCHEMA_V6,ARTIFACT_SCHEMA_V7,ARTIFACT_SCHEMA_V8,ARTIFACT_SCHEMA_V9,ARTIFACT_SCHEMA_V10,ARTIFACT_SCHEMA_V11} and doc['temperature_reference_mode']!=TEMPERATURE_REFERENCE_MODE_NATIVE:
            raise ContractError('mos_materializer_artifact_definition_invalid')
        if schema in {ARTIFACT_SCHEMA_V6,ARTIFACT_SCHEMA_V8,ARTIFACT_SCHEMA_V9,ARTIFACT_SCHEMA_V10,ARTIFACT_SCHEMA_V11} and doc['rmax_observation_scope']!=RMAX_SCOPE_ALL_SETTLING:
            raise ContractError('mos_materializer_artifact_definition_invalid')
        if schema in {ARTIFACT_SCHEMA_V9,ARTIFACT_SCHEMA_V10,ARTIFACT_SCHEMA_V11}:
            if (doc['shape_aggregation_mode']!=SHAPE_AGGREGATION_SKILL_AGE
                    or not 0.0<=number(doc['yday_err_scale'])<=1.0):
                raise ContractError('mos_materializer_artifact_definition_invalid')
        if schema in {ARTIFACT_SCHEMA_V10,ARTIFACT_SCHEMA_V11}:
            sat_lag=doc['allow_sat_lag_hours']
            if isinstance(sat_lag,bool) or not isinstance(sat_lag,int) or not 0<=sat_lag<=2:
                raise ContractError('mos_materializer_artifact_definition_invalid')
        authority=doc['activation'];_strict(authority,ACTIVATION_FIELDS,'mos_materializer_activation_fields_invalid')
        if (authority['mode']!='explicit_user_override' or type(authority['charter']) is not int or authority['charter']!=285
                or type(authority['formal_oos_rows']) is not int or authority['formal_oos_rows']!=0
                or authority['authorization_text']!=AUTHORIZATION_TEXT):
            raise ContractError('mos_materializer_explicit_override_required')
        if not instant(authority['authorized_at_utc'])<=instant(doc['available_at_utc'])<=instant(decision_at_utc):
            raise ContractError('mos_materializer_artifact_not_available_as_of')
        if schema==ARTIFACT_SCHEMA_V11:
            if (doc['regime_keys']!=list(REGIME_KEYS_V11)
                    or doc['vector_fields']!=list(VECTOR_FIELDS_V11)):
                raise ContractError('mos_materializer_artifact_definition_invalid')
            for field in ('parameters_by_regime','metar_only_parameters_by_regime'):
                table=doc[field]
                if not isinstance(table,dict) or set(table)!=set(REGIME_KEYS_V11):
                    raise ContractError('mos_materializer_parameter_hour_invalid')
                for vec in table.values():
                    unpack_entry_v11(vec)
            for sfield in ('station_parameters_by_regime','station_metar_only_parameters_by_regime'):
                stable=doc[sfield]
                if not isinstance(stable,dict) or len(stable)>49:
                    raise ContractError('mos_materializer_station_parameters_invalid')
                for st_key,rtable in stable.items():
                    if not isinstance(st_key,str) or not re.fullmatch('[A-Z0-9]{4}',st_key):
                        raise ContractError('mos_materializer_station_parameters_invalid')
                    if not isinstance(rtable,dict) or set(rtable)!=set(REGIME_KEYS_V11):
                        raise ContractError('mos_materializer_parameter_hour_invalid')
                    for vec in rtable.values():
                        unpack_entry_v11(vec)
        elif uses_v3_math:
            for field in ('parameters_by_hour','metar_only_parameters_by_hour'):
                table=doc[field]
                if not isinstance(table,dict) or not 0<len(table)<=24 or set(table)-set(HOURS_STR):
                    raise ContractError('mos_materializer_parameter_hour_invalid')
                for entry in table.values():
                    _strict(entry,('likelihood','hurdle'),'mos_materializer_v3_entry_fields_invalid')
                    StudentTIncrementLikelihood.from_mapping(entry['likelihood'])
                    HurdleBoundaryParameters.from_mapping(entry['hurdle'])
            if schema in {ARTIFACT_SCHEMA_V7,ARTIFACT_SCHEMA_V8,ARTIFACT_SCHEMA_V9,ARTIFACT_SCHEMA_V10,ARTIFACT_SCHEMA_V11}:
                for sfield in ('station_parameters_by_hour','station_metar_only_parameters_by_hour'):
                    stable=doc[sfield]
                    if not isinstance(stable,dict) or len(stable)>49:
                        raise ContractError('mos_materializer_station_parameters_invalid')
                    for st_key,htable in stable.items():
                        if not isinstance(st_key,str) or not re.fullmatch('[A-Z0-9]{4}',st_key):
                            raise ContractError('mos_materializer_station_parameters_invalid')
                        if not isinstance(htable,dict) or set(htable)!=set(HOURS_STR):
                            raise ContractError('mos_materializer_parameter_hour_invalid')
                        for entry in htable.values():
                            _strict(entry,('likelihood','hurdle'),'mos_materializer_v3_entry_fields_invalid')
                            StudentTIncrementLikelihood.from_mapping(entry['likelihood'])
                            HurdleBoundaryParameters.from_mapping(entry['hurdle'])
        elif schema==ARTIFACT_SCHEMA_V2:
            table=doc['parameters_by_hour']
            if not isinstance(table,dict) or not 0<len(table)<=24 or set(table)-set(HOURS_STR):
                raise ContractError('mos_materializer_parameter_hour_invalid')
            for params in table.values():IncrementLikelihood.from_mapping(params)
        else:
            table=doc['parameters_by_phase']
            if not isinstance(table,dict) or not 0<len(table)<=len(PHASES) or set(table)-set(PHASES):
                raise ContractError('mos_materializer_parameter_phase_invalid')
            for params in table.values():IncrementLikelihood.from_mapping(params)
        return doc
    except ContractError:raise
    except (KeyError,TypeError,ValueError,AttributeError,IndexError,OverflowError) as exc:
        raise ContractError('mos_materializer_artifact_malformed') from exc


def select_likelihood_parameters(artifact, hour, *, evidence_mode='FULL_SAT_MOS', station_id=None):
    """Select the exact validated likelihood parameters for ``hour`` and ``evidence_mode``."""
    selected_phase=phase(hour)
    schema=artifact.get('schema')
    if schema==ARTIFACT_SCHEMA_V11:
        rkey=regime_key_v11(hour)
        if evidence_mode=='FULL_SAT_MOS':
            table=artifact['parameters_by_regime']
            st_table=artifact.get('station_parameters_by_regime')
        elif evidence_mode=='METAR_ONLY_NO_SAT':
            table=artifact['metar_only_parameters_by_regime']
            st_table=artifact.get('station_metar_only_parameters_by_regime')
        else:
            raise ContractError('mos_materializer_evidence_mode_invalid')
        if isinstance(st_table,dict) and station_id and station_id in st_table:
            if rkey not in st_table[station_id]:
                raise ContractError('mos_materializer_hour_not_fitted')
            return unpack_entry_v11(st_table[station_id][rkey])
        if rkey not in table:
            raise ContractError('mos_materializer_hour_not_fitted')
        return unpack_entry_v11(table[rkey])
    if schema in {ARTIFACT_SCHEMA_V3,ARTIFACT_SCHEMA_V4,ARTIFACT_SCHEMA_V5,ARTIFACT_SCHEMA_V6,ARTIFACT_SCHEMA_V7,ARTIFACT_SCHEMA_V8,ARTIFACT_SCHEMA_V9,ARTIFACT_SCHEMA_V10}:
        key=str(hour)
        if evidence_mode=='FULL_SAT_MOS':
            table=artifact['parameters_by_hour']
            st_table=artifact.get('station_parameters_by_hour') if schema in {ARTIFACT_SCHEMA_V7,ARTIFACT_SCHEMA_V8,ARTIFACT_SCHEMA_V9,ARTIFACT_SCHEMA_V10,ARTIFACT_SCHEMA_V11} else None
        elif evidence_mode=='METAR_ONLY_NO_SAT':
            table=artifact['metar_only_parameters_by_hour']
            st_table=artifact.get('station_metar_only_parameters_by_hour') if schema in {ARTIFACT_SCHEMA_V7,ARTIFACT_SCHEMA_V8,ARTIFACT_SCHEMA_V9,ARTIFACT_SCHEMA_V10,ARTIFACT_SCHEMA_V11} else None
        else:
            raise ContractError('mos_materializer_evidence_mode_invalid')
        if isinstance(st_table,dict) and station_id and station_id in st_table:
            if key not in st_table[station_id]:
                raise ContractError('mos_materializer_hour_not_fitted')
            return st_table[station_id][key]
        if key not in table:
            raise ContractError('mos_materializer_hour_not_fitted')
        return table[key]
    if schema==ARTIFACT_SCHEMA_V2:
        key=str(hour)
        if key not in artifact['parameters_by_hour']:
            raise ContractError('mos_materializer_hour_not_fitted')
        return artifact['parameters_by_hour'][key]
    if selected_phase not in artifact['parameters_by_phase']:
        raise ContractError('mos_materializer_phase_not_fitted')
    return artifact['parameters_by_phase'][selected_phase]


def _root_reference(root,committed):
    if not isinstance(root,ProbabilityEnvelope) or root.stage!='P0':raise ContractError('mos_materializer_p0_root_required')
    raw=_clone(root.to_dict());rebuilt=ProbabilityEnvelope.from_mapping(raw)
    if rebuilt.content_sha256!=root.content_sha256:raise ContractError('mos_materializer_mutated_p0_root')
    row={k:v for k,v in raw.items() if k not in {'schema','bucket_ordinals','probabilities','lineage'}}
    row.update({k+'_json':_json(raw[k]) for k in ('bucket_ordinals','probabilities','lineage')})
    row.update(state='COMMITTED',created_at=committed,content_sha256=root.content_sha256)
    return freeze_p0_reference(row)


def _bound(root,ordered,intervals,excluded_buckets,proof,decision):
    if not isinstance(excluded_buckets,(list,tuple)) or len(excluded_buckets)>256:
        raise ContractError('mos_materializer_exclusions_invalid')
    excluded=list(excluded_buckets)
    if any(not isinstance(k,str) for k in excluded) or len(set(excluded))!=len(excluded) or set(excluded)-set(ordered):
        raise ContractError('mos_materializer_exclusions_invalid')
    excluded=sorted(excluded,key=ordered.index)
    if proof is None:
        if excluded:raise ContractError('mos_materializer_canonical_hard_bound_required')
        return None,excluded
    doc=_clone(proof);_strict(doc,HARD_BOUND_FIELDS,'mos_materializer_hard_bound_fields_invalid');verify(doc,HARD_BOUND_SCHEMA)
    if ((doc['station_id'],doc['event_date'],doc['settlement_timezone'])!=(root.station_id,root.event_date,root.settlement_timezone)
            or doc['p0_root_content_sha256']!=root.content_sha256):
        raise ContractError('mos_materializer_hard_bound_root_scope_mismatch')
    for k in ('canonical_bounds_content_sha256','canonical_observation_content_sha256'):sha(doc[k])
    if instant(doc['as_of_utc'])>decision:raise ContractError('mos_materializer_hard_bound_in_future')
    high=number(doc['hard_bound_c'])
    expected=list(hard_bound_excluded_buckets(ordered,{k:intervals[k][1] for k in ordered},high))
    if doc['excluded_buckets']!=expected or excluded!=expected:raise ContractError('mos_materializer_hard_bound_exclusion_mismatch')
    return doc,excluded


def materialize_mos_bayes(root, prefix, artifact, *, decision_at_utc, root_committed_at_utc,
                          excluded_buckets=(), hard_bound_proof=None, observation_evidence_lineage=None,
                          satellite_source_lineage=None, seb_artifact=None, soft_bound_guard=None):
    """Construct one deterministic P1 from P0 plus one verified full MOS prefix.

    The optional observation mapping is a whitelist of hard facts only. No
    legacy P1 envelope/probability vector is accepted by this function.
    """
    try:
        _memory()
        return _materialize(root,prefix,artifact,decision_at_utc=decision_at_utc,root_committed_at_utc=root_committed_at_utc,
                            excluded_buckets=excluded_buckets,hard_bound_proof=hard_bound_proof,
                            observation_evidence_lineage=observation_evidence_lineage,
                            satellite_source_lineage=satellite_source_lineage,
                            seb_artifact=seb_artifact,soft_bound_guard=soft_bound_guard)
    except ContractError:raise
    except (KeyError,TypeError,ValueError,AttributeError,IndexError,OverflowError) as exc:
        raise ContractError('mos_materializer_input_malformed') from exc


def _materialize(root,prefix,artifact,*,decision_at_utc,root_committed_at_utc,excluded_buckets,hard_bound_proof,
                 observation_evidence_lineage,satellite_source_lineage,seb_artifact=None,soft_bound_guard=None):
    reference=_root_reference(root,root_committed_at_utc)
    if not 0<len(root.probabilities)<=256:raise ContractError('mos_materializer_bucket_cap')
    decision=instant(decision_at_utc)
    if not instant(root.decision_at_utc)<decision or not root.is_servable(decision_at_utc):
        raise ContractError('mos_materializer_p0_root_not_servable')
    assert_event_day_started(root.event_date,as_of_utc=decision_at_utc,target_timezone=root.settlement_timezone)
    weight=validate_likelihood_artifact(artifact,decision_at_utc=decision_at_utc)
    doc=_clone(prefix);verify(doc,PREFIX_SCHEMA)
    if (doc.get('state')!='READY_CANDIDATE' or doc.get('complete_prefix_verified') is not True
            or doc.get('physical_calculation_verified') is not True):raise ContractError('mos_materializer_prefix_not_ready')
    if ((doc['station_id'],doc['event_date'])!=(root.station_id,root.event_date)
            or doc['p0_reference_content_sha256']!=reference['content_sha256']):
        raise ContractError('mos_materializer_prefix_root_scope_mismatch')
    if 'settlement_timezone' in doc and doc['settlement_timezone']!=root.settlement_timezone:
        raise ContractError('mos_materializer_prefix_timezone_mismatch')
    if 'temperature_unit' in doc and doc['temperature_unit']!='degC':raise ContractError('mos_materializer_prefix_unit_invalid')
    cut,computed=instant(doc['as_of_utc']),instant(doc['computed_at_utc'])
    if not instant(root_committed_at_utc)<=cut<=computed<=decision:raise ContractError('mos_materializer_prefix_clock_invalid')
    hour=doc['hour'];selected_phase=phase(hour);zone=ZoneInfo(root.settlement_timezone)
    hour_start=datetime.combine(datetime.fromisoformat(root.event_date).date(),datetime.min.time(),zone)+timedelta(hours=hour)
    hour_start=hour_start.astimezone(timezone.utc)
    age=(cut-hour_start).total_seconds()
    if not 0<=age<=MAX_EVIDENCE_AGE_SECONDS:raise ContractError('mos_materializer_prefix_evidence_age_invalid')
    if cut.astimezone(zone).date().isoformat()!=root.event_date:raise ContractError('mos_materializer_prefix_cutoff_date_invalid')
    effective=doc['effective_model'];verify(effective,EFFECTIVE_SCHEMA)
    if (effective['mode']!=MODE or effective['night_intercept_applied'] is not False
            or effective['m18_state']!='EXPLICITLY_EXCLUDED_BY_BASE_ONLY_MODE'
            or effective['night_document_is_model_input'] is not False
            or effective['empty_night_source_evidence_created'] is not False
            or effective['selected_entry_key'] is not None or effective['selected_entry_content_sha256'] is not None
            or doc.get('m18_yday_evidence') is not None):raise ContractError('mos_materializer_frozen_base_required')
    if ((effective['station_id'],effective['event_date'],effective['hour'])!=(root.station_id,root.event_date,hour)
            or effective['state']!='RESOLVED_CANDIDATE' or effective['missing']!=[]):
        raise ContractError('mos_materializer_effective_model_scope_invalid')
    if (instant(effective['as_of_utc'])!=cut
            or not cut<=instant(effective['computed_at_utc'])<=computed
            or instant(effective['source_available_at_utc'])>cut
            or instant(effective['base_fitted_at_utc'])>cut):
        raise ContractError('mos_materializer_effective_model_clock_invalid')
    is_v11 = weight['schema'] == ARTIFACT_SCHEMA_V11
    is_v10 = weight['schema'] in {ARTIFACT_SCHEMA_V10, ARTIFACT_SCHEMA_V11}
    is_v9 = weight['schema'] in {ARTIFACT_SCHEMA_V9, ARTIFACT_SCHEMA_V10, ARTIFACT_SCHEMA_V11}
    is_v6 = weight['schema'] in {ARTIFACT_SCHEMA_V6, ARTIFACT_SCHEMA_V8, ARTIFACT_SCHEMA_V9, ARTIFACT_SCHEMA_V10, ARTIFACT_SCHEMA_V11}
    uses_native_temp = weight['schema'] in {ARTIFACT_SCHEMA_V4, ARTIFACT_SCHEMA_V5, ARTIFACT_SCHEMA_V6, ARTIFACT_SCHEMA_V7, ARTIFACT_SCHEMA_V8, ARTIFACT_SCHEMA_V9, ARTIFACT_SCHEMA_V10, ARTIFACT_SCHEMA_V11}
    uses_v3_math = weight['schema'] in {ARTIFACT_SCHEMA_V3, ARTIFACT_SCHEMA_V4, ARTIFACT_SCHEMA_V5, ARTIFACT_SCHEMA_V6, ARTIFACT_SCHEMA_V7, ARTIFACT_SCHEMA_V8, ARTIFACT_SCHEMA_V9, ARTIFACT_SCHEMA_V10, ARTIFACT_SCHEMA_V11}
    evidence_mode = 'FULL_SAT_MOS'
    if (effective['base_raw_sha256']==weight['frozen_base_raw_sha256']
            and effective['base_fit_content_sha256']==weight['frozen_base_content_sha256']):
        evidence_mode = 'FULL_SAT_MOS'
    elif (uses_v3_math
            and effective['base_raw_sha256']==weight['metar_only_base_raw_sha256']
            and effective['base_fit_content_sha256']==weight['metar_only_base_content_sha256']):
        evidence_mode = 'METAR_ONLY_NO_SAT'
    else:
        raise ContractError('mos_materializer_frozen_base_identity_mismatch')
    shape_systems = None
    if uses_native_temp:
        if doc.get('temperature_reference_mode') != TEMPERATURE_REFERENCE_MODE_NATIVE:
            raise ContractError('mos_materializer_temperature_reference_mode_mismatch')
        sha(doc.get('native_shape_content_sha256'))
        shape_systems = doc.get('native_shape_systems_used')
        if (not isinstance(shape_systems, list) or not shape_systems
                or any(not isinstance(s, str) or not s for s in shape_systems)):
            raise ContractError('mos_materializer_native_shape_systems_invalid')
        expected_mu_p0 = p0_curve_anchor_c(
            reference,
            shape_aggregation_mode=doc.get('shape_aggregation_mode'),
        )
        if abs(number(doc['forecast_tmax_c']) - expected_mu_p0) > 1e-6:
            raise ContractError('mos_materializer_p0_centre_mismatch')
    elif doc.get('temperature_reference_mode') == TEMPERATURE_REFERENCE_MODE_NATIVE:
        raise ContractError('mos_materializer_temperature_reference_mode_mismatch')
    if is_v6:
        if doc.get('rmax_observation_scope') != RMAX_SCOPE_ALL_SETTLING:
            raise ContractError('mos_materializer_rmax_scope_mismatch')
    elif doc.get('rmax_observation_scope') == RMAX_SCOPE_ALL_SETTLING:
        raise ContractError('mos_materializer_rmax_scope_mismatch')
    selected_params=select_likelihood_parameters(weight,hour,evidence_mode=evidence_mode,station_id=root.station_id)
    ordered=sorted(root.bucket_ordinals,key=root.bucket_ordinals.__getitem__)
    intervals=reference['bucket_intervals_c'];geom=finite_geometry(ordered,intervals)
    proof,excluded=_bound(root,ordered,intervals,excluded_buckets,hard_bound_proof,decision)
    observations=_clone({} if observation_evidence_lineage is None else observation_evidence_lineage)
    if not isinstance(observations,dict) or set(observations)-OBSERVATION_FIELDS:raise ContractError('mos_materializer_observation_fields_invalid')
    if any(not isinstance(v,str) or not v for v in observations.values()):raise ContractError('mos_materializer_observation_lineage_type_invalid')
    if observations.get('settlement_timezone',root.settlement_timezone)!=root.settlement_timezone:
        raise ContractError('mos_materializer_observation_timezone_mismatch')
    if 'canonical_observation_committed_at' in observations and instant(observations['canonical_observation_committed_at'])>decision:
        raise ContractError('mos_materializer_observation_in_future')
    if 'canonical_observation_sha256' in observations:
        sha(observations['canonical_observation_sha256'])
        if proof is not None and observations['canonical_observation_sha256']!=proof['canonical_observation_content_sha256']:
            raise ContractError('mos_materializer_observation_bound_identity_mismatch')
    seb_res = None
    seb_art = None
    soft_guard_doc = None
    if isinstance(soft_bound_guard, Mapping) and bool(soft_bound_guard.get('active')):
        sg_eps = number(soft_bound_guard['soft_floor_eps'])
        sg_prim = number(soft_bound_guard['primary_bound_c'])
        sg_alt = number(soft_bound_guard['soft_floor_alt_c'])
        sg_reason = str(soft_bound_guard.get('reason') or '').strip()
        if not (0.0 < sg_eps < 1.0) or not (sg_alt < sg_prim) or not sg_reason:
            raise ContractError('mos_materializer_soft_bound_guard_invalid')
        if proof is not None and abs(number(proof['hard_bound_c']) - sg_alt) > 1e-6:
            raise ContractError('mos_materializer_soft_bound_proof_mismatch')
        soft_guard_doc = {
            'schema': str(soft_bound_guard.get('schema') or 'dirty_metar_hybrid_guard_v1'),
            'active': True,
            'reason': sg_reason,
            'primary_bound_c': sg_prim,
            'soft_floor_alt_c': sg_alt,
            'soft_floor_eps': sg_eps,
            'suspend_lock_cap': bool(soft_bound_guard.get('suspend_lock_cap', True)),
        }
    if seb_artifact is not None:
        seb_art = _seb_p1.validate_artifact(seb_artifact)
        seb_state = doc.get('seb_physical_state')
        if not isinstance(seb_state, Mapping) or seb_state.get('schema') != 'seb_live_physical_state_v1':
            raise ContractError('mos_materializer_seb_state_missing')
        seb_mode = 'FULL_SAT' if evidence_mode == 'FULL_SAT_MOS' else 'METAR_ONLY_NO_SAT'
        cool_c = number(doc.get('cooling_from_peak_c', 0.0))
        hrs_since = number(doc.get('hours_since_peak', 0.0))
        hb_c = number(proof['hard_bound_c']) if proof is not None else (
            number(doc['running_max_c']) if doc.get('running_max_c') is not None else None
        )
        rmax_for_seb = hb_c if hb_c is not None else (number(seb_state['c_fut_max_c']) - 15.0)
        ex_idx = [ordered.index(k) for k in excluded]
        prior_vec = [root.probabilities[k] for k in ordered]
        if soft_guard_doc is not None:
            ex_prim_bkts = list(
                hard_bound_excluded_buckets(
                    ordered,
                    {k: intervals[k][1] for k in ordered},
                    soft_guard_doc['primary_bound_c'],
                )
            )
            ex_prim = [ordered.index(k) for k in ex_prim_bkts]
            kw_prim = _seb_p1.build_canonical_infer_kwargs(
                artifact=seb_art,
                station_id=root.station_id,
                event_date=root.event_date,
                evidence_mode=seb_mode,
                ordered_buckets=ordered,
                bucket_intervals_c=intervals,
                prior_p0=prior_vec,
                p0_mu_c=number(doc['forecast_tmax_c']),
                excluded_indices=ex_prim,
                seb_state=seb_state,
                rmax_c=soft_guard_doc['primary_bound_c'],
                cool_from_peak_c=cool_c,
                hours_since_peak=hrs_since,
                floor=PROBABILITY_FLOOR,
            )
            kw_alt = _seb_p1.build_canonical_infer_kwargs(
                artifact=seb_art,
                station_id=root.station_id,
                event_date=root.event_date,
                evidence_mode=seb_mode,
                ordered_buckets=ordered,
                bucket_intervals_c=intervals,
                prior_p0=prior_vec,
                p0_mu_c=number(doc['forecast_tmax_c']),
                excluded_indices=ex_idx,
                seb_state=seb_state,
                rmax_c=soft_guard_doc['soft_floor_alt_c'],
                cool_from_peak_c=cool_c,
                hours_since_peak=hrs_since,
                floor=PROBABILITY_FLOOR,
            )
            cool_arg = number(kw_alt['cool_from_peak_c'])
            hrs_arg = number(kw_alt['hours_since_peak'])
            seb_prim = _seb_p1.infer(**kw_prim)
            seb_alt = _seb_p1.infer(**kw_alt)
            sg_eps = soft_guard_doc['soft_floor_eps']
            p1_mix = blend_soft_floor_probability_vectors(
                primary_vec=seb_prim['probabilities_vec'],
                alt_vec=seb_alt['probabilities_vec'],
                alt_excluded_indices=ex_idx,
                eps=sg_eps,
                floor=PROBABILITY_FLOOR,
            )
            merged_seb = {k: v for k, v in seb_prim.items() if k != 'content_sha256'}
            merged_seb['probabilities_vec'] = p1_mix
            merged_seb['probabilities'] = {ordered[i]: float(p1_mix[i]) for i in range(len(ordered))}
            merged_seb['excluded_indices'] = list(ex_idx)
            _live_ex = [i for i in range(len(ordered)) if i not in set(ex_idx)]
            if _live_ex:
                merged_seb['b0_index'] = int(_live_ex[0])
            merged_seb['p_peak_locked'] = round(
                (1.0 - sg_eps) * number(seb_prim['p_peak_locked']) + sg_eps * number(seb_alt['p_peak_locked']),
                5,
            )
            if 'canonical_pseb_vec' in seb_prim and 'canonical_pseb_vec' in seb_alt:
                pseb_mix = blend_soft_floor_probability_vectors(
                    primary_vec=seb_prim['canonical_pseb_vec'],
                    alt_vec=seb_alt['canonical_pseb_vec'],
                    alt_excluded_indices=ex_idx,
                    eps=sg_eps,
                    floor=0.0,
                )
                merged_seb['canonical_pseb_vec'] = pseb_mix
                merged_seb['canonical_pseb_bucket_probabilities'] = {
                    ordered[i]: float(pseb_mix[i]) for i in range(len(ordered))
                }
                ssot_mix_tmax = _seb_p1.compute_discrete_bucket_expectation_c(
                    ordered_buckets=ordered,
                    bucket_intervals_c=intervals,
                    probabilities_vec=pseb_mix,
                )
                merged_seb['raw_expected_tmax_c'] = ssot_mix_tmax
                if 'expected_tmax_eff_c' in merged_seb:
                    merged_seb['expected_tmax_eff_c'] = ssot_mix_tmax
                if 'implied_tmax_c' in merged_seb:
                    merged_seb['implied_tmax_c'] = ssot_mix_tmax
                merged_seb['delta_total_c'] = round(ssot_mix_tmax - number(doc['forecast_tmax_c']), 5)
            merged_seb['suspend_lock_cap'] = bool(soft_guard_doc['suspend_lock_cap'])
            merged_seb['soft_bound_guard'] = dict(soft_guard_doc)
            seb_res = sealed(merged_seb)
        else:
            seb_infer_kwargs = _seb_p1.build_canonical_infer_kwargs(
                artifact=seb_art,
                station_id=root.station_id,
                event_date=root.event_date,
                evidence_mode=seb_mode,
                ordered_buckets=ordered,
                bucket_intervals_c=intervals,
                prior_p0=prior_vec,
                p0_mu_c=number(doc['forecast_tmax_c']),
                excluded_indices=ex_idx,
                seb_state=seb_state,
                rmax_c=rmax_for_seb,
                cool_from_peak_c=cool_c,
                hours_since_peak=hrs_since,
                floor=PROBABILITY_FLOOR,
            )
            cool_arg = number(seb_infer_kwargs['cool_from_peak_c'])
            hrs_arg = number(seb_infer_kwargs['hours_since_peak'])
            seb_res = _seb_p1.infer(**seb_infer_kwargs)
        ex_set = set(seb_res['excluded_indices'])
        masked_raw = [0.0 if i in ex_set else float(prior_vec[i]) for i in range(len(ordered))]
        m_sum = math.fsum(masked_raw)
        if m_sum > 0:
            masked_prior = [v / m_sum for v in masked_raw]
        else:
            live_cnt = len(ordered) - len(ex_set)
            masked_prior = (
                [0.0 if i in ex_set else (1.0 / live_cnt) for i in range(len(ordered))]
                if live_cnt > 0
                else list(prior_vec)
            )
        sky_fc_c = number(seb_res['rad_forcing_c'])
        if 'canonical_pseb_vec' in seb_res:
            # Axiom-5 SSOT (A3_PSEB_DISC): derive mu_c / delta_total_out uniquely from E_disc(P_seb)
            ssot_tmax_c = _seb_p1.compute_discrete_bucket_expectation_c(
                ordered_buckets=ordered,
                bucket_intervals_c=intervals,
                probabilities_vec=seb_res['canonical_pseb_vec'],
            )
            if abs(ssot_tmax_c - number(seb_res['raw_expected_tmax_c'])) > 1e-12:
                raise ContractError('mos_execution_ssot_expectation_mismatch')
            mu_c_out = ssot_tmax_c
        else:
            mu_c_out = number(seb_res['raw_expected_tmax_c'])
        delta_total_out = number(seb_res['delta_total_c'])
        math_body = {
            'schema': MATH_SCHEMA_SEB,
            'probabilities': list(seb_res['probabilities_vec']),
            'masked_prior': masked_prior,
            'mu_c': mu_c_out,
            'delta_c': delta_total_out,
            'reference_forecast_c': number(doc['forecast_tmax_c']),
            'effective_noise_sd_c': number(seb_res['sigma_fut_c']),
            'hard_bound_c': hb_c,
            'cooling_from_peak_c': cool_arg,
            'hours_since_peak': hrs_arg,
            'sky_forcing_c': sky_fc_c,
            'wind_forcing_c': number(seb_res['wind_forcing_c']),
            'mu_fut_c': number(seb_res['mu_fut_c']),
            'sigma_fut_c': number(seb_res['sigma_fut_c']),
            'nu': number(seb_res['nu']),
            'w_seb': number(seb_res['w_seb']),
            'p_peak_locked': number(seb_res['p_peak_locked']),
            'tau': number(seb_res['tau']),
            'solar_phase': str(seb_res['solar_phase']),
            'geometry_version': GEOMETRY_VERSION,
            'geometry_content_sha256': geom['content_sha256'],
            'excluded_indices': list(seb_res['excluded_indices']),
            'probability_floor': PROBABILITY_FLOOR,
            'evidence_semantics': 'FULL_PREFIX_RECOMPUTE_FROM_P0',
            'serving_authority_granted': False,
            'formal_oos_authority_granted': False,
            'seb_inference_sha256': seb_res['content_sha256'],
            'seb_artifact_content_sha256': seb_art['content_sha256'],
        }
        if 'mu_fut_eff_c' in seb_res and 'sigma_fut_eff_c' in seb_res:
            math_body['mu_fut_eff_c'] = number(seb_res['mu_fut_eff_c'])
            math_body['sigma_fut_eff_c'] = number(seb_res['sigma_fut_eff_c'])
        if 'mixture_pi_break' in seb_res and 'mixture_dmu_break_c' in seb_res:
            math_body['mixture_pi_break'] = number(seb_res['mixture_pi_break'])
            math_body['mixture_dmu_break_c'] = number(seb_res['mixture_dmu_break_c'])
        if 'mixture_pi_adv' in seb_res and 'mixture_dmu_adv_c' in seb_res:
            math_body['mixture_pi_adv'] = number(seb_res['mixture_pi_adv'])
            math_body['mixture_dmu_adv_c'] = number(seb_res['mixture_dmu_adv_c'])
        if isinstance(seb_res.get('boxcar_mode'), str):
            math_body['boxcar_mode'] = str(seb_res['boxcar_mode'])
        if soft_guard_doc is not None:
            math_body['suspend_lock_cap'] = bool(soft_guard_doc['suspend_lock_cap'])
        math_receipt = sealed(math_body)
    elif uses_v3_math:
        raw_sd = doc.get('station_resid_sd_c')
        if raw_sd is None:
            raw_sd = effective.get('station_resid_sd_c')
        station_sd = number(raw_sd) if raw_sd is not None else 0.0
        shape_sp = number(doc.get('shape_spread_c', 0.0)) if is_v9 else 0.0
        sky_fc_c = number(doc.get('sky_forcing_c', 0.0)) if is_v10 else 0.0
        cool_c = number(doc.get('cooling_from_peak_c', 0.0))
        hrs_since = number(doc.get('hours_since_peak', 0.0))
        hb_c = number(proof['hard_bound_c']) if proof is not None else (
            number(doc['running_max_c']) if doc.get('running_max_c') is not None else None
        )
        delta_total_out = number(doc['delta_total_c'])
        math_receipt=update_v3([root.probabilities[k] for k in ordered],geom,delta_c=delta_total_out,
                               reference_forecast_c=number(doc['forecast_tmax_c']),
                               likelihood=StudentTIncrementLikelihood.from_mapping(selected_params['likelihood']),
                               hurdle=HurdleBoundaryParameters.from_mapping(selected_params['hurdle']),
                               station_resid_sd_c=station_sd,shape_spread_c=shape_sp,sky_forcing_c=sky_fc_c,
                               hard_bound_c=hb_c,cooling_from_peak_c=cool_c,hours_since_peak=hrs_since,
                               excluded=[ordered.index(k) for k in excluded],floor=PROBABILITY_FLOOR)
    else:
        delta_total_out = number(doc['delta_total_c'])
        math_receipt=update([root.probabilities[k] for k in ordered],geom,delta_c=delta_total_out,
                            reference_forecast_c=number(doc['forecast_tmax_c']),
                            likelihood=IncrementLikelihood.from_mapping(selected_params),
                            excluded=[ordered.index(k) for k in excluded],floor=PROBABILITY_FLOOR)
    fresh=min(instant(root.fresh_until_utc),cut+timedelta(seconds=1800),hour_start+timedelta(seconds=MAX_EVIDENCE_AGE_SECONDS))
    fresh_text=_stamp(fresh);decision_text=_stamp(decision)
    assert_mintable_freshness_window(decision_text,fresh_text,name='mos_bayes')
    probabilities=dict(zip(ordered,math_receipt['probabilities']))
    receipt_payload={'schema':RECEIPT_SCHEMA,'probability_method':'P0_MOS_BAYES','root_checkpoint_id':root.checkpoint_id,
        'station_id':root.station_id,'event_date':root.event_date,'settlement_timezone':root.settlement_timezone,
        'posterior_version':P0_MOS_POSTERIOR_VERSION,'decision_at_utc':decision_text,'fresh_until_utc':fresh_text,
        'root_content_sha256':root.content_sha256,'root_committed_at_utc':root_committed_at_utc,
        'prefix_content_sha256':doc['content_sha256'],'artifact_content_sha256':weight['content_sha256'],
        'artifact_available_at_utc':weight['available_at_utc'],
        'source_audit_content_sha256':weight['source_audit_content_sha256'],'frozen_base_raw_sha256':effective['base_raw_sha256'],
        'frozen_base_content_sha256':effective['base_fit_content_sha256'],'evidence_hour':hour,'evidence_phase':selected_phase,
        'evidence_age_seconds':age,'same_hour_research_score_applicable':False,
        'prefix_as_of_utc':doc['as_of_utc'],'prefix_computed_at_utc':doc['computed_at_utc'],
        'evidence_valid_until_utc':_stamp(hour_start+timedelta(seconds=MAX_EVIDENCE_AGE_SECONDS)),
        'mos_variant':MODE,'delta_kind':'mos_total','station_intercept_included':True,
        'forecast_tmax_c':number(doc['forecast_tmax_c']),'delta_total_c':delta_total_out,
        'hard_bound_proof':proof,'geometry':geom,'math_receipt':math_receipt,'activation':weight['activation'],
        'authority_basis':'EXPLICIT_USER_OVERRIDE_NOT_FORMAL_OOS','formal_oos_rows':0}
    if seb_res is not None and seb_art is not None:
        receipt_payload['seb_bayes_p1'] = seb_res
        receipt_payload['seb_artifact_content_sha256'] = seb_art['content_sha256']
    if soft_guard_doc is not None:
        receipt_payload['soft_bound_guard'] = dict(soft_guard_doc)
    if is_v11:
        st_tbl = weight['station_parameters_by_regime'] if evidence_mode == 'FULL_SAT_MOS' else weight['station_metar_only_parameters_by_regime']
        param_src = 'STATION_DEDICATED' if (root.station_id in st_tbl) else 'FLEET_FALLBACK'
        receipt_payload['likelihood_artifact_slice'] = sealed({
            'schema': SLICE_SCHEMA_V11,
            'model_id': weight['model_id'],
            'artifact_content_sha256': weight['content_sha256'],
            'source_audit_content_sha256': weight['source_audit_content_sha256'],
            'available_at_utc': weight['available_at_utc'],
            'activation': weight['activation'],
            'station_id': root.station_id,
            'evidence_hour': hour,
            'evidence_mode': evidence_mode,
            'parameter_source': param_src,
            'selected_parameters': _clone(selected_params),
            'frozen_base_raw_sha256': weight['frozen_base_raw_sha256'],
            'frozen_base_content_sha256': weight['frozen_base_content_sha256'],
            'metar_only_base_raw_sha256': weight['metar_only_base_raw_sha256'],
            'metar_only_base_content_sha256': weight['metar_only_base_content_sha256'],
            'temperature_reference_mode': weight['temperature_reference_mode'],
            'rmax_observation_scope': weight['rmax_observation_scope'],
            'shape_aggregation_mode': weight['shape_aggregation_mode'],
            'yday_err_scale': weight['yday_err_scale'],
            'allow_sat_lag_hours': weight['allow_sat_lag_hours'],
            'geometry_version': weight['geometry_version'],
            'probability_floor': weight['probability_floor'],
            'delta_kind': weight['delta_kind'],
            'mos_variant': weight['mos_variant'],
            'temperature_unit': weight['temperature_unit'],
        })
    else:
        receipt_payload['likelihood_artifact'] = weight
    if uses_native_temp:
        receipt_payload.update({
            'temperature_reference_mode':TEMPERATURE_REFERENCE_MODE_NATIVE,
            'native_shape_content_sha256':doc['native_shape_content_sha256'],
            'native_shape_systems_used':list(shape_systems),
        })
    if is_v6:
        receipt_payload['rmax_observation_scope'] = RMAX_SCOPE_ALL_SETTLING
    eff_shape_agg_mode = (
        doc['shape_aggregation_mode']
        if doc.get('shape_aggregation_mode') in SHAPE_AGGREGATION_SKILL_MODES
        else SHAPE_AGGREGATION_SKILL_AGE
    )
    if is_v9:
        receipt_payload['shape_aggregation_mode'] = eff_shape_agg_mode
    if is_v10:
        receipt_payload['sky_forcing_c'] = sky_fc_c
        receipt_payload['allow_sat_lag_hours'] = int(weight['allow_sat_lag_hours'])
    receipt=sealed(receipt_payload)
    sat_lineage=_clone({} if satellite_source_lineage is None else satellite_source_lineage)
    if not isinstance(sat_lineage,dict) or set(sat_lineage)-SATELLITE_LINEAGE_FIELDS:
        raise ContractError('mos_materializer_satellite_lineage_fields_invalid')
    if any(not isinstance(v,str) or not v for v in sat_lineage.values()):
        raise ContractError('mos_materializer_satellite_lineage_type_invalid')
    if sat_lineage:
        mode=sat_lineage.get('mos_satellite_source_mode')
        if mode not in SATELLITE_SOURCE_MODES:
            raise ContractError('mos_materializer_satellite_source_mode_invalid')
        if mode in {'FALLBACK_NATIVE','FALLBACK_REPUBLISHER'}:
            expected_lineage='official_native' if mode=='FALLBACK_NATIVE' else 'aggregator_republisher'
            if (sat_lineage.get('mos_satellite_lineage_class')!=expected_lineage
                    or sat_lineage.get('mos_satellite_selected_product')==sat_lineage.get('mos_satellite_primary_product')
                    or sat_lineage.get('mos_satellite_fallback_reason') in {None,'','NONE'}):
                raise ContractError('mos_materializer_satellite_fallback_lineage_invalid')
    lineage=dict(root.lineage);lineage.update(observations);lineage.update(sat_lineage)
    lineage.update({'probability_method':'P0_MOS_BAYES','materialization_schema':RECEIPT_SCHEMA,
        'predecessor_checkpoint_id':root.checkpoint_id,'predecessor_content_sha256':root.content_sha256,
        'prediction_root_stage':'P0','prediction_root_checkpoint_id':root.checkpoint_id,'prediction_root_content_sha256':root.content_sha256,
        'p0_root_checkpoint_id':root.checkpoint_id,'p0_root_content_sha256':root.content_sha256,
        'mos_bayes_prefix_content_sha256':doc['content_sha256'],'mos_bayes_artifact_content_sha256':weight['content_sha256'],
        'mos_bayes_source_audit_content_sha256':weight['source_audit_content_sha256'],
        'mos_bayes_frozen_base_raw_sha256':effective['base_raw_sha256'],'mos_bayes_frozen_base_content_sha256':effective['base_fit_content_sha256'],
        'mos_evidence_valid_until_utc':receipt['evidence_valid_until_utc'],'mos_bayes_activation_mode':'explicit_user_override',
        'mos_bayes_override_charter':'285','mos_bayes_formal_oos_rows':'0','mos_bayes_delta_kind':'mos_total',
        'mos_bayes_station_intercept_included':'true','mos_bayes_receipt_sha256':receipt['content_sha256'],
        'mos_bayes_update_json':_json(receipt),'hard_excluded_buckets':','.join(excluded) or 'NONE',
        'event_consumed_once':'full_prefix_content_addressed','settlement_timezone':root.settlement_timezone})
    if proof is not None:lineage['mos_canonical_hard_bound_sha256']=proof['content_sha256']
    if uses_v3_math:lineage['mos_bayes_evidence_mode']=evidence_mode
    if uses_native_temp:
        lineage['mos_bayes_temperature_reference_mode']=TEMPERATURE_REFERENCE_MODE_NATIVE
        lineage['mos_bayes_native_shape_content_sha256']=doc['native_shape_content_sha256']
        lineage['mos_bayes_native_shape_systems']=','.join(shape_systems)
    if is_v6:
        lineage['mos_bayes_rmax_observation_scope']=RMAX_SCOPE_ALL_SETTLING
    if is_v9:
        lineage['mos_bayes_shape_aggregation_mode']=eff_shape_agg_mode
    if is_v10:
        lineage['mos_bayes_sky_forcing_c']=format(sky_fc_c,'g')
        lineage['mos_bayes_allow_sat_lag_hours']=str(int(weight['allow_sat_lag_hours']))
    if seb_res is not None and seb_art is not None:
        lineage['mos_bayes_seb_artifact_sha256']=seb_art['content_sha256']
        lineage['mos_bayes_seb_inference_sha256']=seb_res['content_sha256']
        if isinstance(seb_state, Mapping) and seb_state.get('gfs_upper_air_state'):
            lineage['mos_bayes_gfs_upper_air_state'] = str(seb_state['gfs_upper_air_state'])
            if seb_state.get('gfs_g_deep') is not None:
                lineage['mos_bayes_gfs_g_deep'] = format(number(seb_state['gfs_g_deep']), 'g')
    if soft_guard_doc is not None:
        lineage['mos_bayes_soft_bound_guard']=soft_guard_doc['reason']
        lineage['mos_bayes_suspend_lock_cap']='true' if soft_guard_doc['suspend_lock_cap'] else 'false'
    identity={'schema':RECEIPT_SCHEMA,'stage':'P1','posterior_version':P0_MOS_POSTERIOR_VERSION,
              'predecessor_content_sha256':root.content_sha256,'decision_at_utc':decision_text,'fresh_until_utc':fresh_text,
              'probabilities':probabilities,'lineage':lineage,'bridge_sha256':root.bridge_sha256}
    posterior_sha=content_sha256(identity)
    envelope=ProbabilityEnvelope.from_mapping({'stage':'P1','checkpoint_id':'p1_mos_'+posterior_sha[:32],
          'station_id':root.station_id,'event_date':root.event_date,'settlement_timezone':root.settlement_timezone,
          'decision_at_utc':decision_text,'fresh_until_utc':fresh_text,'bucket_ordinals':dict(root.bucket_ordinals),
          'probabilities':probabilities,'posterior_version':P0_MOS_POSTERIOR_VERSION,'posterior_sha256':posterior_sha,
          'bridge_sha256':root.bridge_sha256,'lineage':lineage})
    _clone(envelope.to_dict())
    _memory()
    return envelope


EXECUTION_RECEIPT_FIELDS=frozenset({'schema','probability_method','root_checkpoint_id',
    'station_id','event_date','settlement_timezone','posterior_version','decision_at_utc','fresh_until_utc',
    'root_content_sha256','root_committed_at_utc','prefix_content_sha256','artifact_content_sha256',
    'artifact_available_at_utc','likelihood_artifact','source_audit_content_sha256','frozen_base_raw_sha256',
    'frozen_base_content_sha256','evidence_hour','evidence_phase','evidence_age_seconds',
    'same_hour_research_score_applicable','prefix_as_of_utc','prefix_computed_at_utc','evidence_valid_until_utc',
    'mos_variant','delta_kind','station_intercept_included','forecast_tmax_c','delta_total_c','hard_bound_proof',
    'geometry','math_receipt','activation','authority_basis','formal_oos_rows'})
EXECUTION_RECEIPT_FIELDS_V4=EXECUTION_RECEIPT_FIELDS|{'temperature_reference_mode','native_shape_content_sha256','native_shape_systems_used'}
EXECUTION_RECEIPT_FIELDS_V6=EXECUTION_RECEIPT_FIELDS_V4|{'rmax_observation_scope'}
EXECUTION_RECEIPT_FIELDS_V9=EXECUTION_RECEIPT_FIELDS_V6|{'shape_aggregation_mode'}
EXECUTION_RECEIPT_FIELDS_V10=EXECUTION_RECEIPT_FIELDS_V9|{'sky_forcing_c','allow_sat_lag_hours'}
EXECUTION_RECEIPT_FIELDS_V11=(EXECUTION_RECEIPT_FIELDS_V10-{'likelihood_artifact'})|{'likelihood_artifact_slice'}
MATH_FIELDS=frozenset({'schema','probabilities','masked_prior','mu_c','delta_c','reference_forecast_c',
    'likelihood_parameters','geometry_version','geometry_content_sha256','excluded_indices','probability_floor',
    'floor_applied','update_applied','evidence_semantics','serving_authority_granted','formal_oos_authority_granted',
    'content_sha256'})
MATH_FIELDS_V3=frozenset({'schema','probabilities','masked_prior','mu_c','delta_c','reference_forecast_c',
    'effective_noise_sd_c','station_resid_sd_c','hard_bound_c','cooling_from_peak_c','hours_since_peak',
    'headroom_c','rem_mos_c','likelihood_parameters','hurdle_parameters','hurdle_applied',
    'geometry_version','geometry_content_sha256','excluded_indices','probability_floor',
    'floor_applied','update_applied','evidence_semantics','serving_authority_granted','formal_oos_authority_granted',
    'content_sha256'})
MATH_FIELDS_V4=MATH_FIELDS_V3|{'shape_spread_c'}
MATH_FIELDS_V5=MATH_FIELDS_V4|{'sky_forcing_c'}
MATH_FIELDS_SEB=frozenset({'schema','probabilities','masked_prior','mu_c','delta_c','reference_forecast_c',
    'effective_noise_sd_c','hard_bound_c','cooling_from_peak_c','hours_since_peak','sky_forcing_c',
    'wind_forcing_c','mu_fut_c','sigma_fut_c','nu','w_seb','p_peak_locked','tau','solar_phase',
    'geometry_version','geometry_content_sha256','excluded_indices','probability_floor',
    'evidence_semantics','serving_authority_granted','formal_oos_authority_granted',
    'seb_inference_sha256','seb_artifact_content_sha256','content_sha256'})
MATH_FIELDS_SEB_V2=MATH_FIELDS_SEB|{'mu_fut_eff_c','sigma_fut_eff_c'}
MATH_FIELDS_SEB_V3=MATH_FIELDS_SEB_V2|{'mixture_pi_break','mixture_dmu_break_c'}
MATH_FIELDS_SEB_V4=MATH_FIELDS_SEB_V3|{'mixture_pi_adv','mixture_dmu_adv_c'}
MATH_FIELDS_SEB_V5=MATH_FIELDS_SEB_V4|{'boxcar_mode'}
MATH_FIELDS_SEB_V6=MATH_FIELDS_SEB_V5|{'suspend_lock_cap'}


def _probability_vector(value,count):
    if not isinstance(value,list) or len(value)!=count:raise ContractError('mos_execution_probability_axis_invalid')
    result=[number(v) for v in value]
    if any(v<0 or v>1 for v in result) or abs(math.fsum(result)-1.)>1e-12:
        raise ContractError('mos_execution_probability_vector_invalid')
    return result


def _same_vector(a,b):
    return len(a)==len(b) and all(abs(x-y)<=1e-12 for x,y in zip(a,b))


def assert_mos_execution_evidence(lineage,*,envelope=None,p0_root=None):
    """Verify the MOS execution receipt without network or database access.

    A lineage-only call verifies its typed authority, complete identities,
    canonical hard-fact mask and integral arithmetic. A caller owning the
    actual envelope/P0 should pass both: this additionally compares the
    served probabilities and masked prior to those actual vectors. Freshness
    at the consumer's current clock and latest-root selection remain the
    shared database authority's responsibility.
    """
    try:
        _assert_execution(lineage,envelope=envelope,p0_root=p0_root)
    except ContractError:raise
    except (KeyError,TypeError,ValueError,AttributeError,IndexError,OverflowError) as exc:
        raise ContractError('mos_execution_evidence_malformed') from exc


def _assert_execution(lineage,*,envelope,p0_root):
    _memory();line=_clone(lineage)
    if not isinstance(line,dict) or any(not isinstance(v,str) or not v for v in line.values()):
        raise ContractError('mos_execution_lineage_invalid')
    raw=line['mos_bayes_update_json']
    if len(raw.encode())>1024**2:raise ContractError('mos_execution_receipt_size_cap')
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ContractError('mos_execution_duplicate_json_key')
            result[key]=value
        return result
    receipt=_clone(json.loads(raw,object_pairs_hook=unique,
        parse_constant=lambda _:(_ for _ in ()).throw(ContractError('mos_execution_nonfinite_json'))))
    is_v11_slice = isinstance(receipt.get('likelihood_artifact_slice'), Mapping) and receipt['likelihood_artifact_slice'].get('schema') == SLICE_SCHEMA_V11
    art_schema = (
        ARTIFACT_SCHEMA_V11 if is_v11_slice
        else (receipt.get('likelihood_artifact',{}).get('schema') if isinstance(receipt.get('likelihood_artifact'),Mapping) else None)
    )
    is_seb = 'seb_bayes_p1' in receipt
    receipt_fields = (
        EXECUTION_RECEIPT_FIELDS_V11 if art_schema == ARTIFACT_SCHEMA_V11
        else EXECUTION_RECEIPT_FIELDS_V10 if art_schema == ARTIFACT_SCHEMA_V10
        else EXECUTION_RECEIPT_FIELDS_V9 if art_schema == ARTIFACT_SCHEMA_V9
        else EXECUTION_RECEIPT_FIELDS_V6 if art_schema in {ARTIFACT_SCHEMA_V6,ARTIFACT_SCHEMA_V8}
        else EXECUTION_RECEIPT_FIELDS_V4 if art_schema in {ARTIFACT_SCHEMA_V4,ARTIFACT_SCHEMA_V5,ARTIFACT_SCHEMA_V7}
        else EXECUTION_RECEIPT_FIELDS
    )
    if is_seb:
        receipt_fields = receipt_fields | {'seb_bayes_p1', 'seb_artifact_content_sha256'}
    if 'soft_bound_guard' in receipt:
        receipt_fields = receipt_fields | {'soft_bound_guard'}
    _strict(receipt,receipt_fields|{'content_sha256'},'mos_execution_receipt_fields_invalid')
    verify(receipt,RECEIPT_SCHEMA)
    fixed={'probability_method':'P0_MOS_BAYES','materialization_schema':RECEIPT_SCHEMA,
        'prediction_root_stage':'P0','mos_bayes_activation_mode':'explicit_user_override','mos_bayes_override_charter':'285',
        'mos_bayes_formal_oos_rows':'0','mos_bayes_delta_kind':'mos_total','mos_bayes_station_intercept_included':'true',
        'event_consumed_once':'full_prefix_content_addressed'}
    if any(line[k]!=v for k,v in fixed.items()):raise ContractError('mos_execution_mode_lineage_mismatch')
    bindings={'mos_bayes_receipt_sha256':'content_sha256','predecessor_checkpoint_id':'root_checkpoint_id',
        'prediction_root_checkpoint_id':'root_checkpoint_id','p0_root_checkpoint_id':'root_checkpoint_id',
        'predecessor_content_sha256':'root_content_sha256','prediction_root_content_sha256':'root_content_sha256',
        'p0_root_content_sha256':'root_content_sha256','mos_bayes_prefix_content_sha256':'prefix_content_sha256',
        'mos_bayes_artifact_content_sha256':'artifact_content_sha256',
        'mos_bayes_source_audit_content_sha256':'source_audit_content_sha256',
        'mos_bayes_frozen_base_raw_sha256':'frozen_base_raw_sha256',
        'mos_bayes_frozen_base_content_sha256':'frozen_base_content_sha256',
        'mos_evidence_valid_until_utc':'evidence_valid_until_utc','settlement_timezone':'settlement_timezone'}
    if any(line[k]!=receipt[v] for k,v in bindings.items()):raise ContractError('mos_execution_receipt_lineage_mismatch')
    if (receipt['probability_method']!='P0_MOS_BAYES' or receipt['posterior_version']!=P0_MOS_POSTERIOR_VERSION
            or receipt['mos_variant']!=MODE or receipt['delta_kind']!='mos_total'
            or receipt['station_intercept_included'] is not True
            or receipt['same_hour_research_score_applicable'] is not False
            or receipt['authority_basis']!='EXPLICIT_USER_OVERRIDE_NOT_FORMAL_OOS'
            or type(receipt['formal_oos_rows']) is not int or receipt['formal_oos_rows']!=0):
        raise ContractError('mos_execution_receipt_definition_invalid')
    for key in ('root_content_sha256','prefix_content_sha256','artifact_content_sha256','source_audit_content_sha256',
                'frozen_base_raw_sha256','frozen_base_content_sha256'):sha(receipt[key])
    if is_v11_slice:
        sl_doc = _clone(receipt['likelihood_artifact_slice'])
        _strict(sl_doc, SLICE_FIELDS_V11, 'mos_execution_slice_fields_invalid')
        verify(sl_doc, SLICE_SCHEMA_V11)
        for k in ('artifact_content_sha256', 'source_audit_content_sha256',
                  'frozen_base_raw_sha256', 'frozen_base_content_sha256',
                  'metar_only_base_raw_sha256', 'metar_only_base_content_sha256'):
            sha(sl_doc[k])
        if (sl_doc['geometry_version'] != GEOMETRY_VERSION or number(sl_doc['probability_floor']) != PROBABILITY_FLOOR
                or sl_doc['delta_kind'] != 'mos_total' or sl_doc['mos_variant'] != MODE
                or sl_doc['temperature_unit'] != 'degC'
                or sl_doc['temperature_reference_mode'] != TEMPERATURE_REFERENCE_MODE_NATIVE
                or sl_doc['rmax_observation_scope'] != RMAX_SCOPE_ALL_SETTLING
                or sl_doc['shape_aggregation_mode'] != SHAPE_AGGREGATION_SKILL_AGE
                or not 0.0 <= number(sl_doc['yday_err_scale']) <= 1.0
                or isinstance(sl_doc['allow_sat_lag_hours'], bool)
                or not isinstance(sl_doc['allow_sat_lag_hours'], int)
                or not 0 <= sl_doc['allow_sat_lag_hours'] <= 2
                or sl_doc['parameter_source'] not in {'STATION_DEDICATED', 'FLEET_FALLBACK'}
                or sl_doc['station_id'] != receipt['station_id']
                or sl_doc['evidence_hour'] != receipt['evidence_hour']):
            raise ContractError('mos_execution_slice_definition_invalid')
        auth_sl = sl_doc['activation']
        _strict(auth_sl, ACTIVATION_FIELDS, 'mos_materializer_activation_fields_invalid')
        if (auth_sl['mode'] != 'explicit_user_override' or type(auth_sl['charter']) is not int or auth_sl['charter'] != 285
                or type(auth_sl['formal_oos_rows']) is not int or auth_sl['formal_oos_rows'] != 0
                or auth_sl['authorization_text'] != AUTHORIZATION_TEXT
                or not instant(auth_sl['authorized_at_utc']) <= instant(sl_doc['available_at_utc']) <= instant(receipt['decision_at_utc'])):
            raise ContractError('mos_materializer_explicit_override_required')
        sel_p = sl_doc['selected_parameters']
        _strict(sel_p, ('likelihood', 'hurdle'), 'mos_materializer_v3_entry_fields_invalid')
        StudentTIncrementLikelihood.from_mapping(sel_p['likelihood'])
        HurdleBoundaryParameters.from_mapping(sel_p['hurdle'])
        artifact = sl_doc
        is_v11 = True
        is_v10 = True
        is_v9 = True
        is_v6 = True
        uses_native_temp = True
        uses_v3_math = True
        if (sl_doc['artifact_content_sha256'] != receipt['artifact_content_sha256'] or sl_doc['activation'] != receipt['activation']
                or sl_doc['available_at_utc'] != receipt['artifact_available_at_utc']
                or sl_doc['source_audit_content_sha256'] != receipt['source_audit_content_sha256']):
            raise ContractError('mos_execution_artifact_binding_mismatch')
    else:
        artifact=validate_likelihood_artifact(receipt['likelihood_artifact'],decision_at_utc=receipt['decision_at_utc'])
        is_v11 = False
        is_v10 = artifact['schema'] == ARTIFACT_SCHEMA_V10
        is_v9 = artifact['schema'] in {ARTIFACT_SCHEMA_V9, ARTIFACT_SCHEMA_V10}
        is_v6 = artifact['schema'] in {ARTIFACT_SCHEMA_V6, ARTIFACT_SCHEMA_V8, ARTIFACT_SCHEMA_V9, ARTIFACT_SCHEMA_V10}
        uses_native_temp = artifact['schema'] in {ARTIFACT_SCHEMA_V4, ARTIFACT_SCHEMA_V5, ARTIFACT_SCHEMA_V6, ARTIFACT_SCHEMA_V7, ARTIFACT_SCHEMA_V8, ARTIFACT_SCHEMA_V9, ARTIFACT_SCHEMA_V10}
        uses_v3_math = artifact['schema'] in {ARTIFACT_SCHEMA_V3, ARTIFACT_SCHEMA_V4, ARTIFACT_SCHEMA_V5, ARTIFACT_SCHEMA_V6, ARTIFACT_SCHEMA_V7, ARTIFACT_SCHEMA_V8, ARTIFACT_SCHEMA_V9, ARTIFACT_SCHEMA_V10}
        if (artifact['content_sha256']!=receipt['artifact_content_sha256'] or artifact['activation']!=receipt['activation']
                or artifact['available_at_utc']!=receipt['artifact_available_at_utc']
                or artifact['source_audit_content_sha256']!=receipt['source_audit_content_sha256']):
            raise ContractError('mos_execution_artifact_binding_mismatch')
    evidence_mode = 'FULL_SAT_MOS'
    if (artifact['frozen_base_raw_sha256']==receipt['frozen_base_raw_sha256']
            and artifact['frozen_base_content_sha256']==receipt['frozen_base_content_sha256']):
        evidence_mode = 'FULL_SAT_MOS'
    elif (uses_v3_math
            and artifact['metar_only_base_raw_sha256']==receipt['frozen_base_raw_sha256']
            and artifact['metar_only_base_content_sha256']==receipt['frozen_base_content_sha256']):
        evidence_mode = 'METAR_ONLY_NO_SAT'
    else:
        raise ContractError('mos_execution_artifact_binding_mismatch')
    if uses_v3_math and line.get('mos_bayes_evidence_mode') != evidence_mode:
        raise ContractError('mos_execution_evidence_mode_mismatch')
    if uses_native_temp:
        shape_systems = receipt.get('native_shape_systems_used')
        if (receipt.get('temperature_reference_mode') != TEMPERATURE_REFERENCE_MODE_NATIVE
                or not isinstance(shape_systems, list) or not shape_systems
                or any(not isinstance(s, str) or not s for s in shape_systems)):
            raise ContractError('mos_execution_native_shape_binding_invalid')
        sha(receipt.get('native_shape_content_sha256'))
        if (line.get('mos_bayes_temperature_reference_mode') != TEMPERATURE_REFERENCE_MODE_NATIVE
                or line.get('mos_bayes_native_shape_content_sha256') != receipt['native_shape_content_sha256']
                or line.get('mos_bayes_native_shape_systems') != ','.join(shape_systems)):
            raise ContractError('mos_execution_native_shape_lineage_mismatch')
    elif line.get('mos_bayes_temperature_reference_mode') == TEMPERATURE_REFERENCE_MODE_NATIVE:
        raise ContractError('mos_execution_temperature_reference_mode_mismatch')
    if is_v6:
        if (receipt.get('rmax_observation_scope') != RMAX_SCOPE_ALL_SETTLING
                or line.get('mos_bayes_rmax_observation_scope') != RMAX_SCOPE_ALL_SETTLING):
            raise ContractError('mos_execution_rmax_scope_mismatch')
    elif line.get('mos_bayes_rmax_observation_scope') == RMAX_SCOPE_ALL_SETTLING:
        raise ContractError('mos_execution_rmax_scope_mismatch')
    if is_v9:
        if (receipt.get('shape_aggregation_mode') not in SHAPE_AGGREGATION_SKILL_MODES
                or line.get('mos_bayes_shape_aggregation_mode') != receipt.get('shape_aggregation_mode')):
            raise ContractError('mos_execution_shape_aggregation_mismatch')
    elif line.get('mos_bayes_shape_aggregation_mode') in SHAPE_AGGREGATION_SKILL_MODES:
        raise ContractError('mos_execution_shape_aggregation_mismatch')
    if is_v10:
        if (receipt.get('allow_sat_lag_hours') != artifact['allow_sat_lag_hours']
                or line.get('mos_bayes_allow_sat_lag_hours') != str(int(artifact['allow_sat_lag_hours']))
                or line.get('mos_bayes_sky_forcing_c') != format(number(receipt['sky_forcing_c']), 'g')):
            raise ContractError('mos_execution_v10_lineage_mismatch')
    zone=ZoneInfo(receipt['settlement_timezone']);hour=receipt['evidence_hour'];selected=phase(hour)
    begin=datetime.combine(datetime.fromisoformat(receipt['event_date']).date(),datetime.min.time(),zone)+timedelta(hours=hour)
    begin=begin.astimezone(timezone.utc)
    cut,computed,decision=map(instant,(receipt['prefix_as_of_utc'],receipt['prefix_computed_at_utc'],receipt['decision_at_utc']))
    fresh=instant(receipt['fresh_until_utc']);age=(cut-begin).total_seconds()
    if (not instant(receipt['root_committed_at_utc'])<=cut<=computed<=decision<fresh
            or not 0<=age<=MAX_EVIDENCE_AGE_SECONDS or number(receipt['evidence_age_seconds'])!=age
            or receipt['evidence_phase']!=selected or instant(receipt['evidence_valid_until_utc'])!=begin+timedelta(hours=3)
            or cut.astimezone(zone).date().isoformat()!=receipt['event_date']
            or fresh>min(cut+timedelta(seconds=1800),begin+timedelta(hours=3))):
        raise ContractError('mos_execution_receipt_clock_invalid')
    assert_mintable_freshness_window(receipt['decision_at_utc'],receipt['fresh_until_utc'],name='mos_execution')
    geometry=receipt['geometry'];ordered=geometry['ordered_buckets'];intervals=geometry['bucket_intervals_c']
    if geometry!=finite_geometry(ordered,intervals):raise ContractError('mos_execution_geometry_invalid')
    if json.loads(line['bucket_intervals_c_json'])!=intervals:raise ContractError('mos_execution_root_geometry_mismatch')
    proof=receipt['hard_bound_proof']
    _strict(proof,HARD_BOUND_FIELDS,'mos_execution_canonical_bound_required');verify(proof,HARD_BOUND_SCHEMA)
    if ((proof['station_id'],proof['event_date'],proof['settlement_timezone'])!=(receipt['station_id'],receipt['event_date'],receipt['settlement_timezone'])
            or proof['p0_root_content_sha256']!=receipt['root_content_sha256']
            or line['mos_canonical_hard_bound_sha256']!=proof['content_sha256']
            or instant(proof['as_of_utc'])>decision):raise ContractError('mos_execution_canonical_bound_binding_mismatch')
    for key in ('canonical_bounds_content_sha256','canonical_observation_content_sha256'):sha(proof[key])
    excluded=list(hard_bound_excluded_buckets(ordered,{k:intervals[k][1] for k in ordered},number(proof['hard_bound_c'])))
    if (proof['excluded_buckets']!=excluded or line['hard_excluded_buckets']!=(','.join(excluded) or 'NONE')
            or line['canonical_observation_sha256']!=proof['canonical_observation_content_sha256']):
        raise ContractError('mos_execution_canonical_mask_mismatch')
    for field in ('canonical_observation_event_id','hard_bound_id','source_lane','report_type'):
        if not isinstance(line.get(field),str) or not line[field]:raise ContractError('mos_execution_canonical_observation_required')
    if instant(line['canonical_observation_committed_at'])>instant(proof['as_of_utc']):
        raise ContractError('mos_execution_observation_clock_invalid')
    if 'soft_bound_guard' in receipt:
        sg_rec = receipt['soft_bound_guard']
        if (not isinstance(sg_rec, Mapping) or sg_rec.get('active') is not True
                or not (0.0 < number(sg_rec['soft_floor_eps']) < 1.0)
                or not (number(sg_rec['soft_floor_alt_c']) < number(sg_rec['primary_bound_c']))
                or abs(number(proof['hard_bound_c']) - number(sg_rec['soft_floor_alt_c'])) > 1e-6
                or line.get('mos_bayes_soft_bound_guard') != str(sg_rec.get('reason') or '')
                or line.get('mos_bayes_suspend_lock_cap') != ('true' if sg_rec.get('suspend_lock_cap') else 'false')):
            raise ContractError('mos_execution_soft_bound_guard_mismatch')
    math_receipt=receipt['math_receipt']
    if is_seb:
        seb_math_fields = (
            MATH_FIELDS_SEB_V6 if ('suspend_lock_cap' in math_receipt and 'boxcar_mode' in math_receipt)
            else (MATH_FIELDS_SEB_V4 | {'suspend_lock_cap'}) if ('suspend_lock_cap' in math_receipt and 'mixture_pi_adv' in math_receipt)
            else (MATH_FIELDS_SEB | {'suspend_lock_cap'}) if 'suspend_lock_cap' in math_receipt
            else MATH_FIELDS_SEB_V5 if 'boxcar_mode' in math_receipt
            else MATH_FIELDS_SEB_V4 if 'mixture_pi_adv' in math_receipt
            else MATH_FIELDS_SEB_V3 if 'mixture_pi_break' in math_receipt
            else MATH_FIELDS_SEB_V2 if 'mu_fut_eff_c' in math_receipt
            else MATH_FIELDS_SEB
        )
        _strict(math_receipt,seb_math_fields,'mos_execution_math_fields_invalid');verify(math_receipt,MATH_SCHEMA_SEB)
        seb_doc = receipt['seb_bayes_p1']
        verify(seb_doc, _seb_p1.INFERENCE_SCHEMA)
        sha(receipt['seb_artifact_content_sha256'])
        if (seb_doc['artifact_content_sha256'] != receipt['seb_artifact_content_sha256']
                or math_receipt['seb_artifact_content_sha256'] != receipt['seb_artifact_content_sha256']
                or math_receipt['seb_inference_sha256'] != seb_doc['content_sha256']
                or line.get('mos_bayes_seb_artifact_sha256') != receipt['seb_artifact_content_sha256']
                or line.get('mos_bayes_seb_inference_sha256') != seb_doc['content_sha256']
                or seb_doc['station_id'] != receipt['station_id']
                or seb_doc['event_date'] != receipt['event_date']
                or number(seb_doc['delta_total_c']) != number(receipt['delta_total_c'])
                or number(seb_doc['rad_forcing_c']) != number(math_receipt['sky_forcing_c'])
                or ('sky_forcing_c' in receipt and number(seb_doc['rad_forcing_c']) != number(receipt['sky_forcing_c']))):
            raise ContractError('mos_execution_seb_binding_mismatch')
        count=len(ordered);prior=_probability_vector(math_receipt['masked_prior'],count)
        posterior=_probability_vector(math_receipt['probabilities'],count)
        seb_post=_probability_vector(seb_doc['probabilities_vec'],count)
        if not _same_vector(posterior, seb_post):
            raise ContractError('mos_execution_seb_probability_mismatch')
        if (math_receipt['geometry_version']!=GEOMETRY_VERSION or math_receipt['geometry_content_sha256']!=geometry['content_sha256']
                or math_receipt['excluded_indices']!=[ordered.index(k) for k in excluded]
                or seb_doc['excluded_indices']!=[ordered.index(k) for k in excluded]
                or number(math_receipt['delta_c'])!=number(receipt['delta_total_c'])
                or number(math_receipt['reference_forecast_c'])!=number(receipt['forecast_tmax_c'])
                or number(math_receipt['probability_floor'])!=PROBABILITY_FLOOR
                or math_receipt['evidence_semantics']!='FULL_PREFIX_RECOMPUTE_FROM_P0'
                or math_receipt['serving_authority_granted'] is not False or math_receipt['formal_oos_authority_granted'] is not False
                or math_receipt['hard_bound_c'] is None
                or abs(number(math_receipt['hard_bound_c'])-number(proof['hard_bound_c']))>1e-9):
            raise ContractError('mos_execution_math_definition_invalid')
        if any(prior[i]!=0 or posterior[i]!=0 for i in math_receipt['excluded_indices']):
            raise ContractError('mos_execution_hard_zero_revived')
        if p0_root is not None:
            reference=_root_reference(p0_root,receipt['root_committed_at_utc'])
            if ((p0_root.station_id,p0_root.event_date,p0_root.settlement_timezone)!=(receipt['station_id'],receipt['event_date'],receipt['settlement_timezone'])
                    or p0_root.checkpoint_id!=receipt['root_checkpoint_id'] or p0_root.content_sha256!=receipt['root_content_sha256']
                    or reference['bucket_intervals_c']!=intervals or reference['ordered_buckets']!=ordered
                    or not p0_root.is_servable(receipt['decision_at_utc']) or fresh>instant(p0_root.fresh_until_utc)):
                raise ContractError('mos_execution_actual_p0_root_mismatch')
            if uses_native_temp:
                fc_mu = number(receipt['forecast_tmax_c'])
                if (abs(fc_mu - p0_unmasked_mean_c(reference)) > 1e-6
                        and abs(fc_mu - p0_discrete_mean_c(reference)) > 1e-6):
                    raise ContractError('mos_execution_p0_centre_mismatch')
    else:
        if uses_v3_math:
            if is_v10:
                _strict(math_receipt,MATH_FIELDS_V5,'mos_execution_math_fields_invalid');verify(math_receipt,MATH_SCHEMA_V5)
            elif is_v9:
                _strict(math_receipt,MATH_FIELDS_V4,'mos_execution_math_fields_invalid');verify(math_receipt,MATH_SCHEMA_V4)
            else:
                _strict(math_receipt,MATH_FIELDS_V3,'mos_execution_math_fields_invalid');verify(math_receipt,MATH_SCHEMA_V3)
        else:
            _strict(math_receipt,MATH_FIELDS,'mos_execution_math_fields_invalid');verify(math_receipt,MATH_SCHEMA)
        count=len(ordered);prior=_probability_vector(math_receipt['masked_prior'],count)
        posterior=_probability_vector(math_receipt['probabilities'],count)
        if is_v11:
            if artifact['evidence_mode'] != evidence_mode:
                raise ContractError('mos_execution_evidence_mode_mismatch')
            expected_params = artifact['selected_parameters']
        else:
            expected_params = select_likelihood_parameters(artifact,hour,evidence_mode=evidence_mode,station_id=receipt['station_id'])
        if (math_receipt['geometry_version']!=GEOMETRY_VERSION or math_receipt['geometry_content_sha256']!=geometry['content_sha256']
                or math_receipt['excluded_indices']!=[ordered.index(k) for k in excluded]
                or number(math_receipt['delta_c'])!=number(receipt['delta_total_c'])
                or number(math_receipt['reference_forecast_c'])!=number(receipt['forecast_tmax_c'])
                or number(math_receipt['probability_floor'])!=PROBABILITY_FLOOR
                or math_receipt['evidence_semantics']!='FULL_PREFIX_RECOMPUTE_FROM_P0'
                or math_receipt['serving_authority_granted'] is not False or math_receipt['formal_oos_authority_granted'] is not False):
            raise ContractError('mos_execution_math_definition_invalid')
        if uses_v3_math:
            if (math_receipt['likelihood_parameters']!=expected_params['likelihood']
                    or math_receipt['hurdle_parameters']!=expected_params['hurdle']
                    or math_receipt['hard_bound_c'] is None
                    or abs(number(math_receipt['hard_bound_c'])-number(proof['hard_bound_c']))>1e-9):
                raise ContractError('mos_execution_math_definition_invalid')
        elif math_receipt['likelihood_parameters']!=expected_params:
            raise ContractError('mos_execution_math_definition_invalid')
        if any(prior[i]!=0 or posterior[i]!=0 for i in math_receipt['excluded_indices']):
            raise ContractError('mos_execution_hard_zero_revived')
        if p0_root is not None:
            reference=_root_reference(p0_root,receipt['root_committed_at_utc'])
            if ((p0_root.station_id,p0_root.event_date,p0_root.settlement_timezone)!=(receipt['station_id'],receipt['event_date'],receipt['settlement_timezone'])
                    or p0_root.checkpoint_id!=receipt['root_checkpoint_id'] or p0_root.content_sha256!=receipt['root_content_sha256']
                    or reference['bucket_intervals_c']!=intervals or reference['ordered_buckets']!=ordered
                    or not p0_root.is_servable(receipt['decision_at_utc']) or fresh>instant(p0_root.fresh_until_utc)):
                raise ContractError('mos_execution_actual_p0_root_mismatch')
            if uses_native_temp:
                fc_mu = number(receipt['forecast_tmax_c'])
                if (abs(fc_mu - p0_unmasked_mean_c(reference)) > 1e-6
                        and abs(fc_mu - p0_discrete_mean_c(reference)) > 1e-6):
                    raise ContractError('mos_execution_p0_centre_mismatch')
            source_prior=[p0_root.probabilities[k] for k in ordered]
        else:source_prior=prior
        if uses_v3_math:
            replay=update_v3(source_prior,geometry,delta_c=number(receipt['delta_total_c']),
                reference_forecast_c=number(receipt['forecast_tmax_c']),
                likelihood=StudentTIncrementLikelihood.from_mapping(math_receipt['likelihood_parameters']),
                hurdle=HurdleBoundaryParameters.from_mapping(math_receipt['hurdle_parameters']),
                station_resid_sd_c=number(math_receipt['station_resid_sd_c']),
                shape_spread_c=number(math_receipt['shape_spread_c']) if is_v9 else 0.0,
                sky_forcing_c=number(math_receipt['sky_forcing_c']) if is_v10 else 0.0,
                hard_bound_c=number(proof['hard_bound_c']),
                cooling_from_peak_c=number(math_receipt['cooling_from_peak_c']),
                hours_since_peak=number(math_receipt['hours_since_peak']),
                excluded=math_receipt['excluded_indices'],floor=PROBABILITY_FLOOR)
            if (not _same_vector(posterior,replay['probabilities']) or not _same_vector(prior,replay['masked_prior'])
                    or abs(number(math_receipt['mu_c'])-replay['mu_c'])>1e-10
                    or abs(number(math_receipt['effective_noise_sd_c'])-replay['effective_noise_sd_c'])>1e-10
                    or math_receipt['hurdle_applied'] is not replay['hurdle_applied']
                    or math_receipt['floor_applied'] is not replay['floor_applied']
                    or math_receipt['update_applied'] is not replay['update_applied']):
                raise ContractError('mos_execution_math_replay_mismatch')
        else:
            replay=update(source_prior,geometry,delta_c=number(receipt['delta_total_c']),reference_forecast_c=number(receipt['forecast_tmax_c']),
                likelihood=IncrementLikelihood.from_mapping(math_receipt['likelihood_parameters']),
                excluded=math_receipt['excluded_indices'],floor=PROBABILITY_FLOOR)
            if (not _same_vector(posterior,replay['probabilities']) or not _same_vector(prior,replay['masked_prior'])
                    or abs(number(math_receipt['mu_c'])-replay['mu_c'])>1e-10
                    or math_receipt['floor_applied'] is not replay['floor_applied']
                    or math_receipt['update_applied'] is not replay['update_applied']):
                raise ContractError('mos_execution_math_replay_mismatch')
    if envelope is not None:
        actual=envelope.to_dict() if isinstance(envelope,ProbabilityEnvelope) else _clone(envelope)
        for key in ('stage','posterior_version','station_id','event_date','settlement_timezone','decision_at_utc','fresh_until_utc'):
            expected='P1' if key=='stage' else receipt[key]
            if actual[key]!=expected:raise ContractError('mos_execution_actual_envelope_scope_mismatch')
        probabilities=actual['probabilities']
        if (not isinstance(probabilities,dict) or set(probabilities)!=set(ordered)
                or not _same_vector([number(probabilities[k]) for k in ordered],posterior)
                or 'lineage' in actual and actual['lineage']!=line):
            raise ContractError('mos_execution_actual_envelope_probability_mismatch')
    _memory()
