"""Real immutable inputs and deterministic source/cache state-machine boundaries."""
from copy import deepcopy
from datetime import datetime,timedelta,timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from bayes_basket_target import mos_production_sources as M
from bayes_basket_target import mos_model_snapshots as models
from bayes_basket_target import physical_source_receipts as weather
from bayes_basket_target import mos_prefix_acceptance as prefix
from bayes_basket_target.mos_satellite_reference_capture import ENDPOINT as SATELLITE_ENDPOINT
from bayes_basket_target.awc_observation_contract import RAW_OBJECT_KIND,AWC_ORIGIN_URL
from bayes_basket_target.contracts import ContractError,ProbabilityEnvelope,content_sha256
from bayes_basket_target.physical_increment_evidence import sealed,freeze_p0_reference,verify

DAY='2026-10-10'
CUT=DAY+'T10:10:00Z'
NOW=DAY+'T11:00:00Z'
PRODUCT='dwd_sis_europe_africa_v4'
POINT={'latitude':30.576,'longitude':103.95,'settlement_timezone':'UTC'}
SCOPE={'station_id':'ZUUU','event_date':DAY,'settlement_timezone':'UTC','station':POINT}


def root_row():
    doc={'stage':'P0','checkpoint_id':'root-1','station_id':'ZUUU','event_date':DAY,'settlement_timezone':'UTC',
         'decision_at_utc':DAY+'T04:00:00Z','fresh_until_utc':DAY+'T23:59:00Z',
         'bucket_ordinals':{'20':0,'21':1,'22':2},'probabilities':{'20':.7,'21':.2,'22':.1},
         'posterior_version':'daily-test','posterior_sha256':'a'*64,'bridge_sha256':'b'*64,
         'lineage':{'bucket_intervals_c_json':json.dumps({'20':[19.5,20.5],'21':[20.5,21.5],'22':[21.5,22.5]})}}
    envelope=ProbabilityEnvelope.from_mapping(doc)
    row={k:v for k,v in envelope.to_dict().items() if k not in {'bucket_ordinals','probabilities','lineage'}}
    row.update({k+'_json':json.dumps(doc[k]) for k in ('bucket_ordinals','probabilities','lineage')})
    return {**row,'state':'COMMITTED','created_at':DAY+'T04:01:00Z','content_sha256':envelope.content_sha256},envelope


def report(hour):
    raw=f'METAR ZUUU 10{hour:02d}00Z 09005MPS 9999 BKN030 22/10 Q1013'
    stamp=f'{DAY}T{hour:02d}:00:00Z';seen=f'{DAY}T{hour:02d}:01:00Z'
    return {'station_id':'ZUUU','event_date':DAY,'settlement_timezone':'UTC','source_lane':'AWC','report_type':'METAR',
        'observation_id':f'obs-{hour}','observed_at_utc':stamp,'first_seen_at_utc':seen,'fetch_started_at_utc':stamp,
        'fetch_completed_at_utc':seen,'parsed_at_utc':seen,'canonical_committed_at_utc':seen,'origin_committed_at_utc':seen,
        'raw_text':raw,'raw_object_sha256':hashlib.sha256(raw.encode()).hexdigest(),'raw_object_kind':RAW_OBJECT_KIND,
        'origin_source_id':'global_noaa_awc_relay','origin_authority':'NOAA/NWS Aviation Weather Center worldwide relay',
        'origin_url':AWC_ORIGIN_URL,'origin_transport':'official_awc_raw_metar_batch_direct','source_poll_payload_sha256':'1'*64,
        'awc_source_receipt_sha256':'2'*64,'origin_record_sha256':'3'*64,'origin_registry_sha256':'4'*64,
        'origin_lineage_ok':True,'correction_kind':'NONE','correction_suspected':0}


@pytest.fixture
def chain(tmp_path,monkeypatch):
    clock=[DAY+'T04:30:00Z']
    monkeypatch.setattr(weather,'now_utc',lambda:clock[0]);monkeypatch.setattr(models,'now_utc',lambda:clock[0])
    monkeypatch.setattr(M,'now_utc',lambda:NOW)
    monkeypatch.setattr(M,'MIN_OUTPUT_FREE',0)  # _guard default is exercised separately.
    ws=weather.PhysicalSourceStore(tmp_path/'weather',min_free_bytes=0)
    ms=models.ModelSnapshotStore(tmp_path/'models',min_free_bytes=0)
    features=['sw','rh','dew','wind','tdev','rain','phys','rmax','lowcloud','sunahead'];coef=[.002,.01,.02,.03,.4,-.2,1.,.1,-.3,.05]
    base=tmp_path/'base.json';night=tmp_path/'night.json'
    base.write_text(json.dumps({'schema':'tmax_composite_shift_v1','version':'base-v1','fitted_at_utc':'2026-10-09T00:00:00Z',
        'window':['2024-01-01','2026-10-08'],'features':features,'phys':{'peak_hour':15,'fleet_c':.4,'c':{'ZUUU':.5}},
        'by_hour':{str(h):{'fleet_coef':coef,'stations':{'ZUUU':{'coef':coef,'icpt_c':.1,'resid_sd_c':1.}},'t_df':5} for h in range(24)}}))
    night.write_text(json.dumps({'schema':'tmax_composite_night_icpt_v1','entries':{}}))
    pair=ms.capture(base,night)['snapshot']['pair_sha256']
    clock[0]=DAY+'T05:00:00Z'
    payload={'timezone':'GMT','utc_offset_seconds':0,'hourly':{'time':[f'{DAY}T{h:02d}:00' for h in range(24)]},'hourly_units':{}}
    for field,(name,unit) in prefix.FORECAST_FIELDS.items():
        payload['hourly'][name]=[{'temp_c':20.,'dew_c':11.,'rh_pct':60.,'wind_mps':4.,'sw':200.}[field]]*24
        payload['hourly_units'][name]=unit
    raw=tmp_path/'forecast.json';raw.write_text(json.dumps(payload))
    forecast=ws.commit(raw,source_id=M.FORECAST_SOURCE,remote_object_id='https://example.invalid/forecast',
        request_started_at_utc=clock[0],response_completed_at_utc=clock[0],decoded_at_utc=clock[0],
        quantity={'time_kind':'hourly_series','sample_time_kind':'interval_mean','step_seconds':3600,
            'valid_start_utc':DAY+'T00:00:00Z','valid_end_utc':DAY+'T23:00:00Z','forecast_vintage':'previous_day1',
            'target_local_date':DAY,'settlement_timezone':'UTC'},stations={'ZUUU':POINT},decoded_values={'ZUUU':{}},
        decoder_version='raw_only',source_role='mos_hourly_forecast_reference',lineage_class='aggregator_republisher')
    clock[0]=DAY+'T10:05:00Z';satraw=tmp_path/'sat.json';satraw.write_bytes(b'same whole satellite response')
    records=[]
    for h in range(6,11):
        records.append(ws.commit(satraw,source_id=M.SOURCE_IDS[PRODUCT],remote_object_id='https://example.invalid/satellite',
            request_started_at_utc=clock[0],response_completed_at_utc=clock[0],decoded_at_utc=clock[0],
            quantity={'time_kind':'interval_mean','valid_start_utc':f'{DAY}T{h-1:02d}:00:00Z','valid_end_utc':f'{DAY}T{h:02d}:00:00Z',
                'variables':{'swr':prefix.SW_SPEC},'product':PRODUCT,'request_endpoint':SATELLITE_ENDPOINT,
                'request_query':{'models':PRODUCT,'timezone':'UTC','hourly':'shortwave_radiation'},'target_local_date':DAY,'settlement_timezone':'UTC'},
            stations={'ZUUU':POINT},decoded_values={'ZUUU':{'swr':250.+h}},decoder_version=M.SATELLITE_DECODER,
            source_role='physical_observation_reference',lineage_class='aggregator_republisher'))
    manifest=sealed({'schema':'mos_satellite_reference_capture_v1','state':'CAPTURED_CANDIDATE','station_id':'ZUUU','event_date':DAY,
        'product':PRODUCT,'raw_sha256':hashlib.sha256(satraw.read_bytes()).hexdigest(),'interval_count':len(records),
        'fact_keys':[r['fact']['fact_key_sha256'] for r in records],'fact_content_sha256s':[r['fact']['content_sha256'] for r in records],
        'observed_durable_at_utc':[r['commit']['observed_durable_at_utc'] for r in records],'collection_class':M.COLLECTION_CLASS,
        'formal_oos_eligible':False,'serving_eligible':False})
    awc={'schema':'bayes_basket_target_pr12_awc_ingress_evidence_v4','as_of_utc':NOW,'source_read_only':True,'source_query_only':True,
        'station_timezones':{'ZUUU':'UTC'},'rows':[report(h) for h in range(11)],'station_day_halts':[],'station_day_reviews':[],'extraction_gaps':[]}
    awc={**awc,'receipt_sha256':content_sha256(awc)}
    row,envelope=root_row()
    request={'schema':M.REQUEST_SCHEMA,'as_of_utc':CUT,'model_pair_key':pair,'satellite_product':PRODUCT,
        'target_db':str(tmp_path/'not-opened.db'),'archive_db':str(tmp_path/'not-opened-archive.db'),'allow_network':True,
        'p0_row':row,'awc_evidence':awc}
    cache=tmp_path/'cache';cache.mkdir()
    calls=[]
    def satellite(**kwargs):calls.append(kwargs);return deepcopy(manifest)
    return SimpleNamespace(request=request,ws=ws,ms=ms,cache=cache,forecast=forecast,manifest=manifest,satellite=satellite,calls=calls,clock=clock,
        envelope=envelope,row=row,tmp_path=tmp_path)


def run(c,**kwargs):
    return M.capture_production_scope(c.request,weather_store=c.ws,model_store=c.ms,cache_root=c.cache,
        satellite_capture=c.satellite,**kwargs)


def test_real_root_and_sources_produce_base_only_complete_prefix(chain):
    result=run(chain)
    assert result['state']=='READY_CANDIDATE',result
    assert result['prefix']['schema']=='mos_complete_prefix_acceptance_v3'
    assert result['prefix']['hour']==10
    assert result['prefix']['effective_model']['mode']=='FROZEN_BASE_ONLY'
    assert result['reference']==freeze_p0_reference(chain.row)
    assert result['forecast_reused'] is True and len(chain.calls)==1
    assert result['writes_ssot'] is result['serving_eligible'] is result['formal_oos_eligible'] is False
    verify(result,M.SCHEMA)


def test_envelope_input_matches_committed_row_exactly(chain):
    reference,row=M.reference_from_envelope(chain.envelope.to_dict(),committed_at_utc=chain.row['created_at'],
        expected_content_sha256=chain.envelope.content_sha256)
    assert reference==freeze_p0_reference(chain.row)
    chain.request.pop('p0_row');chain.request.update(p0_envelope=chain.envelope.to_dict(),p0_committed_at_utc=chain.row['created_at'])
    assert run(chain)['state']=='READY_CANDIDATE'
    assert row['content_sha256']==chain.row['content_sha256']


def test_latest_complete_prefix_search_is_bounded_and_keeps_real_cutoff(chain):
    seen=[]
    def evaluator(**kwargs):
        seen.append(kwargs)
        return {'state':'READY_CANDIDATE' if kwargs['hour']==8 else 'WAITING_EVIDENCE','hour':kwargs['hour']}
    result=run(chain,prefix_evaluator=evaluator)
    assert [x['hour'] for x in seen]==[10,9,8]
    assert all(x['as_of_utc']==CUT and x['computed_at_utc']==NOW for x in seen)
    assert result['prefix_request']['m18_yday_evidence'] is None
    assert result['prefix_request']['base_model_reference']['mode']=='FROZEN_BASE_ONLY'


def test_no_complete_prefix_never_searches_before_three_hour_window(chain):
    seen=[]
    def evaluator(**kwargs):seen.append(kwargs['hour']);return {'state':'WAITING_EVIDENCE','reasons':['gap']}
    result=run(chain,prefix_evaluator=evaluator)
    assert seen==[10,9,8,7]
    assert result['state']=='WAITING_EVIDENCE' and 'prefix' not in result


@pytest.mark.parametrize('mutation,reason',[
    ('two_roots','AMBIGUOUS'),('future_root','NOT_AVAILABLE'),('expired_root','EXPIRED'),('altered_root','HASH'),
    ('mismatched_reference','REFERENCE_MISMATCH'),('no_root','ROOT_REQUIRED'),('future_cutoff','CUTOFF_IN_FUTURE'),
    ('allow_network_string','ALLOW_NETWORK'),('bad_pair','sha256'),('unknown_field','FIELDS_INVALID')])
def test_bad_request_or_root_stops_before_any_capture(chain,mutation,reason):
    req=chain.request
    if mutation=='two_roots':req['p0_envelope']=chain.envelope.to_dict()
    if mutation=='future_root':req['p0_row']['created_at']=DAY+'T12:00:00Z'
    if mutation=='expired_root':req['as_of_utc']=DAY+'T23:59:00Z';M_NOW=DAY+'T23:59:00Z'
    if mutation=='altered_root':req['p0_row']['posterior_version']='changed'
    if mutation=='mismatched_reference':
        ref=freeze_p0_reference(chain.row);ref['p0_checkpoint_id']='different';ref.pop('content_sha256');req['p0_reference']=sealed(ref)
    if mutation=='no_root':req.pop('p0_row')
    if mutation=='future_cutoff':req['as_of_utc']='2099-01-01T12:00:00Z'
    if mutation=='allow_network_string':req['allow_network']='true'
    if mutation=='bad_pair':req['model_pair_key']='bad'
    if mutation=='unknown_field':req['guess']='not permitted'
    if mutation=='expired_root':
        original=M.now_utc;M.now_utc=lambda:M_NOW
        try:result=run(chain)
        finally:M.now_utc=original
    else:result=run(chain)
    assert result['state']=='WAITING_EVIDENCE' and reason.lower() in result['reasons'][0].lower(),result
    assert not chain.calls


def test_envelope_expected_hash_rejects_tamper(chain):
    with pytest.raises(ContractError,match='CONTENT_HASH'):
        M.reference_from_envelope(chain.envelope.to_dict(),committed_at_utc=chain.row['created_at'],expected_content_sha256='f'*64)


def test_cached_sources_survive_restart_and_network_off(chain):
    first=run(chain);assert first['state']=='READY_CANDIDATE'
    before={p.name:p.read_bytes() for p in chain.cache.glob('*.json')}
    chain.request['allow_network']=False
    chain.satellite=lambda **kwargs:pytest.fail('restart repeated satellite request')
    again=run(chain)
    assert again['prefix']==first['prefix']
    assert before=={p.name:p.read_bytes() for p in chain.cache.glob('*.json')}


def test_satellite_capture_slot_boundary_and_return_to_old_cutoff(chain,monkeypatch):
    run(chain);run(chain)
    assert len(chain.calls)==1
    chain.request['as_of_utc']=DAY+'T10:19:59.999999Z';run(chain)
    assert len(chain.calls)==1
    chain.request['as_of_utc']=DAY+'T10:20:00Z';run(chain)
    assert len(chain.calls)==2
    # A historical request cannot spend another attempt in an already-used
    # slot merely by moving the caller's clock backwards.
    chain.request['as_of_utc']=CUT;run(chain)
    assert len(chain.calls)==2


def test_delayed_satellite_hour_backfills_within_same_hour_slot(chain):
    # At 10:21 (slot=10), initial fetch only has up to 09:00 (10:00 delayed).
    # At 10:35 (same hourly slot=10, next 15m retry sub-slot), backfill MUST
    # retry and ingest 10:00; once 10:00 is present, 10:50 must NOT refetch.
    partial_keys = chain.manifest['fact_keys'][:-1]
    partial_hashes = chain.manifest['fact_content_sha256s'][:-1]
    partial_durable = chain.manifest['observed_durable_at_utc'][:-1]
    partial_manifest = sealed({
        **{k: v for k, v in chain.manifest.items() if k != 'content_sha256'},
        'interval_count': len(partial_keys),
        'fact_keys': partial_keys,
        'fact_content_sha256s': partial_hashes,
        'observed_durable_at_utc': partial_durable,
    })
    full_manifest = deepcopy(chain.manifest)
    seq = [partial_manifest, full_manifest]
    calls = []
    def sat_seq(**kwargs):
        calls.append(kwargs)
        return deepcopy(seq[min(len(calls) - 1, len(seq) - 1)])
    chain.satellite = sat_seq

    chain.request['as_of_utc'] = DAY + 'T10:21:00Z'
    r1 = run(chain)
    assert len(calls) == 1
    assert r1['satellite_manifest']['interval_count'] == len(partial_keys)

    # Same 15m sub-slot (10:25) does not spam network
    chain.request['as_of_utc'] = DAY + 'T10:25:00Z'
    run(chain)
    assert len(calls) == 1

    # Next 15m sub-slot (10:35) sees 10:00 still missing -> backfills full manifest!
    chain.request['as_of_utc'] = DAY + 'T10:35:00Z'
    r2 = run(chain)
    assert len(calls) == 2
    assert r2['satellite_manifest']['interval_count'] == len(full_manifest['fact_keys'])

    # Next 15m sub-slot (10:50): 10:00 is now covered -> zero extra fetch!
    chain.request['as_of_utc'] = DAY + 'T10:50:00Z'
    run(chain)
    assert len(calls) == 2


@pytest.mark.parametrize('field,value',[('product','unknown'),('station_id','LEMD'),('raw_sha256','f'*64),('interval_count',26)])
def test_satellite_manifest_cannot_claim_another_scope_or_raw(chain,field,value):
    doc={k:v for k,v in deepcopy(chain.manifest).items() if k!='content_sha256'};doc[field]=value
    chain.satellite=lambda **kwargs:sealed(doc)
    result=run(chain)
    assert result['state']=='WAITING_EVIDENCE' and 'SATELLITE' in result['reasons'][0]


def test_failed_satellite_refresh_keeps_previous_immutable_snapshot(chain):
    first=run(chain);assert first['state']=='READY_CANDIDATE'
    chain.request['as_of_utc']=DAY+'T10:20:00Z'
    calls=[]
    def failed(**kwargs):calls.append(1);raise ContractError('network failed')
    chain.satellite=failed
    result=run(chain);again=run(chain)
    assert len(calls)==1 and result['state']==again['state']=='READY_CANDIDATE'
    assert result['satellite_manifest']==first['satellite_manifest']


def test_satellite_unknown_product_does_not_guess(chain):
    chain.request['satellite_product']='GOES'
    assert run(chain)['reasons']==['MOS_SOURCE_SATELLITE_PRODUCT_NOT_SUPPORTED']
    assert not chain.calls


def test_daily_forecast_failure_consumes_three_attempts_and_survives_restart(chain):
    # Isolated empty forecast inventory; retain actual satellite facts elsewhere.
    store=weather.PhysicalSourceStore(chain.tmp_path/'empty-weather',min_free_bytes=0);calls=[]
    def fail(**kwargs):calls.append(1);raise ContractError('forecast transport failed')
    for _ in range(5):
        result=M.capture_production_scope(chain.request,weather_store=store,model_store=chain.ms,cache_root=chain.cache,
            forecast_capture=fail,satellite_capture=chain.satellite)
        assert result['state']=='WAITING_EVIDENCE'
    assert len(calls)==M.D1_MAX_DAILY_ATTEMPTS==3
    assert 'ATTEMPT_ALREADY_USED' in result['reasons'][0]


def test_late_existing_forecast_is_cached_without_backdating_or_refetch(chain):
    chain.request['as_of_utc']=DAY+'T04:59:59.999999Z'
    result=run(chain,forecast_capture=lambda **k:pytest.fail('late inventory was refetched'))
    assert result['reasons']==['physical_record_not_available_as_of']
    chain.request['as_of_utc']=CUT
    assert run(chain,forecast_capture=lambda **k:pytest.fail('cached capture was refetched'))['state']=='READY_CANDIDATE'


@pytest.mark.parametrize('change',['cache_hash','cache_scope','cache_symlink','inventory_symlink'])
def test_corrupt_cache_or_inventory_fails_closed(chain,change):
    run(chain)
    path=M._cache_path(chain.cache,SCOPE,'d1')
    if change=='cache_hash':
        doc=json.loads(path.read_text());doc['fact_key']='f'*64;path.write_text(json.dumps(doc))
    elif change=='cache_scope':
        doc=json.loads(path.read_text());doc.pop('content_sha256');doc['scope']['event_date']='2026-10-09';path.write_text(json.dumps(sealed(doc)))
    elif change=='cache_symlink':
        other=chain.tmp_path/'other.json';other.write_bytes(path.read_bytes());path.unlink();path.symlink_to(other)
    else:
        path.unlink();facts=chain.ws.root/'facts';(facts/('f'*64+'.json')).symlink_to(facts/(chain.forecast['fact']['fact_key_sha256']+'.json'))
    result=run(chain)
    assert result['state']=='WAITING_EVIDENCE' and 'prefix' not in result


def test_busy_scope_lock_never_waits_or_captures(chain):
    path=M._cache_path(chain.cache,SCOPE,'d1')
    with M._scope_lock(path):result=run(chain)
    assert result['reasons']==['MOS_SOURCE_SCOPE_BUSY'] and not chain.calls


def test_cache_file_and_total_bytes_hard_caps(chain,monkeypatch):
    monkeypatch.setattr(M,'MAX_CACHE_FILES',1)
    result=run(chain)
    assert result['state']=='WAITING_EVIDENCE' and 'CACHE_FILE_CAP' in result['reasons'][0]
    monkeypatch.setattr(M,'MAX_CACHE_FILES',4096);monkeypatch.setattr(M,'MAX_CACHE_BYTES',20)
    assert 'CACHE_TOTAL_BYTE_CAP' in run(chain)['reasons'][0]


def test_resource_guards_reject_unavailable_probe_disk_memory_and_deadline(chain,monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(M.shutil,'disk_usage',lambda p:SimpleNamespace(free=0))
        with pytest.raises(ContractError,match='FREE_FLOOR'):M._guard(chain.cache,M.time.monotonic())
    with monkeypatch.context() as patch:
        patch.setattr(M.shutil,'disk_usage',lambda p:(_ for _ in ()).throw(OSError('missing')))
        with pytest.raises(ContractError,match='PROBE_UNAVAILABLE'):M._guard(chain.cache,M.time.monotonic())
    with monkeypatch.context() as patch:
        patch.setattr(M,'_memory',lambda:(_ for _ in ()).throw(ContractError('memory probe unavailable')))
        assert run(chain)['reasons']==['memory probe unavailable']
    with pytest.raises(ContractError,match='DEADLINE'):M._guard(chain.cache,M.time.monotonic()-91)


def test_oversized_or_malformed_input_still_returns_bounded_waiting(chain):
    for request in (None,[],{'schema':M.REQUEST_SCHEMA,'payload':'x'*(M.MAX_METADATA+1)}):
        result=M.capture_production_scope(request,weather_store=chain.ws,model_store=chain.ms,cache_root=chain.cache)
        assert result['state']=='WAITING_EVIDENCE' and len(json.dumps(result))<1024


def test_cli_timeout_is_bounded_and_temporary_output_is_removed(chain,monkeypatch,capsys):
    spec=importlib.util.spec_from_file_location('mos_scope_cli',M.ROOT/'scripts/capture_mos_production_scope.py')
    cli=importlib.util.module_from_spec(spec);spec.loader.exec_module(cli)
    request=chain.tmp_path/'request.json';request.write_text(json.dumps(chain.request))
    monkeypatch.setattr(cli.sys,'argv',['capture',str(request),'--cache-root',str(chain.cache)])
    def timeout(*a,**k):raise cli.subprocess.TimeoutExpired(a[0],90)
    monkeypatch.setattr(cli.subprocess,'run',timeout)
    assert cli.main()==1
    assert json.loads(capsys.readouterr().out)['reasons']==['MOS_SOURCE_PROCESS_TIMEOUT']
    assert not list(chain.cache.glob('mos-scope-process-*'))


def test_future_event_day_and_unavailable_model_do_not_spend_forecast_attempt(chain):
    request=deepcopy(chain.request);doc=chain.envelope.to_dict();doc['event_date']='2026-10-11'
    envelope=ProbabilityEnvelope.from_mapping(doc)
    _,row=M.reference_from_envelope(envelope.to_dict(),committed_at_utc=chain.row['created_at'])
    request['p0_row']=row
    calls=[]
    def capture(**kwargs):calls.append(1);pytest.fail('ineligible scope spent a forecast request')
    result=M.capture_production_scope(request,weather_store=chain.ws,model_store=chain.ms,cache_root=chain.cache,forecast_capture=capture)
    assert result['reasons']==['MOS_SOURCE_NOT_CURRENT_LOCAL_DAY'] and not calls
    request=deepcopy(chain.request);request['as_of_utc']=DAY+'T04:15:00Z'
    result=M.capture_production_scope(request,weather_store=chain.ws,model_store=chain.ms,cache_root=chain.cache,forecast_capture=capture)
    assert result['state']=='WAITING_EVIDENCE' and not calls
    assert not list(chain.cache.glob('d1-*.json'))


def test_night_prefix_needs_no_satellite_and_never_guesses_product(chain):
    chain.request['as_of_utc']=DAY+'T05:10:00Z';chain.request['satellite_product']=None
    result=run(chain)
    assert result['state']=='READY_CANDIDATE',result
    assert result['prefix']['hour']==5 and result['satellite_manifest'] is None
    assert result['prefix_request']['swr_keys']==[] and not chain.calls


def test_forecast_one_successful_capture_is_reused_after_late_arrival(chain):
    ws=weather.PhysicalSourceStore(chain.tmp_path/'new-store',min_free_bytes=0);calls=[]
    old=chain.forecast;facts=old['fact']['facts'];transport=old['fact']['transport']
    chain.clock[0]=NOW
    raw=chain.ws.root/'objects'/(facts['source_object_sha256']+'.blob')
    def capture(**kwargs):
        calls.append(kwargs)
        record=ws.commit(raw,source_id=facts['source_id'],remote_object_id=facts['remote_object_id'],
            request_started_at_utc=NOW,response_completed_at_utc=NOW,decoded_at_utc=NOW,
            quantity=facts['quantity'],stations=facts['stations'],decoded_values=facts['decoded_values'],
            decoder_version=facts['decoder_version'],source_role=facts['source_role'],lineage_class=facts['lineage_class'])
        return {'record':record}
    first=M._forecast(chain.request,SCOPE,ws,chain.cache,M.time.monotonic(),capture)
    assert first[2] is False
    with pytest.raises(ContractError,match='not_available_as_of'):weather.validate_record(first[1],as_of_utc=CUT)
    for _ in range(3):
        again=M._forecast(chain.request,SCOPE,ws,chain.cache,M.time.monotonic(),capture)
        assert again[0]==first[0] and again[2] is True
    weather.validate_record(again[1],as_of_utc=NOW)
    assert len(calls)==1


def test_interrupted_daily_attempt_retries_up_to_three_times_then_stops(chain):
    # User ruling 2026-12-02 (「加到3次」): an interrupted ATTEMPTED (legacy cache
    # without explicit attempts -> 1 spent) or mos_capture_deadline may retry up
    # to D1_MAX_DAILY_ATTEMPTS=3 total attempts, then must stop and refuse.
    assert M.D1_MAX_DAILY_ATTEMPTS == 3
    path = M._cache_path(chain.cache, SCOPE, 'd1')
    M._write_cache(path, SCOPE, 'ATTEMPTED', attempted_at_utc=CUT)
    empty = weather.PhysicalSourceStore(chain.tmp_path / 'interrupted-empty', min_free_bytes=0)

    calls = []
    def fail_deadline(**kwargs):
        calls.append(1)
        raise ContractError('mos_capture_deadline')

    # Attempt 2 (recovering from orphan ATTEMPTED) -> hits deadline, records attempts=2
    res2 = M.capture_production_scope(
        chain.request, weather_store=empty, model_store=chain.ms, cache_root=chain.cache,
        forecast_capture=fail_deadline,
    )
    assert len(calls) == 1 and res2['reasons'] == ['mos_capture_deadline']
    assert M._cache(path, SCOPE)['attempts'] == 2

    # Attempt 3 (recovering from mos_capture_deadline) -> hits deadline, records attempts=3
    res3 = M.capture_production_scope(
        chain.request, weather_store=empty, model_store=chain.ms, cache_root=chain.cache,
        forecast_capture=fail_deadline,
    )
    assert len(calls) == 2 and res3['reasons'] == ['mos_capture_deadline']
    assert M._cache(path, SCOPE)['attempts'] == 3

    # Attempt 4 -> refused locally without calling network!
    res4 = M.capture_production_scope(
        chain.request, weather_store=empty, model_store=chain.ms, cache_root=chain.cache,
        forecast_capture=lambda **k: pytest.fail('4th attempt must be blocked'),
    )
    assert res4['reasons'] == ['MOS_SOURCE_D1_DAILY_ATTEMPT_ALREADY_USED']


def test_missing_receipt_quota_cache_defers_before_spending_daily_attempt(chain, monkeypatch):
    empty=weather.PhysicalSourceStore(chain.tmp_path/'quota-pending',min_free_bytes=0)
    empty._directories()
    (empty.root/'facts'/'unexpected').write_text('x')
    calls=[]
    def capture(**kwargs):calls.append(kwargs);pytest.fail('capture must be deferred')
    monkeypatch.setattr(M,'capture_hourly_reference',capture)
    monkeypatch.setattr(M.open_meteo_quota,'exhausted',lambda:False)
    # Isolate the quota preflight from immutable-inventory recovery.
    monkeypatch.setattr(M,'_inventory_forecast',lambda *args:None)
    request={**chain.request,'allow_network':True}
    with pytest.raises(ContractError,match='MOS_SOURCE_PHYSICAL_STORE_QUOTA_REBUILD_PENDING'):
        M._forecast(request,SCOPE,empty,chain.cache,M.time.monotonic(),capture)
    assert not calls and not M._cache_path(chain.cache,SCOPE,'d1').exists()


def test_local_open_meteo_day_exhausted_does_not_burn_daily_attempt_after_reset(chain,monkeypatch):
    path=M._cache_path(chain.cache,SCOPE,'d1')
    M._write_cache(path,SCOPE,'FAILED',reason='open_meteo_day_exhausted')
    empty=weather.PhysicalSourceStore(chain.tmp_path/'quota-empty',min_free_bytes=0)
    # While quota is still exhausted, stay deferred without burning or calling capture.
    monkeypatch.setattr(M.open_meteo_quota,'exhausted',lambda *a,**k:True)
    res_wait=M.capture_production_scope(chain.request,weather_store=empty,model_store=chain.ms,cache_root=chain.cache,
        forecast_capture=lambda **k:pytest.fail('should not call capture while exhausted'))
    assert res_wait['reasons']==['MOS_SOURCE_OPEN_METEO_DAY_EXHAUSTED']
    # Once UTC midnight resets quota, the single daily capture is allowed to run.
    monkeypatch.setattr(M.open_meteo_quota,'exhausted',lambda *a,**k:False)
    chain.clock[0]=NOW
    calls=[]
    old=chain.forecast;facts=old['fact']['facts']
    raw=chain.ws.root/'objects'/(facts['source_object_sha256']+'.blob')
    def fake_capture(**kwargs):
        calls.append(kwargs)
        committed=empty.commit(raw,source_id=facts['source_id'],remote_object_id=facts['remote_object_id'],
            request_started_at_utc=NOW,response_completed_at_utc=NOW,decoded_at_utc=NOW,
            quantity=facts['quantity'],stations=facts['stations'],decoded_values=facts['decoded_values'],
            decoder_version=facts['decoder_version'],source_role=facts['source_role'],lineage_class=facts['lineage_class'])
        return {'record':committed}
    key,_,reused=M._forecast({**chain.request,'allow_network':True},SCOPE,empty,chain.cache,M.time.monotonic(),fake_capture)
    assert len(calls)==1 and reused is False and key==old['fact']['fact_key_sha256']


def test_local_writer_busy_or_lane_budget_refusal_recovers_once_cleared(chain, monkeypatch):
    path = M._cache_path(chain.cache, SCOPE, 'd1')
    empty = weather.PhysicalSourceStore(chain.tmp_path / 'writer-busy-empty', min_free_bytes=0)
    chain.clock[0] = NOW
    old = chain.forecast; facts = old['fact']['facts']
    raw = chain.ws.root / 'objects' / (facts['source_object_sha256'] + '.blob')
    calls = []

    def fake_capture(**kwargs):
        calls.append(kwargs)
        committed = empty.commit(
            raw, source_id=facts['source_id'], remote_object_id=facts['remote_object_id'],
            request_started_at_utc=NOW, response_completed_at_utc=NOW, decoded_at_utc=NOW,
            quantity=facts['quantity'], stations=facts['stations'], decoded_values=facts['decoded_values'],
            decoder_version=facts['decoder_version'], source_role=facts['source_role'], lineage_class=facts['lineage_class'],
        )
        return {'record': committed}

    M._write_cache(path, SCOPE, 'FAILED', reason='physical_receipt_writer_busy')
    key, _, reused = M._forecast({**chain.request, 'allow_network': True}, SCOPE, empty, chain.cache, M.time.monotonic(), fake_capture)
    assert len(calls) == 1 and reused is False and key == old['fact']['fact_key_sha256']

    # Also verify dedicated satellite quota lane is isolated from research.
    from bayes_basket_target import mos_satellite_reference_capture as sat_cap
    assert sat_cap.QUOTA_LANE == 'mos_production_satellite'
    assert M.open_meteo_quota.DAILY_BUDGET[sat_cap.QUOTA_LANE] >= 500


def test_interrupted_attempt_recovers_already_committed_source_without_network(chain):
    path=M._cache_path(chain.cache,SCOPE,'d1');M._write_cache(path,SCOPE,'ATTEMPTED',attempted_at_utc=CUT)
    result=run(chain,forecast_capture=lambda **k:pytest.fail('recovery refetched forecast'))
    assert result['state']=='READY_CANDIDATE',result
    assert M._cache(path,SCOPE)['origin']=='RECOVERED_IMMUTABLE_INVENTORY'


def test_exact_reference_root_reader_is_readonly_and_requires_unique_hash(chain):
    path=chain.tmp_path/'target.db';row=chain.row
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE basket_probability_envelope('+','.join('"'+k+'" TEXT' for k in row)+')')
        conn.execute('INSERT INTO basket_probability_envelope VALUES('+','.join('?' for _ in row)+')',tuple(row.values()))
    reference=freeze_p0_reference(row);req={'p0_reference':reference,'target_db':str(path),'as_of_utc':CUT}
    assert M._root(req,M.time.monotonic())==reference
    with M._readonly(path,M.time.monotonic()) as conn:
        assert conn.execute('PRAGMA query_only').fetchone()[0]==1
        with pytest.raises(sqlite3.OperationalError):conn.execute('DELETE FROM basket_probability_envelope')
        held=conn
    with pytest.raises(sqlite3.ProgrammingError):held.execute('SELECT 1')
    with sqlite3.connect(path) as conn:
        conn.execute('INSERT INTO basket_probability_envelope VALUES('+','.join('?' for _ in row)+')',tuple(row.values()))
    with pytest.raises(ContractError,match='NOT_UNIQUE'):M._root(req,M.time.monotonic())


def test_readonly_source_uses_existing_production_disk_floor(chain,monkeypatch):
    path=chain.tmp_path/'empty.db'
    with sqlite3.connect(path):pass
    floors=[];original=M._guard
    def guard(path,started,**kwargs):floors.append(kwargs.get('floor'));return original(path,started,**kwargs)
    monkeypatch.setattr(M,'_guard',guard)
    with M._readonly(path,M.time.monotonic()) as conn:conn.execute('SELECT 1')
    assert floors==[512*1024**2]


def test_cli_bad_request_prints_waiting_receipt_without_starting_child(chain,monkeypatch,capsys):
    spec=importlib.util.spec_from_file_location('mos_scope_cli_bad',M.ROOT/'scripts/capture_mos_production_scope.py')
    cli=importlib.util.module_from_spec(spec);spec.loader.exec_module(cli)
    request=chain.tmp_path/'bad-request.json';request.write_text('{')
    monkeypatch.setattr(cli.sys,'argv',['capture',str(request),'--cache-root',str(chain.cache)])
    monkeypatch.setattr(cli.subprocess,'run',lambda *a,**k:pytest.fail('bad request started child'))
    assert cli.main()==1
    assert json.loads(capsys.readouterr().out)['state']=='WAITING_EVIDENCE'


def test_worker_file_size_limit_is_enforced_or_fails_closed(monkeypatch):
    calls=[]
    monkeypatch.setattr(M.resource,'getrlimit',lambda kind:(M.resource.RLIM_INFINITY,M.resource.RLIM_INFINITY))
    monkeypatch.setattr(M.resource,'setrlimit',lambda kind,value:calls.append((kind,value)))
    M._limit_process_files()
    assert calls==[(M.resource.RLIMIT_FSIZE,(M.MAX_WORKER_FILE_BYTES,M.resource.RLIM_INFINITY))]
    monkeypatch.setattr(M.resource,'setrlimit',lambda *a:(_ for _ in ()).throw(OSError('unavailable')))
    with pytest.raises(ContractError,match='FILE_LIMIT_UNAVAILABLE'):M._limit_process_files()


def test_real_cli_child_reads_cached_immutable_inputs_and_emits_ready(chain):
    # Exercise the real parent -> worker subprocess path. Temporary process
    # output must not appear inside the strictly bounded cache directory.
    assert run(chain)['state']=='READY_CANDIDATE'
    request=chain.tmp_path/'cli-request.json';body=deepcopy(chain.request);body['allow_network']=False
    request.write_text(json.dumps(body))
    result=M.subprocess.run([M.sys.executable,str(M.ROOT/'scripts/capture_mos_production_scope.py'),str(request),
        '--cache-root',str(chain.cache),'--weather-store',str(chain.ws.root),'--model-store',str(chain.ms.root)],
        cwd=M.ROOT,capture_output=True,text=True,timeout=90,check=False)
    assert result.returncode==0,(result.stdout,result.stderr)
    parsed=json.loads(result.stdout)
    assert parsed['state']=='READY_CANDIDATE',parsed
    assert parsed['prefix']['hour']==10 and parsed['writes_ssot'] is False
    assert not list(chain.tmp_path.glob('mos-scope-process-*'))
    assert all(p.is_file() for p in chain.cache.iterdir())


def native_records(c,*,hours=range(6,11),update=None,at=DAY+'T10:05:00Z',value=260.,label='original'):
    c.clock[0]=at;records=[]
    for h in hours:
        raw=c.tmp_path/f'native-{label}-{h}.nc';raw.write_bytes(f'whole native source {label} {h}'.encode())
        data={'source_id':M.NATIVE_SOURCE[0],'lineage_class':M.NATIVE_SOURCE[1],'decoder_version':M.NATIVE_SOURCE[2],
            'source_role':'physical_observation_reference','remote_object_id':f'/JAXA/{label}-{h}.nc',
            'request_started_at_utc':at,'response_completed_at_utc':at,'decoded_at_utc':at,
            'quantity':{'time_kind':'interval_mean','valid_start_utc':f'{DAY}T{h-1:02d}:00:00Z','valid_end_utc':f'{DAY}T{h:02d}:00:00Z',
                'variables':{'swr':prefix.SW_SPEC}},
            'stations':{'ZUUU':{'latitude':POINT['latitude'],'longitude':POINT['longitude'],'grid_row':1,'grid_column':2,
                'grid_id':'JAXA_SWR_0.05_2401x2801','spatial_operator':'nearest_cell'}},'decoded_values':{'ZUUU':{'swr':value}}}
        if update:update(data)
        records.append(c.ws.commit(raw,**data))
    return records


def test_native_jaxa_uses_retained_whole_raw_without_network_capture(chain):
    records=native_records(chain);chain.request['satellite_product']=M.NATIVE_PRODUCT
    result=run(chain)
    assert result['state']=='READY_CANDIDATE',result
    manifest=result['satellite_manifest']
    assert manifest['network_capture'] is False and manifest['product']==M.NATIVE_PRODUCT
    assert manifest['fact_keys']==[r['fact']['fact_key_sha256'] for r in records]
    assert result['prefix']['hour']==10 and not chain.calls
    assert not list(chain.cache.glob('sat-*.json'))


def test_native_jaxa_missing_never_downloads_or_substitutes_another_product(chain):
    chain.request['satellite_product']=M.NATIVE_PRODUCT
    assert run(chain)['reasons']==['MOS_SOURCE_NATIVE_SATELLITE_MISSING']
    assert not chain.calls


@pytest.mark.parametrize('change',['station','coordinates','decoder','lineage','unit','instant'])
def test_native_jaxa_exact_source_and_scope_are_required(chain,change):
    def update(data):
        if change=='station':
            data['stations']['ZZZZ']=data['stations'].pop('ZUUU');data['decoded_values']['ZZZZ']=data['decoded_values'].pop('ZUUU')
        if change=='coordinates':data['stations']['ZUUU']['latitude']+=1
        if change=='decoder':data['decoder_version']='unknown'
        if change=='lineage':data['lineage_class']='aggregator_republisher'
        if change=='unit':data['quantity']['variables']={'swr':{'unit':'J m-2','statistic':'surface_downwelling_shortwave_interval_mean'}}
        if change=='instant':
            data['quantity']['time_kind']='instant';data['quantity']['valid_start_utc']=data['quantity']['valid_end_utc']
    native_records(chain,update=update);chain.request['satellite_product']=M.NATIVE_PRODUCT
    assert run(chain)['reasons']==['MOS_SOURCE_NATIVE_SATELLITE_MISSING'] and not chain.calls


def test_native_jaxa_late_latest_interval_uses_earlier_complete_hour_and_keeps_cutoff(chain):
    native_records(chain,hours=range(6,10));native_records(chain,hours=[10],at=DAY+'T10:11:00Z',label='late')
    chain.request['satellite_product']=M.NATIVE_PRODUCT
    result=run(chain)
    assert result['state']=='READY_CANDIDATE',result
    assert result['prefix']['hour']==9 and result['prefix']['as_of_utc']==CUT
    assert result['prefix']['evidence_age_seconds']==4200
    assert len(result['satellite_manifest']['fact_keys'])==4 and not chain.calls


def test_native_jaxa_selects_latest_available_revision_per_interval_and_can_rewind(chain):
    first=native_records(chain)
    new=native_records(chain,hours=[10],at=DAY+'T10:06:00Z',value=300.,label='new')[0]
    chain.request['satellite_product']=M.NATIVE_PRODUCT
    result=run(chain);assert result['state']=='READY_CANDIDATE'
    assert result['satellite_manifest']['fact_keys'][-1]==new['fact']['fact_key_sha256']
    chain.request['as_of_utc']=DAY+'T10:05:30Z'
    rewind=run(chain);assert rewind['state']=='READY_CANDIDATE'
    assert rewind['satellite_manifest']['fact_keys'][-1]==first[-1]['fact']['fact_key_sha256']
    chain.request['as_of_utc']=CUT
    assert run(chain)['satellite_manifest']==result['satellite_manifest']


def test_native_jaxa_conflicting_same_arrival_and_tampered_raw_fail_closed(chain):
    native_records(chain)
    native_records(chain,hours=[10],at=DAY+'T10:05:00Z',value=300.,label='conflict')
    chain.request['satellite_product']=M.NATIVE_PRODUCT
    assert run(chain)['reasons']==['MOS_SOURCE_NATIVE_SATELLITE_INTERVAL_AMBIGUOUS']


def test_native_jaxa_raw_integrity_is_rechecked_by_prefix(chain):
    records=native_records(chain);chain.request['satellite_product']=M.NATIVE_PRODUCT
    raw=chain.ws.root/'objects'/(records[-1]['fact']['facts']['source_object_sha256']+'.blob')
    raw.chmod(0o600)
    raw.write_bytes(b'altered raw source')
    result=run(chain)
    # Every usable prefix rejects the selected, damaged source inventory.
    # The fourth search hour can independently fail its three-hour age gate.
    assert result['state']=='WAITING_EVIDENCE'
    assert any('hash' in a['reasons'][0].lower() for a in result['attempts']),result['attempts']


@pytest.mark.parametrize('limit,value,reason',[('MAX_FACTS',1,'COUNT_CAP'),('MAX_INVENTORY_BYTES',1,'BYTE_CAP'),('MAX_NATIVE_RAW_BYTES',1,'RAW_BYTE_CAP')])
def test_native_inventory_count_metadata_and_cumulative_raw_caps(chain,monkeypatch,limit,value,reason):
    native_records(chain);chain.request['satellite_product']=M.NATIVE_PRODUCT
    monkeypatch.setattr(M,limit,value)
    assert reason in run(chain)['reasons'][0]


@pytest.mark.parametrize('read_mode',['iterator','fetchall','fetchmany'])
def test_awc_read_resultsets_have_hard_row_caps_even_for_halts_reviews(monkeypatch,read_mode):
    monkeypatch.setattr(M,'MAX_AWC_QUERY_ROWS',2)
    with sqlite3.connect(':memory:',factory=M._BoundedAWCConnection) as conn:
        conn.executescript("CREATE TABLE source(value TEXT); INSERT INTO source VALUES('a'),('b'),('c');")
        cur=conn.execute('SELECT * FROM source')
        with pytest.raises(ContractError,match='QUERY_ROW_CAP'):
            if read_mode=='iterator':list(cur)
            elif read_mode=='fetchall':cur.fetchall()
            else:
                cur.fetchmany(2);cur.fetchmany(2)


def test_awc_read_cumulative_bytes_and_deadline_are_bounded(monkeypatch):
    with sqlite3.connect(':memory:',factory=M._BoundedAWCConnection) as conn:
        conn.executescript("CREATE TABLE source(value TEXT); INSERT INTO source VALUES('12345'),('67890');")
        monkeypatch.setattr(M,'MAX_AWC_READ_BYTES',8)
        with pytest.raises(ContractError,match='READ_BYTE_CAP'):conn.execute('SELECT * FROM source').fetchall()
    with sqlite3.connect(':memory:',factory=M._BoundedAWCConnection) as conn:
        monkeypatch.setattr(M,'MAX_AWC_READ_BYTES',8*1024**2)
        conn._mos_deadline=M.time.monotonic()-1
        with pytest.raises(ContractError,match='READ_DEADLINE'):conn.execute('SELECT 1').fetchone()


def test_native_goes_abi_l2_dsrf_uses_retained_facts_and_fails_closed_when_missing(chain):
    chain.request['satellite_product'] = M.NATIVE_GOES_PRODUCT
    assert run(chain)['reasons'] == ['MOS_SOURCE_NATIVE_SATELLITE_MISSING']
    assert not chain.calls

    at = DAY + 'T10:05:00Z'
    chain.clock[0] = at
    records = []
    for h in range(6, 11):
        raw = chain.tmp_path / f'goes-{h}.json'
        raw.write_bytes(json.dumps({'station_id': 'ZUUU', 'hour': h, 'swr_wm2': 240.0}).encode())
        records.append(chain.ws.commit(
            raw,
            source_id=M.NATIVE_GOES_SOURCE[0],
            lineage_class=M.NATIVE_GOES_SOURCE[1],
            decoder_version=M.NATIVE_GOES_SOURCE[2],
            source_role='physical_observation_reference',
            remote_object_id=f'https://noaa-goes19.s3.amazonaws.com/ABI-L2-DSRF/2026/283/{h:02d}/scan.nc',
            request_started_at_utc=at,
            response_completed_at_utc=at,
            decoded_at_utc=at,
            quantity={
                'time_kind': 'interval_mean',
                'valid_start_utc': f'{DAY}T{h-1:02d}:00:00Z',
                'valid_end_utc': f'{DAY}T{h:02d}:00:00Z',
                'variables': {'swr': prefix.SW_SPEC},
            },
            stations={
                'ZUUU': {
                    'latitude': POINT['latitude'],
                    'longitude': POINT['longitude'],
                    'grid_row': 10,
                    'grid_column': 20,
                    'grid_id': 'NOAA_noaa-goes19_ABI_L2_DSRF_2KM',
                    'spatial_operator': '5x5_pixel_box_mean',
                }
            },
            decoded_values={'ZUUU': {'swr': 240.0}},
        ))
    result = run(chain)
    assert result['state'] == 'READY_CANDIDATE', result
    assert result['satellite_selection']['mode'] == 'PRIMARY_NATIVE'
    assert result['satellite_selection']['selected_product'] == M.NATIVE_GOES_PRODUCT
    assert result['satellite_selection']['selected_source_id'] == M.NATIVE_GOES_SOURCE[0]
    assert result['satellite_manifest']['fact_keys'] == [r['fact']['fact_key_sha256'] for r in records]
    assert not chain.calls


def test_goes_capture_physical_dsr_hour_commits_valid_fact(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from bayes_basket_target import goes_surface_radiation as G
    from bayes_basket_target.physical_source_receipts import PhysicalSourceStore

    store = PhysicalSourceStore(tmp_path / 'phys', min_free_bytes=0)
    monkeypatch.setattr(G, 'PHYSICAL_CACHE_PATH', tmp_path / 'goes_phys.json')
    monkeypatch.setattr(G, '_read_dsr_hour_with_meta', lambda lat, lon, inst: {
        'bucket': 'noaa-goes19',
        's3_key': 'ABI-L2-DSRF/2026/283/15/hourly_6scan_mean',
        's3_object_bytes': 12345,
        'grid_row': 100,
        'grid_column': 200,
        'valid_pixels': 25,
        'scan_count': 6,
        'swr_wm2': 512.4,
        'request_started_at_utc': '2026-10-10T16:05:00.000000Z',
        'response_completed_at_utc': '2026-10-10T16:05:02.000000Z',
    })
    # Daytime UTC hour at KATL (33.63N, -84.44W -> 15:00 UTC is 11:00 EDT)
    rec = G.capture_physical_dsr_hour('KATL', 33.63, -84.44, datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc), store=store)
    assert rec is not None
    facts = rec['fact']['facts']
    assert (facts['source_id'], facts['lineage_class'], facts['decoder_version']) == M.NATIVE_GOES_SOURCE
    assert facts['decoded_values']['KATL']['swr'] == pytest.approx(512.4)
    # Night UTC hour at KATL (05:00 UTC is 01:00 EDT -> solar elevation < 0 -> 0.0 without network)
    night_rec = G.capture_physical_dsr_hour('KATL', 33.63, -84.44, datetime(2026, 10, 10, 5, 0, tzinfo=timezone.utc), store=store)
    assert night_rec is not None
    assert night_rec['fact']['facts']['decoded_values']['KATL']['swr'] == 0.0


def test_facts_index_v3_fast_path_and_source_station_isolation(chain, monkeypatch):
    import time
    # Commit both Himawari and GOES native satellite facts into the same store
    native_records(chain, hours=[6, 7], label='himawari')
    for h in (6, 7):
        at = f'{DAY}T{h:02d}:05:00Z'
        raw = chain.tmp_path / f'goes-test-{h}.nc'
        raw.write_bytes(f'goes-test-{h}'.encode())
        chain.ws.commit(
            raw,
            source_id=M.NATIVE_GOES_SOURCE[0],
            lineage_class=M.NATIVE_GOES_SOURCE[1],
            decoder_version=M.NATIVE_GOES_SOURCE[2],
            source_role='physical_observation_reference',
            remote_object_id=f'https://noaa-goes19.s3.amazonaws.com/ABI-L2-DSRF/2026/283/{h:02d}/scan.nc',
            request_started_at_utc=at,
            response_completed_at_utc=at,
            decoded_at_utc=at,
            quantity={
                'time_kind': 'interval_mean',
                'valid_start_utc': f'{DAY}T{h-1:02d}:00:00Z',
                'valid_end_utc': f'{DAY}T{h:02d}:00:00Z',
                'variables': {'swr': prefix.SW_SPEC},
            },
            stations={
                'ZUUU': {
                    'latitude': POINT['latitude'],
                    'longitude': POINT['longitude'],
                    'grid_row': 10,
                    'grid_column': 20,
                    'grid_id': 'NOAA_noaa-goes19_ABI_L2_DSRF_2KM',
                    'spatial_operator': '5x5_pixel_box_mean',
                }
            },
            decoded_values={'ZUUU': {'swr': 240.0}},
        )

    idx = M._sync_facts_index(chain.ws, chain.cache, time.monotonic())
    assert idx is not None and idx.name.endswith('_v3.sqlite')

    # Verify v3 index records real source_id and station_id on kind=2 rows
    with sqlite3.connect(str(idx)) as conn:
        rows = conn.execute("SELECT source_id, station_id, COUNT(*) FROM fact_index WHERE kind=2 GROUP BY source_id, station_id").fetchall()
    by_pair = {(r[0], r[1]): r[2] for r in rows}
    assert by_pair[(M.NATIVE_SOURCE[0], 'ZUUU')] == 2
    assert by_pair[(M.NATIVE_GOES_SOURCE[0], 'ZUUU')] == 2

    # Second call with unchanged facts/ directory MUST NOT call _scan_facts_folder
    monkeypatch.setattr(M, '_scan_facts_folder', lambda *a, **k: pytest.fail('scandir called on unchanged facts dir'))
    idx2 = M._sync_facts_index(chain.ws, chain.cache, time.monotonic())
    assert idx2 == idx

    # Native satellite query for Himawari must only load Himawari facts (2), never GOES
    loaded = []
    orig_load = chain.ws.load
    def spy_load(key, *a, **k):
        rec = orig_load(key, *a, **k)
        loaded.append(rec['fact']['facts']['source_id'])
        return rec
    monkeypatch.setattr(chain.ws, 'load', spy_load)
    keys, _ = M._native_satellite(chain.request, SCOPE, chain.ws, chain.cache, time.monotonic(), product=M.NATIVE_PRODUCT)
    assert len(keys) == 2
    assert loaded == [M.NATIVE_SOURCE[0], M.NATIVE_SOURCE[0]]


def test_dedicated_worker_runs_awc_in_process_and_enforces_output_cap(chain, monkeypatch):
    from bayes_basket_target import awc_observation_builder as builder
    from bayes_basket_target.pr12_authority_scope_projection import validate_pr12_authority_scope_projection

    proj_path = chain.tmp_path / 'proj.json'
    reg_sha = 'a' * 64
    proj = {
        'schema': 'pr12_authority_scope_projection_v1',
        'rows': [{
            'station_id': 'ZUUU',
            'settlement_timezone': 'Asia/Shanghai',
            'settlement_definition': {'unit': 'C'},
            'legacy_station_registry_content_sha256': reg_sha,
        }],
    }
    proj_path.write_text(json.dumps(proj))
    target_db = chain.tmp_path / 'target_awc.db'
    with sqlite3.connect(target_db) as conn:
        conn.execute('CREATE TABLE calibration_station_registry (station_id TEXT, settlement_definition TEXT, content_sha256 TEXT)')
        conn.execute('INSERT INTO calibration_station_registry VALUES (?, ?, ?)', ('ZUUU', '{"unit":"C"}', reg_sha))
    archive_db = chain.tmp_path / 'archive_awc.db'
    with sqlite3.connect(archive_db):
        pass

    monkeypatch.setattr(M, '_IN_DEDICATED_WORKER', True)
    monkeypatch.setattr(M.subprocess, 'run', lambda *a, **k: pytest.fail('dedicated worker must not spawn --awc-worker'))
    monkeypatch.setattr('bayes_basket_target.pr12_authority_scope_projection.validate_pr12_authority_scope_projection', lambda d: d)
    orig_connect = builder.sqlite3.connect
    orig_max_rows = builder.MAX_ROWS

    seen_payloads = []
    def fake_export(source, **kwargs):
        seen_payloads.append((Path(source), kwargs['station_ids'], builder.MAX_ROWS))
        assert builder.sqlite3.connect is not orig_connect
        return {'schema': 'awc_ingress_evidence_v4', 'rows': []}

    monkeypatch.setattr(builder, 'export_awc_ingress_evidence_v4', fake_export)
    req = {
        'archive_db': str(archive_db),
        'target_db': str(target_db),
        'authority_projection_path': str(proj_path),
        'as_of_utc': CUT,
    }
    ref = {'station_id': 'ZUUU', 'settlement_timezone': 'Asia/Shanghai', 'event_date': DAY}
    chain.clock[0] = DAY + 'T10:10:02Z'
    out = M._awc(req, ref, chain.cache, M.time.monotonic())
    assert out == {'schema': 'awc_ingress_evidence_v4', 'rows': []}
    assert len(seen_payloads) == 1 and seen_payloads[0][2] == M.MAX_AWC_QUERY_ROWS
    assert builder.sqlite3.connect is orig_connect
    assert builder.MAX_ROWS == orig_max_rows

    # Oversized AWC export must still fail closed with MOS_SOURCE_AWC_OUTPUT_BYTE_CAP.
    monkeypatch.setattr(M, 'MAX_METADATA', 1024)
    monkeypatch.setattr(builder, 'export_awc_ingress_evidence_v4', lambda *a, **k: {'rows': ['x' * 600, 'y' * 600]})
    with pytest.raises(ContractError, match='MOS_SOURCE_AWC_OUTPUT_BYTE_CAP'):
        M._awc(req, ref, chain.cache, M.time.monotonic())
    assert builder.sqlite3.connect is orig_connect
    assert builder.MAX_ROWS == orig_max_rows


def test_cache_capacity_reuses_summary_when_unchanged_and_revalidates_caps_and_symlinks(chain, monkeypatch):
    M._CACHE_CAPACITY_MEM.clear()
    path = M._cache_path(chain.cache, SCOPE, 'd1')
    M._write_cache(path, SCOPE, 'CAPTURED', fact_key=chain.forecast['fact']['fact_key_sha256'], origin='TEST')

    # Unchanged directory must reuse cached summary without scanning via os.scandir.
    monkeypatch.setattr(M.os, 'scandir', lambda *a, **k: pytest.fail('scandir called on unchanged cache dir'))
    count, total, exists, old = M._cache_capacity(path, 16)
    assert count >= 1 and total >= old and exists is True and old > 0

    # Lowered caps must still fail closed immediately using the cached counts/bytes.
    monkeypatch.setattr(M, 'MAX_CACHE_FILES', 0)
    with pytest.raises(ContractError, match='CACHE_FILE_CAP'):
        M._cache_capacity(path, 16)
    monkeypatch.setattr(M, 'MAX_CACHE_FILES', 4096)
    monkeypatch.setattr(M, 'MAX_CACHE_BYTES', 1)
    with pytest.raises(ContractError, match='CACHE_TOTAL_BYTE_CAP'):
        M._cache_capacity(path, 16)

    # Replacing target path with a symlink must fail closed immediately.
    monkeypatch.setattr(M, 'MAX_CACHE_BYTES', 256 * 1024 ** 2)
    other = chain.tmp_path / 'sym-target.json'
    other.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(other)
    monkeypatch.undo()
    with pytest.raises(ContractError, match='MOS_SOURCE_CACHE_ENTRY_INVALID'):
        M._cache_capacity(path, 16)


def test_mos_capture_existing_alarm_failure_recovers_without_spending_attempts(chain, monkeypatch):
    """A pre-network mos_capture_existing_alarm failure (from outer SIGALRM)
    must not permanently lock a station-day out with DAILY_ATTEMPT_ALREADY_USED."""
    path = M._cache_path(chain.cache, SCOPE, 'd1')
    M._write_cache(path, SCOPE, 'FAILED', reason='mos_capture_existing_alarm', attempts=3)
    monkeypatch.setattr(M.open_meteo_quota, 'exhausted', lambda *a, **k: False)
    monkeypatch.setattr(M, '_inventory_forecast', lambda *a, **k: None)
    calls = []

    def ok_capture(**kwargs):
        calls.append(kwargs)
        return {'record': chain.forecast}

    key, record, reused = M._forecast(
        {**chain.request, 'allow_network': True},
        SCOPE, chain.ws, chain.cache, M.time.monotonic(), ok_capture,
    )
    assert len(calls) == 1 and reused is False
    assert key == chain.forecast['fact']['fact_key_sha256']
    assert record['fact']['fact_key_sha256'] == key
    saved = M._cache(path, SCOPE)
    assert saved['state'] == 'CAPTURED' and saved['attempts'] == 1


def test_worker_loop_does_not_arm_sigalrm():
    """scripts/capture_mos_production_scope.py --worker-loop must not arm
    signal.alarm/ITIMER_REAL, which collides with inner _fetch_deadline()."""
    src = (Path(__file__).resolve().parents[1] / 'scripts' / 'capture_mos_production_scope.py').read_text(encoding='utf-8')
    assert 'signal.alarm(' not in src and 'setitimer(' not in src


def test_minute_aware_satellite_lag_gate_rejects_2h_lag_and_degrades_after_35m(chain):
    """Native satellites publish within 10-25m (never 1-2h). Verify:
    1) Before :35, at most 1h SWR lag is bridged (2h lag is rejected even on allow_sat_lag_hours=2);
    2) At/after :35, swr_lag_hours==0 is required, degrading cleanly to current-hour
       NO_SATELLITE_METAR_ONLY if satellite is delayed ~60m.
    """
    features = ['sw', 'rh', 'dew', 'wind', 'tdev', 'rain', 'phys', 'rmax', 'lowcloud', 'sunahead']
    coef = [.002, .01, .02, .03, .4, -.2, 1., .1, -.3, .05]
    mo_features = ['rh', 'dew', 'wind', 'tdev', 'rain', 'rmax']
    mo_coef = [.01, .02, .03, .4, -.2, .1]
    base_lag2 = chain.tmp_path / 'base_lag2.json'
    base_mo = chain.tmp_path / 'base_mo.json'
    night = chain.tmp_path / 'night_lag2.json'
    base_lag2.write_text(json.dumps({
        'schema': 'tmax_composite_shift_v1', 'version': 'base-lag2',
        'fitted_at_utc': '2026-10-09T00:00:00Z', 'window': ['2024-01-01', '2026-10-08'],
        'allow_sat_lag_hours': 2, 'features': features,
        'phys': {'peak_hour': 15, 'fleet_c': .4, 'c': {'ZUUU': .5}},
        'by_hour': {str(h): {'fleet_coef': coef, 'stations': {'ZUUU': {'coef': coef, 'icpt_c': .1, 'resid_sd_c': 1.}}, 't_df': 5} for h in range(24)},
    }))
    base_mo.write_text(json.dumps({
        'schema': 'tmax_composite_shift_v1', 'version': 'base-mo',
        'fitted_at_utc': '2026-10-09T00:00:00Z', 'window': ['2024-01-01', '2026-10-08'],
        'allow_sat_lag_hours': 0, 'features': mo_features,
        'phys': {'peak_hour': 15, 'fleet_c': 0.0, 'c': {'ZUUU': 0.0}},
        'by_hour': {str(h): {'fleet_coef': mo_coef, 'stations': {'ZUUU': {'coef': mo_coef, 'icpt_c': .1, 'resid_sd_c': 1.1}}, 't_df': 5} for h in range(24)},
    }))
    night.write_text(json.dumps({'schema': 'tmax_composite_night_icpt_v1', 'entries': {}}))
    chain.clock[0] = DAY + 'T04:30:00Z'
    pair_lag2 = chain.ms.capture(base_lag2, night)['snapshot']['pair_sha256']
    pair_mo = chain.ms.capture(base_mo, night)['snapshot']['pair_sha256']

    # Only hours 6..8 satellite available (hour 9 & 10 missing -> 2h lag at hour 10!)
    native_records(chain, hours=range(6, 9), at=DAY + 'T08:15:00Z', label='lag2')
    chain.request['model_pair_key'] = pair_lag2
    chain.request['metar_only_model_pair_key'] = pair_mo
    chain.request['satellite_product'] = M.NATIVE_PRODUCT

    # At 10:15 (<35m): 2h satellite lag MUST NOT be accepted at hour=10 -> degrades to METAR_ONLY hour=10
    chain.request['as_of_utc'] = DAY + 'T10:15:00Z'
    res_2h = run(chain)
    assert res_2h['state'] == 'READY_CANDIDATE', res_2h
    assert res_2h['prefix']['hour'] == 10
    assert res_2h['satellite_selection']['mode'] == 'NO_SATELLITE_METAR_ONLY'

    # Now add hour 9 satellite (1h lag at hour 10)
    native_records(chain, hours=[9], at=DAY + 'T09:15:00Z', label='lag1')

    # At 10:15 (<35m normal publication window): 1h bridge is accepted in PRIMARY_NATIVE at hour=10
    res_15 = run(chain)
    assert res_15['state'] == 'READY_CANDIDATE', res_15
    assert res_15['prefix']['hour'] == 10
    assert res_15['satellite_selection']['mode'] == 'PRIMARY_NATIVE'
    assert res_15['prefix']['swr_lag_hours'] == 1

    # At 10:40 (>=35m, past 10-25m native arrival window): 1h lag is refused -> clean current-hour METAR_ONLY!
    chain.request['as_of_utc'] = DAY + 'T10:40:00Z'
    res_40 = run(chain)
    assert res_40['state'] == 'READY_CANDIDATE', res_40
    assert res_40['prefix']['hour'] == 10
    assert res_40['satellite_selection']['mode'] == 'NO_SATELLITE_METAR_ONLY'

    # Once delayed hour 10 satellite arrives at 10:45, FULL_SAT_MOS (swr_lag_hours==0) immediately resumes!
    native_records(chain, hours=[10], at=DAY + 'T10:44:00Z', label='arrived10')
    chain.request['as_of_utc'] = DAY + 'T10:45:00Z'
    res_45 = run(chain)
    assert res_45['state'] == 'READY_CANDIDATE', res_45
    assert res_45['prefix']['hour'] == 10
    assert res_45['satellite_selection']['mode'] == 'PRIMARY_NATIVE'
    assert res_45['prefix']['swr_lag_hours'] == 0


def test_resident_mos_wakes_and_clears_retry_backoff_on_async_facts_arrival():
    from bayes_basket_target import mos_bayes_runtime as rt

    r = rt.ResidentMOS.__new__(rt.ResidentMOS)
    r.config = {'stations': {'EDDM': {'settlement_timezone': 'UTC', 'satellite_product': 'dwd_sis_ea_v4'}}}
    r.ready = {}
    r.pending = {}
    r.last = {'EDDM': 100.0}
    r.last_attempt = {'EDDM': 100.0}
    r.retry_after = {'EDDM': 400.0}
    r.errors = {}
    r._seed_order = {'EDDM': '2026-10-10T09:00:00Z'}
    r._obs_woken = set()
    r._rerun_after_pending = set()
    r._wake_event = rt.threading.Event()
    r._past_peak_frozen = {}
    r.lock = rt.threading.Lock()

    woken = r._wake_stations(['EDDM'], mark_obs_woken=True, now_utc_dt=datetime(2026, 10, 10, 10, 15, tzinfo=timezone.utc))
    assert woken == 1
    assert 'EDDM' not in r.retry_after
    assert 'EDDM' not in r.last
    assert 'EDDM' in r._obs_woken
    assert r._wake_event.is_set()


def test_native_satellite_keeps_0530_interval_for_half_hour_timezone(tmp_path):
    import time
    from bayes_basket_target.physical_source_receipts import PhysicalSourceStore
    store = PhysicalSourceStore(tmp_path / 'store')
    cache = tmp_path / 'cache'
    cache.mkdir()
    src_id, lineage, dec = M.NATIVE_SOURCES[M.NATIVE_IODC_PRODUCT]
    station = 'VILK'
    coords = {'latitude': 26.7606, 'longitude': 80.8893}

    def commit_hour(start_iso, end_iso, swr):
        raw = tmp_path / f'raw_{end_iso.replace(":", "")}.json'
        raw.write_text(f'{{"swr":{swr}}}', encoding='utf-8')
        return store.commit(
            raw,
            source_id=src_id,
            remote_object_id=f'https://lsa-saf.eumetsat.int/iodc/{end_iso}',
            request_started_at_utc='2026-12-09T07:00:00Z',
            response_completed_at_utc='2026-12-09T07:00:01Z',
            decoded_at_utc='2026-12-09T07:00:02Z',
            quantity={
                'time_kind': 'interval_mean',
                'valid_start_utc': start_iso,
                'valid_end_utc': end_iso,
                'sampling_definition': 'hourly_mean_of_15min_mdssftd_00_to_45',
                'variables': {'swr': {'unit': 'W m-2', 'statistic': 'surface_downwelling_shortwave_interval_mean'}},
            },
            stations={station: dict(coords)},
            decoded_values={station: {'swr': swr}},
            decoder_version=dec,
            source_role='physical_observation_reference',
            lineage_class=lineage,
        )

    # Asia/Kolkata = UTC+5:30:
    # 22:00Z..23:00Z -> ends 04:30 IST (must be excluded)
    # 23:00Z..00:00Z -> ends 05:30 IST (must be kept for h=6 half-hour interpolation)
    # 00:00Z..01:00Z -> ends 06:30 IST (must be kept)
    commit_hour('2026-12-08T22:00:00Z', '2026-12-08T23:00:00Z', 0.0)
    k0530 = commit_hour('2026-12-08T23:00:00Z', '2026-12-09T00:00:00Z', 0.0)['fact']['fact_key_sha256']
    k0630 = commit_hour('2026-12-09T00:00:00Z', '2026-12-09T01:00:00Z', 25.0)['fact']['fact_key_sha256']

    scope = {'station_id': station, 'event_date': '2026-12-09', 'settlement_timezone': 'Asia/Kolkata', 'station': coords}
    keys, _ = M._native_satellite(
        {'as_of_utc': '2099-01-01T00:00:00Z'}, scope, store, cache, time.monotonic(), product=M.NATIVE_IODC_PRODUCT
    )
    assert keys == [k0530, k0630]

    # Whole-hour timezone (UTC) must still exclude 05:00 ending interval.
    commit_hour('2026-12-09T04:00:00Z', '2026-12-09T05:00:00Z', 0.0)
    k0600 = commit_hour('2026-12-09T05:00:00Z', '2026-12-09T06:00:00Z', 10.0)['fact']['fact_key_sha256']
    utc_scope = {'station_id': station, 'event_date': '2026-12-09', 'settlement_timezone': 'UTC', 'station': coords}
    utc_keys, _ = M._native_satellite(
        {'as_of_utc': '2099-01-01T00:00:00Z'}, utc_scope, store, cache, time.monotonic(), product=M.NATIVE_IODC_PRODUCT
    )
    assert utc_keys == [k0600]


def test_transient_republisher_satellite_lock_failure_retries_same_slot(chain):
    sat_scope = {
        'station_id': 'ZUUU',
        'event_date': DAY,
        'settlement_timezone': 'Asia/Shanghai',
        'station': SCOPE['station'],
        'product': PRODUCT,
    }
    path = M._cache_path(chain.cache, sat_scope, 'sat')
    token = (M.instant(chain.request['as_of_utc']) - M.timedelta(minutes=20)).strftime('%Y%m%d%H')
    local_dt = M.instant(chain.request['as_of_utc']).astimezone(M.ZoneInfo('Asia/Shanghai'))
    retry_slot = f"{token}_{local_dt.minute // 15}"
    M._write_cache(
        path,
        sat_scope,
        'FAILED',
        capture_slot=token,
        retry_slot=retry_slot,
        manifest=None,
        reason='physical_receipt_writer_busy',
    )
    res = run(chain)
    assert res['state'] == 'READY_CANDIDATE'
    assert len(chain.calls) == 1


def test_failed_daily_forecast_recovers_after_30_minute_cooldown_including_legacy_mtime_cache(chain, monkeypatch):
    store = weather.PhysicalSourceStore(chain.tmp_path / 'cooldown-weather', min_free_bytes=0)
    now_box = [DAY + 'T10:05:00Z']
    monkeypatch.setattr(M, 'now_utc', lambda: now_box[0])
    calls = []

    def fail(**kwargs):
        calls.append(now_box[0])
        raise ContractError('mos_capture_deadline')

    # 1) Exhaust 3 attempts at 10:05Z
    chain.clock[0] = DAY + 'T10:05:00Z'
    for _ in range(3):
        with pytest.raises(ContractError, match='mos_capture_deadline'):
            M._forecast(chain.request, SCOPE, store, chain.cache, M.time.monotonic(), fail)
    assert len(calls) == 3

    # 2) 10 minutes later (10:15Z < 30m cooldown): blocked via attempted_at_utc without spending network call
    now_box[0] = DAY + 'T10:15:00Z'
    with pytest.raises(ContractError, match='MOS_SOURCE_D1_DAILY_ATTEMPT_ALREADY_USED'):
        M._forecast(chain.request, SCOPE, store, chain.cache, M.time.monotonic(), fail)
    assert len(calls) == 3

    # 3) 31 minutes later (10:36Z >= 30m cooldown) via attempted_at_utc: retries once; if still failing, resets 30m cooldown
    now_box[0] = DAY + 'T10:36:00Z'
    with pytest.raises(ContractError, match='mos_capture_deadline'):
        M._forecast(chain.request, SCOPE, store, chain.cache, M.time.monotonic(), fail)
    assert len(calls) == 4
    now_box[0] = DAY + 'T10:45:00Z'
    with pytest.raises(ContractError, match='MOS_SOURCE_D1_DAILY_ATTEMPT_ALREADY_USED'):
        M._forecast(chain.request, SCOPE, store, chain.cache, M.time.monotonic(), fail)
    assert len(calls) == 4

    # 4) Strip attempted_at_utc (exact legacy live MMMX FAILED cache schema) and backdate mtime to 10:05Z -> heals to CAPTURED!
    d1_path = M._cache_path(chain.cache, SCOPE, 'd1')
    legacy_doc = json.loads(d1_path.read_text(encoding='utf-8'))
    legacy_doc.pop('content_sha256', None)
    legacy_doc.pop('attempted_at_utc', None)
    d1_path.write_text(json.dumps(sealed(legacy_doc)), encoding='utf-8')
    t_1005 = M.instant(DAY + 'T10:05:00Z').timestamp()
    M.os.utime(d1_path, (t_1005, t_1005))

    now_box[0] = DAY + 'T10:40:00Z'
    chain.clock[0] = DAY + 'T10:40:00Z'

    def succeed(**kwargs):
        calls.append(now_box[0])
        raw = chain.tmp_path / 'recovered-d1.json'
        raw.write_bytes(b'{"recovered":true}')
        facts = deepcopy(chain.forecast['fact']['facts'])
        rec = store.commit(
            raw,
            source_id=facts['source_id'],
            lineage_class=facts['lineage_class'],
            decoder_version=facts['decoder_version'],
            source_role=facts['source_role'],
            remote_object_id=facts['remote_object_id'],
            request_started_at_utc=DAY + 'T10:39:50Z',
            response_completed_at_utc=DAY + 'T10:39:55Z',
            decoded_at_utc=DAY + 'T10:39:56Z',
            quantity=facts['quantity'],
            stations=facts['stations'],
            decoded_values=facts['decoded_values'],
        )
        return {'record': rec}

    key, _, reused = M._forecast(chain.request, SCOPE, store, chain.cache, M.time.monotonic(), succeed)
    assert len(calls) == 5 and reused is False and len(key) == 64
    assert json.loads(d1_path.read_text(encoding='utf-8'))['state'] == 'CAPTURED'


def test_per_station_and_per_product_satellite_publication_grace_windows():
    from datetime import datetime, timezone
    from bayes_basket_target import mos_bayes_runtime as MBR

    cfg_path = Path(__file__).resolve().parents[1] / 'config' / 'trading' / 'mos_bayes_production_v1.json'
    cfg = MBR.load_config(cfg_path)
    assert len(cfg['stations']) == 48
    for st, scope in cfg['stations'].items():
        gmap = scope.get('satellite_publication_grace_minutes')
        assert isinstance(gmap, dict) and scope['satellite_product'] in gmap, st
        if scope.get('fallback_satellite_product'):
            assert scope['fallback_satellite_product'] in gmap, st

    # Himawari-9 L1b (16m aligned with S3 :50 segment arrival)
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='Asia/Shanghai', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 4, 15, tzinfo=timezone.utc),
        sat_product=M.NATIVE_HIMAWARI_L1B_PRODUCT, station_id='ZUUU',
    ) == 1
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='Asia/Shanghai', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 4, 16, tzinfo=timezone.utc),
        sat_product=M.NATIVE_HIMAWARI_L1B_PRODUCT, station_id='ZUUU',
    ) == 0

    # DWD FDv3 (16m) vs DWD EAv4 (20m) vs EUMETSAT IODC (26m; VILK 32m)
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='America/Argentina/Buenos_Aires', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 15, 15, tzinfo=timezone.utc),
        sat_product=M.NATIVE_DWD_FD_PRODUCT, station_id='SAEZ',
    ) == 1
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='America/Argentina/Buenos_Aires', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 15, 16, tzinfo=timezone.utc),
        sat_product=M.NATIVE_DWD_FD_PRODUCT, station_id='SAEZ',
    ) == 0
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='Asia/Kolkata', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 7, 31, tzinfo=timezone.utc),
        sat_product=M.NATIVE_IODC_PRODUCT, station_id='VILK',
    ) == 1
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='Asia/Kolkata', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 7, 32, tzinfo=timezone.utc),
        sat_product=M.NATIVE_IODC_PRODUCT, station_id='VILK',
    ) == 0
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='Europe/Berlin', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 11, 19, tzinfo=timezone.utc),
        sat_product=M.NATIVE_DWD_EA_PRODUCT, station_id='EDDM',
    ) == 1
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='Europe/Berlin', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 11, 20, tzinfo=timezone.utc),
        sat_product=M.NATIVE_DWD_EA_PRODUCT, station_id='EDDM',
    ) == 0
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='Asia/Karachi', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 7, 25, tzinfo=timezone.utc),
        sat_product=M.NATIVE_IODC_PRODUCT, station_id='OPKC',
    ) == 1
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='Asia/Karachi', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 7, 26, tzinfo=timezone.utc),
        sat_product=M.NATIVE_IODC_PRODUCT, station_id='OPKC',
    ) == 0

    # Per-station GOES differentiation: GOES-18 West KLAX (18m) vs GOES-19 East CYYZ/MPMG (20m)
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='America/Los_Angeles', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 20, 17, tzinfo=timezone.utc),
        sat_product=M.NATIVE_GOES_PRODUCT, station_id='KLAX',
    ) == 1
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='America/Los_Angeles', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 20, 18, tzinfo=timezone.utc),
        sat_product=M.NATIVE_GOES_PRODUCT, station_id='KLAX',
    ) == 0
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='America/Panama', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 17, 19, tzinfo=timezone.utc),
        sat_product=M.NATIVE_GOES_PRODUCT, station_id='MPMG',
    ) == 1
    assert M._satellite_lag_override_for_hour(
        event_date='2026-12-09', settlement_timezone='America/Panama', hour=12,
        cutoff_utc_dt=datetime(2026, 12, 9, 17, 20, tzinfo=timezone.utc),
        sat_product=M.NATIVE_GOES_PRODUCT, station_id='MPMG',
    ) == 0

    # Validation rejects invalid grace values fail-closed
    for bad in (0, -5, 61, True, {}, {'unknown_sat': 20}, {M.NATIVE_PRODUCT: 0}):
        with pytest.raises(ContractError, match='MOS_SOURCE_SATELLITE_GRACE_MINUTES_INVALID'):
            M.validate_satellite_publication_grace_minutes(bad)


def test_request_station_grace_override_controls_live_lag_degradation(chain):
    features = ['sw', 'rh', 'dew', 'wind', 'tdev', 'rain', 'phys', 'rmax', 'lowcloud', 'sunahead']
    coef = [.002, .01, .02, .03, .4, -.2, 1., .1, -.3, .05]
    mo_features = ['rh', 'dew', 'wind', 'tdev', 'rain', 'rmax']
    mo_coef = [.01, .02, .03, .4, -.2, .1]
    base_lag2 = chain.tmp_path / 'base_lag2_grace.json'
    base_mo = chain.tmp_path / 'base_mo_grace.json'
    night = chain.tmp_path / 'night_grace.json'
    base_lag2.write_text(json.dumps({
        'schema': 'tmax_composite_shift_v1', 'version': 'base-lag2',
        'fitted_at_utc': '2026-10-09T00:00:00Z', 'window': ['2024-01-01', '2026-10-08'],
        'allow_sat_lag_hours': 2, 'features': features,
        'phys': {'peak_hour': 15, 'fleet_c': .4, 'c': {'ZUUU': .5}},
        'by_hour': {str(h): {'fleet_coef': coef, 'stations': {'ZUUU': {'coef': coef, 'icpt_c': .1, 'resid_sd_c': 1.}}, 't_df': 5} for h in range(24)},
    }))
    base_mo.write_text(json.dumps({
        'schema': 'tmax_composite_shift_v1', 'version': 'base-mo',
        'fitted_at_utc': '2026-10-09T00:00:00Z', 'window': ['2024-01-01', '2026-10-08'],
        'allow_sat_lag_hours': 0, 'features': mo_features,
        'phys': {'peak_hour': 15, 'fleet_c': 0.0, 'c': {'ZUUU': 0.0}},
        'by_hour': {str(h): {'fleet_coef': mo_coef, 'stations': {'ZUUU': {'coef': mo_coef, 'icpt_c': .1, 'resid_sd_c': 1.1}}, 't_df': 5} for h in range(24)},
    }))
    night.write_text(json.dumps({'schema': 'tmax_composite_night_icpt_v1', 'entries': {}}))
    chain.clock[0] = DAY + 'T04:30:00Z'
    pair_lag2 = chain.ms.capture(base_lag2, night)['snapshot']['pair_sha256']
    pair_mo = chain.ms.capture(base_mo, night)['snapshot']['pair_sha256']

    native_records(chain, hours=range(6, 10), at=DAY + 'T09:10:00Z', label='lag1_grace')
    chain.request['model_pair_key'] = pair_lag2
    chain.request['metar_only_model_pair_key'] = pair_mo
    chain.request['satellite_product'] = M.NATIVE_PRODUCT
    chain.request['satellite_publication_grace_minutes'] = {M.NATIVE_PRODUCT: 15}

    # At 10:14 (<15m station override): 1h bridge allowed
    chain.request['as_of_utc'] = DAY + 'T10:14:00Z'
    res_14 = run(chain)
    assert res_14['state'] == 'READY_CANDIDATE'
    assert res_14['satellite_selection']['mode'] == 'PRIMARY_NATIVE'
    assert res_14['prefix']['swr_lag_hours'] == 1

    # At 10:16 (>=15m station override, well before old 35m blanket): degrades to METAR_ONLY
    chain.request['as_of_utc'] = DAY + 'T10:16:00Z'
    res_16 = run(chain)
    assert res_16['state'] == 'READY_CANDIDATE'
    assert res_16['satellite_selection']['mode'] == 'NO_SATELLITE_METAR_ONLY'


def test_dawn_hour6_publication_grace_bridges_empty_swr_without_false_metar_only_drop(chain):
    """At 06:00..06:15 local (before the [05:00, 06:00] pre-dawn satellite fact publishes),
    PRIMARY_NATIVE bridges hour=6 cleanly (swr_lag_hours=1) instead of false-dropping to
    NO_SATELLITE_METAR_ONLY; past grace (>=06:16) without [05:00, 06:00] it degrades honestly."""
    features = ['sw', 'rh', 'dew', 'wind', 'tdev', 'rain', 'phys', 'rmax', 'lowcloud', 'sunahead']
    coef = [.002, .01, .02, .03, .4, -.2, 1., .1, -.3, .05]
    mo_features = ['rh', 'dew', 'wind', 'tdev', 'rain', 'rmax']
    mo_coef = [.01, .02, .03, .4, -.2, .1]
    base_lag2 = chain.tmp_path / 'base_dawn_lag2.json'
    base_mo = chain.tmp_path / 'base_dawn_mo.json'
    night = chain.tmp_path / 'night_dawn.json'
    base_lag2.write_text(json.dumps({
        'schema': 'tmax_composite_shift_v1', 'version': 'base-dawn-lag2',
        'fitted_at_utc': '2026-10-09T00:00:00Z', 'window': ['2024-01-01', '2026-10-08'],
        'allow_sat_lag_hours': 2, 'features': features,
        'phys': {'peak_hour': 15, 'fleet_c': .4, 'c': {'ZUUU': .5}},
        'by_hour': {str(h): {'fleet_coef': coef, 'stations': {'ZUUU': {'coef': coef, 'icpt_c': .1, 'resid_sd_c': 1.}}, 't_df': 5} for h in range(24)},
    }))
    base_mo.write_text(json.dumps({
        'schema': 'tmax_composite_shift_v1', 'version': 'base-dawn-mo',
        'fitted_at_utc': '2026-10-09T00:00:00Z', 'window': ['2024-01-01', '2026-10-08'],
        'allow_sat_lag_hours': 0, 'features': mo_features,
        'phys': {'peak_hour': 15, 'fleet_c': 0.0, 'c': {'ZUUU': 0.0}},
        'by_hour': {str(h): {'fleet_coef': mo_coef, 'stations': {'ZUUU': {'coef': mo_coef, 'icpt_c': .1, 'resid_sd_c': 1.1}}, 't_df': 5} for h in range(24)},
    }))
    night.write_text(json.dumps({'schema': 'tmax_composite_night_icpt_v1', 'entries': {}}))
    chain.clock[0] = DAY + 'T04:30:00Z'
    pair_lag2 = chain.ms.capture(base_lag2, night)['snapshot']['pair_sha256']
    pair_mo = chain.ms.capture(base_mo, night)['snapshot']['pair_sha256']
    chain.clock[0] = DAY + 'T06:04:00Z'

    # Zero satellite facts committed yet for event_date at 06:04 local
    chain.request['model_pair_key'] = pair_lag2
    chain.request['metar_only_model_pair_key'] = pair_mo
    chain.request['satellite_product'] = M.NATIVE_HIMAWARI_L1B_PRODUCT
    chain.request['satellite_publication_grace_minutes'] = {M.NATIVE_HIMAWARI_L1B_PRODUCT: 16}

    chain.request['as_of_utc'] = DAY + 'T06:04:00Z'
    res_04 = run(chain)
    assert res_04['state'] == 'READY_CANDIDATE', (res_04.get('reasons'), res_04.get('attempts'))
    assert res_04['prefix']['hour'] == 6
    assert res_04['satellite_selection']['mode'] == 'PRIMARY_NATIVE'
    assert res_04['prefix']['swr_lag_hours'] == 1

    # Past 16m grace at 06:18 local with [05:00, 06:00] still absent: degrades honestly to METAR_ONLY
    chain.request['as_of_utc'] = DAY + 'T06:18:00Z'
    res_18 = run(chain)
    assert res_18['state'] == 'READY_CANDIDATE', res_18
    assert res_18['prefix']['hour'] == 6
    assert res_18['satellite_selection']['mode'] == 'NO_SATELLITE_METAR_ONLY'





