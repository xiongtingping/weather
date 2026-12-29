"""Temporary SQLite scopes, real MOS math, and an isolated writer handoff.

No production database, service, network transport, or scheduler thread is used.
"""
from concurrent.futures import Future
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import threading
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from bayes_basket_target import mos_bayes_runtime as R
from bayes_basket_target import mos_bayes_materializer as M
from bayes_basket_target.contracts import ContractError,ProbabilityEnvelope,P0_MOS_POSTERIOR_VERSION,content_sha256
from bayes_basket_target.mos_increment_likelihood import GEOMETRY_VERSION
from bayes_basket_target.physical_increment_evidence import sealed,verify

DAY='2026-10-10'


def at(hour,minute=0,second=0):return f'{DAY}T{hour:02d}:{minute:02d}:{second:02d}Z'


def reseal(doc,**changes):return sealed({k:v for k,v in deepcopy(doc).items() if k!='content_sha256'}|changes)


def insert_envelope(conn,envelope,created):
    raw=envelope.to_dict();row={k:v for k,v in raw.items() if k not in {'schema','bucket_ordinals','probabilities','lineage'}}
    row.update({k+'_json':json.dumps(raw[k],sort_keys=True,separators=(',',':')) for k in ('bucket_ordinals','probabilities','lineage')})
    row.update(envelope_id=envelope.checkpoint_id,state='COMMITTED',content_sha256=envelope.content_sha256,created_at=created)
    conn.execute('INSERT INTO basket_probability_envelope('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',tuple(row.values()))


@pytest.fixture
def scope(tmp_path,monkeypatch):
    root=ProbabilityEnvelope.from_mapping({'stage':'P0','checkpoint_id':'root-1','station_id':'ZUUU','event_date':DAY,
        'settlement_timezone':'UTC','decision_at_utc':at(5),'fresh_until_utc':at(23),
        'bucket_ordinals':{'20':0,'21':1,'22':2},'probabilities':{'20':.7,'21':.2,'22':.1},
        'posterior_version':'daily-v1','posterior_sha256':'a'*64,'bridge_sha256':'b'*64,
        'lineage':{'bucket_intervals_c_json':json.dumps({'20':[19.5,20.5],'21':[20.5,21.5],'22':[21.5,22.5]})}})
    committed=at(5,1)
    facts={'canonical_observation_event_id':'obs-1','canonical_observation_sha256':'c'*64,
        'canonical_observation_committed_at':at(10,1),'hard_bound_id':f'ZUUU:{DAY}:AWC:obs-1',
        'source_lane':'AWC','report_type':'METAR','reported_high_c':'20.5',
        'metar_trajectory_running_high_c':'20.5','metar_trajectory_hard_bound_c':'20.5',
        'settlement_timezone':'UTC'}
    side=ProbabilityEnvelope.from_mapping(root.to_dict()|{'stage':'P1','checkpoint_id':'legacy-sidecar',
        'decision_at_utc':at(10,2),'posterior_version':'p1_joint_likelihood_legacy',
        'probabilities':{'20':.01,'21':.89,'22':.1},'lineage':dict(root.lineage,**facts,
            p0_root_content_sha256=root.content_sha256,p0_root_checkpoint_id=root.checkpoint_id)})
    bound={'station_id':'ZUUU','event_date':DAY,'settlement_timezone':'UTC','selected_source_lane':'awc',
        'observed_max_c':20.5,'max_observation_id':'obs-1','updated_at':at(10,2),'winner_token':'one'}
    obs={'observation_id':'obs-1','station_id':'ZUUU','source_lane':'awc','report_type':'METAR',
        'reported_temperature_c':20.5,'raw_sha256':'c'*64,'canonical_committed_at':at(10,1)}
    effective=sealed({'schema':M.EFFECTIVE_SCHEMA,'mode':M.MODE,'night_intercept_applied':False,
        'm18_state':'EXPLICITLY_EXCLUDED_BY_BASE_ONLY_MODE','night_document_is_model_input':False,
        'empty_night_source_evidence_created':False,'selected_entry_key':None,'selected_entry_content_sha256':None,
        'station_id':'ZUUU','event_date':DAY,'hour':10,'as_of_utc':at(10,10),'computed_at_utc':at(10,11),
        'state':'RESOLVED_CANDIDATE','missing':[],'source_available_at_utc':at(4),'base_fitted_at_utc':at(3),
        'base_raw_sha256':'1'*64,'base_fit_content_sha256':'2'*64})
    prefix=sealed({'schema':M.PREFIX_SCHEMA,'state':'READY_CANDIDATE','complete_prefix_verified':True,
        'physical_calculation_verified':True,'station_id':'ZUUU','event_date':DAY,'hour':10,'as_of_utc':at(10,10),
        'computed_at_utc':at(10,11),'delta_total_c':2.,'forecast_tmax_c':20.,'effective_model':effective,
        'p0_reference_content_sha256':M._root_reference(root,committed)['content_sha256']})
    source=sealed({'schema':'mos_production_source_scope_v1','state':'READY_CANDIDATE','prefix':prefix,
        'writes_ssot':False,'serving_eligible':False,'formal_oos_eligible':False})
    params={'intercept_c':0.,'residual_slope':1.,'prior_offset_slope':.2,'noise_sd_c':1.2}
    artifact=sealed({'schema':M.ARTIFACT_SCHEMA,'model_id':'runtime-bound-test','parameters_by_phase':{p:params for p in M.PHASES},
        'frozen_base_raw_sha256':'1'*64,'frozen_base_content_sha256':'2'*64,'geometry_version':GEOMETRY_VERSION,
        'probability_floor':.001,'delta_kind':'mos_total','mos_variant':M.MODE,'temperature_unit':'degC',
        'source_audit_content_sha256':'3'*64,'available_at_utc':at(7),'activation':{'mode':'explicit_user_override',
            'charter':285,'authorized_at_utc':at(6),'authorization_text':M.AUTHORIZATION_TEXT,'formal_oos_rows':0}})
    target=tmp_path/'target.db';archive=tmp_path/'archive.db'
    conn=sqlite3.connect(target);conn.row_factory=sqlite3.Row
    conn.execute('CREATE TABLE basket_probability_envelope (envelope_id TEXT PRIMARY KEY,stage TEXT,checkpoint_id TEXT,station_id TEXT,event_date TEXT,'
        'settlement_timezone TEXT,decision_at_utc TEXT,fresh_until_utc TEXT,bucket_ordinals_json TEXT,probabilities_json TEXT,lineage_json TEXT,'
        'posterior_version TEXT,posterior_sha256 TEXT,bridge_sha256 TEXT,state TEXT,content_sha256 TEXT,created_at TEXT)')
    insert_envelope(conn,root,committed);insert_envelope(conn,side,at(10,2));conn.commit()
    with sqlite3.connect(archive) as ac:
        ac.execute('CREATE TABLE reported_trajectory_canonical_station_day_bounds (station_id TEXT,event_date TEXT,settlement_timezone TEXT,'
            'selected_source_lane TEXT,observed_max_c REAL,max_observation_id TEXT,updated_at TEXT,winner_token TEXT,PRIMARY KEY(station_id,event_date))')
        ac.execute('INSERT INTO reported_trajectory_canonical_station_day_bounds VALUES(?,?,?,?,?,?,?,?)',tuple(bound.values()))
        ac.execute('CREATE TABLE reported_trajectory_observations (observation_id TEXT PRIMARY KEY,station_id TEXT,source_lane TEXT,'
            'report_type TEXT,reported_temperature_c REAL,raw_sha256 TEXT,canonical_committed_at TEXT)')
        ac.execute('INSERT INTO reported_trajectory_observations VALUES(?,?,?,?,?,?,?)',tuple(obs.values()))
    config=tmp_path/'config.json';config.write_text('{}')
    runtime=tmp_path/'runtime';runtime.mkdir()
    monkeypatch.setattr(R,'DEFAULT_TARGET_DB',target);monkeypatch.setattr(R,'SHARED_LIVE_DB',archive)
    monkeypatch.setattr(R,'CONFIG',config);monkeypatch.setattr(R,'RUNTIME',runtime)
    monkeypatch.setattr(R,'_RUNTIME',None)
    original_connect=sqlite3.connect
    def only_temporary_databases(database,*args,**kwargs):
        name=str(database)
        if name!=':memory:':
            path=Path(unquote(name[5:].split('?',1)[0]) if name.startswith('file:') else name).resolve()
            assert path==tmp_path or tmp_path in path.parents,'runtime test attempted non-temporary database: '+str(path)
        return original_connect(database,*args,**kwargs)
    monkeypatch.setattr(sqlite3,'connect',only_temporary_databases)
    bound_validator=R.assert_canonical_bound_unchanged
    monkeypatch.setattr(R,'assert_canonical_bound_unchanged',
        lambda result,*,at_utc:bound_validator(result,at_utc=at_utc,archive_db=archive))
    s=SimpleNamespace(root=root,committed=committed,side=side,facts=facts,bounds=bound,source=source,artifact=artifact,
        conn=conn,target=target,archive=archive,runtime=runtime,tmp_path=tmp_path)
    yield s
    conn.close()


def result_for(scope,*,decision=at(10,12),delta=2.):
    facts=dict(scope.facts)
    source=reseal(scope.source,prefix=reseal(scope.source['prefix'],delta_total_c=delta))
    return R.build_result(scope.root,scope.committed,facts,scope.bounds,source,scope.artifact,decision_at_utc=decision)


def resident_with(scope,result):
    resident=SimpleNamespace(ready={'ZUUU':result},pending={},last={},errors={},lock=threading.Lock())
    R._RUNTIME=resident
    return resident


def handoff(scope,materializer=None,*,at_utc=at(10,12,30)):
    calls=[]
    def capture(conn,envelope,**kwargs):calls.append((conn,envelope,kwargs));return {'checkpoint_id':envelope.checkpoint_id}
    receipts=R.writer_handoff(scope.conn,created_at_utc=at_utc,materializer=materializer or capture)
    return receipts,calls


def test_read_scope_reads_only_exact_committed_root_and_canonical_archive_facts_without_legacy_p1(scope):
    # Track 3A: legacy P1 sidecar is NOT required; delete it completely and verify read_scope still works.
    scope.conn.execute("DELETE FROM basket_probability_envelope WHERE stage='P1'")
    scope.conn.commit()
    root,committed,facts,bounds=R.read_scope(scope.target,scope.archive,'ZUUU',DAY,at(10,10))
    assert root.to_dict()==scope.root.to_dict() and committed==scope.committed and bounds==scope.bounds
    assert facts==scope.facts
    assert 'probabilities' not in facts and 'posterior_version' not in facts
    assert all(isinstance(v,str) for v in facts.values())


@pytest.mark.parametrize('mutation,reason',[
    ('no_root','p0_missing'),('root_commit_late','committed_after_cut'),('root_hash','hash_mismatch'),
    ('bound_missing','bounds_missing'),('bound_timezone','bounds_invalid'),('bound_late','bounds_invalid'),
    ('obs_missing','observation_missing'),('obs_high','observation_mismatch'),
    ('obs_lane','observation_mismatch'),('obs_late','observation_mismatch')])
def test_read_scope_never_accepts_late_or_conflicting_canonical_inputs(scope,mutation,reason):
    conn=scope.conn
    if mutation=='no_root':conn.execute("DELETE FROM basket_probability_envelope WHERE stage='P0'")
    if mutation=='root_commit_late':conn.execute("UPDATE basket_probability_envelope SET created_at=? WHERE stage='P0'",(at(10,10,1),))
    if mutation=='root_hash':conn.execute("UPDATE basket_probability_envelope SET content_sha256=? WHERE stage='P0'",('f'*64,))
    conn.commit()
    with sqlite3.connect(scope.archive) as ac:
        if mutation=='bound_missing':ac.execute('DELETE FROM reported_trajectory_canonical_station_day_bounds')
        if mutation=='bound_timezone':ac.execute("UPDATE reported_trajectory_canonical_station_day_bounds SET settlement_timezone='Asia/Shanghai'")
        if mutation=='bound_late':ac.execute('UPDATE reported_trajectory_canonical_station_day_bounds SET updated_at=?',(at(10,10,1),))
        if mutation=='obs_missing':ac.execute('DELETE FROM reported_trajectory_observations')
        if mutation=='obs_high':ac.execute('UPDATE reported_trajectory_canonical_station_day_bounds SET observed_max_c=21.5')
        if mutation=='obs_lane':ac.execute("UPDATE reported_trajectory_canonical_station_day_bounds SET selected_source_lane='IEM'")
        if mutation=='obs_late':ac.execute('UPDATE reported_trajectory_observations SET canonical_committed_at=?',(at(10,10,1),))
    with pytest.raises(ContractError,match=reason):R.read_scope(scope.target,scope.archive,'ZUUU',DAY,at(10,10))


def test_build_result_masks_hard_bound_and_preserves_exact_root_scope(scope):
    result=result_for(scope);verify(result,'mos_bayes_runtime_result_v1')
    env=ProbabilityEnvelope.from_mapping(result['envelope'])
    assert env.posterior_version==P0_MOS_POSTERIOR_VERSION and env.probabilities['20']==0.
    assert env.lineage['p0_root_content_sha256']==scope.root.content_sha256
    assert result['canonical_bounds_row']==scope.bounds
    assert result['hard_bound_reference']['canonical_bounds_content_sha256']==content_sha256(scope.bounds)
    assert result['hard_bound_reference']['excluded_buckets']==['20']
    M.assert_mos_execution_evidence(env.lineage,envelope=env,p0_root=scope.root)


def test_legacy_probabilities_are_not_a_numerical_input(scope):
    first=result_for(scope)
    scope.conn.execute("DELETE FROM basket_probability_envelope WHERE stage='P1'")
    changed=ProbabilityEnvelope.from_mapping(scope.side.to_dict()|{'probabilities':{'20':.98,'21':.01,'22':.01}})
    insert_envelope(scope.conn,changed,at(10,2));scope.conn.commit()
    root,committed,facts,bounds=R.read_scope(scope.target,scope.archive,'ZUUU',DAY,at(10,10))
    actual=R.build_result(root,committed,facts,bounds,scope.source,scope.artifact,decision_at_utc=at(10,12))
    assert actual['envelope']==first['envelope']


def test_build_result_refuses_missing_or_late_source_and_wrong_root(scope):
    with pytest.raises(ContractError,match='source_not_ready'):
        R.build_result(scope.root,scope.committed,scope.facts,scope.bounds,{'state':'WAITING_EVIDENCE'},scope.artifact,decision_at_utc=at(10,12))
    with pytest.raises(ContractError,match='clock_invalid'):
        R.build_result(scope.root,scope.committed,scope.facts,scope.bounds,scope.source,scope.artifact,decision_at_utc=at(10,10))
    altered=ProbabilityEnvelope.from_mapping(scope.root.to_dict()|{'checkpoint_id':'new-root'})
    with pytest.raises(ContractError,match='root_scope_mismatch'):
        R.build_result(altered,scope.committed,scope.facts,scope.bounds,scope.source,scope.artifact,decision_at_utc=at(10,12))


def test_writer_commits_only_current_precomputed_result_and_pops_it_once(scope):
    result=result_for(scope);resident=resident_with(scope,result)
    receipts,calls=handoff(scope)
    assert len(receipts)==len(calls)==1 and calls[0][0] is scope.conn
    assert calls[0][1].to_dict()==result['envelope']
    assert not resident.ready and not resident.errors
    assert handoff(scope)==([],[])


def test_writer_rejects_superseded_root_without_calling_materializer(scope):
    resident=resident_with(scope,result_for(scope))
    root=ProbabilityEnvelope.from_mapping(scope.root.to_dict()|{'checkpoint_id':'root-2','decision_at_utc':at(10,12)})
    insert_envelope(scope.conn,root,at(10,12,1));scope.conn.commit()
    receipts,calls=handoff(scope)
    assert receipts==calls==[] and not resident.ready
    assert 'root_superseded' in resident.errors['ZUUU'] and resident.last['ZUUU']==0


@pytest.mark.parametrize('mutation',['high','lane','token','updated_at'])
def test_writer_rejects_canonical_winner_change_before_any_ssot_mutation(scope,mutation):
    resident=resident_with(scope,result_for(scope));before=scope.conn.total_changes
    with sqlite3.connect(scope.archive) as ac:
        if mutation=='high':ac.execute('UPDATE reported_trajectory_canonical_station_day_bounds SET observed_max_c=21.5')
        if mutation=='lane':ac.execute("UPDATE reported_trajectory_canonical_station_day_bounds SET selected_source_lane='IEM'")
        if mutation=='token':ac.execute("UPDATE reported_trajectory_canonical_station_day_bounds SET winner_token='two'")
        if mutation=='updated_at':ac.execute('UPDATE reported_trajectory_canonical_station_day_bounds SET updated_at=?',(at(10,12,31),))
    receipts,calls=handoff(scope)
    assert receipts==calls==[] and scope.conn.total_changes==before
    assert not resident.ready and resident.last['ZUUU']==0
    assert 'bound' in resident.errors['ZUUU'] or 'winner' in resident.errors['ZUUU']


@pytest.mark.parametrize('mutation',['id','hash','high'])
def test_writer_rejects_newer_observation_sidecar_even_when_root_is_unchanged(scope,mutation):
    resident=resident_with(scope,result_for(scope));doc=scope.side.to_dict()
    doc.update(checkpoint_id='new-sidecar',decision_at_utc=at(10,12,15))
    if mutation=='id':doc['lineage']['canonical_observation_event_id']='obs-new'
    if mutation=='hash':doc['lineage']['canonical_observation_sha256']='f'*64
    if mutation=='high':doc['lineage']['reported_high_c']='21.5'
    insert_envelope(scope.conn,ProbabilityEnvelope.from_mapping(doc),at(10,12,20));scope.conn.commit()
    receipts,calls=handoff(scope)
    assert receipts==calls==[] and not resident.ready
    assert any(part in resident.errors['ZUUU'] for part in ('sidecar','observation','hard_fact'))


def test_writer_never_consumes_a_result_decided_after_commit_clock(scope):
    resident=resident_with(scope,result_for(scope,decision=at(10,15)))
    receipts,calls=handoff(scope)
    assert receipts==calls==[] and not resident.ready
    assert resident.errors['ZUUU']


def test_writer_future_evidence_expiry_has_no_generic_p1_grace(scope):
    resident=resident_with(scope,result_for(scope));receipts,calls=handoff(scope,at_utc=at(13))
    assert receipts==calls==[] and 'expired' in resident.errors['ZUUU']


def test_writer_compare_and_pop_preserves_concurrently_replaced_ready_result(scope):
    first=result_for(scope);next_result=result_for(scope,decision=at(10,13),delta=1.)
    resident=resident_with(scope,first)
    def replace(conn,env,**kwargs):
        with resident.lock:resident.ready['ZUUU']=next_result
        return {'committed':env.checkpoint_id}
    receipts,_=handoff(scope,materializer=replace)
    assert len(receipts)==1 and resident.ready['ZUUU']==next_result


def test_writer_materialization_failure_discards_only_matching_ready_result(scope):
    first=result_for(scope);next_result=result_for(scope,decision=at(10,13),delta=1.)
    resident=resident_with(scope,first)
    def fail(conn,env,**kwargs):
        with resident.lock:resident.ready['ZUUU']=next_result
        raise ContractError('temporary materialization failure')
    receipts,_=handoff(scope,materializer=fail)
    assert not receipts and resident.ready['ZUUU']==next_result
    assert resident.errors['ZUUU']=='temporary materialization failure'


@pytest.mark.parametrize('value',[None,[],{}, {'content_sha256':'0'*64}])
def test_malformed_ready_item_never_escapes_into_the_production_writer(scope,value):
    resident=resident_with(scope,value)
    receipts,calls=handoff(scope)
    assert receipts==calls==[] and not resident.ready and resident.errors['ZUUU']


class Pool:
    def __init__(self):self.calls=[]
    def submit(self,function,*args):
        future=Future();self.calls.append((function,args,future));return future


def scheduler(config):
    resident=R.ResidentMOS.__new__(R.ResidentMOS)
    resident.config=config;resident.ready={};resident.pending={};resident.last={};resident.errors={}
    resident.status_identity=None;resident.last_status=0.
    resident.lock=threading.Lock();resident.pool=Pool()
    return resident


def test_quota_rebuild_is_single_background_process_and_reports_failure(monkeypatch):
    from bayes_basket_target.physical_source_receipts import PhysicalSourceStore
    resident=scheduler({'stations':{}});resident.quota_rebuild=None
    clock=[1000.];monkeypatch.setattr(R.time,'monotonic',lambda:clock[0])
    ready=[False];launched=[]
    class Process:
        code=None
        def poll(self):return self.code
    def launch(*args,**kwargs):
        proc=Process();launched.append((proc,args,kwargs));return proc
    monkeypatch.setattr(PhysicalSourceStore,'quota_cache_ready',lambda self:ready[0])
    monkeypatch.setattr(R.subprocess,'Popen',launch)
    resident._maintain_physical_quota();resident._maintain_physical_quota()
    assert len(launched)==1 and resident.quota_rebuild is launched[0][0]
    launched[0][0].code=1
    resident._maintain_physical_quota()
    assert resident.errors['physical_quota_rebuild']=='exit:1'
    assert resident.quota_rebuild is None and len(launched)==1
    resident._maintain_physical_quota()
    assert len(launched)==1
    ready[0]=True;resident._maintain_physical_quota()
    assert 'physical_quota_rebuild' not in resident.errors
    ready[0]=False
    clock[0]+=300;resident._maintain_physical_quota()
    assert len(launched)==2
    launched[1][0].code=0;ready[0]=True
    resident._maintain_physical_quota()
    assert 'physical_quota_rebuild' not in resident.errors


def test_poll_has_only_two_read_workers_and_restart_recomputes_queue(scope,monkeypatch):
    monkeypatch.setattr(R.time,'monotonic',lambda:1000.)
    config={'stations':{'ZUUU':{},'ZBAA':{},'ZSPD':{}}}
    resident=scheduler(config);resident.poll()
    assert len(resident.pending)==len(resident.pool.calls)==2
    resident.poll();assert len(resident.pool.calls)==2
    resident.pool.calls[0][2].set_result(result_for(scope));resident.poll()
    assert len(resident.ready)==1 and len(resident.pending)==2 and len(resident.pool.calls)==3
    status=json.loads((scope.runtime/'status.json').read_text())
    assert status['writes_ssot'] is False and status['posterior_version']==P0_MOS_POSTERIOR_VERSION
    restarted=scheduler(config);restarted.poll()
    assert not restarted.ready and len(restarted.pending)==2


def test_poll_late_capture_failure_retries_after_one_minute_without_spinning(scope,monkeypatch):
    clock=[1000.];monkeypatch.setattr(R.time,'monotonic',lambda:clock[0])
    resident=scheduler({'stations':{'ZUUU':{}}});resident.poll()
    resident.pool.calls[0][2].set_exception(ContractError('receipt after cutoff'));resident.poll()
    assert not resident.pending and len(resident.pool.calls)==1
    assert 'receipt after cutoff' in resident.errors['ZUUU']
    clock[0]+=59.999;resident.poll();assert len(resident.pool.calls)==1
    clock[0]+=.001;resident.poll();assert len(resident.pool.calls)==2


def test_persisted_evidence_is_content_addressed_and_tamper_rejected(scope):
    result=result_for(scope);R._persist_evidence(result,scope.runtime)
    path=scope.runtime/'evidence'/(result['content_sha256']+'.json');before=path.stat().st_mtime_ns
    R._persist_evidence(result,scope.runtime)
    assert path.stat().st_mtime_ns==before
    path.write_text('{}')
    with pytest.raises(ContractError,match='conflict'):R._persist_evidence(result,scope.runtime)


def fake_source_job(scope,monkeypatch,*,source=None,during_wait=None):
    from bayes_basket_target import mos_bayes_activation as activation
    config={'stations':{'ZUUU':{'settlement_timezone':'UTC','satellite_product':'jaxa_himawari_l3_swr'}},
        'artifact_path':'test-artifact.json','source_audit_path':'test-source-audit.json',
        'artifact_content_sha256':scope.artifact['content_sha256'],'model_pair_key':'4'*64}
    times=iter((at(10,10),at(10,12)));requests=[]
    monkeypatch.setattr(R,'now_utc',lambda:next(times))
    monkeypatch.setattr(activation,'load_activation_package',lambda *a,**k:{'artifact':scope.artifact})
    response=scope.source if source is None else source
    class Process:
        def __init__(self,command,**kwargs):
            self.output=kwargs['stdout'];self.returncode=None
            requests.append(json.loads(Path(command[2]).read_text()))
            assert kwargs['start_new_session'] is True
        def wait(self,timeout):
            assert timeout==95
            if during_wait:during_wait()
            self.output.write(json.dumps(response).encode());self.output.flush();self.returncode=0
            return 0
    monkeypatch.setattr(R.subprocess,'Popen',Process)
    def run():return R.compute_scope(config,'ZUUU',target_db=scope.target,archive_db=scope.archive,
        runtime_root=scope.runtime,allow_network=False)
    return run,requests


def test_compute_scope_binds_real_committed_root_and_actual_cutoff_to_source_request(scope,monkeypatch):
    run,requests=fake_source_job(scope,monkeypatch)
    result=run()
    assert len(requests)==1
    assert requests[0]['as_of_utc']==at(10,10) and requests[0]['p0_committed_at_utc']==scope.committed
    assert requests[0]['p0_content_sha256']==scope.root.content_sha256 and requests[0]['p0_envelope']==scope.root.to_dict()
    assert requests[0]['allow_network'] is False
    assert result['envelope']==result_for(scope)['envelope']
    assert (scope.runtime/'evidence'/(result['content_sha256']+'.json')).exists()
    assert not list(scope.runtime.glob('scope-*'))


def test_p0_replacement_during_read_executor_job_cannot_be_committed_by_writer(scope,monkeypatch):
    def replace():
        root=ProbabilityEnvelope.from_mapping(scope.root.to_dict()|{'checkpoint_id':'root-during-source','decision_at_utc':at(10,11)})
        insert_envelope(scope.conn,root,at(10,11,1));scope.conn.commit()
    run,_=fake_source_job(scope,monkeypatch,during_wait=replace)
    result=run();assert result['root_content_sha256']==scope.root.content_sha256
    resident=resident_with(scope,result);receipts,calls=handoff(scope)
    assert receipts==calls==[] and 'root_superseded' in resident.errors['ZUUU']


def test_winner_replacement_during_executor_source_job_cannot_reach_writer(scope,monkeypatch):
    def replace():
        with sqlite3.connect(scope.archive) as ac:
            ac.execute("UPDATE reported_trajectory_canonical_station_day_bounds SET winner_token='during-source',updated_at=?",(at(10,11),))
    run,_=fake_source_job(scope,monkeypatch,during_wait=replace)
    result=run();resident=resident_with(scope,result)
    receipts,calls=handoff(scope)
    assert receipts==calls==[] and 'bound' in resident.errors['ZUUU']


def test_source_job_cannot_move_the_requested_as_of_forward(scope,monkeypatch):
    old=scope.source['prefix'];effective=reseal(old['effective_model'],as_of_utc=at(10,11))
    source=reseal(scope.source,prefix=reseal(old,as_of_utc=at(10,11),effective_model=effective))
    run,_=fake_source_job(scope,monkeypatch,source=source)
    with pytest.raises(ContractError,match='cutoff|as_of|clock'):run()


def test_source_scope_hash_tamper_is_rejected_before_minting(scope,monkeypatch):
    source=deepcopy(scope.source);source['writes_ssot']=True
    run,_=fake_source_job(scope,monkeypatch,source=source)
    with pytest.raises(ContractError,match='hash'):run()


def test_poll_native_satellite_missing_backs_off_five_minutes(scope,monkeypatch):
    clock=[1000.];monkeypatch.setattr(R.time,'monotonic',lambda:clock[0])
    resident=scheduler({'stations':{'ZUUU':{}}});resident.poll()
    resident.pool.calls[0][2].set_exception(
        ContractError('mos_runtime_source_wait:MOS_SOURCE_NATIVE_SATELLITE_MISSING'))
    resident.poll()
    assert not resident.pending and len(resident.pool.calls)==1
    clock[0]+=299.9;resident.poll();assert len(resident.pool.calls)==1
    clock[0]+=.2;resident.poll();assert len(resident.pool.calls)==2


def test_cache_directory_lock_waits_for_peer_and_fails_closed_on_timeout(tmp_path):
    import fcntl,os,time as _time
    from bayes_basket_target import mos_production_sources as S
    lock_file=tmp_path/'.cache-quota.lock'
    fd=os.open(lock_file,os.O_RDWR|os.O_CREAT,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(ContractError,match='MOS_SOURCE_CACHE_BUSY'):
            with S._cache_directory_lock(tmp_path,wait_seconds=0.05):
                pass
        def release():
            _time.sleep(0.06)
            fcntl.flock(fd,fcntl.LOCK_UN)
        t=threading.Thread(target=release);t.start()
        try:
            with S._cache_directory_lock(tmp_path,wait_seconds=1.0):
                acquired=True
            assert acquired is True
        finally:
            t.join()
    finally:
        os.close(fd)


def test_build_result_records_explicit_iodc_fallback_lineage_and_passes_audit(scope):
    sel={
        'mode':'FALLBACK_REPUBLISHER',
        'configured_primary_product':'jaxa_himawari_l3_swr',
        'selected_product':'eumetsat_lsa_saf_iodc',
        'selected_source_id':'OPEN_METEO_SATELLITE_EUMETSAT_LSA_SAF_IODC',
        'selected_lineage_class':'aggregator_republisher',
        'fallback_reason':'MOS_SOURCE_NATIVE_SATELLITE_MISSING',
    }
    facts=dict(scope.facts,p1_state_refresh_of_checkpoint_id=scope.side.checkpoint_id)
    source=reseal(scope.source,satellite_selection=sel)
    result=R.build_result(scope.root,scope.committed,facts,scope.bounds,source,scope.artifact,decision_at_utc=at(10,12))
    env=ProbabilityEnvelope.from_mapping(result['envelope'])
    assert env.lineage['mos_satellite_source_mode']=='FALLBACK_REPUBLISHER'
    assert env.lineage['mos_satellite_primary_product']=='jaxa_himawari_l3_swr'
    assert env.lineage['mos_satellite_selected_product']=='eumetsat_lsa_saf_iodc'
    assert env.lineage['mos_satellite_lineage_class']=='aggregator_republisher'
    assert env.lineage['mos_satellite_fallback_reason']=='MOS_SOURCE_NATIVE_SATELLITE_MISSING'
    M.assert_mos_execution_evidence(env.lineage,envelope=env,p0_root=scope.root)
    from bayes_basket_target.station_day_board import _p1_brief
    brief=_p1_brief({'version':env.posterior_version,'lineage':env.lineage})
    assert brief['satellite_source_mode']=='FALLBACK_REPUBLISHER'
    assert brief['satellite_selected_product']=='eumetsat_lsa_saf_iodc'
    assert brief['satellite_primary_product']=='jaxa_himawari_l3_swr'


def test_load_config_accepts_explicit_fallback_and_rejects_invalid_fallback(tmp_path):
    base=json.loads((Path(__file__).resolve().parents[1]/'config/trading/mos_bayes_production_v1.json').read_text())
    loaded=R.load_config(Path(__file__).resolve().parents[1]/'config/trading/mos_bayes_production_v1.json')
    for station in ('WMKK', 'WSSS', 'ZGGG', 'ZGSZ', 'ZHHH', 'ZUCK', 'ZUUU'):
        assert loaded['stations'][station]['satellite_product']=='himawari_l1b_heliosat_v1'
        assert loaded['stations'][station]['fallback_satellite_product']=='lsa_saf_iodc_mdssftd'
    for station in ('ZBAA', 'ZSQD', 'ZSPD', 'RCSS', 'RPLL', 'RKSI', 'RKPK', 'RJTT'):
        assert loaded['stations'][station]['satellite_product']=='himawari_l1b_heliosat_v1'
        assert loaded['stations'][station]['fallback_satellite_product']=='jaxa_himawari_l3_swr'
    assert loaded['stations']['NZWN']['satellite_product']=='himawari_l1b_heliosat_v1'
    assert loaded['stations']['NZWN']['fallback_satellite_product']=='noaa_goes_abi_l2_dsrf'
    for station in ('CYYZ', 'KATL', 'KDEN', 'KLAX', 'KLGA', 'KORD', 'KSEA', 'KSFO', 'MMMX', 'MPMG', 'SAEZ', 'SBGR'):
        assert loaded['stations'][station]['satellite_product']=='noaa_goes_abi_l2_dsrf'
    good=deepcopy(base);good.pop('content_sha256',None)
    good['stations']['ZUUU']['fallback_satellite_product']='eumetsat_lsa_saf_iodc'
    good['stations']['ZUUU']['satellite_publication_grace_minutes']['eumetsat_lsa_saf_iodc']=35
    pg=tmp_path/'good.json';pg.write_text(json.dumps(sealed(good)))
    assert R.load_config(pg)['stations']['ZUUU']['fallback_satellite_product']=='eumetsat_lsa_saf_iodc'
    bad=deepcopy(base);bad.pop('content_sha256',None)
    bad['stations']['ZUUU']['fallback_satellite_product']='himawari_l1b_heliosat_v1'
    p=tmp_path/'bad.json';p.write_text(json.dumps(sealed(bad)))
    with pytest.raises(ContractError,match='station_scope_invalid'):
        R.load_config(p)


def test_production_sources_fallback_republisher_cannot_rewind_behind_fresh_metar_only(scope, tmp_path, monkeypatch):
    from bayes_basket_target import mos_production_sources as S
    from bayes_basket_target.mos_model_snapshots import ModelSnapshotStore
    from bayes_basket_target.physical_source_receipts import PhysicalSourceStore

    # UTC timezone in scope fixture: 14:45 local == 14:45 UTC on DAY; primary JAXA missing, IODC only complete to h=13, METAR-only complete to h=14.
    as_of = at(14, 45)
    monkeypatch.setattr(S, 'station_coordinates', lambda _s: {'latitude': 30.58, 'longitude': 103.95})
    monkeypatch.setattr(S, 'freeze_base_model_reference', lambda _st, pk, **k: {'schema': 'base', 'source_pair_sha256': pk, 'content_sha256': pk})
    monkeypatch.setattr(S, '_forecast', lambda *a, **k: ('f'*64, {'dummy': True}, True))
    monkeypatch.setattr(S, 'validate_record', lambda *a, **k: None)
    monkeypatch.setattr(S, '_awc', lambda *a, **k: {'schema': 'awc'})
    monkeypatch.setattr(S, 'now_utc', lambda: at(14, 46))
    monkeypatch.setattr(S, '_native_satellite', lambda *a, **k: (_ for _ in ()).throw(ContractError('MOS_SOURCE_NATIVE_SATELLITE_MISSING')))
    monkeypatch.setattr(S, '_republisher_satellite', lambda *a, **k: (['k_iodc'], {'product': 'eumetsat_lsa_saf_iodc', 'source_id': S.SOURCE_IDS['eumetsat_lsa_saf_iodc'], 'lineage_class': 'aggregator_republisher'}))

    def fake_prefix(**kw):
        h = kw['hour']
        if kw['swr_keys'] == ['k_iodc'] and h >= 14:
            return {'schema': 'p', 'state': 'WAITING_EVIDENCE', 'reasons': ['sat_lagged']}
        return {'schema': 'p', 'state': 'READY_CANDIDATE', 'hour': h, 'swr_keys': kw['swr_keys']}

    p0_env = scope.root.to_dict()
    req = {
        'schema': S.REQUEST_SCHEMA, 'as_of_utc': as_of,
        'model_pair_key': '4'*64, 'metar_only_model_pair_key': '5'*64,
        'satellite_product': S.NATIVE_PRODUCT, 'fallback_satellite_product': 'eumetsat_lsa_saf_iodc',
        'target_db': str(scope.target), 'archive_db': str(scope.archive),
        'p0_envelope': p0_env, 'p0_committed_at_utc': scope.committed,
        'p0_content_sha256': scope.root.content_sha256, 'allow_network': False,
    }
    res = S.capture_production_scope(
        req, weather_store=PhysicalSourceStore(tmp_path/'phys'),
        model_store=ModelSnapshotStore(tmp_path/'mod'), cache_root=tmp_path/'cache', prefix_evaluator=fake_prefix,
    )
    assert res['state'] == 'READY_CANDIDATE'
    assert res['prefix']['hour'] == 14
    assert res['satellite_selection']['mode'] == 'NO_SATELLITE_METAR_ONLY'
    assert res['base_model_reference']['source_pair_sha256'] == '5'*64


def test_production_sources_prefers_primary_native_and_falls_back_to_iodc_when_missing(scope,tmp_path,monkeypatch):
    from bayes_basket_target import mos_production_sources as S
    from bayes_basket_target.mos_model_snapshots import ModelSnapshotStore
    from bayes_basket_target.physical_source_receipts import PhysicalSourceStore
    monkeypatch.setattr(S,'station_coordinates',lambda _s:{'latitude':30.58,'longitude':103.95})
    monkeypatch.setattr(S,'freeze_base_model_reference',lambda *a,**k:{'schema':'base','content_sha256':'1'*64})
    monkeypatch.setattr(S,'_forecast',lambda *a,**k:('f'*64,{'dummy':True},True))
    monkeypatch.setattr(S,'validate_record',lambda *a,**k:None)
    monkeypatch.setattr(S,'_awc',lambda *a,**k:{'schema':'awc'})
    monkeypatch.setattr(S,'now_utc',lambda:at(10,12))
    fb_called=[]
    def fake_repub(req,sc,store,cache_root,started,capture,*,product):
        fb_called.append(product)
        return ['k_iodc'],{'product':product,'source_id':S.SOURCE_IDS[product],'lineage_class':'aggregator_republisher'}
    monkeypatch.setattr(S,'_republisher_satellite',fake_repub)
    def fake_prefix(**kw):
        assert kw['swr_keys'] in (['k_native'],['k_iodc'])
        return {'schema':'p','state':'READY_CANDIDATE','swr_keys':kw['swr_keys']}
    req={
        'schema':S.REQUEST_SCHEMA,'as_of_utc':at(10,10),'model_pair_key':'4'*64,
        'satellite_product':S.NATIVE_PRODUCT,'fallback_satellite_product':'eumetsat_lsa_saf_iodc',
        'target_db':str(scope.target),'archive_db':str(scope.archive),
        'p0_envelope':scope.root.to_dict(),'p0_committed_at_utc':scope.committed,
        'p0_content_sha256':scope.root.content_sha256,'allow_network':False,
    }
    # 1. Native missing -> falls back to explicit IODC republisher
    monkeypatch.setattr(S,'_native_satellite',lambda *a,**k:(_ for _ in ()).throw(ContractError('MOS_SOURCE_NATIVE_SATELLITE_MISSING')))
    res_fb=S.capture_production_scope(req,weather_store=PhysicalSourceStore(tmp_path/'phys'),
        model_store=ModelSnapshotStore(tmp_path/'mod'),cache_root=tmp_path/'cache',prefix_evaluator=fake_prefix)
    assert res_fb['state']=='READY_CANDIDATE'
    assert fb_called==['eumetsat_lsa_saf_iodc']
    assert res_fb['satellite_selection']['mode']=='FALLBACK_REPUBLISHER'
    assert res_fb['satellite_selection']['selected_product']=='eumetsat_lsa_saf_iodc'
    assert res_fb['satellite_selection']['fallback_reason']=='MOS_SOURCE_NATIVE_SATELLITE_MISSING'
    # 2. Native available -> native wins, fallback is NEVER called
    fb_called.clear()
    monkeypatch.setattr(S,'_native_satellite',lambda *a,**k:(['k_native'],{'product':S.NATIVE_PRODUCT}))
    res_nat=S.capture_production_scope(req,weather_store=PhysicalSourceStore(tmp_path/'phys'),
        model_store=ModelSnapshotStore(tmp_path/'mod'),cache_root=tmp_path/'cache',prefix_evaluator=fake_prefix)
    assert res_nat['state']=='READY_CANDIDATE'
    assert fb_called==[]
    assert res_nat['satellite_selection']['mode']=='PRIMARY_NATIVE'
    assert res_nat['satellite_selection']['selected_product']==S.NATIVE_PRODUCT


def test_update_v3_student_t_hetero_hurdle_and_dual_base_materializer(scope):
    from bayes_basket_target.mos_increment_likelihood import (
        StudentTIncrementLikelihood, HurdleBoundaryParameters, finite_geometry, update_v3,
    )
    geom = finite_geometry(['20', '21', '22', '23'], {
        '20': [None, 20.5], '21': [20.5, 21.5], '22': [21.5, 22.5], '23': [22.5, None],
    })
    lik = StudentTIncrementLikelihood(
        intercept_c=0.0, residual_slope=0.9, prior_offset_slope=0.2,
        noise_sd_c=0.5, station_sd_scale=0.6, t_df=4.0,
    )
    hur = HurdleBoundaryParameters(
        intercept=0.0, logit_slope=1.0, cool_slope=0.4,
        hours_since_peak_slope=0.1, headroom_slope=-0.3, rem_rise_slope=-0.3,
    )
    warm_r = update_v3(
        [0.1, 0.4, 0.35, 0.15], geom, delta_c=1.0, reference_forecast_c=21.0,
        likelihood=lik, hurdle=hur, station_resid_sd_c=0.7, hard_bound_c=20.6,
        cooling_from_peak_c=0.0, hours_since_peak=0.0, excluded=[0],
    )
    cool_r = update_v3(
        [0.1, 0.4, 0.35, 0.15], geom, delta_c=1.0, reference_forecast_c=21.0,
        likelihood=lik, hurdle=hur, station_resid_sd_c=0.7, hard_bound_c=20.6,
        cooling_from_peak_c=3.0, hours_since_peak=3.0, excluded=[0],
    )
    assert warm_r['probabilities'][0] == 0.0 and cool_r['probabilities'][0] == 0.0
    assert cool_r['hurdle_applied'] is True
    assert cool_r['probabilities'][1] > warm_r['probabilities'][1]
    assert abs(cool_r['effective_noise_sd_c'] - (0.5**2 + (0.6 * 0.7)**2)**0.5) < 1e-12

    v3_entry = {'likelihood': lik.to_mapping(), 'hurdle': hur.to_mapping()}
    v3_art = sealed({
        'schema': M.ARTIFACT_SCHEMA_V3, 'model_id': 'v3-dual-test',
        'parameters_by_hour': {str(h): v3_entry for h in range(24)},
        'metar_only_parameters_by_hour': {str(h): v3_entry for h in range(24)},
        'frozen_base_raw_sha256': '1'*64, 'frozen_base_content_sha256': '2'*64,
        'metar_only_base_raw_sha256': '7'*64, 'metar_only_base_content_sha256': '8'*64,
        'geometry_version': GEOMETRY_VERSION, 'probability_floor': .001, 'delta_kind': 'mos_total',
        'mos_variant': M.MODE, 'temperature_unit': 'degC', 'source_audit_content_sha256': '3'*64,
        'available_at_utc': at(7), 'activation': {
            'mode': 'explicit_user_override', 'charter': 285, 'authorized_at_utc': at(6),
            'authorization_text': M.AUTHORIZATION_TEXT, 'formal_oos_rows': 0,
        },
    })
    # 1) Full-sat base materialization + replay
    p_full = reseal(scope.source['prefix'], station_resid_sd_c=0.7, cooling_from_peak_c=1.5, hours_since_peak=2.0)
    s_full = reseal(scope.source, prefix=p_full)
    res_full = R.build_result(scope.root, scope.committed, scope.facts, scope.bounds, s_full, v3_art, decision_at_utc=at(10, 12))
    env_full = ProbabilityEnvelope.from_mapping(res_full['envelope'])
    assert env_full.lineage['mos_bayes_evidence_mode'] == 'FULL_SAT_MOS'
    M.assert_mos_execution_evidence(env_full.lineage, envelope=env_full, p0_root=scope.root)

    # 2) METAR-only base materialization + replay with explicit NO_SATELLITE_METAR_ONLY lineage
    eff_mo = reseal(scope.source['prefix']['effective_model'], base_raw_sha256='7'*64, base_fit_content_sha256='8'*64, station_resid_sd_c=0.8)
    p_mo = reseal(scope.source['prefix'], effective_model=eff_mo, station_resid_sd_c=0.8, cooling_from_peak_c=2.0, hours_since_peak=1.0)
    s_mo = reseal(scope.source, prefix=p_mo, satellite_selection={
        'mode': 'NO_SATELLITE_METAR_ONLY', 'configured_primary_product': None,
        'selected_product': None, 'selected_source_id': None, 'selected_lineage_class': None,
        'fallback_reason': 'STATION_HAS_NO_SUPPORTED_SATELLITE_PRODUCT',
    })
    res_mo = R.build_result(scope.root, scope.committed, scope.facts, scope.bounds, s_mo, v3_art, decision_at_utc=at(10, 12))
    env_mo = ProbabilityEnvelope.from_mapping(res_mo['envelope'])
    assert env_mo.lineage['mos_bayes_evidence_mode'] == 'METAR_ONLY_NO_SAT'
    assert env_mo.lineage['mos_satellite_source_mode'] == 'NO_SATELLITE_METAR_ONLY'
    M.assert_mos_execution_evidence(env_mo.lineage, envelope=env_mo, p0_root=scope.root)

    # 3) Unknown base identity must fail closed
    eff_bad = reseal(scope.source['prefix']['effective_model'], base_raw_sha256='9'*64)
    s_bad = reseal(scope.source, prefix=reseal(scope.source['prefix'], effective_model=eff_bad))
    with pytest.raises(ContractError, match='frozen_base_identity_mismatch'):
        R.build_result(scope.root, scope.committed, scope.facts, scope.bounds, s_bad, v3_art, decision_at_utc=at(10, 12))


def test_production_sources_routes_no_satellite_station_to_metar_only_base(scope, tmp_path, monkeypatch):
    from bayes_basket_target import mos_production_sources as S
    from bayes_basket_target.mos_model_snapshots import ModelSnapshotStore
    from bayes_basket_target.physical_source_receipts import PhysicalSourceStore
    monkeypatch.setattr(S, 'station_coordinates', lambda _s: {'latitude': 33.64, 'longitude': -84.42})
    monkeypatch.setattr(S, 'freeze_base_model_reference', lambda _st, pk, **k: {'schema': 'base', 'source_pair_sha256': pk, 'content_sha256': pk})
    monkeypatch.setattr(S, ' _forecast'.strip(), lambda *a, **k: ('f'*64, {'dummy': True}, True))
    monkeypatch.setattr(S, 'validate_record', lambda *a, **k: None)
    monkeypatch.setattr(S, '_awc', lambda *a, **k: {'schema': 'awc'})
    monkeypatch.setattr(S, 'now_utc', lambda: at(10, 12))
    seen_calls = []
    def fake_prefix(**kw):
        seen_calls.append((kw['model_key'], kw['swr_keys'], kw['hour']))
        return {'schema': 'p', 'state': 'READY_CANDIDATE', 'hour': kw['hour'], 'swr_keys': kw['swr_keys']}
    req = {
        'schema': S.REQUEST_SCHEMA, 'as_of_utc': at(10, 10),
        'model_pair_key': '4'*64, 'metar_only_model_pair_key': '5'*64,
        'satellite_product': None,
        'target_db': str(scope.target), 'archive_db': str(scope.archive),
        'p0_envelope': scope.root.to_dict(), 'p0_committed_at_utc': scope.committed,
        'p0_content_sha256': scope.root.content_sha256, 'allow_network': False,
    }
    res = S.capture_production_scope(
        req, weather_store=PhysicalSourceStore(tmp_path/'phys'),
        model_store=ModelSnapshotStore(tmp_path/'mod'), cache_root=tmp_path/'cache', prefix_evaluator=fake_prefix,
    )
    assert res['state'] == 'READY_CANDIDATE'
    assert seen_calls == [('5'*64, [], 10)]
    assert res['satellite_selection']['mode'] == 'NO_SATELLITE_METAR_ONLY'
    assert res['base_model_reference']['source_pair_sha256'] == '5'*64


def test_writer_commits_cleanly_without_any_legacy_p1_sidecar_in_ssot(scope):
    scope.conn.execute("DELETE FROM basket_probability_envelope WHERE stage='P1'")
    scope.conn.commit()
    root, committed, facts, bounds = R.read_scope(scope.target, scope.archive, 'ZUUU', DAY, at(10, 10))
    res = R.build_result(root, committed, facts, bounds, scope.source, scope.artifact, decision_at_utc=at(10, 12))
    resident = resident_with(scope, res)
    receipts, calls = handoff(scope)
    assert len(receipts) == len(calls) == 1 and not resident.ready and not resident.errors


def test_us_fahrenheit_hard_bound_uses_precise_tgroup_and_avoids_whole_degree_mis_exclusion(tmp_path, monkeypatch):
    # Reproduces KAUS 2026-11-24: RMK T01060022 (10.6C = 51.08F, inside 50-51F whose upper is 10.833C)
    # rounded up to whole-degree observed_max_c = 11.0C in canonical bounds.
    intervals = {
        '48-49°F': [(47.5 - 32.0) * 5.0 / 9.0, (49.5 - 32.0) * 5.0 / 9.0],
        '50-51°F': [(49.5 - 32.0) * 5.0 / 9.0, (51.5 - 32.0) * 5.0 / 9.0],
        '52-53°F': [(51.5 - 32.0) * 5.0 / 9.0, (53.5 - 32.0) * 5.0 / 9.0],
    }
    root = ProbabilityEnvelope.from_mapping({
        'stage': 'P0', 'checkpoint_id': 'root-kaus', 'station_id': 'KAUS', 'event_date': DAY,
        'settlement_timezone': 'UTC', 'decision_at_utc': at(5), 'fresh_until_utc': at(23),
        'bucket_ordinals': {'48-49°F': 0, '50-51°F': 1, '52-53°F': 2},
        'probabilities': {'48-49°F': 0.2, '50-51°F': 0.5, '52-53°F': 0.3},
        'posterior_version': 'daily-v1', 'posterior_sha256': 'a' * 64, 'bridge_sha256': 'b' * 64,
        'lineage': {'bucket_intervals_c_json': json.dumps(intervals)},
    })
    committed = at(5, 1)
    effective = sealed({
        'schema': M.EFFECTIVE_SCHEMA, 'mode': M.MODE, 'night_intercept_applied': False,
        'm18_state': 'EXPLICITLY_EXCLUDED_BY_BASE_ONLY_MODE', 'night_document_is_model_input': False,
        'empty_night_source_evidence_created': False, 'selected_entry_key': None, 'selected_entry_content_sha256': None,
        'station_id': 'KAUS', 'event_date': DAY, 'hour': 10, 'as_of_utc': at(10, 10), 'computed_at_utc': at(10, 11),
        'state': 'RESOLVED_CANDIDATE', 'missing': [], 'source_available_at_utc': at(4), 'base_fitted_at_utc': at(3),
        'base_raw_sha256': '1' * 64, 'base_fit_content_sha256': '2' * 64,
    })
    prefix = sealed({
        'schema': M.PREFIX_SCHEMA, 'state': 'READY_CANDIDATE', 'complete_prefix_verified': True,
        'physical_calculation_verified': True, 'station_id': 'KAUS', 'event_date': DAY, 'hour': 10,
        'as_of_utc': at(10, 10), 'computed_at_utc': at(10, 11), 'delta_total_c': 0.5, 'forecast_tmax_c': 11.0,
        'effective_model': effective, 'p0_reference_content_sha256': M._root_reference(root, committed)['content_sha256'],
    })
    source = sealed({
        'schema': 'mos_production_source_scope_v1', 'state': 'READY_CANDIDATE', 'prefix': prefix,
        'writes_ssot': False, 'serving_eligible': False, 'formal_oos_eligible': False,
    })
    params = {'intercept_c': 0.0, 'residual_slope': 1.0, 'prior_offset_slope': 0.2, 'noise_sd_c': 1.2}
    artifact = sealed({
        'schema': M.ARTIFACT_SCHEMA, 'model_id': 'us-f-bound-test',
        'parameters_by_phase': {p: params for p in M.PHASES},
        'frozen_base_raw_sha256': '1' * 64, 'frozen_base_content_sha256': '2' * 64,
        'geometry_version': GEOMETRY_VERSION, 'probability_floor': 0.001, 'delta_kind': 'mos_total',
        'mos_variant': M.MODE, 'temperature_unit': 'degC', 'source_audit_content_sha256': '3' * 64,
        'available_at_utc': at(7), 'activation': {
            'mode': 'explicit_user_override', 'charter': 285, 'authorized_at_utc': at(6),
            'authorization_text': M.AUTHORIZATION_TEXT, 'formal_oos_rows': 0,
        },
    })
    target = tmp_path / 'target.db'
    archive = tmp_path / 'archive.db'
    with sqlite3.connect(target) as conn:
        conn.execute(
            'CREATE TABLE basket_probability_envelope (envelope_id TEXT PRIMARY KEY,stage TEXT,checkpoint_id TEXT,'
            'station_id TEXT,event_date TEXT,settlement_timezone TEXT,decision_at_utc TEXT,fresh_until_utc TEXT,'
            'bucket_ordinals_json TEXT,probabilities_json TEXT,lineage_json TEXT,posterior_version TEXT,'
            'posterior_sha256 TEXT,bridge_sha256 TEXT,state TEXT,content_sha256 TEXT,created_at TEXT)'
        )
        insert_envelope(conn, root, committed)
    with sqlite3.connect(archive) as ac:
        ac.execute(
            'CREATE TABLE reported_trajectory_canonical_station_day_bounds (station_id TEXT,event_date TEXT,'
            'settlement_timezone TEXT,selected_source_lane TEXT,observed_max_c REAL,max_observation_id TEXT,'
            'updated_at TEXT,PRIMARY KEY(station_id,event_date))'
        )
        ac.execute(
            'INSERT INTO reported_trajectory_canonical_station_day_bounds VALUES(?,?,?,?,?,?,?)',
            ('KAUS', DAY, 'UTC', 'awc', 11.0, 'obs-kaus-1', at(10, 2)),
        )
        ac.execute(
            'CREATE TABLE reported_trajectory_observations (observation_id TEXT PRIMARY KEY,station_id TEXT,'
            'source_lane TEXT,report_type TEXT,reported_temperature_c REAL,raw_sha256 TEXT,'
            'canonical_committed_at TEXT,raw_text TEXT)'
        )
        ac.execute(
            'INSERT INTO reported_trajectory_observations VALUES(?,?,?,?,?,?,?,?)',
            ('obs-kaus-1', 'KAUS', 'awc', 'METAR', 10.6, 'c' * 64, at(10, 1),
             'METAR KAUS 100953Z 00000KT 10SM CLR 11/02 A3000 RMK AO2 T01060022'),
        )

    # 1) With RMK T0106 (10.6C): 48-49F (upper 9.722C) excluded; 50-51F (upper 10.833C) MUST survive!
    r_root, r_comm, facts, bounds = R.read_scope(target, archive, 'KAUS', DAY, at(10, 10))
    assert facts['reported_high_c'] == '10.6'
    assert facts['metar_trajectory_hard_bound_c'] == '10.6'
    res = R.build_result(r_root, r_comm, facts, bounds, source, artifact, decision_at_utc=at(10, 12))
    env = ProbabilityEnvelope.from_mapping(res['envelope'])
    assert res['hard_bound_reference']['hard_bound_c'] == 10.6
    assert res['hard_bound_reference']['excluded_buckets'] == ['48-49°F']
    assert env.probabilities['48-49°F'] == 0.0
    assert env.probabilities['50-51°F'] > 0.0
    M.assert_mos_execution_evidence(env.lineage, envelope=env, p0_root=root)

    # 2) Whole-degree only (no RMK T-group, 11/02): 50-51F upper 10.833C lies in (10.5, 11.0] -> safe bound 10.5C!
    with sqlite3.connect(archive) as ac:
        ac.execute(
            "UPDATE reported_trajectory_observations SET reported_temperature_c=11.0,"
            " raw_text='METAR KAUS 100953Z 00000KT 10SM CLR 11/02 A3000' WHERE observation_id='obs-kaus-1'"
        )
    r_root, r_comm, facts_w, bounds_w = R.read_scope(target, archive, 'KAUS', DAY, at(10, 10))
    assert facts_w['reported_high_c'] == '11'
    assert facts_w['metar_trajectory_hard_bound_c'] == '10.5'
    res_w = R.build_result(r_root, r_comm, facts_w, bounds_w, source, artifact, decision_at_utc=at(10, 12))
    env_w = ProbabilityEnvelope.from_mapping(res_w['envelope'])
    assert res_w['hard_bound_reference']['excluded_buckets'] == ['48-49°F']
    assert env_w.probabilities['50-51°F'] > 0.0
    M.assert_mos_execution_evidence(env_w.lineage, envelope=env_w, p0_root=root)

    # 3) Precise RMK T0111 (11.1C = 51.98F): exceeds 50-51F upper 10.833C -> excludes both 48-49F and 50-51F!
    with sqlite3.connect(archive) as ac:
        ac.execute(
            "UPDATE reported_trajectory_observations SET reported_temperature_c=11.1,"
            " raw_text='METAR KAUS 100953Z 00000KT 10SM CLR 11/02 A3000 RMK AO2 T01110022' WHERE observation_id='obs-kaus-1'"
        )
    r_root, r_comm, facts_hi, bounds_hi = R.read_scope(target, archive, 'KAUS', DAY, at(10, 10))
    assert facts_hi['metar_trajectory_hard_bound_c'] == '11.1'
    res_hi = R.build_result(r_root, r_comm, facts_hi, bounds_hi, source, artifact, decision_at_utc=at(10, 12))
    assert res_hi['hard_bound_reference']['excluded_buckets'] == ['48-49°F', '50-51°F']


def test_quantization_safe_hard_bound_preserves_1c_ladders_byte_identically():
    from bayes_basket_target.metar_trajectory import quantization_safe_hard_bound_c
    c_uppers = {'20°C': 20.5, '21°C': 21.5, '22°C': 22.5}
    # Whole-degree 21.0C on 1C ladder: no upper edge lies strictly in (20.5, 21.0] -> exact 21.0C (headroom unchanged)
    assert quantization_safe_hard_bound_c(21.0, c_uppers, resolution_c=1.0) == 21.0
    # Whole-degree 21.0C on 2F ladder (68-69F upper 20.833C in (20.5, 21.0]) -> shifted to 20.5C
    f_uppers = {'66-67°F': (67.5 - 32.0) * 5.0 / 9.0, '68-69°F': (69.5 - 32.0) * 5.0 / 9.0, '70-71°F': (71.5 - 32.0) * 5.0 / 9.0}
    assert quantization_safe_hard_bound_c(21.0, f_uppers, resolution_c=1.0) == 20.5
    # 0.1C T-group 20.6C or 21.1C on 2F ladder -> exact reported temperature preserved
    assert quantization_safe_hard_bound_c(20.6, f_uppers, resolution_c=0.1) == 20.6
    assert quantization_safe_hard_bound_c(21.1, f_uppers, resolution_c=0.1) == 21.1


def test_poll_timeout_backs_off_five_minutes_and_cannot_starve_healthy_stations(scope, monkeypatch):
    clock = [2000.0]
    monkeypatch.setattr(R.time, 'monotonic', lambda: clock[0])
    resident = scheduler({'stations': {'EDDM': {}, 'ZBAA': {}, 'ZSPD': {}}})
    resident.poll()
    # EDDM and ZBAA run first (alphabetical cold start)
    assert [c[1][1] for c in resident.pool.calls] == ['EDDM', 'ZBAA']

    # EDDM times out; ZBAA succeeds at t=2095
    clock[0] = 2095.0
    resident.pool.calls[0][2].set_exception(ContractError('mos_runtime_source_wait:MOS_SOURCE_PROCESS_TIMEOUT'))
    resident.pool.calls[1][2].set_result(result_for(scope))
    resident.poll()
    # ZSPD starts immediately; EDDM must NOT retry after 60s (5-min timeout backoff!)
    assert [c[1][1] for c in resident.pool.calls] == ['EDDM', 'ZBAA', 'ZSPD']
    resident.pool.calls[2][2].set_result(result_for(scope))

    clock[0] = 2095.0 + 299.0
    resident.poll()
    assert len(resident.pool.calls) == 3  # still in 5-min timeout backoff

    # Even when EDDM becomes eligible again (t=2396), if ZBAA is also eligible
    # with an older last_attempt, ZBAA MUST NOT be starved by EDDM's backoff!
    resident.last['ZBAA'] = 1400.0
    resident.last_attempt['ZBAA'] = 1400.0
    resident.last_attempt['ZSPD'] = 2095.0
    resident.last['ZSPD'] = 2095.0
    clock[0] = 2095.0 + 301.0
    resident.poll()
    scheduled_new = [c[1][1] for c in resident.pool.calls[3:]]
    assert scheduled_new[0] == 'ZBAA'  # healthy older station goes BEFORE timed-out EDDM
    assert 'EDDM' in scheduled_new


def test_poll_prioritizes_active_daytime_stations_over_overnight_without_starving(scope, monkeypatch):
    from datetime import datetime, timezone
    # 06:00Z = 14:00 Asia/Shanghai (active daytime), 01:00 America/New_York (overnight)
    fixed_utc = datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc)
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_utc if tz is not None else fixed_utc.replace(tzinfo=None)
    monkeypatch.setattr(R, 'datetime', _FixedDatetime)

    clock = [5000.0]
    monkeypatch.setattr(R.time, 'monotonic', lambda: clock[0])
    # Cold start (last_attempt empty): active daytime stations MUST STILL beat overnight stations!
    resident_cold = scheduler({
        'stations': {
            'KLGA': {'settlement_timezone': 'America/New_York'},
            'KORD': {'settlement_timezone': 'America/Chicago'},
            'ZBAA': {'settlement_timezone': 'Asia/Shanghai'},
            'ZSPD': {'settlement_timezone': 'Asia/Shanghai'},
        }
    })
    resident_cold.poll()
    assert [c[1][1] for c in resident_cold.pool.calls] == ['ZBAA', 'ZSPD']

    resident = scheduler({
        'stations': {
            'KLGA': {'settlement_timezone': 'America/New_York'},
            'KORD': {'settlement_timezone': 'America/Chicago'},
            'ZBAA': {'settlement_timezone': 'Asia/Shanghai'},
            'ZSPD': {'settlement_timezone': 'Asia/Shanghai'},
        }
    })
    resident.last_attempt = {}
    # All four previously ran 16 min ago (<30 min cap), so all are eligible (960 >= 900)
    for st in ('KLGA', 'KORD', 'ZBAA', 'ZSPD'):
        resident.last[st] = 4040.0
        resident.last_attempt[st] = 4040.0
    resident.poll()
    # Active daytime stations (ZBAA, ZSPD) MUST be picked ahead of overnight KLGA, KORD
    assert [c[1][1] for c in resident.pool.calls] == ['ZBAA', 'ZSPD']

    # Once overnight KLGA is overdue >= 30 min (1800s), it promotes back to tier 1 (never starved!)
    resident.pool.calls[0][2].set_result(result_for(scope))
    resident.pool.calls[1][2].set_result(result_for(scope))
    resident.last_attempt['KLGA'] = 3100.0  # 1900s old >= 1800s
    resident.last['KLGA'] = 3100.0
    resident.poll()
    assert 'KLGA' in [c[1][1] for c in resident.pool.calls[2:]]


def test_notify_observations_updated_breaks_cooldown_prioritizes_fresh_metar_and_reruns_inflight(scope, monkeypatch):
    clock = [6000.0]
    monkeypatch.setattr(R.time, 'monotonic', lambda: clock[0])
    resident = scheduler({
        'stations': {
            'ZBAA': {'settlement_timezone': 'Asia/Shanghai'},
            'ZSPD': {'settlement_timezone': 'Asia/Shanghai'},
            'ZGGG': {'settlement_timezone': 'Asia/Shanghai'},
        }
    })
    resident._wake_event = threading.Event()
    # All three recently ran: ZBAA & ZSPD are eligible via routine 900s expiry, ZGGG is still in cooldown.
    resident.last = {'ZBAA': 5000.0, 'ZSPD': 5050.0, 'ZGGG': 5700.0}
    resident.last_attempt = {'ZBAA': 5000.0, 'ZSPD': 5050.0, 'ZGGG': 5700.0}
    resident.ready['ZGGG'] = result_for(scope)

    # New METAR lands for ZGGG during daytime (12:00 Asia/Shanghai = 04:00Z) while in 900s cooldown:
    # must clear cooldown, drop stale ready, signal wake_event, and jump ahead of ZBAA/ZSPD!
    from datetime import datetime, timezone
    daytime_dt = datetime(2026, 12, 6, 4, 0, tzinfo=timezone.utc)
    woken = resident.notify_observations_updated(['zggg'], now_utc_dt=daytime_dt)
    assert woken == 1
    assert resident._wake_event.is_set()
    assert 'ZGGG' not in resident.ready
    assert 'ZGGG' not in resident.last
    resident.poll()
    scheduled = [c[1][1] for c in resident.pool.calls]
    assert scheduled == ['ZGGG', 'ZBAA']

    # Now suppose ANOTHER new METAR lands for ZGGG while ZGGG is STILL in-flight (pending):
    resident._wake_event.clear()
    assert resident.notify_observations_updated(['ZGGG'], now_utc_dt=daytime_dt) == 1
    assert resident._wake_event.is_set()
    # Finish both in-flight futures: ZBAA's result enters ready, while ZGGG's pre-METAR result is
    # discarded and ZGGG is immediately re-scheduled on the very same poll() tick.
    resident.pool.calls[0][2].set_result(result_for(scope))
    resident.pool.calls[1][2].set_result(result_for(scope))
    resident.poll()
    assert 'ZBAA' in resident.ready
    assert 'ZGGG' not in resident.ready
    rescheduled = [c[1][1] for c in resident.pool.calls[2:]]
    assert rescheduled[0] == 'ZGGG'


def test_notify_observations_updated_skips_off_hours_stations(scope):
    from datetime import datetime, timezone
    resident = scheduler({
        'stations': {
            'ZGGG': {'settlement_timezone': 'Asia/Shanghai'},
            'KLGA': {'settlement_timezone': 'America/New_York'},
        }
    })
    resident._wake_event = threading.Event()
    resident.last = {'ZGGG': 5700.0, 'KLGA': 5700.0}
    # 10:40Z = 18:40 Asia/Shanghai (post-window) and 05:40 America/New_York (pre-window)
    off_hours_dt = datetime(2026, 12, 6, 10, 40, tzinfo=timezone.utc)
    assert resident.notify_observations_updated(['ZGGG', 'KLGA'], now_utc_dt=off_hours_dt) == 0
    assert not resident._wake_event.is_set()
    assert resident.last['ZGGG'] == 5700.0
    assert resident.last['KLGA'] == 5700.0
    # 01:00Z = 09:00 Asia/Shanghai (in 08-17h active daytime for 09h persistence baseline)
    pre_open_dt = datetime(2026, 12, 6, 1, 0, tzinfo=timezone.utc)
    assert resident.notify_observations_updated(['ZGGG', 'KLGA'], now_utc_dt=pre_open_dt) == 1
    assert resident._wake_event.is_set()
    assert 'ZGGG' not in resident.last
    assert resident.last['KLGA'] == 5700.0


def test_freshly_captured_satellite_triggers_immediate_p1_rerun(scope, monkeypatch):
    class FakeFuture:
        def __init__(self):
            self._done = False
            self._res = None
        def done(self):
            return self._done
        def set_result(self, res):
            self._res = res
            self._done = True
        def result(self):
            return self._res

    class FakePool:
        def __init__(self):
            self.calls = []
        def submit(self, fn, *args):
            f = FakeFuture()
            self.calls.append((fn, args, f))
            return f

    resident = R.ResidentMOS.__new__(R.ResidentMOS)
    resident.config = {'stations': {'ZUUU': {'settlement_timezone': 'Asia/Shanghai'}}}
    resident.ready = {}
    resident.pending = {}
    resident.last = {}
    resident.last_attempt = {}
    resident.errors = {}
    resident._seed_order = {}
    resident._obs_woken = set()
    resident._rerun_after_pending = set()
    resident._wake_event = R.threading.Event()
    resident.last_status = 0
    resident.status_identity = None
    resident.last_jaxa_schedule = 1e12
    resident.lock = R.threading.Lock()
    resident.pool = FakePool()
    monkeypatch.setattr(R, 'RUNTIME', scope.tmp_path / 'rt_sat_rerun')

    # 1. First poll dispatches ZUUU
    resident.poll()
    assert len(resident.pool.calls) == 1
    assert resident.pool.calls[0][1][1] == 'ZUUU'

    # 2. First run completes with satellite_freshly_captured=True -> MUST immediately schedule rerun!
    resident.pool.calls[0][2].set_result({'source': {'satellite_freshly_captured': True}})
    resident.poll()
    assert len(resident.pool.calls) == 2
    assert resident.pool.calls[1][1][1] == 'ZUUU'

    # 3. Second run completes with satellite_freshly_captured=False -> NO third run (zero loop!)
    resident.pool.calls[1][2].set_result({'source': {}})
    resident.poll()
    assert len(resident.pool.calls) == 2


def test_production_sources_primary_lagged_by_1h_switches_to_fresher_fallback_keeping_current_metar_hour(scope, tmp_path, monkeypatch):
    """When primary satellite lags past allow_sat_lag_hours so primary only builds h=12 at 13:30 local,
    a configured fallback satellite that completes h=13 MUST be selected so 13:00/13:30 METAR is not
    truncated back to 12:30; if fallback also only completes h=12 (e.g. 13:00 METAR not yet issued),
    PRIMARY_NATIVE at h=12 is preserved."""
    from bayes_basket_target import mos_production_sources as S
    from bayes_basket_target.mos_model_snapshots import ModelSnapshotStore
    from bayes_basket_target.physical_source_receipts import PhysicalSourceStore

    as_of = at(13, 30)
    monkeypatch.setattr(S, 'station_coordinates', lambda _s: {'latitude': 30.58, 'longitude': 103.95})
    monkeypatch.setattr(S, 'freeze_base_model_reference', lambda _st, pk, **k: {'schema': 'base', 'source_pair_sha256': pk, 'content_sha256': pk})
    monkeypatch.setattr(S, '_forecast', lambda *a, **k: ('f' * 64, {'dummy': True}, True))
    monkeypatch.setattr(S, 'validate_record', lambda *a, **k: None)
    monkeypatch.setattr(S, '_awc', lambda *a, **k: {'schema': 'awc'})
    monkeypatch.setattr(S, 'now_utc', lambda: at(13, 31))
    monkeypatch.setattr(S, '_native_satellite', lambda *a, **k: (['k_nat_lag'], {'product': S.NATIVE_PRODUCT}))
    monkeypatch.setattr(S, '_republisher_satellite', lambda *a, **k: (['k_iodc_fresh'], {
        'product': 'eumetsat_lsa_saf_iodc',
        'source_id': S.SOURCE_IDS['eumetsat_lsa_saf_iodc'],
        'lineage_class': 'aggregator_republisher',
    }))

    fb_max_hour = 13

    def fake_prefix(**kw):
        h = kw['hour']
        if kw['swr_keys'] == ['k_nat_lag'] and h >= 13:
            return {'schema': 'p', 'state': 'WAITING_EVIDENCE', 'reasons': ['primary_sat_lagged_gt_2h']}
        if h > fb_max_hour:
            return {'schema': 'p', 'state': 'WAITING_EVIDENCE', 'reasons': ['metar_13_not_arrived']}
        return {'schema': 'p', 'state': 'READY_CANDIDATE', 'hour': h, 'swr_keys': kw['swr_keys']}

    req = {
        'schema': S.REQUEST_SCHEMA, 'as_of_utc': as_of,
        'model_pair_key': '4' * 64, 'metar_only_model_pair_key': '5' * 64,
        'satellite_product': S.NATIVE_PRODUCT, 'fallback_satellite_product': 'eumetsat_lsa_saf_iodc',
        'target_db': str(scope.target), 'archive_db': str(scope.archive),
        'p0_envelope': scope.root.to_dict(), 'p0_committed_at_utc': scope.committed,
        'p0_content_sha256': scope.root.content_sha256, 'allow_network': False,
    }

    # Case A: 13:30 METAR is available and fallback completes h=13 while primary only completes h=12
    res_a = S.capture_production_scope(
        req, weather_store=PhysicalSourceStore(tmp_path / 'phys_a'),
        model_store=ModelSnapshotStore(tmp_path / 'mod_a'), cache_root=tmp_path / 'cache_a',
        prefix_evaluator=fake_prefix,
    )
    assert res_a['state'] == 'READY_CANDIDATE'
    assert res_a['prefix']['hour'] == 13
    assert res_a['satellite_selection']['mode'] == 'FALLBACK_REPUBLISHER'
    assert res_a['satellite_selection']['fallback_reason'] == 'MOS_SOURCE_PRIMARY_SATELLITE_LAGGED'

    # Case B: Both primary and fallback only complete h=12 (13:00 METAR not yet out) -> keep PRIMARY_NATIVE!
    fb_max_hour = 12
    res_b = S.capture_production_scope(
        req, weather_store=PhysicalSourceStore(tmp_path / 'phys_b'),
        model_store=ModelSnapshotStore(tmp_path / 'mod_b'), cache_root=tmp_path / 'cache_b',
        prefix_evaluator=fake_prefix,
    )
    assert res_b['state'] == 'READY_CANDIDATE'
    assert res_b['prefix']['hour'] == 12
    assert res_b['satellite_selection']['mode'] == 'PRIMARY_NATIVE'
    assert res_b['satellite_selection']['selected_product'] == S.NATIVE_PRODUCT


def test_writer_handoff_skips_idempotent_active_p1_and_commits_on_prob_or_ttl_change(scope):
    first = result_for(scope, decision=at(10, 12), delta=2.0)
    env1 = ProbabilityEnvelope.from_mapping(first['envelope'])
    insert_envelope(scope.conn, env1, at(10, 12, 30))
    scope.conn.commit()

    # 1) Same delta/obs/root 60s later (ample remaining TTL & decision_age=60s <= 540s): skip write!
    dup = result_for(scope, decision=at(10, 13), delta=2.0)
    resident = resident_with(scope, dup)
    receipts, calls = handoff(scope, at_utc=at(10, 13, 30))
    assert receipts == [] and calls == []
    assert not resident.ready and not resident.errors

    # 2) Same delta/obs/root 10m later (decision_age=600s > 540s): renew TTL via real commit!
    renew = result_for(scope, decision=at(10, 22), delta=2.0)
    resident = resident_with(scope, renew)
    receipts, calls = handoff(scope, at_utc=at(10, 22, 30))
    assert len(receipts) == 1 and len(calls) == 1
    env2 = ProbabilityEnvelope.from_mapping(renew['envelope'])
    insert_envelope(scope.conn, env2, at(10, 22, 30))
    scope.conn.commit()

    # 3) Probability shift >= 5e-4 only 60s later: commit immediately without waiting!
    shifted = result_for(scope, decision=at(10, 23), delta=3.2)
    resident = resident_with(scope, shifted)
    receipts, calls = handoff(scope, at_utc=at(10, 23, 30))
    assert len(receipts) == 1 and len(calls) == 1


def test_physical_source_store_commit_notifies_only_committed_satellite_stations(tmp_path, monkeypatch):
    from bayes_basket_target.physical_source_receipts import PhysicalSourceStore

    store_dir = tmp_path / 'phys_default'
    monkeypatch.setenv('PM_PHYSICAL_INCREMENT_EVIDENCE_DIR', str(store_dir))
    notified: list[list[str]] = []
    monkeypatch.setattr(R, 'notify_satellite_updated', lambda sts: (notified.append(list(sts)) or len(sts)))

    store = PhysicalSourceStore(min_free_bytes=0)
    raw = tmp_path / 'sat.bin'
    raw.write_bytes(b'himawari-frame-payload')
    kwargs = dict(
        source_id='JAXA_HIMAWARI_L3_SWR',
        lineage_class='official_native',
        decoder_version='jaxa_ptree_swr_cell_v1',
        source_role='physical_observation_reference',
        remote_object_id='/pub/himawari/sat.nc',
        request_started_at_utc='2026-10-08T02:05:00Z',
        response_completed_at_utc='2026-10-08T02:05:01Z',
        decoded_at_utc='2026-10-08T02:05:02Z',
        quantity={
            'time_kind': 'interval_mean',
            'valid_start_utc': '2026-10-08T01:00:00Z',
            'valid_end_utc': '2026-10-08T02:00:00Z',
            'variables': {'swr': {'unit': 'W/m^2', 'aggregation': 'mean'}},
        },
        stations={'RJTT': {'latitude': 35.55, 'longitude': 139.78}},
        decoded_values={'RJTT': {'swr': 410.0}},
    )
    rec1 = store.commit(raw, **kwargs)
    assert rec1['newly_recorded'] is True
    assert notified == [['RJTT']]
    # Duplicate commit is a no-op and must not broadcast again
    rec2 = store.commit(raw, **kwargs)
    assert rec2['newly_recorded'] is False
    assert notified == [['RJTT']]




