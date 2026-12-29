"""Resident MOS source executor and short, existing-writer handoff.

Only the resident's probability writer may commit a ready result. Background
threads/processes use independent read-only SQLite connections, never SSOT
writes. A bounded source process is used because source deadlines use signals.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import math
import os
import signal
import sqlite3
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from zoneinfo import ZoneInfo
from contextlib import closing
from urllib.parse import quote

from .contracts import ContractError, ProbabilityEnvelope, P0_MOS_POSTERIOR_VERSION, content_sha256
from .database import DEFAULT_TARGET_DB, SHARED_LIVE_DB
from .materialization import rehydrate_lineage_documents
from .mos_production_sources import _readonly, _guard, now_utc
from .physical_increment_evidence import instant, sealed, sha, verify
from .physical_source_receipts import _open_regular, _read_json, _body, _sync_dir

ROOT=Path(__file__).resolve().parents[1]
CONFIG=ROOT/'config/trading/mos_bayes_production_v1.json'
RUNTIME=ROOT/'data/mos_bayes_production'
_HOT_ROOT=Path.home()/'weather_hot'
EVIDENCE_CHECKPOINT_INDEX=_HOT_ROOT/'mos_evidence_checkpoint_index.jsonl' if _HOT_ROOT.is_dir() else None
_EVIDENCE_STATS_SIDECAR=_HOT_ROOT/'mos_evidence_folder_stats.json' if _HOT_ROOT.is_dir() else None
_WARM_TMP_ROOT=_HOT_ROOT/'mos_scope_tmp' if _HOT_ROOT.is_dir() else None
_ORIG_POPEN=subprocess.Popen
_ARTIFACT_CACHE_LOCK=threading.Lock()
_PACKAGE_CACHE: dict[tuple[str, str, str, int], tuple[tuple[int, int, int, int], dict]] = {}
_SEB_ARTIFACT_CACHE: dict[tuple[str, str], tuple[tuple[int, int], dict]] = {}
_ARCHIVE_OBS_COLS_CACHE: dict[str, frozenset[str]] = {}
_WARM_POOL_LOCK=threading.Lock()
_WARM_WORKERS: list['_WarmSourceWorker'] = []
_WARM_WORKER_MAX_REQUESTS=200
_WARM_WORKER_TIMEOUT_SEC=92.0


class _WarmSourceWorker:
    """Long-lived isolated worker subprocess running ``capture_mos_production_scope.py --worker-loop``."""

    def __init__(self, cache_root: Path):
        self.cache_root = cache_root
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.requests_served = 0

    def _start(self) -> None:
        self._kill()
        self.cache_root.mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable,
            str(ROOT / 'scripts/capture_mos_production_scope.py'),
            str(self.cache_root / '_unused_loop_placeholder.json'),
            '--worker-loop',
            '--cache-root',
            str(self.cache_root),
        ]
        self.proc = _ORIG_POPEN(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=ROOT,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
        self.requests_served = 0

    def _kill(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=1.5)
        except Exception:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=1.5)
            except Exception:
                pass

    def run_request(self, request_path: Path, cache_root: Path, timeout_sec: float = _WARM_WORKER_TIMEOUT_SEC) -> tuple[bool, dict]:
        import select
        with self.lock:
            if self.proc is None or self.proc.poll() is not None or self.requests_served >= _WARM_WORKER_MAX_REQUESTS:
                self._start()
            assert self.proc is not None and self.proc.stdin is not None and self.proc.stdout is not None
            payload = json.dumps({
                'request': str(request_path),
                'cache_root': str(cache_root),
                'timeout_sec': max(10, int(timeout_sec) - 2),
            }, separators=(',', ':')) + '\n'
            try:
                self.proc.stdin.write(payload)
                self.proc.stdin.flush()
                ready, _, _ = select.select([self.proc.stdout], [], [], timeout_sec)
                if not ready:
                    self._kill()
                    raise ContractError('mos_runtime_source_process_timeout')
                line = self.proc.stdout.readline()
                if not line:
                    self._kill()
                    raise ContractError('mos_runtime_source_wait:MOS_SOURCE_PROCESS_FAILED')
                if len(line.encode('utf-8')) > 1024**2:
                    self._kill()
                    raise ContractError('mos_runtime_process_output_cap')
                self.requests_served += 1
                msg = json.loads(line)
                return bool(msg.get('ok')), dict(msg.get('result') or {})
            except ContractError:
                raise
            except Exception:
                self._kill()
                raise


def _shutdown_warm_workers() -> None:
    global _RUNTIME
    with _LOCK:
        rt = _RUNTIME
        _RUNTIME = None
    if rt is not None and hasattr(rt, 'stop'):
        try:
            rt.stop()
        except Exception:
            pass
    with _WARM_POOL_LOCK:
        workers = list(_WARM_WORKERS)
        _WARM_WORKERS.clear()
    for w in workers:
        try:
            w._kill()
        except Exception:
            pass


import atexit as _atexit
_atexit.register(_shutdown_warm_workers)


def _acquire_warm_worker(cache_root: Path) -> _WarmSourceWorker:
    with _WARM_POOL_LOCK:
        for w in _WARM_WORKERS:
            if not w.lock.locked():
                return w
        if len(_WARM_WORKERS) < 4:
            w = _WarmSourceWorker(cache_root)
            _WARM_WORKERS.append(w)
            return w
        return _WARM_WORKERS[0]


def _load_cached_activation_package(art_path: Path, audit_path: Path, *, at_utc: str, expected_sha256: str) -> dict:
    from .mos_bayes_activation import load_activation_package
    try:
        st_a = art_path.stat()
        st_s = audit_path.stat()
    except OSError:
        return load_activation_package(art_path, audit_path, at_utc=at_utc, expected_artifact_sha256=expected_sha256)
    sig = (st_a.st_mtime_ns, st_a.st_size, st_s.st_mtime_ns, st_s.st_size)
    key = (str(art_path), str(audit_path), str(expected_sha256), id(load_activation_package))
    with _ARTIFACT_CACHE_LOCK:
        hit = _PACKAGE_CACHE.get(key)
        if hit is not None and hit[0] == sig:
            return hit[1]
    pkg = load_activation_package(art_path, audit_path, at_utc=at_utc, expected_artifact_sha256=expected_sha256)
    with _ARTIFACT_CACHE_LOCK:
        _PACKAGE_CACHE[key] = (sig, pkg)
    return pkg


MAX_SEB_ARTIFACT_BYTES = 8 * 1024**2
MAX_SEB_ARTIFACT_JSON_NODES = 200_000


def _read_seb_artifact_json(path: Path) -> dict:
    """Bounded fail-closed JSON reader for sealed multi-expert SEB parameter artifacts."""
    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ContractError('physical_json_duplicate_key')
            out[key] = value
        return out

    with _open_regular(path) as handle:
        body = handle.read(MAX_SEB_ARTIFACT_BYTES + 1)
    if not 0 < len(body) <= MAX_SEB_ARTIFACT_BYTES:
        raise ContractError('physical_fact_size_cap')
    try:
        doc = json.loads(
            body,
            object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ContractError('physical_json_number_invalid')),
        )
    except ContractError:
        raise
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ContractError('physical_fact_json_invalid') from exc
    if not isinstance(doc, dict):
        raise ContractError('physical_fact_json_invalid')
    stack = [(doc, 0)]
    nodes = 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if nodes > MAX_SEB_ARTIFACT_JSON_NODES or depth > 16:
            raise ContractError('physical_json_structure_cap')
        if isinstance(item, dict):
            for k, v in item.items():
                if not isinstance(k, str):
                    raise ContractError('physical_json_key_invalid')
                nodes += 1
                if nodes > MAX_SEB_ARTIFACT_JSON_NODES:
                    raise ContractError('physical_json_structure_cap')
                stack.append((v, depth + 1))
        elif isinstance(item, list):
            for v in item:
                stack.append((v, depth + 1))
        elif isinstance(item, int) and not isinstance(item, bool) and item.bit_length() > 256:
            raise ContractError('physical_json_number_invalid')
        elif isinstance(item, float) and not math.isfinite(item):
            raise ContractError('physical_json_number_invalid')
        elif item is not None and not isinstance(item, (bool, int, float, str)):
            raise ContractError('physical_json_type_invalid')
    return doc


def _load_cached_seb_artifact(seb_path: Path, *, expected_sha256: str) -> dict:
    st = seb_path.stat()
    sig = (st.st_mtime_ns, st.st_size)
    key = (str(seb_path), str(expected_sha256))
    base_art = None
    with _ARTIFACT_CACHE_LOCK:
        hit = _SEB_ARTIFACT_CACHE.get(key)
        if hit is not None and hit[0] == sig:
            base_art = hit[1]
    if base_art is None:
        from . import seb_bayes_p1 as _seb_p1
        seb_raw = _read_seb_artifact_json(seb_path)
        base_art = _seb_p1.validate_artifact(seb_raw, expected_sha256=expected_sha256)
        with _ARTIFACT_CACHE_LOCK:
            _SEB_ARTIFACT_CACHE[key] = (sig, base_art)
    from . import stage_b_runtime as _sb_rt
    overlaid, _ = _sb_rt.maybe_overlay_active_stage_b(base_art)
    return overlaid
MAX_READY=49
MAX_EVIDENCE_FILES=65536
MAX_EVIDENCE_BYTES=2*1024**3
EVIDENCE_MIN_RETENTION_SECONDS=6*3600
EVIDENCE_PRUNE_WATERMARK=0.70
_LOCK=threading.Lock()
_EVIDENCE_LOCK=threading.Lock()
_EVIDENCE_FOLDER_STATS={}
_EVIDENCE_RESCAN_WRITES=200
_RUNTIME=None


def load_config(path=CONFIG):
    doc=_read_json(Path(path));verify(doc,'mos_bayes_production_config_v1')
    sha(doc.get('model_pair_key'))
    if doc.get('metar_only_model_pair_key') is not None:
        sha(doc.get('metar_only_model_pair_key'))
    sha(doc.get('artifact_content_sha256'))
    if doc.get('seb_artifact_path') is not None or doc.get('seb_artifact_content_sha256') is not None:
        if not isinstance(doc.get('seb_artifact_path'), str) or not doc['seb_artifact_path']:
            raise ContractError('mos_runtime_config_path_invalid')
        sp = Path(doc['seb_artifact_path'])
        if sp.is_absolute() or '..' in sp.parts:
            raise ContractError('mos_runtime_config_path_invalid')
        sha(doc.get('seb_artifact_content_sha256'))
    if (doc['posterior_version']!=P0_MOS_POSTERIOR_VERSION or type(doc['enabled']) is not bool
            or doc['source_interval_seconds']!=900 or doc['source_workers']!=2):
        raise ContractError('mos_runtime_config_definition_invalid')
    for field in ('artifact_path','source_audit_path'):
        p=Path(doc[field])
        if p.is_absolute() or '..' in p.parts:raise ContractError('mos_runtime_config_path_invalid')
    stations=doc['stations']
    if not isinstance(stations,dict) or not 0<len(stations)<=49:raise ContractError('mos_runtime_station_cap')
    from .mos_production_sources import (
        NATIVE_SOURCES as _NATIVE_SAT_SOURCES,
        validate_satellite_publication_grace_minutes as _validate_sat_grace,
    )
    from .mos_satellite_reference_capture import SOURCE_IDS as _SAT_SOURCE_IDS
    _ALLOWED_FALLBACK_SATS = {*_SAT_SOURCE_IDS, *_NATIVE_SAT_SOURCES}
    for station,scope in stations.items():
        if (len(station)!=4 or not isinstance(scope,dict)
                or not {'settlement_timezone','satellite_product'}<=set(scope)
                or set(scope)-{'settlement_timezone','satellite_product','fallback_satellite_product','satellite_publication_grace_minutes'}):
            raise ContractError('mos_runtime_station_scope_invalid')
        fb=scope.get('fallback_satellite_product')
        if fb is not None and (fb not in _ALLOWED_FALLBACK_SATS or fb==scope['satellite_product']):
            raise ContractError('mos_runtime_station_scope_invalid')
        if 'satellite_publication_grace_minutes' in scope:
            _validate_sat_grace(
                scope.get('satellite_publication_grace_minutes'),
                allowed_products=_ALLOWED_FALLBACK_SATS,
                error_code='mos_runtime_station_scope_invalid',
            )
        ZoneInfo(scope['settlement_timezone'])
    return doc


def _envelope(conn,row):
    fields={'stage','checkpoint_id','station_id','event_date','settlement_timezone','decision_at_utc',
            'fresh_until_utc','posterior_version','posterior_sha256','bridge_sha256',
            'bucket_ordinals_json','probabilities_json','lineage_json'}
    d={k:row[k] for k in fields}
    for key in ('bucket_ordinals','probabilities','lineage'):
        d[key]=json.loads(d.pop(key+'_json'))
    d['lineage']=rehydrate_lineage_documents(conn,d['lineage'])
    env=ProbabilityEnvelope.from_mapping(d)
    if env.content_sha256!=row['content_sha256']:raise ContractError('mos_runtime_stored_envelope_hash_mismatch')
    return env


def read_scope(target_db,archive_db,station,day,at):
    """Read exact committed P0 and canonical archive hard facts; zero legacy P1 sidecar dependency."""
    started=time.monotonic()
    with _readonly(target_db,started) as conn:
        root_row=conn.execute("SELECT * FROM basket_probability_envelope WHERE station_id=? AND event_date=?"
            " AND +stage='P0' AND state='COMMITTED' AND decision_at_utc<=? ORDER BY decision_at_utc DESC LIMIT 1",
            (station,day,at)).fetchone()
        if root_row is None:raise ContractError('mos_runtime_p0_missing')
        root=_envelope(conn,root_row)
        if not root.is_servable(at):raise ContractError('mos_runtime_p0_stale')
        if instant(root_row['created_at'])>instant(at):
            raise ContractError('mos_runtime_source_committed_after_cut')
    from .metar_precision import official_temperature_c,REMARK_RESOLUTION_C,WHOLE_DEGREE_RESOLUTION_C
    from .metar_trajectory import SOFT_PATH_SOURCE_LANES, quantization_safe_hard_bound_c
    from .mos_bayes_materializer import _root_reference
    from .settlement_basis import report_settles
    with _readonly(archive_db,started) as conn:
        winner=conn.execute('SELECT * FROM reported_trajectory_canonical_station_day_bounds WHERE station_id=? AND event_date=?',
                            (station,day)).fetchone()
        if winner is None:raise ContractError('mos_runtime_canonical_bounds_missing')
        bound=dict(winner)
        if bound['settlement_timezone']!=root.settlement_timezone or instant(bound['updated_at'])>instant(at):
            raise ContractError('mos_runtime_canonical_bounds_invalid')
        winner_lane=str(bound.get('selected_source_lane') or '').strip().lower()
        if winner_lane in SOFT_PATH_SOURCE_LANES:
            has_awc_bounds=conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reported_trajectory_station_day_bounds'"
            ).fetchone()
            if has_awc_bounds is None:raise ContractError('mos_runtime_canonical_bounds_missing')
            awc_winner=conn.execute(
                "SELECT * FROM reported_trajectory_station_day_bounds WHERE source_lane='awc' AND station_id=? AND event_date=?",
                (station,day),
            ).fetchone()
            if awc_winner is None:raise ContractError('mos_runtime_canonical_bounds_missing')
            awc_bound=dict(awc_winner)
            if awc_bound['settlement_timezone']!=root.settlement_timezone or instant(awc_bound['updated_at'])>instant(at):
                raise ContractError('mos_runtime_canonical_bounds_invalid')
            obs_id=awc_bound.get('max_observation_id')
            expected_lane='awc'
            expected_max_c=float(awc_bound['reported_max_c'])
        else:
            obs_id=bound.get('max_observation_id')
            expected_lane=winner_lane
            expected_max_c=float(bound['observed_max_c'])
        if not isinstance(obs_id,str) or not obs_id:
            raise ContractError('mos_runtime_canonical_observation_missing')
        obs_cols_key = str(Path(archive_db).resolve())
        obs_cols = _ARCHIVE_OBS_COLS_CACHE.get(obs_cols_key)
        if obs_cols is None:
            obs_cols = frozenset(row['name'] for row in conn.execute('PRAGMA table_info(reported_trajectory_observations)').fetchall())
            _ARCHIVE_OBS_COLS_CACHE[obs_cols_key] = obs_cols
        select_cols='observation_id,station_id,source_lane,report_type,reported_temperature_c,raw_sha256,canonical_committed_at'
        if 'raw_text' in obs_cols:
            select_cols+=',raw_text'
        if 'correction_suspected' in obs_cols:
            select_cols+=',correction_suspected'
        obs_row=conn.execute(
            f'SELECT {select_cols} FROM reported_trajectory_observations WHERE observation_id=?',
            (obs_id,),
        ).fetchone()
        if obs_row is None:raise ContractError('mos_runtime_canonical_observation_missing')
        obs=dict(obs_row)
        if (obs['station_id']!=station
                or str(obs['source_lane']).strip().lower()!=expected_lane
                or not isinstance(obs.get('report_type'),str) or not obs['report_type']
                or abs(float(obs['reported_temperature_c'])-expected_max_c)>0.6
                or instant(obs['canonical_committed_at'])>instant(at)):
            raise ContractError('mos_runtime_canonical_observation_mismatch')
        if not report_settles(station,day,obs['report_type']):
            raise ContractError('mos_runtime_non_settling_observation_bound')
        if int(obs.get('correction_suspected') or 0)==1:
            has_reviews=conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reported_trajectory_station_halt_reviews'"
            ).fetchone()
            if has_reviews is None:
                raise ContractError('mos_runtime_unreviewed_correction_bound')
            rev_rows=[
                (instant(r['reviewed_at']), str(r['review_id'] or ''), str(r['decision'] or '').strip().upper())
                for r in conn.execute(
                    "SELECT review_id,decision,reviewed_at FROM reported_trajectory_station_halt_reviews"
                    " WHERE source_lane='awc' AND station_id=? AND event_date=? AND triggering_observation_id=?",
                    (station,day,obs_id),
                ).fetchall()
                if instant(r['reviewed_at'])<=instant(at)
            ]
            rev_rows.sort(key=lambda item:(item[0],item[1]))
            if not rev_rows or rev_rows[-1][2] not in {'CLEAR_REFERENCE_ONLY','CLEAR_WITH_REPLACEMENT'}:
                raise ContractError('mos_runtime_unreviewed_correction_bound')
        sha(obs['raw_sha256'])
    lane=expected_lane.upper()
    reported_c=float(obs['reported_temperature_c'])
    raw_text=obs.get('raw_text')
    if isinstance(raw_text,str) and raw_text.strip():
        _,resolution_c=official_temperature_c(raw_text,whole_degree_c=round(reported_c))
    else:
        resolution_c=REMARK_RESOLUTION_C if abs(reported_c-round(reported_c))>1e-6 else WHOLE_DEGREE_RESOLUTION_C
    intervals=_root_reference(root,str(root_row['created_at']))['bucket_intervals_c']
    hard_bound_c=quantization_safe_hard_bound_c(
        reported_c,
        {k:v[1] for k,v in intervals.items()},
        resolution_c=resolution_c,
    )
    high_text=format(reported_c,'g')
    bound_text=format(hard_bound_c,'g')
    facts={
        'canonical_observation_event_id':str(obs['observation_id']),
        'canonical_observation_sha256':str(obs['raw_sha256']),
        'canonical_observation_committed_at':str(obs['canonical_committed_at']),
        'settlement_timezone':str(bound['settlement_timezone']),
        'source_lane':lane,
        'report_type':str(obs['report_type']),
        'hard_bound_id':f"{station}:{day}:{lane}:{obs['observation_id']}",
        'reported_high_c':high_text,
        'metar_trajectory_running_high_c':high_text,
        'metar_trajectory_hard_bound_c':bound_text,
    }
    return root,str(root_row['created_at']),facts,bound


def read_soft_bound_guard(
    archive_db,
    *,
    station_id,
    event_date,
    settlement_timezone,
    as_of_utc,
    intervals,
    enable_midnight_speci_soft_bound=True,
):
    """Strictly read-only check for Mechanism B soft-bound uncertainty (COR / midnight SPECI)."""
    from .awc_station_day_bounds import evaluate_awc_station_day_guard
    from .metar_precision import REMARK_RESOLUTION_C, WHOLE_DEGREE_RESOLUTION_C
    from .metar_trajectory import quantization_safe_hard_bound_c

    started = time.monotonic()
    with _readonly(archive_db, started) as conn:
        guard = evaluate_awc_station_day_guard(
            conn,
            station_id=station_id,
            event_date=event_date,
            settlement_timezone=settlement_timezone,
            as_of_utc=as_of_utc,
            enable_midnight_speci_soft_bound=enable_midnight_speci_soft_bound,
        )
    if not guard or not guard.get("soft_bound_active"):
        return None
    alt_raw = guard.get("soft_floor_alt_c")
    prim_raw = guard.get("primary_bound_c")
    eps_raw = float(guard.get("soft_floor_eps") or 0.0)
    if alt_raw is None or prim_raw is None or not (0.0 < eps_raw < 1.0):
        return None
    alt_f = float(alt_raw)
    prim_f = float(prim_raw)
    alt_res = REMARK_RESOLUTION_C if abs(alt_f - round(alt_f)) > 1e-6 else WHOLE_DEGREE_RESOLUTION_C
    prim_res = REMARK_RESOLUTION_C if abs(prim_f - round(prim_f)) > 1e-6 else WHOLE_DEGREE_RESOLUTION_C
    upper_map = {k: v[1] for k, v in intervals.items()}
    alt_safe = quantization_safe_hard_bound_c(alt_f, upper_map, resolution_c=alt_res)
    prim_safe = quantization_safe_hard_bound_c(prim_f, upper_map, resolution_c=prim_res)
    if alt_safe >= prim_safe - 1e-9:
        return None
    return {
        "schema": str(guard["schema"]),
        "active": True,
        "reason": str(guard.get("soft_bound_reason") or "COR_UPWARD_MAX_DIVERGENCE_SOFT_BOUND"),
        "primary_bound_c": float(prim_safe),
        "soft_floor_alt_c": float(alt_safe),
        "soft_floor_eps": float(eps_raw),
        "suspend_lock_cap": bool(guard.get("suspend_lock_cap", True)),
    }


def build_result(root,committed,facts,bounds,source,artifact,*,decision_at_utc,seb_artifact=None,soft_bound_guard=None):
    """Pure boundary after complete source validation, before writer handoff."""
    from .mos_bayes_materializer import materialize_mos_bayes,HARD_BOUND_SCHEMA
    from .metar_trajectory import hard_bound_excluded_buckets
    if source.get('state')!='READY_CANDIDATE':raise ContractError('mos_runtime_source_not_ready')
    ordered=sorted(root.bucket_ordinals,key=root.bucket_ordinals.__getitem__)
    from .mos_bayes_materializer import _root_reference
    intervals=_root_reference(root,committed)['bucket_intervals_c']
    raw_hard_bound=facts.get('metar_trajectory_hard_bound_c') if isinstance(facts,dict) else None
    high=float(raw_hard_bound) if raw_hard_bound not in (None,'') else float(bounds['observed_max_c'])
    eff_facts=dict(facts)
    active_soft = isinstance(soft_bound_guard, dict) and bool(soft_bound_guard.get('active'))
    if active_soft:
        alt_c = float(soft_bound_guard['soft_floor_alt_c'])
        if alt_c < high:
            high = alt_c
            eff_facts['metar_trajectory_hard_bound_c'] = format(high, 'g')
    excluded=list(hard_bound_excluded_buckets(ordered,{k:intervals[k][1] for k in ordered},high))
    proof=sealed({'schema':HARD_BOUND_SCHEMA,'station_id':root.station_id,'event_date':root.event_date,
        'settlement_timezone':root.settlement_timezone,'p0_root_content_sha256':root.content_sha256,
        'as_of_utc':source['prefix']['as_of_utc'],'hard_bound_c':high,'excluded_buckets':excluded,
        'canonical_bounds_content_sha256':content_sha256(bounds),
        'canonical_observation_content_sha256':eff_facts['canonical_observation_sha256']})
    sat_lineage=None
    sel=source.get('satellite_selection')
    if isinstance(sel,dict) and sel.get('mode'):
        sat_lineage={
            'mos_satellite_source_mode':str(sel['mode']),
            'mos_satellite_primary_product':str(sel.get('configured_primary_product') or 'NONE'),
            'mos_satellite_selected_product':str(sel.get('selected_product') or 'NONE'),
            'mos_satellite_selected_source_id':str(sel.get('selected_source_id') or 'NONE'),
            'mos_satellite_lineage_class':str(sel.get('selected_lineage_class') or 'NONE'),
            'mos_satellite_fallback_reason':str(sel.get('fallback_reason') or 'NONE'),
        }
    env=materialize_mos_bayes(root,source['prefix'],artifact,decision_at_utc=decision_at_utc,
        root_committed_at_utc=committed,excluded_buckets=excluded,hard_bound_proof=proof,
        observation_evidence_lineage=eff_facts,satellite_source_lineage=sat_lineage,
        seb_artifact=seb_artifact,soft_bound_guard=(soft_bound_guard if active_soft else None))
    return sealed({'schema':'mos_bayes_runtime_result_v1','envelope':env.to_dict(),
        'root_content_sha256':root.content_sha256,'source':source,'canonical_bounds_row':bounds,
        'canonical_bounds_reference_definition':'CONTENT_HASH_OF_UNIQUE_CANONICAL_WINNER_ROW',
        'hard_bound_reference':proof,'observation_facts':eff_facts})


def assert_canonical_bound_unchanged(result,*,at_utc,archive_db=SHARED_LIVE_DB):
    """Single-key compare before an SSOT write, never a source scan/capture."""
    from .metar_trajectory import SOFT_PATH_SOURCE_LANES
    started=time.monotonic();scope=result['canonical_bounds_row']
    path=Path(archive_db).resolve(strict=True)
    with closing(sqlite3.connect('file:'+quote(str(path),safe='/')+'?mode=ro',uri=True,timeout=0.25)) as conn:
        conn.execute('PRAGMA query_only=ON');conn.execute('PRAGMA cache_size=-128');conn.execute('PRAGMA mmap_size=0')
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,32768)
        conn.set_progress_handler(lambda:int(time.monotonic()-started>.5),100)
        cursor=conn.execute('SELECT * FROM reported_trajectory_canonical_station_day_bounds WHERE station_id=? AND event_date=?',
                            (scope['station_id'],scope['event_date']))
        row=cursor.fetchone()
        current=dict(zip((c[0] for c in cursor.description),row)) if row is not None else None
        awc_row=None
        if str(scope.get('selected_source_lane') or '').strip().lower() in SOFT_PATH_SOURCE_LANES:
            has_awc=conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reported_trajectory_station_day_bounds'"
            ).fetchone()
            if has_awc is None:
                raise ContractError('mos_runtime_canonical_bound_superseded')
            awc_row=conn.execute(
                "SELECT max_observation_id,updated_at FROM reported_trajectory_station_day_bounds"
                " WHERE source_lane='awc' AND station_id=? AND event_date=?",
                (scope['station_id'],scope['event_date']),
            ).fetchone()
    if (time.monotonic()-started>.5 or current is None or content_sha256(current)!=content_sha256(scope)
            or instant(current['updated_at'])>instant(at_utc)):
        raise ContractError('mos_runtime_canonical_bound_superseded')
    if str(scope.get('selected_source_lane') or '').strip().lower() in SOFT_PATH_SOURCE_LANES:
        expected_obs_id=str((result.get('observation_facts') or {}).get('canonical_observation_event_id') or '')
        if (awc_row is None or str(awc_row[0] or '')!=expected_obs_id
                or instant(awc_row[1])>instant(at_utc)):
            raise ContractError('mos_runtime_canonical_bound_superseded')


def _scan_and_bound_evidence(folder: Path, body_len: int) -> tuple[int, int]:
    """Scan ``folder``, pruning expired (>6h) ``.json`` receipts oldest-first if at cap."""
    entries_meta = []
    count = total = 0
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.is_symlink():
                raise ContractError('mos_runtime_evidence_capacity')
            st = entry.stat(follow_symlinks=False)
            count += 1
            total += st.st_size
            if entry.name.endswith('.json') and not entry.name.startswith('.'):
                entries_meta.append((st.st_mtime_ns, st.st_size, entry.path))
    if count >= MAX_EVIDENCE_FILES or total + body_len > MAX_EVIDENCE_BYTES:
        cutoff_ns = time.time_ns() - int(EVIDENCE_MIN_RETENTION_SECONDS * 1_000_000_000)
        target_files = max(1, int(MAX_EVIDENCE_FILES * EVIDENCE_PRUNE_WATERMARK))
        target_bytes = max(body_len, int(MAX_EVIDENCE_BYTES * EVIDENCE_PRUNE_WATERMARK))
        entries_meta.sort(key=lambda item: item[0])
        removed = False
        for mtime_ns, fsize, fpath in entries_meta:
            if count < target_files and total + body_len <= target_bytes:
                break
            if mtime_ns > cutoff_ns:
                break
            try:
                os.unlink(fpath)
                count -= 1
                total -= fsize
                removed = True
            except FileNotFoundError:
                count = max(0, count - 1)
                total = max(0, total - fsize)
        if removed:
            _sync_dir(folder)
    if count >= MAX_EVIDENCE_FILES or total + body_len > MAX_EVIDENCE_BYTES:
        raise ContractError('mos_runtime_evidence_capacity')
    return count, total


_EVIDENCE_FSYNC_LOCK = threading.Lock()
_EVIDENCE_FSYNC_PENDING: list[tuple[Path, Path]] = []
_EVIDENCE_FSYNC_EVENT = threading.Event()
_EVIDENCE_FSYNC_THREAD: threading.Thread | None = None


def _evidence_fsync_loop() -> None:
    while True:
        _EVIDENCE_FSYNC_EVENT.wait(2.0)
        _EVIDENCE_FSYNC_EVENT.clear()
        with _EVIDENCE_FSYNC_LOCK:
            batch = list(_EVIDENCE_FSYNC_PENDING)
            _EVIDENCE_FSYNC_PENDING.clear()
        if not batch:
            continue
        synced_dirs: set[Path] = set()
        for fpath, folder in batch:
            try:
                fd = os.open(fpath, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            except OSError:
                pass
            synced_dirs.add(folder)
        for folder in synced_dirs:
            try:
                _sync_dir(folder)
            except OSError:
                pass


def _enqueue_evidence_fsync(fpath: Path, folder: Path) -> None:
    global _EVIDENCE_FSYNC_THREAD
    with _EVIDENCE_FSYNC_LOCK:
        if len(_EVIDENCE_FSYNC_PENDING) < 256:
            _EVIDENCE_FSYNC_PENDING.append((fpath, folder))
        if _EVIDENCE_FSYNC_THREAD is None or not _EVIDENCE_FSYNC_THREAD.is_alive():
            _EVIDENCE_FSYNC_THREAD = threading.Thread(
                target=_evidence_fsync_loop,
                name='mos-evidence-fsync',
                daemon=True,
            )
            _EVIDENCE_FSYNC_THREAD.start()
    _EVIDENCE_FSYNC_EVENT.set()


def _load_evidence_stats_sidecar(folder_key: str, dir_st) -> dict | None:
    sidecar = _EVIDENCE_STATS_SIDECAR
    if sidecar is None or not sidecar.exists():
        return None
    try:
        doc = json.loads(sidecar.read_bytes().decode('utf-8'))
        if (
            isinstance(doc, dict)
            and doc.get('folder_key') == folder_key
            and doc.get('mtime_ns') == dir_st.st_mtime_ns
            and doc.get('ctime_ns') == dir_st.st_ctime_ns
            and type(doc.get('count')) is int and doc['count'] >= 0
            and type(doc.get('total')) is int and doc['total'] >= 0
        ):
            return {
                'mtime_ns': doc['mtime_ns'],
                'ctime_ns': doc['ctime_ns'],
                'count': doc['count'],
                'total': doc['total'],
                'writes': int(doc.get('writes') or 0),
            }
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return None


def _save_evidence_stats_sidecar(folder_key: str, stats: dict) -> None:
    sidecar = _EVIDENCE_STATS_SIDECAR
    if sidecar is None:
        return
    try:
        payload = json.dumps({'folder_key': folder_key, **stats}, separators=(',', ':')).encode('utf-8')
        fd, tmp = tempfile.mkstemp(prefix='.ev-stats-', dir=sidecar.parent)
        try:
            with os.fdopen(fd, 'wb') as fh:
                fh.write(payload)
            os.replace(tmp, sidecar)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    except OSError:
        pass


def _persist_evidence(result,runtime_root):
    folder=runtime_root/'evidence';folder.mkdir(parents=True,exist_ok=True)
    path=folder/(result['content_sha256']+'.json');body=_body(result)
    if path.exists():
        if _read_json(path)!=result:raise ContractError('mos_runtime_evidence_conflict')
        return
    folder_key=str(folder.resolve())
    is_prod_runtime = (runtime_root == RUNTIME)
    with _EVIDENCE_LOCK:
        if path.exists():
            if _read_json(path)!=result:raise ContractError('mos_runtime_evidence_conflict')
            return
        dir_st=folder.stat()
        cached=_EVIDENCE_FOLDER_STATS.get(folder_key)
        if cached is None and is_prod_runtime:
            cached=_load_evidence_stats_sidecar(folder_key, dir_st)
        need_scan=(
            cached is None
            or cached['mtime_ns']!=dir_st.st_mtime_ns
            or cached['ctime_ns']!=dir_st.st_ctime_ns
            or cached['writes']>=_EVIDENCE_RESCAN_WRITES
            or cached['count']>=int(MAX_EVIDENCE_FILES*0.95)
            or cached['total']+len(body)>int(MAX_EVIDENCE_BYTES*0.95)
        )
        if need_scan:
            count,total=_scan_and_bound_evidence(folder,len(body))
            writes=0
        else:
            count=cached['count'];total=cached['total'];writes=cached['writes']
            if count>=MAX_EVIDENCE_FILES or total+len(body)>MAX_EVIDENCE_BYTES:
                count,total=_scan_and_bound_evidence(folder,len(body))
                writes=0
        fd,name=tempfile.mkstemp(prefix='.evidence-',dir=folder)
        try:
            with os.fdopen(fd,'wb') as handle:
                handle.write(body);handle.flush()
                if not is_prod_runtime:
                    os.fsync(handle.fileno())
            os.replace(name,path)
            if not is_prod_runtime:
                _sync_dir(folder)
            else:
                _enqueue_evidence_fsync(path, folder)
        finally:
            if os.path.exists(name):os.unlink(name)
        after_st=folder.stat()
        stats_entry={
            'mtime_ns':after_st.st_mtime_ns,
            'ctime_ns':after_st.st_ctime_ns,
            'count':count+1,
            'total':total+len(body),
            'writes':writes+1,
        }
        _EVIDENCE_FOLDER_STATS[folder_key]=stats_entry
        if is_prod_runtime:
            _save_evidence_stats_sidecar(folder_key, stats_entry)
        # Append O(1) checkpoint_id -> filename index on SSD so read-only boards
        # (SEB-BSM) locate new receipts without scanning thousands of HDD files.
        idx_path=EVIDENCE_CHECKPOINT_INDEX
        if idx_path is not None and runtime_root==RUNTIME:
            cp_id=(result.get('envelope') or {}).get('checkpoint_id') if isinstance(result,dict) else None
            if isinstance(cp_id,str) and cp_id:
                try:
                    line=json.dumps({'cp':cp_id,'file':path.name,'mtime':time.time()},separators=(',',':'))+'\n'
                    with idx_path.open('a',encoding='utf-8') as idx_fh:
                        idx_fh.write(line)
                except OSError:
                    pass


def compute_scope(config,station,*,target_db=DEFAULT_TARGET_DB,archive_db=SHARED_LIVE_DB,runtime_root=RUNTIME,allow_network=True):
    """One bounded read/source/compute job. Never opens a write connection."""
    started=time.monotonic();runtime_root=Path(runtime_root);_guard(runtime_root,started)
    runtime_root.mkdir(parents=True,exist_ok=True)
    at=now_utc();scope=config['stations'][station]
    local_now=instant(at).astimezone(ZoneInfo(scope['settlement_timezone']))
    if (local_now.hour>=6 and scope.get('satellite_product') is None
            and scope.get('fallback_satellite_product') is None
            and not config.get('metar_only_model_pair_key')):
        raise ContractError('mos_runtime_source_wait:MOS_SOURCE_SATELLITE_PRODUCT_NOT_SUPPORTED')
    day=local_now.date().isoformat()
    root,committed,facts,bounds=read_scope(target_db,archive_db,station,day,at)
    package=_load_cached_activation_package(
        ROOT/config['artifact_path'], ROOT/config['source_audit_path'],
        at_utc=at, expected_sha256=config['artifact_content_sha256'],
    )
    if (isinstance(package.get('source_audit'),dict)
            and package['source_audit']['frozen_base_reference']['source_pair_sha256']!=config['model_pair_key']):
        raise ContractError('mos_runtime_config_model_pair_mismatch')
    if (config.get('metar_only_model_pair_key') is not None
            and isinstance(package.get('source_audit'),dict)
            and isinstance(package['source_audit'].get('metar_only_base_reference'),dict)
            and package['source_audit']['metar_only_base_reference']['source_pair_sha256']!=config['metar_only_model_pair_key']):
        raise ContractError('mos_runtime_config_metar_only_model_pair_mismatch')
    seb_artifact=None
    if config.get('seb_artifact_path') is not None:
        seb_artifact=_load_cached_seb_artifact(
            ROOT/config['seb_artifact_path'],
            expected_sha256=config['seb_artifact_content_sha256'],
        )
    request={'schema':'mos_production_source_request_v1','as_of_utc':at,'model_pair_key':config['model_pair_key'],
        'satellite_product':scope['satellite_product'],'target_db':str(target_db),'archive_db':str(archive_db),
        'allow_network':allow_network,'p0_envelope':root.to_dict(),'p0_content_sha256':root.content_sha256,
        'p0_committed_at_utc':committed}
    if isinstance(seb_artifact, dict) and bool(seb_artifact.get('continuous_obs_clock', False)):
        request['continuous_obs_clock']=True
    if isinstance(seb_artifact, dict) and isinstance(seb_artifact.get('shape_aggregation_mode'), str):
        request['shape_aggregation_mode']=str(seb_artifact['shape_aggregation_mode'])
    if isinstance(seb_artifact, dict) and isinstance(seb_artifact.get('feature_profile'), str):
        request['seb_feature_profile']=str(seb_artifact['feature_profile'])
    if config.get('metar_only_model_pair_key') is not None:
        request['metar_only_model_pair_key']=config['metar_only_model_pair_key']
    if scope.get('fallback_satellite_product') is not None:
        request['fallback_satellite_product']=scope['fallback_satellite_product']
    if scope.get('satellite_publication_grace_minutes') is not None:
        request['satellite_publication_grace_minutes']=scope['satellite_publication_grace_minutes']
    tmp_parent = _WARM_TMP_ROOT if (_WARM_TMP_ROOT is not None and runtime_root == RUNTIME) else runtime_root
    tmp_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='scope-',dir=tmp_parent) as tmp:
        request_path=Path(tmp)/'request.json';request_path.write_bytes(_body(request))
        use_warm = (subprocess.Popen is _ORIG_POPEN)
        if use_warm:
            worker = _acquire_warm_worker(runtime_root/'sources')
            ok_flag, source = worker.run_request(request_path, runtime_root/'sources', timeout_sec=_WARM_WORKER_TIMEOUT_SEC)
            verify(source,'mos_production_source_scope_v1')
            if (not ok_flag) or source.get('state')!='READY_CANDIDATE':
                raise ContractError('mos_runtime_source_wait:'+','.join(source.get('reasons',[]) or [
                    a.get('reasons',['unknown'])[0] for a in source.get('attempts',[])][-1:]))
        else:
            output=Path(tmp)/'output.json';err=Path(tmp)/'stderr.txt'
            # CLI bounds its own worker. Parent enforces a final wall-clock bound.
            command=[sys.executable,str(ROOT/'scripts/capture_mos_production_scope.py'),str(request_path),
                     '--cache-root',str(runtime_root/'sources')]
            with output.open('wb') as stdout,err.open('wb') as stderr:
                process=subprocess.Popen(command,stdout=stdout,stderr=stderr,cwd=ROOT,start_new_session=True)
                try:process.wait(timeout=95)
                except subprocess.TimeoutExpired:
                    # Terminate the complete source process tree, including the
                    # CLI's signal-bounded worker, before releasing this slot.
                    os.killpg(process.pid,signal.SIGTERM)
                    try:process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid,signal.SIGKILL);process.wait(timeout=2)
                    raise ContractError('mos_runtime_source_process_timeout')
            if output.stat().st_size>1024**2 or err.stat().st_size>16384:raise ContractError('mos_runtime_process_output_cap')
            source=_read_json(output)
            verify(source,'mos_production_source_scope_v1')
            if process.returncode or source.get('state')!='READY_CANDIDATE':
                raise ContractError('mos_runtime_source_wait:'+','.join(source.get('reasons',[]) or [
                    a.get('reasons',['unknown'])[0] for a in source.get('attempts',[])][-1:]))
        if instant(source['prefix']['as_of_utc'])!=instant(at):
            raise ContractError('mos_runtime_source_cutoff_mismatch')
    _guard(runtime_root,started)
    from .mos_bayes_materializer import _root_reference as _rt_root_ref
    soft_guard=read_soft_bound_guard(
        archive_db,
        station_id=station,
        event_date=day,
        settlement_timezone=scope['settlement_timezone'],
        as_of_utc=at,
        intervals=_rt_root_ref(root,committed)['bucket_intervals_c'],
    )
    result=build_result(root,committed,facts,bounds,source,package['artifact'],decision_at_utc=now_utc(),seb_artifact=seb_artifact,soft_bound_guard=soft_guard)
    _persist_evidence(result,runtime_root)
    return result


def _schedule_native_jaxa_swr(config):
    """Non-blocking hourly native Himawari L3 SWR prefetch for Asian/Oceania stations.

    ``jaxa_ptree_radiation.measured`` downloads each full-disk UTC hour once
    in its own background thread (zero SSOT writes) and commits the raw object
    plus decoded SWR facts to ``PhysicalSourceStore``.
    """
    now = datetime.now(timezone.utc)
    hours_utc: set[datetime] = set()
    rep_station: str | None = None
    for station, scope in (config.get('stations') or {}).items():
        if not isinstance(scope, dict) or (
            scope.get('satellite_product') != 'jaxa_himawari_l3_swr'
            and scope.get('fallback_satellite_product') != 'jaxa_himawari_l3_swr'
        ):
            continue
        tz_name = scope.get('settlement_timezone')
        if not tz_name:
            continue
        rep_station = rep_station or station
        zone = ZoneInfo(tz_name)
        local = now.astimezone(zone)
        if local.hour < 5:
            continue
        day_start = datetime.combine(local.date(), datetime.min.time(), zone)
        for h in range(6, min(max(local.hour, 6), 17) + 1):
            interval_start = (day_start + timedelta(hours=h - 1)).astimezone(timezone.utc)
            interval_end = interval_start + timedelta(hours=1)
            if interval_end <= now:
                lo_hr = interval_start.replace(minute=0, second=0, microsecond=0)
                hours_utc.add(lo_hr)
                if interval_start.minute != 0:
                    hi_hr = lo_hr + timedelta(hours=1)
                    if hi_hr + timedelta(hours=1) <= now:
                        hours_utc.add(hi_hr)
    if rep_station and hours_utc:
        from . import jaxa_ptree_radiation as jaxa
        jaxa.measured(rep_station, sorted(hours_utc))


def _schedule_native_goes_swr(config):
    """Non-blocking hourly native NOAA GOES ABI-L2-DSRF prefetch for Americas stations.

    Commits immutable official_native SWR facts to PhysicalSourceStore on its
    own background thread (zero SSOT writes).
    """
    from .station_registry import station_coordinates
    from . import goes_surface_radiation as goes

    now = datetime.now(timezone.utc)
    station_batches: list[tuple[str, float, float, list[datetime]]] = []
    for station, scope in (config.get('stations') or {}).items():
        if not isinstance(scope, dict) or (
            scope.get('satellite_product') != goes.NATIVE_PRODUCT
            and scope.get('fallback_satellite_product') != goes.NATIVE_PRODUCT
        ):
            continue
        tz_name = scope.get('settlement_timezone')
        if not tz_name:
            continue
        zone = ZoneInfo(tz_name)
        local = now.astimezone(zone)
        if local.hour < 5:
            continue
        day_start = datetime.combine(local.date(), datetime.min.time(), zone)
        hours_utc: list[datetime] = []
        for h in range(6, min(max(local.hour, 6), 17) + 1):
            interval_start = (day_start + timedelta(hours=h - 1)).astimezone(timezone.utc)
            if interval_start + timedelta(hours=1) <= now:
                hours_utc.append(interval_start.replace(minute=0, second=0, microsecond=0))
        if hours_utc:
            coords = station_coordinates(station)
            station_batches.append((station, coords['latitude'], coords['longitude'], sorted(hours_utc, reverse=True)))
    if station_batches:
        max_len = max(len(hrs) for *_, hrs in station_batches)
        for idx in range(max_len):
            for st, lat, lon, hrs in station_batches:
                if idx < len(hrs):
                    goes.prefetch_physical_dsr(st, lat, lon, [hrs[idx]])


def _schedule_native_dwd_sis_swr(config):
    """Non-blocking hourly native DWD Open Data SIS prefetch (EAv4 + FDv3).

    Commits immutable official_native multi-station SWR facts to
    PhysicalSourceStore on dedicated background threads (zero SSOT writes).
    """
    from . import dwd_sis_radiation as dwd_sis

    now = datetime.now(timezone.utc)
    hours_by_prod: dict[str, set[datetime]] = {
        dwd_sis.NATIVE_EA_PRODUCT: set(),
        dwd_sis.NATIVE_FD_PRODUCT: set(),
    }
    active_prods: set[str] = set()
    for station, scope in (config.get('stations') or {}).items():
        if not isinstance(scope, dict):
            continue
        matched_prods = [
            p for p in (scope.get('satellite_product'), scope.get('fallback_satellite_product'))
            if p in hours_by_prod
        ]
        if not matched_prods:
            continue
        tz_name = scope.get('settlement_timezone')
        if not tz_name:
            continue
        zone = ZoneInfo(tz_name)
        local = now.astimezone(zone)
        if local.hour < 5:
            continue
        if local.hour <= 17:
            active_prods.update(matched_prods)
        day_start = datetime.combine(local.date(), datetime.min.time(), zone)
        for h in range(6, min(max(local.hour, 6), 17) + 1):
            interval_start = (day_start + timedelta(hours=h - 1)).astimezone(timezone.utc)
            if interval_start + timedelta(hours=1) <= now:
                hr_utc = interval_start.replace(minute=0, second=0, microsecond=0)
                for prod in matched_prods:
                    hours_by_prod[prod].add(hr_utc)
    for prod, hrs in hours_by_prod.items():
        if hrs:
            dwd_sis.prefetch_physical_hours(prod, sorted(hrs, reverse=True))
        if prod in active_prods:
            dwd_sis.prefetch_intra_hour_scans(prod, now)


def _schedule_native_iodc_swr(config):
    """Non-blocking hourly native EUMETSAT LSA SAF IODC MDSSFTD prefetch.

    Commits immutable official_native multi-station SWR facts to
    PhysicalSourceStore on a dedicated background thread (zero SSOT writes).
    """
    from . import lsa_saf_iodc_radiation as iodc

    if not iodc.has_credentials():
        return
    now = datetime.now(timezone.utc)
    hours_utc: set[datetime] = set()
    any_active_day = False
    for station, scope in (config.get('stations') or {}).items():
        if not isinstance(scope, dict) or (
            scope.get('satellite_product') != iodc.NATIVE_PRODUCT
            and scope.get('fallback_satellite_product') != iodc.NATIVE_PRODUCT
        ):
            continue
        tz_name = scope.get('settlement_timezone')
        if not tz_name:
            continue
        zone = ZoneInfo(tz_name)
        local = now.astimezone(zone)
        if local.hour < 5:
            continue
        if local.hour <= 17:
            any_active_day = True
        day_start = datetime.combine(local.date(), datetime.min.time(), zone)
        for h in range(6, min(max(local.hour, 6), 17) + 1):
            interval_start = (day_start + timedelta(hours=h - 1)).astimezone(timezone.utc)
            interval_end = interval_start + timedelta(hours=1)
            if interval_end <= now:
                lo_hr = interval_start.replace(minute=0, second=0, microsecond=0)
                hours_utc.add(lo_hr)
                if interval_start.minute != 0:
                    hi_hr = lo_hr + timedelta(hours=1)
                    if hi_hr + timedelta(hours=1) <= now:
                        hours_utc.add(hi_hr)
    if hours_utc:
        iodc.prefetch_physical_hours(sorted(hours_utc))
    if any_active_day:
        iodc.prefetch_intra_hour_scans(now)


def _schedule_native_himawari_l1b_swr(config):
    """Non-blocking hourly NOAA AWS Himawari-9 L1b Heliosat-2 SWR prefetch for East Asia.

    Commits immutable official_native multi-station SWR facts to
    PhysicalSourceStore on a dedicated background thread (zero SSOT writes).
    """
    from . import himawari_l1b_radiation as hima

    now = datetime.now(timezone.utc)
    hours_utc: set[datetime] = set()
    any_active_day = False
    for station, scope in (config.get('stations') or {}).items():
        if not isinstance(scope, dict) or (
            scope.get('satellite_product') != hima.NATIVE_PRODUCT
            and scope.get('fallback_satellite_product') != hima.NATIVE_PRODUCT
        ):
            continue
        tz_name = scope.get('settlement_timezone')
        if not tz_name:
            continue
        zone = ZoneInfo(tz_name)
        local = now.astimezone(zone)
        if local.hour < 5:
            continue
        if local.hour <= 18:
            any_active_day = True
        day_start = datetime.combine(local.date(), datetime.min.time(), zone)
        for h in range(6, min(max(local.hour, 6), 18) + 1):
            interval_start = (day_start + timedelta(hours=h - 1)).astimezone(timezone.utc)
            if interval_start + timedelta(hours=1) <= now:
                hours_utc.add(interval_start.replace(minute=0, second=0, microsecond=0))
    if hours_utc:
        hima.prefetch_physical_hours(sorted(hours_utc, reverse=True))
    if any_active_day:
        hima.prefetch_intra_hour_scans(now)


_STRUCTURAL_WAIT_TOKENS = (
    'MOS_SOURCE_SATELLITE_PRODUCT_NOT_SUPPORTED',
    'MOS_SOURCE_NATIVE_SATELLITE_MISSING',
    'MOS_SOURCE_NO_COMPLETE_PREFIX_WITHIN_3H',
    'MOS_NATIVE_SHAPE_UNAVAILABLE',
    'MOS_SOURCE_D1_DAILY_ATTEMPT_ALREADY_USED',
    'MOS_SOURCE_PHYSICAL_STORE_QUOTA_REBUILD_PENDING',
    'MOS_SOURCE_OPEN_METEO_DAY_EXHAUSTED',
    'MOS_SOURCE_AWC_READ_BYTE_CAP',
    'MOS_LEGACY_24H_AXIS_AMBIGUOUS',
    'MOS_SOURCE_PROCESS_TIMEOUT',
    'MOS_SOURCE_DEADLINE',
    'mos_runtime_source_process_timeout',
    'mos_runtime_p0_missing',
    'mos_runtime_canonical_sidecar_missing',
)
# User ruling 2026-11-27 (「ZUUU优先级最高」): whenever ZUUU is eligible in
# ResidentMOS.poll(), schedule it ahead of all other eligible stations.
PRIORITY_STATIONS: tuple[str, ...] = ('ZUUU',)
# Active local daytime hours prioritized ahead of overnight off-hours stations
# while capping off-hours wait at 30 minutes so no station is ever starved.
ACTIVE_DAYTIME_LOCAL_HOURS: frozenset[int] = frozenset(range(7, 18))
OFF_HOURS_MAX_STARVE_SECONDS: float = 1800.0
RESIDENT_MOS_WORKERS: int = 2
ACTIVE_DAYTIME_REFRESH_SECONDS: float = 60.0
PAST_PEAK_KEEPALIVE_SECONDS: float = 720.0
OFF_HOURS_REFRESH_SECONDS: float = 900.0
IDEMPOTENT_MAX_DECISION_AGE_SECONDS: float = 540.0
IDEMPOTENT_MIN_REMAINING_FRESH_SECONDS: float = 900.0
IDEMPOTENT_PROB_TOL: float = 5e-4
# Do NOT include wall-clock-polluted hashes like ``mos_canonical_hard_bound_sha256``
# (which hashes ``hard_bound_proof.as_of_utc`` to the microsecond and would make
# ``_is_idempotent_active_p1`` return False 100% of the time). Every business field
# of ``hard_bound_proof`` is covered by ``p0_root_content_sha256``,
# ``canonical_observation_sha256``, ``reported_high_c``,
# ``metar_trajectory_hard_bound_c``, and ``hard_excluded_buckets``; adding
# ``mos_bayes_seb_inference_sha256`` also guarantees any SEB state-machine change
# (e.g., ``seb_probabilities``, ``tau``, ``mu_fut_c``, ``sky_forcing_c``) commits.
_IDEMPOTENT_LINEAGE_KEYS: tuple[str, ...] = (
    'p0_root_checkpoint_id',
    'p0_root_content_sha256',
    'canonical_observation_event_id',
    'canonical_observation_sha256',
    'reported_high_c',
    'metar_trajectory_hard_bound_c',
    'hard_excluded_buckets',
    'mos_evidence_valid_until_utc',
    'mos_bayes_evidence_mode',
    'mos_satellite_source_mode',
    'mos_satellite_selected_product',
    'mos_bayes_artifact_content_sha256',
    'mos_bayes_seb_artifact_sha256',
    'mos_bayes_seb_inference_sha256',
)


def _max_source_workers(config: object) -> int:
    if isinstance(config, dict):
        raw = config.get('source_workers')
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1:
            return raw
    return RESIDENT_MOS_WORKERS


def _station_local_day(scope: object, *, now_utc_dt: datetime | None = None) -> str | None:
    if not isinstance(scope, dict):
        return None
    tz_name = scope.get('settlement_timezone')
    if not tz_name:
        return None
    try:
        dt = now_utc_dt if now_utc_dt is not None else datetime.now(timezone.utc)
        return dt.astimezone(ZoneInfo(str(tz_name))).date().isoformat()
    except Exception:
        return None


def _read_current_running_high_c(
    station: str,
    day: str,
    *,
    archive_db: Path = SHARED_LIVE_DB,
) -> float | None:
    try:
        resolved = Path(archive_db).expanduser().resolve(strict=True)
        with closing(sqlite3.connect('file:' + quote(str(resolved), safe='/') + '?mode=ro', uri=True, timeout=0.5)) as conn:
            conn.execute('PRAGMA query_only=ON')
            row = conn.execute(
                'SELECT observed_max_c FROM reported_trajectory_canonical_station_day_bounds'
                ' WHERE station_id=? AND event_date=?',
                (station, day),
            ).fetchone()
            return None if (row is None or row[0] is None) else float(row[0])
    except Exception:
        return None


def _has_open_seb_edge_stop_position(conn: sqlite3.Connection, station: str, day: str) -> bool:
    try:
        tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='seb_edge_stop_lane_evaluation' LIMIT 1"
        ).fetchone()
        if tbl is None:
            return False
        row = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN action IN ('BUY','BUY_YES') THEN COALESCE(filled_shares, 0.0)"
            " WHEN action IN ('SELL_STOP','SELL_TP') THEN -COALESCE(filled_shares, 0.0) ELSE 0.0 END), 0.0)"
            " FROM seb_edge_stop_lane_evaluation"
            " WHERE lane='seb_edge_stop' AND station_id=? AND event_date=?",
            (station, day),
        ).fetchone()
        return bool(row is not None and float(row[0] or 0.0) >= 5.0 - 1e-6)
    except Exception:
        return False


def _check_station_past_peak(
    station: str,
    day: str,
    tz_name: str,
    *,
    target_db: Path = DEFAULT_TARGET_DB,
    now_utc_dt: datetime | None = None,
) -> tuple[bool, float | None]:
    """Use the canonical ``station_day_board.past_peak`` criterion so production
    freezes decision updates once a station-day is past peak (user ruling 2026-12-09),
    strictly after local daytime entry windows (10-17h) close and only for genuine
    daytime peaks (>=11h local), while keeping open seb_edge_stop positions alive
    through the 10-21h stop-loss window.
    Fails open to (False, None) on any read error so active stations are never starved.
    """
    try:
        from .station_day_board import _utc, past_peak  # noqa: PLC0415

        dt = now_utc_dt if now_utc_dt is not None else datetime.now(timezone.utc)
        zone = ZoneInfo(str(tz_name))
        local_now = dt.astimezone(zone)
        if local_now.hour < 18:
            return False, None
        resolved = Path(target_db).expanduser().resolve(strict=True)
        with closing(sqlite3.connect('file:' + quote(str(resolved), safe='/') + '?mode=ro', uri=True, timeout=0.8)) as conn:
            conn.execute('PRAGMA query_only=ON')
            conn.execute('PRAGMA mmap_size=0')
            if local_now.hour <= 21 and _has_open_seb_edge_stop_position(conn, station, day):
                return False, None
            info = past_peak(conn, station, day, zone, dt)
        peak_meta = info.get('peak') if isinstance(info.get('peak'), dict) else None
        peak_at = _utc(peak_meta.get('peak_at_utc')) if peak_meta else None
        if peak_at is None or peak_at.astimezone(zone).hour < 11:
            return False, None
        is_past = bool(info.get('past'))
        high = info.get('running_high_c')
        return is_past, (None if high is None else float(high))
    except Exception:
        return False, None


def _station_in_active_daytime(
    scope: object,
    *,
    now_utc_dt: datetime | None = None,
) -> bool:
    if not isinstance(scope, dict):
        return False
    tz_name = scope.get('settlement_timezone')
    if not tz_name:
        return False
    try:
        dt = now_utc_dt if now_utc_dt is not None else datetime.now(timezone.utc)
        return dt.astimezone(ZoneInfo(str(tz_name))).hour in ACTIVE_DAYTIME_LOCAL_HOURS
    except Exception:
        return False


def _station_priority_tier(
    station: str,
    scope: object,
    *,
    now_mono: float,
    last_attempt: float,
    now_utc_dt: datetime,
) -> int:
    if station in PRIORITY_STATIONS:
        return 0
    # After a station has run once, cap off-hours wait at 30 minutes so no
    # station is starved; on cold start (last_attempt <= 0), prioritize active
    # daytime stations ahead of overnight stations.
    if last_attempt > 0.0 and (now_mono - last_attempt) >= OFF_HOURS_MAX_STARVE_SECONDS:
        return 1
    if isinstance(scope, dict):
        tz_name = scope.get('settlement_timezone')
        if tz_name:
            try:
                local_hour = now_utc_dt.astimezone(ZoneInfo(str(tz_name))).hour
                return 1 if local_hour in ACTIVE_DAYTIME_LOCAL_HOURS else 2
            except Exception:
                pass
    return 1


def _seed_station_freshness(target_db: Path = DEFAULT_TARGET_DB) -> dict[str, str]:
    """Read each station's latest committed ``p0_mos_bayes_v4`` decision_at_utc.

    Used only to break startup ties in ``ResidentMOS.poll()`` so restarts
    prioritize the stalest stations first rather than always starting
    alphabetically at ``CYYZ`` and starving ``Z*`` stations at #47-#49.
    Never blocks or raises on test/missing DBs.
    """
    try:
        resolved = Path(target_db).expanduser().resolve(strict=True)
        with closing(sqlite3.connect('file:' + quote(str(resolved), safe='/') + '?mode=ro', uri=True, timeout=1.0)) as conn:
            conn.execute('PRAGMA query_only=ON')
            conn.execute('PRAGMA mmap_size=0')
            row = conn.execute('SELECT MAX(rowid) FROM basket_probability_envelope').fetchone()
            mx = int(row[0]) if row and row[0] is not None else 0
            if mx <= 0:
                return {}
            return {
                str(st): str(ts or '')
                for st, ts in conn.execute(
                    'SELECT station_id, MAX(decision_at_utc) FROM basket_probability_envelope'
                    ' WHERE rowid > ? AND posterior_version = ? AND state = ?'
                    ' GROUP BY station_id',
                    (max(0, mx - 25000), P0_MOS_POSTERIOR_VERSION, 'COMMITTED'),
                )
            }
    except Exception:
        return {}


def _seed_metar_only_degraded(
    stations: object = None,
    target_db: Path = DEFAULT_TARGET_DB,
) -> set[tuple[str, str]]:
    """Seed currently degraded ``METAR_ONLY_NO_SAT`` ``(station_id, event_date)`` pairs
    from SSOT on startup using ``basket_probability_envelope_station_stage_recency_idx``
    (48 single-row index seeks, zero table scan) so a cold restart during local evening
    immediately wakes them as soon as backfilled daytime satellite frames commit."""
    try:
        station_ids = sorted(str(s) for s in (stations or ()) if str(s or '').strip())
        if not station_ids:
            return set()
        resolved = Path(target_db).expanduser().resolve(strict=True)
        with closing(sqlite3.connect('file:' + quote(str(resolved), safe='/') + '?mode=ro', uri=True, timeout=1.0)) as conn:
            conn.execute('PRAGMA query_only=ON')
            conn.execute('PRAGMA mmap_size=0')
            out: set[tuple[str, str]] = set()
            for st in station_ids:
                row = conn.execute(
                    "SELECT event_date, posterior_version,"
                    " json_extract(lineage_json, '$.mos_bayes_evidence_mode')"
                    " FROM basket_probability_envelope"
                    " WHERE station_id=? AND stage='P1' AND state='COMMITTED'"
                    " ORDER BY decision_at_utc DESC LIMIT 1",
                    (st,),
                ).fetchone()
                if (
                    row is not None
                    and row[0]
                    and str(row[1] or '') == P0_MOS_POSTERIOR_VERSION
                    and str(row[2] or '') == 'METAR_ONLY_NO_SAT'
                ):
                    out.add((st, str(row[0])))
            return out
    except Exception:
        return set()


class ResidentMOS:
    def __init__(self,config):
        self.config=config;self.ready={};self.pending={};self.last={};self.last_attempt={};self.errors={}
        self.retry_after={}
        self._seed_order=_seed_station_freshness()
        self._obs_woken=set();self._rerun_after_pending=set();self._wake_event=threading.Event()
        self._stop_event=threading.Event();self._stopped=False
        self._status_write_lock=threading.Lock()
        self._last_config_check=0.
        self._past_peak_frozen={};self._metar_only_degraded=_seed_metar_only_degraded((config or {}).get('stations'))
        self.last_status=0;self.status_identity=None;self.last_jaxa_schedule=0.
        self.last_quota_check=0.;self.quota_rebuild=None;self.quota_retry_after=0.
        workers=_max_source_workers(config)
        self.lock=threading.Lock();self.pool=ThreadPoolExecutor(max_workers=workers,thread_name_prefix='mos-source')
        self.thread=threading.Thread(target=self.run,name='mos-read-scheduler',daemon=True)
        self.thread.start()

    def stop(self, *, wait: bool = False, timeout: float = 5.0) -> None:
        """Stop background scheduler and worker pool cleanly so old instances never race."""
        self._stopped = True
        stop_ev = getattr(self, '_stop_event', None)
        if stop_ev is not None:
            stop_ev.set()
        wake_ev = getattr(self, '_wake_event', None)
        if wake_ev is not None:
            wake_ev.set()
        th = getattr(self, 'thread', None)
        if wait and th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=timeout)
        pool = getattr(self, 'pool', None)
        if pool is not None and hasattr(pool, 'shutdown'):
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                pool.shutdown(wait=False)

    def reload_config(self, new_config: dict, *, cfg_sig=None) -> bool:
        """Atomically hot-swap ``self.config`` in-place without leaking threads or resetting NWP cursor."""
        seb_rel = new_config.get('seb_artifact_path')
        seb_sha = new_config.get('seb_artifact_content_sha256')
        if isinstance(seb_rel, str) and seb_rel and isinstance(seb_sha, str) and len(seb_sha) == 64:
            _load_cached_seb_artifact(ROOT / seb_rel, expected_sha256=seb_sha)
        with self.lock:
            self.config = new_config
            if cfg_sig is not None:
                self._config_mtime_sig = cfg_sig
            self.ready.clear()
            rerun = getattr(self, '_rerun_after_pending', None)
            if rerun is None:
                rerun = set()
                self._rerun_after_pending = rerun
            rerun.update(self.pending.keys())
            self.last.clear()
            if isinstance(getattr(self, 'last_attempt', None), dict):
                self.last_attempt.clear()
            if isinstance(getattr(self, 'retry_after', None), dict):
                self.retry_after.clear()
            obs_woken = getattr(self, '_obs_woken', None)
            if isinstance(obs_woken, set):
                obs_woken.update(new_config.get('stations') or ())
            for k in list(self.errors.keys()):
                msg = str(self.errors.get(k) or '')
                if (
                    k == 'config_reload'
                    or 'seb_p1_artifact_digest_pinned_mismatch' in msg
                    or 'mos_runtime_config_' in msg
                    or 'artifact_sha256' in msg
                ):
                    self.errors.pop(k, None)
        wake_ev = getattr(self, '_wake_event', None)
        if wake_ev is not None:
            wake_ev.set()
        return True

    def _maybe_reload_config_from_disk(self) -> None:
        tracked_sig = getattr(self, '_config_mtime_sig', None)
        if tracked_sig is None:
            return
        cfg_path = getattr(self, '_config_path', CONFIG)
        try:
            st = Path(cfg_path).stat()
            cur_sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return
        if cur_sig == tracked_sig:
            return
        try:
            new_cfg = load_config(cfg_path)
            if not new_cfg.get('enabled'):
                return
            self.reload_config(new_cfg, cfg_sig=cur_sig)
        except Exception as exc:
            with self.lock:
                self.errors['config_reload'] = f"{type(exc).__name__}:{str(exc)[:160]}"

    def run(self):
        stop_ev = getattr(self, '_stop_event', None)
        while not getattr(self, '_stopped', False) and not (stop_ev is not None and stop_ev.is_set()):
            try:
                self.poll()
            except Exception as exc:
                with self.lock:self.errors['scheduler']=type(exc).__name__+':'+str(exc)[:160]
            if getattr(self, '_stopped', False) or (stop_ev is not None and stop_ev.is_set()):
                break
            wake_event=getattr(self,'_wake_event',None)
            if wake_event is not None:
                wake_event.wait(0.25)
                wake_event.clear()
            else:
                time.sleep(0.25)

    def poll(self):
        if getattr(self, '_stopped', False):
            return
        now=time.monotonic()
        if now - getattr(self, '_last_config_check', 0.) >= 5.:
            self._last_config_check = now
            self._maybe_reload_config_from_disk()
        if hasattr(self, 'quota_rebuild') and now-self.last_quota_check>=60.:
            self.last_quota_check=now
            self._maintain_physical_quota()
        if now - getattr(self, 'last_jaxa_schedule', 0.) >= 20.:
            self.last_jaxa_schedule = now
            for err_key, sched_fn in (
                ('jaxa_swr', _schedule_native_jaxa_swr),
                ('goes_swr', _schedule_native_goes_swr),
                ('dwd_sis_swr', _schedule_native_dwd_sis_swr),
                ('iodc_swr', _schedule_native_iodc_swr),
                ('himawari_l1b_swr', _schedule_native_himawari_l1b_swr),
            ):
                try:
                    sched_fn(self.config)
                except Exception as exc:
                    with self.lock:
                        self.errors[err_key] = type(exc).__name__ + ':' + str(exc)[:160]
        with self.lock:
            last_attempt_map=getattr(self,'last_attempt',None)
            if last_attempt_map is None:
                last_attempt_map={}
                self.last_attempt=last_attempt_map
            obs_woken=getattr(self,'_obs_woken',None)
            if obs_woken is None:
                obs_woken=set()
                self._obs_woken=obs_woken
            rerun_after_pending=getattr(self,'_rerun_after_pending',None)
            if rerun_after_pending is None:
                rerun_after_pending=set()
                self._rerun_after_pending=rerun_after_pending
            for station,future in list(self.pending.items()):
                if not future.done():continue
                del self.pending[station]
                if station in rerun_after_pending:
                    rerun_after_pending.discard(station)
                    try:
                        future.result()
                    except Exception:
                        pass
                    self.ready.pop(station,None)
                    self.last.pop(station,None)
                    last_attempt_map.pop(station,None)
                    obs_woken.add(station)
                    continue
                try:
                    result=future.result()
                    if len(self.ready)<MAX_READY or station in self.ready:self.ready[station]=result
                    self.last[station]=now
                    self.errors.pop(station,None)
                    if hasattr(self,'retry_after'):self.retry_after.pop(station,None)
                    # Check if this station-day has now passed its daily peak;
                    # if so, freeze further decision updates for the rest of the day
                    # (the just-computed post-peak result still commits above).
                    _scope_cfg=self.config['stations'].get(station) or {}
                    _tz=_scope_cfg.get('settlement_timezone')
                    _now_dt=datetime.now(timezone.utc)
                    _lday=_station_local_day(_scope_cfg,now_utc_dt=_now_dt)
                    _ev_mode=((result.get('envelope') or {}).get('lineage') or {}).get('mos_bayes_evidence_mode')
                    _degraded=getattr(self,'_metar_only_degraded',None)
                    if _degraded is None:
                        _degraded=set()
                        self._metar_only_degraded=_degraded
                    if _lday:
                        if _ev_mode == 'METAR_ONLY_NO_SAT':
                            _degraded.add((station,_lday))
                        else:
                            _degraded.discard((station,_lday))
                    if _tz and _lday and _ev_mode != 'METAR_ONLY_NO_SAT':
                        _is_past,_high=_check_station_past_peak(station,_lday,_tz,now_utc_dt=_now_dt)
                        if _is_past and _high is not None:
                            self._past_peak_frozen[(station,_lday)]=_high
                    if bool((result.get('source') or {}).get('satellite_freshly_captured')):
                        if not (_lday and (station,_lday) in self._past_peak_frozen):
                            self.last.pop(station,None)
                            last_attempt_map.pop(station,None)
                            obs_woken.add(station)
                            wake_event=getattr(self,'_wake_event',None)
                            if wake_event is not None:wake_event.set()
                except Exception as exc:
                    message=type(exc).__name__+':'+str(exc)[:256]
                    self.errors[station]=message
                    # A receipt captured after this job's cutoff can become
                    # usable next minute. Structural waits and timeouts back off
                    # 5 minutes, and last_attempt is NOT rewound so failing
                    # stations never jump the queue ahead of healthy stations.
                    wait_sec=300.0 if any(tok in message for tok in _STRUCTURAL_WAIT_TOKENS) else 60.0
                    if not hasattr(self,'retry_after'):self.retry_after={}
                    self.retry_after[station]=now+wait_sec
                    self.last[station]=now-(900.0-wait_sec)
            free=_max_source_workers(self.config)-len(self.pending)
            seed_order=getattr(self,'_seed_order',{})
            now_dt=datetime.now(timezone.utc)
            frozen_map=getattr(self,'_past_peak_frozen',None)
            if frozen_map is None:
                frozen_map={}
                self._past_peak_frozen=frozen_map
            # Prune yesterday's frozen entries automatically on local midnight rollover.
            active_local_days={}
            for s, scfg in self.config['stations'].items():
                ld = _station_local_day(scfg, now_utc_dt=now_dt)
                if ld:
                    active_local_days[s] = ld
            for fkey in list(frozen_map):
                if active_local_days.get(fkey[0]) != fkey[1]:
                    frozen_map.pop(fkey, None)
            degraded_map=getattr(self,'_metar_only_degraded',None)
            if degraded_map:
                for dkey in list(degraded_map):
                    if active_local_days.get(dkey[0]) != dkey[1]:
                        degraded_map.discard(dkey)
            def _refresh_interval_for(st_id: str) -> float:
                if st_id in obs_woken:
                    return 0.0
                if (st_id, active_local_days.get(st_id)) in frozen_map:
                    return PAST_PEAK_KEEPALIVE_SECONDS
                if _station_in_active_daytime(self.config['stations'].get(st_id), now_utc_dt=now_dt):
                    return ACTIVE_DAYTIME_REFRESH_SECONDS
                return OFF_HOURS_REFRESH_SECONDS
            retry_after_map=getattr(self,'retry_after',{})
            eligible=sorted(
                (
                    1 if (s in obs_woken and s not in PRIORITY_STATIONS) else _station_priority_tier(
                        s,
                        self.config['stations'].get(s),
                        now_mono=now,
                        last_attempt=float(last_attempt_map.get(s,0.0)),
                        now_utc_dt=now_dt,
                    ),
                    0 if s in obs_woken else 1,
                    float(last_attempt_map.get(s,0.0)),
                    seed_order.get(s,''),
                    s,
                )
                for s in self.config['stations']
                if s not in self.pending
                and now>=float(retry_after_map.get(s,0.0))
                and (s not in self.last or now-self.last[s]>=_refresh_interval_for(s))
            )
            for *_,station in eligible[:free]:
                self.last[station]=now
                last_attempt_map[station]=now
                obs_woken.discard(station)
                self.pending[station]=self.pool.submit(compute_scope,self.config,station)
            status={'schema':'mos_bayes_runtime_status_v1','at_utc':now_utc(),'posterior_version':P0_MOS_POSTERIOR_VERSION,
                    'ready':list(self.ready),'pending':list(self.pending),
                    'past_peak_frozen':sorted(f'{s}|{d}' for s,d in frozen_map),
                    'errors':dict(self.errors),'writes_ssot':False}
        # This status is operational arrival evidence, not an execution refusal.
        # Guard with per-instance write lock + unique temp filename so concurrent
        # callers never clobber ``status.tmp`` and trigger JSONDecodeError.
        if getattr(self, '_stopped', False):
            return
        status_lock = getattr(self, '_status_write_lock', None)
        if status_lock is None:
            status_lock = self.lock
        with status_lock:
            if getattr(self, '_stopped', False):
                return
            identity={k:v for k,v in status.items() if k!='at_utc'}
            if identity==self.status_identity and time.monotonic()-self.last_status<60:return
            self.status_identity=identity;self.last_status=time.monotonic()
            RUNTIME.mkdir(parents=True,exist_ok=True)
            path=RUNTIME/'status.json'
            temporary=RUNTIME/f'.status.{os.getpid()}.{threading.get_ident()}.tmp'
            try:
                temporary.write_bytes(_body(status))
                os.replace(temporary,path)
            finally:
                try:
                    if temporary.exists():
                        temporary.unlink()
                except OSError:
                    pass

    def _maintain_physical_quota(self):
        """Rebuild a missing receipt quota cache outside both source and SSOT writers."""
        process=self.quota_rebuild
        if process is not None:
            code=process.poll()
            if code is None:return
            self.quota_rebuild=None
            with self.lock:
                if code:
                    self.errors['physical_quota_rebuild']=f'exit:{code}'
                    self.quota_retry_after=time.monotonic()+300.
                else:
                    self.errors.pop('physical_quota_rebuild',None)
                    self.quota_retry_after=0.
        from .physical_source_receipts import PhysicalSourceStore
        if PhysicalSourceStore().quota_cache_ready():
            with self.lock:self.errors.pop('physical_quota_rebuild',None)
            return
        if time.monotonic()<getattr(self,'quota_retry_after',0.):return
        self.quota_rebuild=subprocess.Popen(
            [sys.executable,str(ROOT/'scripts/rebuild_physical_quota_cache.py')],
            cwd=ROOT,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            start_new_session=True)

    def _wake_stations(
        self,
        station_ids,
        *,
        mark_obs_woken: bool = False,
        only_active_daytime: bool = False,
        now_utc_dt: datetime | None = None,
    ) -> int:
        targets = {str(s).strip().upper() for s in (station_ids or ()) if str(s or '').strip()}
        if not targets:
            return 0
        woken = 0
        dt_now = now_utc_dt if now_utc_dt is not None else datetime.now(timezone.utc)
        with self.lock:
            stations = self.config.get('stations') or {}
            seed_order = getattr(self, '_seed_order', None)
            obs_woken = getattr(self, '_obs_woken', None)
            if obs_woken is None and mark_obs_woken:
                obs_woken = set()
                self._obs_woken = obs_woken
            rerun_after_pending = getattr(self, '_rerun_after_pending', None)
            if rerun_after_pending is None:
                rerun_after_pending = set()
                self._rerun_after_pending = rerun_after_pending
            frozen_map = getattr(self, '_past_peak_frozen', None)
            degraded_map = getattr(self, '_metar_only_degraded', None)
            for st in targets:
                if st not in stations:
                    continue
                ld = _station_local_day(stations.get(st), now_utc_dt=dt_now)
                is_degraded_no_sat = bool(degraded_map and ld and (st, ld) in degraded_map)
                if only_active_daytime and not is_degraded_no_sat and not _station_in_active_daytime(stations.get(st), now_utc_dt=dt_now):
                    continue
                if frozen_map and ld and (st, ld) in frozen_map:
                    # Routine obs/satellite wakeups stay throttled at 720s keepalive
                    # unless a genuinely higher observed temperature breaks the peak;
                    # P0 root supersession (mark_obs_woken=False) always wakes immediately.
                    if mark_obs_woken:
                        cur_high = _read_current_running_high_c(st, ld)
                        if cur_high is None or cur_high <= float(frozen_map[(st, ld)]) + 1e-6:
                            continue
                        frozen_map.pop((st, ld), None)
                self.ready.pop(st, None)
                self.last.pop(st, None)
                if isinstance(getattr(self, 'last_attempt', None), dict):
                    self.last_attempt.pop(st, None)
                if isinstance(getattr(self, 'retry_after', None), dict):
                    self.retry_after.pop(st, None)
                if isinstance(seed_order, dict):
                    seed_order[st] = ''
                if mark_obs_woken and obs_woken is not None:
                    obs_woken.add(st)
                if st in self.pending:
                    rerun_after_pending.add(st)
                woken += 1
        if woken:
            wake_event = getattr(self, '_wake_event', None)
            if wake_event is not None:
                wake_event.set()
        return woken

    def notify_p0_root_updated(self, station_ids) -> int:
        return self._wake_stations(station_ids, mark_obs_woken=False)

    def notify_observations_updated(
        self,
        station_ids,
        *,
        only_active_daytime: bool = True,
        now_utc_dt: datetime | None = None,
    ) -> int:
        return self._wake_stations(
            station_ids,
            mark_obs_woken=True,
            only_active_daytime=only_active_daytime,
            now_utc_dt=now_utc_dt,
        )

    def notify_satellite_updated(
        self,
        station_ids,
        *,
        only_active_daytime: bool = True,
        now_utc_dt: datetime | None = None,
    ) -> int:
        return self._wake_stations(
            station_ids,
            mark_obs_woken=True,
            only_active_daytime=only_active_daytime,
            now_utc_dt=now_utc_dt,
        )


def notify_p0_root_updated(station_ids) -> int:
    """Wake ResidentMOS immediately for stations whose P0 root just committed.

    Without this wakeup, a newly committed P0 root supersedes the existing
    ``p0_mos_bayes_v4`` envelope while ``ResidentMOS`` stays in its 900s
    per-station cooldown, leaving the station without a valid MOS posterior
    for up to 15-30 minutes.
    """
    with _LOCK:
        resident = _RUNTIME
    if resident is None:
        return 0
    return resident.notify_p0_root_updated(station_ids)


def notify_observations_updated(station_ids) -> int:
    """Wake ResidentMOS immediately for stations whose METAR/canonical bound just committed.

    Without this wakeup, a newly landed METAR (including a new daily high that
    kills the previous mode bucket) waits out the 900s per-station cooldown
    before P1 (``p0_seb_bayes_v2``) recomputes.
    """
    with _LOCK:
        resident = _RUNTIME
    if resident is None:
        return 0
    return resident.notify_observations_updated(station_ids)


def notify_satellite_updated(station_ids) -> int:
    """Wake ResidentMOS only for active-daytime stations present in a newly committed satellite fact."""
    with _LOCK:
        resident = _RUNTIME
    if resident is None:
        return 0
    return resident.notify_satellite_updated(station_ids)


def _is_idempotent_active_p1(conn: sqlite3.Connection, env: ProbabilityEnvelope, *, at_utc: str) -> bool:
    """Return True when the latest committed active P1 row already serves identical
    lineage and probabilities with ample remaining TTL and fresh decision age.
    """
    try:
        row = conn.execute(
            "SELECT posterior_version, decision_at_utc, fresh_until_utc, probabilities_json, lineage_json"
            " FROM basket_probability_envelope"
            " WHERE station_id=? AND event_date=? AND +stage='P1' AND state='COMMITTED' AND decision_at_utc<=?"
            " ORDER BY decision_at_utc DESC LIMIT 1",
            (env.station_id, env.event_date, at_utc),
        ).fetchone()
        if row is None:
            return False
        prev_ver, prev_dec_at, prev_fresh_until, prev_probs_json, prev_lineage_json = row
        if str(prev_ver or '') != str(env.posterior_version):
            return False
        at_dt = instant(str(at_utc))
        dec_age = (at_dt - instant(str(prev_dec_at))).total_seconds()
        prev_fresh_dt = instant(str(prev_fresh_until))
        new_fresh_dt = instant(str(env.fresh_until_utc))
        rem_fresh = (prev_fresh_dt - at_dt).total_seconds()
        if dec_age < 0.0 or dec_age > IDEMPOTENT_MAX_DECISION_AGE_SECONDS:
            return False
        # Only bypass idempotency for TTL renewal when the candidate envelope
        # genuinely extends fresh_until_utc past the existing committed row.
        # Otherwise, in the final 15 minutes before mos_evidence_valid_until_utc,
        # every 60s daytime refresh has the exact same capped fresh_until_utc and
        # would spam identical zero-change rows into SSOT.
        if rem_fresh < IDEMPOTENT_MIN_REMAINING_FRESH_SECONDS and new_fresh_dt > prev_fresh_dt:
            return False
        prev_lineage = json.loads(prev_lineage_json)
        if not isinstance(prev_lineage, dict):
            return False
        for key in _IDEMPOTENT_LINEAGE_KEYS:
            if prev_lineage.get(key) != env.lineage.get(key):
                return False
        prev_probs = json.loads(prev_probs_json)
        if not isinstance(prev_probs, dict) or set(prev_probs) != set(env.probabilities):
            return False
        max_diff = max(
            (abs(float(env.probabilities[k]) - float(prev_probs[k])) for k in env.probabilities),
            default=0.0,
        )
        return max_diff < IDEMPOTENT_PROB_TOL
    except Exception:
        return False


def needs_handoff():
    """Cheap in-memory check so the resident writer only opens a transaction when needed."""
    if not CONFIG.exists():
        return False
    with _LOCK:
        if _RUNTIME is None:
            return True
        resident = _RUNTIME
    with resident.lock:
        return bool(resident.ready)


def writer_handoff(conn,*,created_at_utc,materializer):
    """Drain up to eight precomputed results using the resident's own writer."""
    global _RUNTIME
    paths=[str(row[2]) for row in conn.execute('PRAGMA database_list') if row[1]=='main']
    if len(paths)!=1 or Path(paths[0]).resolve()!=DEFAULT_TARGET_DB.resolve() or not CONFIG.exists():return []
    try:
        _cfg_st = CONFIG.stat()
        _cfg_sig = (_cfg_st.st_mtime_ns, _cfg_st.st_size)
    except OSError:
        _cfg_sig = None
    with _LOCK:
        if _RUNTIME is None:
            config=load_config()
            if not config['enabled']:return []
            _RUNTIME=ResidentMOS(config)
            _RUNTIME._config_path = CONFIG
            _RUNTIME._config_mtime_sig = _cfg_sig
        elif (
            _cfg_sig is not None
            and hasattr(_RUNTIME, '_config_mtime_sig')
            and getattr(_RUNTIME, '_config_mtime_sig') != _cfg_sig
        ):
            config=load_config()
            if not config['enabled']:
                _RUNTIME.stop()
                _RUNTIME = None
                return []
            _RUNTIME._config_path = CONFIG
            _RUNTIME.reload_config(config, cfg_sig=_cfg_sig)
        resident=_RUNTIME
    with resident.lock:ready=list(resident.ready.items())[:24]
    receipts=[]
    from .stage_authority import assert_mos_current_root
    for station,result in ready:
        digest=result.get('content_sha256') if isinstance(result,dict) else None
        own_tx=not bool(conn.in_transaction)
        try:
            if not isinstance(result,dict) or not digest:raise ContractError('mos_runtime_ready_result_malformed')
            verify(result,'mos_bayes_runtime_result_v1')
            env=ProbabilityEnvelope.from_mapping(result['envelope'])
            assert_mos_current_root(conn,env,at_utc=created_at_utc)
            assert_canonical_bound_unchanged(result,at_utc=created_at_utc)
            latest=conn.execute("SELECT checkpoint_id,lineage_json FROM basket_probability_envelope"
                " WHERE station_id=? AND event_date=? AND +stage='P1' AND state='COMMITTED' AND decision_at_utc>?"
                " ORDER BY decision_at_utc DESC LIMIT 1",(env.station_id,env.event_date,env.decision_at_utc)).fetchone()
            if latest is not None:
                current=json.loads(latest[1])
                for key in ('canonical_observation_event_id','canonical_observation_sha256','reported_high_c'):
                    if current.get(key)!=env.lineage.get(key):raise ContractError('mos_runtime_sidecar_superseded')
            if _is_idempotent_active_p1(conn,env,at_utc=created_at_utc):
                with resident.lock:
                    resident.errors.pop(station,None)
                    current=resident.ready.get(station)
                    if current is result or isinstance(current,dict) and current.get('content_sha256')==digest:
                        resident.ready.pop(station,None)
                continue
            if own_tx:
                from . import sqlite_busy
                sqlite_busy.begin_immediate_if_idle(conn)
                assert_mos_current_root(conn,env,at_utc=created_at_utc)
                assert_canonical_bound_unchanged(result,at_utc=created_at_utc)
                latest=conn.execute("SELECT checkpoint_id,lineage_json FROM basket_probability_envelope"
                    " WHERE station_id=? AND event_date=? AND +stage='P1' AND state='COMMITTED' AND decision_at_utc>?"
                    " ORDER BY decision_at_utc DESC LIMIT 1",(env.station_id,env.event_date,env.decision_at_utc)).fetchone()
                if latest is not None:
                    current=json.loads(latest[1])
                    for key in ('canonical_observation_event_id','canonical_observation_sha256','reported_high_c'):
                        if current.get(key)!=env.lineage.get(key):raise ContractError('mos_runtime_sidecar_superseded')
            receipt=materializer(conn,env,created_at_utc=created_at_utc)
            if own_tx and conn.in_transaction:
                conn.commit()
            if isinstance(receipt, dict):
                receipt={**receipt, 'station_id': env.station_id, 'event_date': env.event_date, 'decision_at_utc': env.decision_at_utc}
            receipts.append(receipt)
            with resident.lock:
                resident.errors.pop(station,None)
                current=resident.ready.get(station)
                if current is result or isinstance(current,dict) and current.get('content_sha256')==digest:
                    resident.ready.pop(station,None)
        except (ContractError,ValueError,KeyError,TypeError,AttributeError,sqlite3.Error,OSError) as exc:
            if own_tx and conn.in_transaction:
                try:conn.rollback()
                except sqlite3.Error:pass
            with resident.lock:
                resident.errors[station]=str(exc)[:256]
                current=resident.ready.get(station)
                if current is result or isinstance(current,dict) and digest and current.get('content_sha256')==digest:
                    resident.ready.pop(station,None)
                resident.last[station]=0 # re-evaluate a superseded root on next executor turn
                if isinstance(getattr(resident,'last_attempt',None),dict):
                    resident.last_attempt[station]=0
    return receipts
