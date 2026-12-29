"""Bounded one-scope MOS inputs; daily D1 cache and explicit source lineage.

No SSOT writes or serving authority. A failed daily forecast attempt is not
retried automatically. Actual receipts after the requested cutoff remain late;
the next production cycle may use them without another forecast request.
"""
from contextlib import closing,contextmanager
from datetime import date,datetime,timedelta,timezone
import fcntl
import json
import os
from pathlib import Path
import re
import resource
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .contracts import ContractError,ProbabilityEnvelope,content_sha256
from .physical_increment_evidence import COLLECTION_CLASS,REFERENCE_SCHEMA,freeze_p0_reference,instant,sealed,sha,verify
from .physical_source_receipts import _clone,_memory,_read_json,_sync_dir,validate_record
from .mos_model_snapshots import ModelSnapshotStore
from .mos_native_shape import (
    SHAPE_AGGREGATION_MEDIAN,
    SHAPE_AGGREGATION_MODES,
    SHAPE_AGGREGATION_SKILL_AGE,
    SHAPE_AGGREGATION_SKILL_MODES,
    TEMPERATURE_REFERENCE_MODE_NATIVE,
    TEMPERATURE_REFERENCE_MODE_OM,
    TEMPERATURE_REFERENCE_MODES,
    default_skill_path_for_mode,
    extract_native_shape_from_conn,
    load_shape_skill_mae,
    validate_native_shape_evidence,
)
from . import open_meteo_quota
from .physical_source_receipts import PhysicalSourceStore
from .mos_base_model_reference import freeze_base_model_reference
from .mos_hourly_reference_capture import capture_hourly_reference,SOURCE_ID as FORECAST_SOURCE
from .mos_satellite_reference_capture import capture_satellite_reference,SOURCE_IDS
from .mos_satellite_reference_capture import DECODER_VERSION as SATELLITE_DECODER
from .resource_bounds import MIN_TARGET_FREE_BYTES
from .station_registry import station_coordinates

SCHEMA='mos_production_source_scope_v1'
REQUEST_SCHEMA='mos_production_source_request_v1'
CACHE_SCHEMA='mos_production_source_cache_v1'
ROOT=Path(__file__).resolve().parents[1]
DEFAULT_CACHE=ROOT/'data/runtime/mos_production_sources'
DEFAULT_PROJECTION=ROOT/'config/artifacts/pr12_authority_scope_projection_current_20261021T120000Z.json'
MAX_SECONDS=90.
MAX_METADATA=1024**2
# facts_index_*.sqlite grows past 1 MiB once PhysicalSourceStore holds >17k facts;
# keep MAX_METADATA=1 MiB for JSON payloads/caches while bounding worker file writes to 32 MiB.
MAX_WORKER_FILE_BYTES=32*1024**2
MAX_INVENTORY_BYTES=2*1024**3
MAX_FACTS=1_048_576
MAX_CACHE_FILES=65_536
MAX_CACHE_BYTES=256*1024**2
MIN_OUTPUT_FREE=3*1024**3
NATIVE_PRODUCT='jaxa_himawari_l3_swr'
NATIVE_SOURCE=('JAXA_HIMAWARI_L3_SWR','official_native','jaxa_ptree_swr_cell_v1')
NATIVE_GOES_PRODUCT='noaa_goes_abi_l2_dsrf'
NATIVE_GOES_SOURCE=('NOAA_GOES_ABI_L2_DSRF','official_native','noaa_goes_abi_l2_dsrf_6scan_mean_v1')
NATIVE_DWD_EA_PRODUCT='dwd_sis_ea_v4'
NATIVE_DWD_EA_SOURCE=('DWD_OPENDATA_SIS_EA_V4','official_native','dwd_sis_ea_v4_10min_mean_v1')
NATIVE_DWD_FD_PRODUCT='dwd_sis_fd_v3'
NATIVE_DWD_FD_SOURCE=('DWD_OPENDATA_SIS_FD_V3','official_native','dwd_sis_fd_v3_15min_mean_v1')
NATIVE_IODC_PRODUCT='lsa_saf_iodc_mdssftd'
NATIVE_IODC_SOURCE=('EUMETSAT_LSA_SAF_IODC_MDSSFTD','official_native','lsa_saf_iodc_mdssftd_15min_mean_v1')
NATIVE_HIMAWARI_L1B_PRODUCT='himawari_l1b_heliosat_v1'
NATIVE_HIMAWARI_L1B_SOURCE=('NOAA_HIMAWARI9_L1B_HELIOSAT','official_native','himawari_l1b_b02_heliosat_6scan_mean_v1')
NATIVE_SOURCES={
    NATIVE_PRODUCT:NATIVE_SOURCE,
    NATIVE_GOES_PRODUCT:NATIVE_GOES_SOURCE,
    NATIVE_DWD_EA_PRODUCT:NATIVE_DWD_EA_SOURCE,
    NATIVE_DWD_FD_PRODUCT:NATIVE_DWD_FD_SOURCE,
    NATIVE_IODC_PRODUCT:NATIVE_IODC_SOURCE,
    NATIVE_HIMAWARI_L1B_PRODUCT:NATIVE_HIMAWARI_L1B_SOURCE,
}
# Empirical native geostationary publication latency varies markedly by
# satellite product (and GOES East vs West bucket size):
#   - Himawari-9 L1b Heliosat (NOAA AWS, 16 APAC stations, intra-hour prefetch + 12s :50 scan): ~3–4.2m -> 10m
#   - DWD SIS FDv3 (South America, intra-hour prefetch + 3-6s HTTP Range): ~5–6.5m -> 14m
#   - NOAA GOES-18 West ABI L2 DSRF (3 Pacific stations, 4-worker lock-free pool): ~7–12m -> 18m
#   - NOAA GOES-19 East ABI L2 DSRF (11 Americas stations, 4-worker lock-free pool, ~1.5m fleet sweep): ~8–14m -> 20m
#   - DWD SIS EAv4 (Europe/ME/Africa, 14 stations, intra-hour prefetch + ~50s :50 scan): ~11.5–14.5m -> 20m
#   - JAXA Himawari L3 SWR (FTPS full-disk): ~15–23m -> 25m
#   - EUMETSAT LSA SAF IODC (South Asia, +19.7m batch publish + 6s 4-frame parallel): ~20–21.5m -> 26m
#   - Open-Meteo republisher fallbacks: 35m cap
# Within each station/product's grace window after the needed UTC frame ends,
# allow at most 1 hour bridged SWR interval so fresh `:00` METARs evaluate
# immediately until the new satellite frame arrives and wakes ResidentMOS.
# Past that station/product's grace window, require current-hour satellite
# (`swr_lag_hours == 0`) or degrade cleanly to `NO_SATELLITE_METAR_ONLY`.
NATIVE_PUBLICATION_GRACE_MINUTES = 35.0
MAX_SATELLITE_PUBLICATION_GRACE_MINUTES = 60.0
SATELLITE_PUBLICATION_GRACE_MINUTES_BY_PRODUCT: dict[str, float] = {
    NATIVE_HIMAWARI_L1B_PRODUCT: 16.0,
    NATIVE_DWD_FD_PRODUCT: 16.0,
    NATIVE_GOES_PRODUCT: 20.0,
    NATIVE_DWD_EA_PRODUCT: 20.0,
    NATIVE_PRODUCT: 25.0,
    NATIVE_IODC_PRODUCT: 26.0,
    'dwd_sis_europe_africa_v4': 35.0,
    'eumetsat_lsa_saf_msg': 35.0,
    'eumetsat_lsa_saf_iodc': 35.0,
}
SATELLITE_PUBLICATION_GRACE_MINUTES_BY_STATION: dict[str, dict[str, float]] = {
    # GOES-18 West (137°W, 3 Pacific stations on independent bucket)
    'KLAX': {NATIVE_GOES_PRODUCT: 18.0},
    'KSEA': {NATIVE_GOES_PRODUCT: 18.0},
    'KSFO': {NATIVE_GOES_PRODUCT: 18.0},
    # GOES-19 East (75.2°W, 13 Americas stations incl. SAEZ/SBGR)
    'CYYZ': {NATIVE_GOES_PRODUCT: 20.0},
    'KATL': {NATIVE_GOES_PRODUCT: 20.0},
    'KAUS': {NATIVE_GOES_PRODUCT: 20.0},
    'KDAL': {NATIVE_GOES_PRODUCT: 20.0},
    'KDEN': {NATIVE_GOES_PRODUCT: 20.0},
    'KHOU': {NATIVE_GOES_PRODUCT: 20.0},
    'KLGA': {NATIVE_GOES_PRODUCT: 20.0},
    'KMIA': {NATIVE_GOES_PRODUCT: 20.0},
    'KORD': {NATIVE_GOES_PRODUCT: 20.0},
    'MMMX': {NATIVE_GOES_PRODUCT: 20.0},
    'MPMG': {NATIVE_GOES_PRODUCT: 20.0},
    'SAEZ': {NATIVE_GOES_PRODUCT: 20.0, NATIVE_DWD_FD_PRODUCT: 16.0},
    'SBGR': {NATIVE_GOES_PRODUCT: 20.0, NATIVE_DWD_FD_PRODUCT: 16.0},
    # Half-hour UTC+5:30 interpolation requires two adjacent UTC hours
    'VILK': {NATIVE_IODC_PRODUCT: 32.0},
}
SATELLITE_LAG_HOURS_OVERRIDE: dict[str, int] = {}
REPUBLISHER_SAT_LAG_HOURS_OVERRIDE = SATELLITE_LAG_HOURS_OVERRIDE


def validate_satellite_publication_grace_minutes(
    spec,
    *,
    allowed_products=None,
    error_code: str = 'MOS_SOURCE_SATELLITE_GRACE_MINUTES_INVALID',
):
    """Validate optional per-station satellite publication grace minutes (scalar or {product: minutes})."""
    if spec is None:
        return None
    valid_products = set(allowed_products) if allowed_products is not None else ({*SOURCE_IDS, *NATIVE_SOURCES})
    if isinstance(spec, bool):
        raise ContractError(error_code)
    if isinstance(spec, (int, float)):
        val = float(spec)
        if not (0.0 < val <= MAX_SATELLITE_PUBLICATION_GRACE_MINUTES):
            raise ContractError(error_code)
        return val
    if isinstance(spec, dict) and spec:
        out: dict[str, float] = {}
        for prod, raw in spec.items():
            if not isinstance(prod, str) or prod not in valid_products:
                raise ContractError(error_code)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise ContractError(error_code)
            val = float(raw)
            if not (0.0 < val <= MAX_SATELLITE_PUBLICATION_GRACE_MINUTES):
                raise ContractError(error_code)
            out[prod] = val
        return out
    raise ContractError(error_code)


def satellite_publication_grace_minutes(
    *,
    sat_product: str | None = None,
    station_id: str | None = None,
    station_grace_override=None,
) -> float:
    """Resolve publication grace window (minutes) for a specific station and satellite product."""
    if station_grace_override is not None:
        if isinstance(station_grace_override, dict):
            if sat_product and sat_product in station_grace_override:
                return float(station_grace_override[sat_product])
        elif not isinstance(station_grace_override, bool) and isinstance(station_grace_override, (int, float)):
            return float(station_grace_override)
    if station_id and sat_product:
        st_map = SATELLITE_PUBLICATION_GRACE_MINUTES_BY_STATION.get(str(station_id))
        if st_map and sat_product in st_map:
            return float(st_map[sat_product])
    if sat_product and sat_product in SATELLITE_PUBLICATION_GRACE_MINUTES_BY_PRODUCT:
        return float(SATELLITE_PUBLICATION_GRACE_MINUTES_BY_PRODUCT[sat_product])
    return float(NATIVE_PUBLICATION_GRACE_MINUTES)


def _satellite_lag_override_for_hour(
    *,
    event_date: str,
    settlement_timezone: str,
    hour: int,
    cutoff_utc_dt: datetime,
    sat_product: str | None = None,
    station_id: str | None = None,
    grace_minutes: float | None = None,
    station_grace_override=None,
) -> int:
    zone = ZoneInfo(settlement_timezone)
    day_start = datetime.combine(date.fromisoformat(event_date), datetime.min.time(), zone)
    hour_end_utc = (day_start + timedelta(hours=int(hour))).astimezone(timezone.utc)
    if hour_end_utc.minute == 30 and hour_end_utc.second == 0:
        needed_utc_end = hour_end_utc + timedelta(minutes=30)
    else:
        needed_utc_end = hour_end_utc
    elapsed_minutes = (cutoff_utc_dt - needed_utc_end).total_seconds() / 60.0
    grace = (
        float(grace_minutes)
        if grace_minutes is not None
        else satellite_publication_grace_minutes(
            sat_product=sat_product,
            station_id=station_id,
            station_grace_override=station_grace_override,
        )
    )
    if elapsed_minutes < grace:
        return 1
    return 0
MAX_NATIVE_RAW_BYTES=512*1024**2
MAX_AWC_QUERY_ROWS=512
# 30-min METAR stations (e.g. LTFM, UUWW) read ~8-16 MiB across joined bulk poll_json rows
# while exporting only ~70-180 KiB (well under MAX_METADATA=1 MiB); keep a strict 32 MiB cap.
MAX_AWC_READ_BYTES=32*1024**2
_IN_DEDICATED_WORKER=False
_CACHE_CAPACITY_MEM={}
_PROJECTION_CACHE={}


def _load_cached_authority_projection(path: Path, validator):
    try:
        st=path.stat()
        sig=(st.st_dev,st.st_ino,st.st_mtime_ns,st.st_size)
    except OSError:
        return validator(_read_json(path))
    key=(str(path),id(validator))
    hit=_PROJECTION_CACHE.get(key)
    if hit is not None and hit[0]==sig:
        return json.loads(hit[1])
    doc=validator(_read_json(path))
    _PROJECTION_CACHE[key]=(sig,json.dumps(doc,separators=(',',':'),ensure_ascii=False))
    return doc


def now_utc():return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00','Z')


def _stamp(t):return t.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00','Z')


def _limit_process_files():
    """Only call in a dedicated worker, before creating transport/output files."""
    try:
        _,hard=resource.getrlimit(resource.RLIMIT_FSIZE)
        cap=MAX_WORKER_FILE_BYTES
        if hard!=resource.RLIM_INFINITY:cap=min(cap,hard)
        resource.setrlimit(resource.RLIMIT_FSIZE,(cap,hard))
    except (OSError,ValueError) as exc:raise ContractError('MOS_SOURCE_PROCESS_FILE_LIMIT_UNAVAILABLE') from exc


def _guard(path,started,*,floor=MIN_OUTPUT_FREE,reserve_seconds=0):
    _memory()
    probe=Path(path)
    while not probe.exists():probe=probe.parent
    try:free=shutil.disk_usage(probe).free
    except OSError as exc:raise ContractError('MOS_SOURCE_DISK_PROBE_UNAVAILABLE') from exc
    if free<floor:raise ContractError('MOS_SOURCE_DISK_FREE_FLOOR')
    if time.monotonic()-started+reserve_seconds>MAX_SECONDS:raise ContractError('MOS_SOURCE_DEADLINE')


@contextmanager
def _readonly(path,started):
    source=Path(path).resolve(strict=True)
    _guard(source.parent,started,floor=MIN_TARGET_FREE_BYTES)
    if sqlite3.sqlite_version_info<(3,51,3):raise ContractError('MOS_SOURCE_UNSAFE_SQLITE')
    with closing(sqlite3.connect('file:'+quote(str(source),safe='/')+'?mode=ro',uri=True,timeout=2)) as conn:
        conn.row_factory=sqlite3.Row
        conn.execute('PRAGMA temp_store=MEMORY');conn.execute('PRAGMA cache_size=-1024');conn.execute('PRAGMA mmap_size=0')
        from .regional_point_store import attach_regional_point_store
        attach_regional_point_store(conn,read_only=True)
        conn.execute('PRAGMA query_only=ON')
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,MAX_METADATA+8192)
        deadline=time.monotonic()+10
        conn.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        yield conn


def reference_from_envelope(payload,*,committed_at_utc,expected_content_sha256=None):
    """Validate the real canonical root payload before making its MOS reference."""
    clean=_clone(payload);envelope=ProbabilityEnvelope.from_mapping(clean)
    if expected_content_sha256 is not None and envelope.content_sha256!=sha(expected_content_sha256):
        raise ContractError('MOS_SOURCE_P0_CONTENT_HASH_MISMATCH')
    canonical=envelope.to_dict()
    row={k:v for k,v in canonical.items() if k not in {'bucket_ordinals','probabilities','lineage'}}
    for key in ('bucket_ordinals','probabilities','lineage'):
        row[key+'_json']=json.dumps(canonical[key],sort_keys=True,separators=(',',':'),allow_nan=False)
    row.update(state='COMMITTED',created_at=committed_at_utc,content_sha256=envelope.content_sha256)
    return freeze_p0_reference(row),row


def _root(request,started):
    present=[key for key in ('p0_row','p0_envelope') if request.get(key) is not None]
    reference=request.get('p0_reference')
    if len(present)>1:raise ContractError('MOS_SOURCE_P0_ENCODING_AMBIGUOUS')
    if present==['p0_row']:
        row=_clone(request['p0_row']);ref=freeze_p0_reference(row)
    elif present==['p0_envelope']:
        ref,row=reference_from_envelope(request['p0_envelope'],committed_at_utc=request['p0_committed_at_utc'],
            expected_content_sha256=request.get('p0_content_sha256'))
    else:
        if reference is None:raise ContractError('MOS_SOURCE_P0_ROOT_REQUIRED')
        verify(reference,REFERENCE_SCHEMA)
        with _readonly(request['target_db'],started) as conn:
            rows=conn.execute('SELECT * FROM basket_probability_envelope WHERE checkpoint_id=? AND content_sha256=? LIMIT 2',
                              (reference['p0_checkpoint_id'],reference['p0_content_sha256'])).fetchall()
            if len(rows)!=1:raise ContractError('MOS_SOURCE_P0_ROOT_NOT_UNIQUE')
            row=dict(rows[0])
            from .materialization import rehydrate_lineage_documents
            row['lineage_json']=json.dumps(rehydrate_lineage_documents(conn,json.loads(row['lineage_json'])),
                                           sort_keys=True,separators=(',',':'),allow_nan=False)
            _clone(row)
        ref=freeze_p0_reference(row)
    if reference is not None and reference!=ref:raise ContractError('MOS_SOURCE_P0_REFERENCE_MISMATCH')
    cutoff=instant(request['as_of_utc'])
    if instant(ref['committed_at_utc'])>cutoff or instant(ref['decision_at_utc'])>cutoff:
        raise ContractError('MOS_SOURCE_P0_NOT_AVAILABLE_AS_OF')
    if cutoff>=instant(row['fresh_until_utc']):raise ContractError('MOS_SOURCE_P0_EXPIRED')
    return ref


def _cache_path(root,scope,kind):return root/(kind+'-'+content_sha256(scope)+'.json')


@contextmanager
def _cache_directory_lock(root,*,wait_seconds=5.0):
    fd=os.open(root/'.cache-quota.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    locked=False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):raise ContractError('MOS_SOURCE_CACHE_LOCK_INVALID')
        deadline=time.monotonic()+max(0.0,float(wait_seconds))
        while True:
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                locked=True
                break
            except BlockingIOError as exc:
                if time.monotonic()>=deadline:raise ContractError('MOS_SOURCE_CACHE_BUSY') from exc
                time.sleep(0.02)
        yield
    finally:
        if locked:fcntl.flock(fd,fcntl.LOCK_UN)
        os.close(fd)


def _cache_capacity_sidecar_path(folder):
    hot_root=Path.home()/'weather_hot'
    if not hot_root.exists():return None
    try:
        resolved=folder.resolve()
        if not str(resolved).startswith(str(ROOT.resolve())):return None
    except OSError:
        return None
    tag=content_sha256({'cache_dir':str(resolved)})[:16]
    return hot_root/'mos_facts_index'/f'cache_cap_{tag}.json'


def _save_cache_dir_totals(folder,sig,count,total):
    key=str(folder)
    _CACHE_CAPACITY_MEM[key]=(sig,count,total)
    sidecar=_cache_capacity_sidecar_path(folder)
    if sidecar is None:return
    try:
        sidecar.parent.mkdir(parents=True,exist_ok=True)
        payload=json.dumps({'sig':sig,'count':count,'total':total},separators=(',',':')).encode()
        fd,tmp=tempfile.mkstemp(prefix='.cache-cap-',dir=sidecar.parent)
        try:
            with os.fdopen(fd,'wb') as f:f.write(payload)
            os.replace(tmp,sidecar)
        finally:
            Path(tmp).unlink(missing_ok=True)
    except OSError:
        pass


def _cache_dir_totals(folder):
    sig=_folder_sig(folder)
    key=str(folder)
    cached=_CACHE_CAPACITY_MEM.get(key)
    if cached is not None and cached[0]==sig:
        return cached[1],cached[2]
    sidecar=_cache_capacity_sidecar_path(folder)
    if sidecar is not None and sidecar.exists():
        try:
            doc=json.loads(sidecar.read_bytes().decode('utf-8'))
            if (isinstance(doc,dict) and doc.get('sig')==sig
                    and type(doc.get('count')) is int and doc['count']>=0
                    and type(doc.get('total')) is int and doc['total']>=0):
                _CACHE_CAPACITY_MEM[key]=(sig,doc['count'],doc['total'])
                return doc['count'],doc['total']
        except (OSError,ValueError,UnicodeDecodeError):
            pass
    with os.scandir(folder) as entries:
        count=total=0
        for entry in entries:
            count+=1;info=entry.stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):raise ContractError('MOS_SOURCE_CACHE_ENTRY_INVALID')
            total+=info.st_size
            if count>MAX_CACHE_FILES:raise ContractError('MOS_SOURCE_CACHE_FILE_CAP')
            if total>MAX_CACHE_BYTES:raise ContractError('MOS_SOURCE_CACHE_TOTAL_BYTE_CAP')
    _save_cache_dir_totals(folder,sig,count,total)
    return count,total


def _cache_capacity(path,size,*,temporary=False):
    count,total=_cache_dir_totals(path.parent)
    if count>MAX_CACHE_FILES:raise ContractError('MOS_SOURCE_CACHE_FILE_CAP')
    if total>MAX_CACHE_BYTES:raise ContractError('MOS_SOURCE_CACHE_TOTAL_BYTE_CAP')
    try:
        info=path.lstat()
    except FileNotFoundError:
        exists=False;old=0
    else:
        if not stat.S_ISREG(info.st_mode):raise ContractError('MOS_SOURCE_CACHE_ENTRY_INVALID')
        exists=True;old=info.st_size
    if count+(not exists)+int(temporary)>MAX_CACHE_FILES:raise ContractError('MOS_SOURCE_CACHE_FILE_CAP')
    # Reserve the temporary replacement while the old cache still exists.
    if total+(size if temporary else max(0,size-old))>MAX_CACHE_BYTES:
        raise ContractError('MOS_SOURCE_CACHE_TOTAL_BYTE_CAP')
    return count,total,exists,old


def _write_cache(path,scope,state,**data):
    body=json.dumps(sealed({'schema':CACHE_SCHEMA,'scope':scope,'state':state,**data}),sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    if len(body)>MAX_METADATA:raise ContractError('MOS_SOURCE_CACHE_BYTE_CAP')
    with _cache_directory_lock(path.parent):
        count,total,exists,old=_cache_capacity(path,len(body),temporary=True)
        fd,temporary=tempfile.mkstemp(prefix='.mos-source-',dir=path.parent)
        try:
            with os.fdopen(fd,'wb') as f:f.write(body);f.flush();os.fsync(f.fileno())
            os.replace(temporary,path);_sync_dir(path.parent)
        finally:Path(temporary).unlink(missing_ok=True)
        _save_cache_dir_totals(path.parent,_folder_sig(path.parent),count+(0 if exists else 1),max(0,total+len(body)-old))


def _cache(path,scope):
    if not path.exists():return None
    doc=_read_json(path);verify(doc,CACHE_SCHEMA)
    if doc.get('scope')!=scope:raise ContractError('MOS_SOURCE_CACHE_SCOPE_MISMATCH')
    return doc


@contextmanager
def _scope_lock(path):
    lock=Path(str(path)+'.lock')
    with _cache_directory_lock(path.parent):
        count,total,exists,_=_cache_capacity(lock,0)
        fd=os.open(lock,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        if not exists:
            _save_cache_dir_totals(path.parent,_folder_sig(path.parent),count+1,total)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):raise ContractError('MOS_SOURCE_CACHE_LOCK_INVALID')
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as exc:raise ContractError('MOS_SOURCE_SCOPE_BUSY') from exc
        yield
    finally:fcntl.flock(fd,fcntl.LOCK_UN);os.close(fd)


def _facts_index_path(store_key, cache_root):
    tag = content_sha256({'store_root': store_key})[:16]
    hot_root = Path.home() / 'weather_hot'
    try:
        in_repo = str(cache_root.resolve()).startswith(str(ROOT.resolve()))
    except OSError:
        in_repo = False
    base = (hot_root / 'mos_facts_index') if (in_repo and hot_root.exists()) else cache_root.parent
    return base / f'facts_index_{tag}_v3.sqlite'


def _folder_sig(folder):
    st = folder.stat()
    return f'{st.st_dev}:{st.st_ino}:{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_size}'


@contextmanager
def _facts_index_lock(index_path, *, wait_seconds=15.0):
    index_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = index_path.with_suffix('.lock')
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    locked = False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ContractError('MOS_SOURCE_CACHE_LOCK_INVALID')
        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise ContractError('MOS_SOURCE_CACHE_BUSY') from exc
                time.sleep(0.02)
        yield
    finally:
        if locked:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _open_facts_index(index_path):
    index_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(index_path), timeout=15.0)
    conn.execute('PRAGMA journal_mode=DELETE')
    conn.execute('PRAGMA synchronous=NORMAL')
    conn.execute('PRAGMA temp_store=MEMORY')
    conn.execute(
        'CREATE TABLE IF NOT EXISTS fact_index ('
        ' fact_key BLOB PRIMARY KEY,'
        ' kind INTEGER NOT NULL,'
        ' source_id TEXT,'
        ' station_id TEXT,'
        ' target_date TEXT,'
        ' valid_end_utc TEXT,'
        ' size_bytes INTEGER NOT NULL'
        ') WITHOUT ROWID'
    )
    conn.execute(
        'CREATE TABLE IF NOT EXISTS meta ('
        ' key TEXT PRIMARY KEY,'
        ' value TEXT NOT NULL'
        ') WITHOUT ROWID'
    )
    conn.execute('CREATE INDEX IF NOT EXISTS idx_fact_d1 ON fact_index(target_date, station_id) WHERE kind=1')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_fact_native ON fact_index(source_id, station_id, valid_end_utc) WHERE kind=2')
    return conn


def _scan_facts_folder(folder, known, cache_root, started):
    present_keys = set()
    new_entries = []
    total = 0
    _guard(cache_root, started)
    with os.scandir(folder) as entries:
        for i, entry in enumerate(entries):
            if i >= MAX_FACTS:
                raise ContractError('MOS_SOURCE_INVENTORY_COUNT_CAP')
            if (i & 255) == 0:
                _guard(cache_root, started)
            if not re.fullmatch(r'[0-9a-f]{64}\.json', entry.name):
                raise ContractError('MOS_SOURCE_INVENTORY_ENTRY_INVALID')
            fkey = entry.name[:-5]
            present_keys.add(fkey)
            if fkey in known:
                total += known[fkey]
                if total > MAX_INVENTORY_BYTES:
                    raise ContractError('MOS_SOURCE_INVENTORY_BYTE_CAP')
            else:
                new_entries.append((fkey, entry))
    return present_keys, new_entries, total


def _sync_facts_index(store, cache_root, started):
    """Incrementally index immutable facts/*.json in a compact SSD-hosted SQLite index (<1 MB)."""
    folder = store.root / 'facts'
    if not folder.exists():
        return None
    store_key = str(store.root.resolve())
    index_path = _facts_index_path(store_key, cache_root)
    sig_now = _folder_sig(folder)
    if index_path.exists():
        try:
            with closing(sqlite3.connect('file:' + quote(str(index_path), safe='/') + '?mode=ro', uri=True, timeout=15.0)) as conn:
                row = conn.execute("SELECT value FROM meta WHERE key='folder_sig'").fetchone()
                if row is not None and row[0] == sig_now:
                    return index_path
        except sqlite3.OperationalError:
            pass
    with _facts_index_lock(index_path, wait_seconds=15.0):
        with closing(_open_facts_index(index_path)) as conn:
            sig_before = _folder_sig(folder)
            row = conn.execute("SELECT value FROM meta WHERE key='folder_sig'").fetchone()
            if row is not None and row[0] == sig_before:
                return index_path
            # One-time fast seed of immutable kind=0/1 rows from legacy v2 index if present.
            if conn.execute("SELECT 1 FROM meta WHERE key='v2_seeded'").fetchone() is None:
                v2_path = index_path.with_name(index_path.name.replace('_v3.sqlite', '_v2.sqlite'))
                if v2_path != index_path and v2_path.exists():
                    try:
                        with closing(sqlite3.connect('file:' + quote(str(v2_path), safe='/') + '?mode=ro', uri=True, timeout=5.0)) as v2c:
                            seed_rows = [
                                (r[0], r[1], None, r[2], r[3], r[4], r[5])
                                for r in v2c.execute(
                                    'SELECT fact_key, kind, station_id, target_date, valid_end_utc, size_bytes'
                                    ' FROM fact_index WHERE kind IN (0, 1)'
                                )
                            ]
                        if seed_rows:
                            conn.executemany(
                                'INSERT OR IGNORE INTO fact_index(fact_key,kind,source_id,station_id,target_date,valid_end_utc,size_bytes)'
                                ' VALUES(?,?,?,?,?,?,?)',
                                seed_rows,
                            )
                        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('v2_seeded','1')")
                        conn.commit()
                    except sqlite3.Error:
                        pass
            known = {
                row[0].hex(): int(row[1])
                for row in conn.execute('SELECT fact_key, size_bytes FROM fact_index')
            }
            present_keys, new_entries, total = _scan_facts_folder(folder, known, cache_root, started)
            to_insert = []
            inserted_any = False
            for fkey, entry in new_entries:
                _guard(cache_root, started)
                info = entry.stat(follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    raise ContractError('MOS_SOURCE_INVENTORY_ENTRY_INVALID')
                total += info.st_size
                if total > MAX_INVENTORY_BYTES:
                    raise ContractError('MOS_SOURCE_INVENTORY_BYTE_CAP')
                doc = _read_json(Path(entry.path))
                facts = doc['facts']; q = facts['quantity']
                key = doc['fact_key_sha256']
                if entry.name != sha(key) + '.json':
                    raise ContractError('MOS_SOURCE_INVENTORY_FACT_NAME_MISMATCH')
                fkey_blob = bytes.fromhex(fkey)
                if (facts['source_id'] == FORECAST_SOURCE
                        and facts['source_role'] == 'mos_hourly_forecast_reference'
                        and facts['lineage_class'] == 'aggregator_republisher'
                        and q.get('forecast_vintage') == 'previous_day1'):
                    stations = facts.get('stations') or {}
                    st_id = next(iter(stations), None) if len(stations) == 1 else '*'
                    to_insert.append((fkey_blob, 1, facts['source_id'], st_id, q.get('target_local_date'), None, int(info.st_size)))
                elif ((facts['source_id'], facts['lineage_class'], facts['decoder_version']) in NATIVE_SOURCES.values()
                        and facts['source_role'] == 'physical_observation_reference'):
                    stations = facts.get('stations') or {}
                    st_id = next(iter(stations), '*') if len(stations) == 1 else '*'
                    to_insert.append((fkey_blob, 2, facts['source_id'], st_id, None, q.get('valid_end_utc'), int(info.st_size)))
                else:
                    to_insert.append((fkey_blob, 0, None, None, None, None, int(info.st_size)))
                if len(to_insert) >= 100:
                    conn.executemany(
                        'INSERT OR REPLACE INTO fact_index(fact_key,kind,source_id,station_id,target_date,valid_end_utc,size_bytes)'
                        ' VALUES(?,?,?,?,?,?,?)',
                        to_insert,
                    )
                    conn.commit()
                    to_insert.clear()
                    inserted_any = True
            if to_insert:
                conn.executemany(
                    'INSERT OR REPLACE INTO fact_index(fact_key,kind,source_id,station_id,target_date,valid_end_utc,size_bytes)'
                    ' VALUES(?,?,?,?,?,?,?)',
                    to_insert,
                )
                inserted_any = True
            stale = set(known) - present_keys
            if stale:
                conn.executemany(
                    'DELETE FROM fact_index WHERE fact_key=?',
                    [(bytes.fromhex(k),) for k in stale],
                )
            if _folder_sig(folder) == sig_before:
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key,value) VALUES('folder_sig',?)",
                    (sig_before,),
                )
                inserted_any = True
            if inserted_any or stale:
                conn.commit()
    return index_path


def _inventory_forecast(store,scope,started,cache_root):
    index_path = _sync_facts_index(store, cache_root, started)
    if index_path is None:
        return None
    with closing(sqlite3.connect('file:' + quote(str(index_path), safe='/') + '?mode=ro', uri=True, timeout=15.0)) as conn:
        keys = [
            row[0].hex()
            for row in conn.execute(
                "SELECT fact_key FROM fact_index WHERE kind=1"
                " AND target_date=? AND (station_id=? OR station_id='*')",
                (scope['event_date'], scope['station_id']),
            )
        ]
    candidates = []
    for key in keys:
        _guard(cache_root, started)
        record = store.load(key, verify_raw=False)
        facts = record['fact']['facts']; q = facts['quantity']
        if (facts['source_id'] != FORECAST_SOURCE or facts['source_role'] != 'mos_hourly_forecast_reference'
                or facts['lineage_class'] != 'aggregator_republisher' or q.get('forecast_vintage') != 'previous_day1'
                or q.get('target_local_date') != scope['event_date'] or q.get('settlement_timezone') != scope['settlement_timezone']
                or facts['stations'].get(scope['station_id']) != scope['station']):
            continue
        candidates.append((instant(record['commit']['observed_durable_at_utc']), key))
    if not candidates:
        return None
    candidates.sort()
    if len(candidates) > 1 and candidates[0][0] == candidates[1][0] and candidates[0][1] != candidates[1][1]:
        raise ContractError('MOS_SOURCE_FORECAST_FIRST_CAPTURE_AMBIGUOUS')
    return candidates[0][1]


# User ruling 2026-12-02 (「加到3次」): allow up to 3 D1 daily capture attempts
# per station-day so an interrupted ATTEMPTED or local mos_capture_deadline does
# not lock a station out of v10 for the entire day. Once CAPTURED, the immutable
# fact is reused with zero further network requests.
D1_MAX_DAILY_ATTEMPTS=3
D1_FAILED_RECOVERY_COOLDOWN=timedelta(minutes=30)


def _forecast(request,scope,store,cache_root,started,capture):
    path=_cache_path(cache_root,scope,'d1')
    # Fast lock-free path: a CAPTURED daily D1 cache pointer is written atomically
    # via os.replace and is immutable for the station-day.
    fast_cached=_cache(path,scope)
    if fast_cached is not None and fast_cached.get('state')=='CAPTURED':
        key=sha(fast_cached['fact_key']);record=store.load(key)
        _validate_forecast_scope(record,scope)
        return key,record,True
    with _scope_lock(path):
        cached=_cache(path,scope)
        if cached is None:
            existing=_inventory_forecast(store,scope,started,cache_root)
            if existing:
                _write_cache(path,scope,'CAPTURED',fact_key=existing,origin='EXISTING_IMMUTABLE_INVENTORY')
                cached=_cache(path,scope)
        prior_attempts=0
        if cached is not None:
            if cached['state']!='CAPTURED':
                # A worker can die after the immutable source commit and
                # before publishing this cache pointer. Recover that exact
                # durable fact; recovery never repeats a network request.
                existing=_inventory_forecast(store,scope,started,cache_root)
                if existing:
                    _write_cache(path,scope,'CAPTURED',fact_key=existing,origin='RECOVERED_IMMUTABLE_INVENTORY')
                    cached=_cache(path,scope)
                elif (cached['state']=='FAILED'
                      and cached.get('reason')=='open_meteo_day_exhausted'):
                    # Local quota refusal occurs strictly before urlopen() (e.g.
                    # local midnight crossed while the previous UTC day's quota
                    # ledger was exhausted). Once UTC midnight resets the quota,
                    # allow the daily network capture to proceed.
                    if open_meteo_quota.exhausted():
                        raise ContractError('MOS_SOURCE_OPEN_METEO_DAY_EXHAUSTED')
                    prior_attempts=max(0,int(cached.get('attempts') or 0))
                    cached=None
                elif (cached['state']=='FAILED'
                      and str(cached.get('reason') or '').startswith('open_meteo_lane_budget_spent:')):
                    # Local lane-budget refusal also occurs strictly before urlopen().
                    parts=str(cached['reason']).split(':')
                    lane_name=parts[1] if len(parts)>=2 and parts[1] else 'best_match_hourly'
                    lane_cap=open_meteo_quota.DAILY_BUDGET.get(lane_name,open_meteo_quota.DEFAULT_LANE_BUDGET)
                    if open_meteo_quota.spent(lane_name)>=lane_cap:
                        raise open_meteo_quota.QuotaRefused(str(cached['reason']))
                    prior_attempts=max(0,int(cached.get('attempts') or 0))
                    cached=None
                elif (cached['state']=='FAILED'
                      and cached.get('reason')=='mos_capture_existing_alarm'):
                    # Local pre-network SIGALRM conflict aborts strictly before
                    # urlopen(); zero daily network attempts were spent.
                    prior_attempts=0
                    cached=None
                elif (cached['state']=='FAILED'
                      and cached.get('reason') in {'physical_receipt_writer_busy','URLError','RemoteDisconnected','TimeoutError','HTTPError','SSLError','ConnectionResetError'}):
                    # Local HDD receipt-store lock contention or transient proxy/TCP/HTTP
                    # failure before receiving a valid upstream payload; allow recovery on next poll.
                    prior_attempts=max(0,int(cached.get('attempts') or 0))
                    cached=None
                elif (cached['state']=='ATTEMPTED'
                      and int(cached.get('attempts') or 1)>=D1_MAX_DAILY_ATTEMPTS
                      and cached.get('attempted_at_utc')
                      and (instant(now_utc())-instant(cached['attempted_at_utc']))>=D1_FAILED_RECOVERY_COOLDOWN):
                    # Previous worker was killed/timed out mid-capture after exhausting attempts;
                    # allow a cooled-down recovery retry instead of locking out the entire day.
                    prior_attempts=max(0,D1_MAX_DAILY_ATTEMPTS-1)
                    cached=None
                else:
                    # Legacy cache files without an explicit attempts counter represent 1 spent attempt.
                    prior_attempts=max(1,int(cached.get('attempts') or 1))
                    if prior_attempts>=D1_MAX_DAILY_ATTEMPTS:
                        last_try_dt=None
                        if cached.get('attempted_at_utc'):
                            try:
                                last_try_dt=instant(str(cached['attempted_at_utc']))
                            except Exception:
                                last_try_dt=None
                        if last_try_dt is None:
                            try:
                                last_try_dt=datetime.fromtimestamp(path.stat().st_mtime,tz=timezone.utc)
                            except OSError:
                                last_try_dt=None
                        if (last_try_dt is not None
                                and (instant(now_utc())-last_try_dt)>=D1_FAILED_RECOVERY_COOLDOWN
                                and not (capture is capture_hourly_reference and open_meteo_quota.exhausted())):
                            prior_attempts=max(0,D1_MAX_DAILY_ATTEMPTS-1)
                            cached=None
                        else:
                            raise ContractError('MOS_SOURCE_D1_DAILY_ATTEMPT_ALREADY_USED')
                    else:
                        cached=None
        if cached is not None:
            key=sha(cached['fact_key']);record=store.load(key)
            _validate_forecast_scope(record,scope)
            return key,record,True
        if request.get('allow_network') is not True:raise ContractError('MOS_SOURCE_FORECAST_MISSING')
        if capture is capture_hourly_reference and open_meteo_quota.exhausted():
            raise ContractError('MOS_SOURCE_OPEN_METEO_DAY_EXHAUSTED')
        if capture is capture_hourly_reference and not store.quota_cache_ready():
            raise ContractError('MOS_SOURCE_PHYSICAL_STORE_QUOTA_REBUILD_PENDING')
        _guard(cache_root,started,reserve_seconds=25)
        next_attempts=prior_attempts+1
        _write_cache(path,scope,'ATTEMPTED',attempted_at_utc=now_utc(),attempts=next_attempts)
        try:
            result=capture(station_id=scope['station_id'],latitude=scope['station']['latitude'],longitude=scope['station']['longitude'],
                settlement_timezone=scope['settlement_timezone'],event_date=scope['event_date'],store=store,temp_dir=cache_root.parent)
            key=result['record']['fact']['fact_key_sha256'];record=store.load(key)
            _validate_forecast_scope(record,scope)
            _write_cache(path,scope,'CAPTURED',fact_key=key,origin='SINGLE_DAILY_CAPTURE',attempts=next_attempts)
            return key,record,False
        except open_meteo_quota.QuotaRefused as exc:
            _write_cache(path,scope,'FAILED',reason=str(exc)[:256],attempted_at_utc=now_utc(),attempts=prior_attempts)
            raise
        except Exception as exc:
            reason=str(exc)[:256] if isinstance(exc,ContractError) else type(exc).__name__
            transient=reason in {'physical_receipt_writer_busy','URLError','RemoteDisconnected','TimeoutError','HTTPError','SSLError','ConnectionResetError'}
            _write_cache(path,scope,'FAILED',reason=reason,attempted_at_utc=now_utc(),attempts=prior_attempts if transient else next_attempts)
            raise


def _validate_forecast_scope(record,scope):
    validate_record(record)
    facts=record['fact']['facts'];q=facts['quantity']
    if (facts['source_id']!=FORECAST_SOURCE or facts['source_role']!='mos_hourly_forecast_reference'
            or facts['lineage_class']!='aggregator_republisher' or q.get('forecast_vintage')!='previous_day1'
            or q.get('target_local_date')!=scope['event_date'] or q.get('settlement_timezone')!=scope['settlement_timezone']
            or facts['stations'].get(scope['station_id'])!=scope['station']):
        raise ContractError('MOS_SOURCE_FORECAST_SCOPE_MISMATCH')


def _validate_satellite_manifest(manifest,scope,store):
    verify(manifest,'mos_satellite_reference_capture_v1')
    if ((manifest['station_id'],manifest['event_date'],manifest['product'])!=
            (scope['station_id'],scope['event_date'],scope['product'])
            or manifest.get('collection_class')!=COLLECTION_CLASS
            or manifest.get('formal_oos_eligible') is not False or manifest.get('serving_eligible') is not False):
        raise ContractError('MOS_SOURCE_SATELLITE_SCOPE_MISMATCH')
    keys=manifest['fact_keys'];hashes=manifest['fact_content_sha256s'];durable=manifest['observed_durable_at_utc']
    if (not isinstance(keys,list) or len(keys)>26 or len(set(keys))!=len(keys)
            or len(keys)!=manifest['interval_count'] or len(hashes)!=len(keys) or len(durable)!=len(keys)):
        raise ContractError('MOS_SOURCE_SATELLITE_FACT_COUNT_INVALID')
    for key,expected_hash,expected_durable in zip(keys,hashes,durable):
        record=store.load(sha(key),verify_raw=False);facts=record['fact']['facts'];quantity=facts['quantity']
        if (facts['source_id']!=SOURCE_IDS[scope['product']] or facts['source_role']!='physical_observation_reference'
                or facts['lineage_class']!='aggregator_republisher' or facts['decoder_version']!=SATELLITE_DECODER
                or facts['stations'].get(scope['station_id'])!=scope['station']
                or facts['source_object_sha256']!=manifest['raw_sha256']
                or quantity.get('product')!=scope['product']
                or quantity.get('target_local_date')!=scope['event_date']
                or record['fact']['content_sha256']!=sha(expected_hash)
                or instant(record['commit']['observed_durable_at_utc'])!=instant(expected_durable)):
            raise ContractError('MOS_SOURCE_SATELLITE_MANIFEST_BINDING_MISMATCH')
    return keys


def _manifest_latest_valid_end(manifest, store):
    keys = (manifest or {}).get('fact_keys') or []
    latest = None
    for key in keys:
        try:
            rec = store.load(sha(key), verify_raw=False)
            end = instant(rec['fact']['facts']['quantity']['valid_end_utc'])
        except Exception:
            continue
        if latest is None or end > latest:
            latest = end
    return latest


_LOCAL_SAT_CONTENTION_REASONS = frozenset({
    'physical_receipt_writer_busy',
    'mos_satellite_deadline',
    'mos_capture_existing_alarm',
})
_TRANSIENT_SAT_CAPTURE_REASONS = _LOCAL_SAT_CONTENTION_REASONS | frozenset({
    'URLError',
    'RemoteDisconnected',
    'TimeoutError',
    'HTTPError',
    'SSLError',
    'ConnectionResetError',
})


def _republisher_satellite(request,scope,store,cache_root,started,capture,*,product):
    if product not in SOURCE_IDS:raise ContractError('MOS_SOURCE_SATELLITE_PRODUCT_NOT_SUPPORTED')
    sat_scope={**scope,'product':product};path=_cache_path(cache_root,sat_scope,'sat')
    # A throttle slot is not publication/availability evidence. The facts keep
    # the actual receipt; this slot only avoids spending quota every cycle.
    cutoff_dt=instant(request['as_of_utc'])
    token=(cutoff_dt-timedelta(minutes=20)).strftime('%Y%m%d%H')
    local_dt=cutoff_dt.astimezone(ZoneInfo(scope['settlement_timezone']))
    retry_slot=f"{token}_{local_dt.minute // 15}"
    # Fast lock-free path when the current slot is already captured and no fetch is due.
    fast_cached=_cache(path,sat_scope)
    if (
        fast_cached is not None
        and fast_cached.get('state')=='CAPTURED'
        and re.fullmatch(r'[0-9]{10}',str(fast_cached.get('capture_slot','')))
        and fast_cached['capture_slot']>=token
        and fast_cached.get('manifest')
    ):
        fast_need_fetch=False
        if (
            fast_cached['capture_slot']==token
            and 6<=local_dt.hour<=17
            and local_dt.minute>=20
            and str(fast_cached.get('retry_slot') or '')<retry_slot
        ):
            expected_end=local_dt.replace(minute=0,second=0,microsecond=0).astimezone(timezone.utc)
            latest_end=_manifest_latest_valid_end(fast_cached.get('manifest'),store)
            if latest_end is None or latest_end<expected_end:
                fast_need_fetch=True
        if not fast_need_fetch:
            manifest=fast_cached['manifest']
            keys=_validate_satellite_manifest(manifest,sat_scope,store)
            return keys,manifest
    with _scope_lock(path):
        cached=_cache(path,sat_scope)
        if cached is not None and not re.fullmatch(r'[0-9]{10}',str(cached.get('capture_slot',''))):
            raise ContractError('MOS_SOURCE_SATELLITE_CAPTURE_SLOT_INVALID')
        # Slot order is monotonic. Revisiting an earlier as-of must never
        # repeat network work, and never makes the retained receipt earlier.
        need_fetch = cached is None or cached['capture_slot'] < token
        if (
            not need_fetch
            and cached is not None
            and cached.get('state') == 'FAILED'
            and (
                (not cached.get('manifest') and cached.get('reason') in _TRANSIENT_SAT_CAPTURE_REASONS)
                or cached.get('reason') in _LOCAL_SAT_CONTENTION_REASONS
            )
        ):
            need_fetch = True
        if (
            not need_fetch
            and cached is not None
            and cached['capture_slot'] == token
            and 6 <= local_dt.hour <= 17
            and local_dt.minute >= 20
            and str(cached.get('retry_slot') or '') < retry_slot
        ):
            expected_end = local_dt.replace(minute=0, second=0, microsecond=0).astimezone(timezone.utc)
            latest_end = _manifest_latest_valid_end(cached.get('manifest'), store)
            if latest_end is None or latest_end < expected_end:
                need_fetch = True
        if need_fetch:
            if request.get('allow_network') is True:
                _guard(cache_root,started,reserve_seconds=25)
                previous=cached.get('manifest') if cached else None
                _write_cache(path,sat_scope,'ATTEMPTED',capture_slot=token,retry_slot=retry_slot,manifest=previous)
                try:
                    manifest=capture(station_id=scope['station_id'],latitude=scope['station']['latitude'],longitude=scope['station']['longitude'],
                        settlement_timezone=scope['settlement_timezone'],event_date=scope['event_date'],product=product,
                        store=store,temp_dir=cache_root.parent)
                    _validate_satellite_manifest(manifest,sat_scope,store)
                    _write_cache(path,sat_scope,'CAPTURED',capture_slot=token,retry_slot=retry_slot,manifest=manifest)
                except Exception as exc:
                    _write_cache(path,sat_scope,'FAILED',capture_slot=token,retry_slot=retry_slot,manifest=previous,
                        reason=str(exc)[:256] if isinstance(exc,ContractError) else type(exc).__name__)
                    if previous is None:raise
                cached=_cache(path,sat_scope)
        if cached is None or not cached.get('manifest'):raise ContractError('MOS_SOURCE_SATELLITE_MISSING')
        manifest=cached['manifest']
        keys=_validate_satellite_manifest(manifest,sat_scope,store)
        # Keep a single full-response capture; never take per-hour maxima from
        # competing products or snapshots.
        return keys,manifest


def _satellite(request,scope,store,cache_root,started,capture):
    product=request.get('satellite_product')
    if product in NATIVE_SOURCES:return _native_satellite(request,scope,store,cache_root,started,product=product)
    return _republisher_satellite(request,scope,store,cache_root,started,capture,product=product)


def _native_satellite(request,scope,store,cache_root,started,*,product=NATIVE_PRODUCT):
    """Select already-retained native satellite hourly originals via incremental index, without a fetch."""
    expected_source=NATIVE_SOURCES[product]
    cutoff=instant(request['as_of_utc']);zone=ZoneInfo(scope['settlement_timezone'])
    index_path = _sync_facts_index(store, cache_root, started)
    if index_path is None:
        raise ContractError('MOS_SOURCE_NATIVE_SATELLITE_MISSING')
    day_local = datetime.fromisoformat(scope['event_date']).replace(tzinfo=zone)
    lo_utc = _stamp((day_local - timedelta(hours=1)).astimezone(timezone.utc))
    hi_utc = _stamp((day_local + timedelta(hours=25)).astimezone(timezone.utc))
    with closing(sqlite3.connect('file:' + quote(str(index_path), safe='/') + '?mode=ro', uri=True, timeout=15.0)) as conn:
        keys = [
            row[0].hex()
            for row in conn.execute(
                "SELECT fact_key FROM fact_index WHERE kind=2"
                " AND source_id=? AND (station_id=? OR station_id='*')"
                " AND valid_end_utc>=? AND valid_end_utc<=?",
                (expected_source[0], scope['station_id'], lo_utc, hi_utc),
            )
        ]
    selected={}
    for key in keys:
        _guard(cache_root, started)
        record=store.load(key,verify_raw=False);validate_record(record)
        facts=record['fact']['facts'];q=facts['quantity']
        if ((facts['source_id'],facts['lineage_class'],facts['decoder_version'])!=expected_source
                or facts['source_role']!='physical_observation_reference'):continue
        point=facts['stations'].get(scope['station_id'])
        if point is None or any(point.get(k)!=scope['station'][k] for k in ('latitude','longitude')):continue
        if q.get('time_kind')!='interval_mean' or q.get('variables',{}).get('swr')!={'unit':'W m-2','statistic':'surface_downwelling_shortwave_interval_mean'}:
            continue
        start,end=instant(q['valid_start_utc']),instant(q['valid_end_utc'])
        if end-start!=timedelta(hours=1) or start.minute or start.second or start.microsecond:continue
        end_local=end.astimezone(zone)
        if (start.astimezone(zone).date().isoformat()!=scope['event_date']
                or (end-timedelta(microseconds=1)).astimezone(zone).date().isoformat()!=scope['event_date']
                or end>cutoff
                or (end_local.hour,end_local.minute)<(5,30)):continue
        durable=instant(record['commit']['observed_durable_at_utc'])
        if durable>cutoff:continue
        previous=selected.get(end)
        if previous is not None and previous[0]==durable and previous[1]!=key:
            raise ContractError('MOS_SOURCE_NATIVE_SATELLITE_INTERVAL_AMBIGUOUS')
        if previous is None or previous[0]<durable:selected[end]=(durable,key,record)
    if not selected:raise ContractError('MOS_SOURCE_NATIVE_SATELLITE_MISSING')
    rows=[selected[end][2] for end in sorted(selected)]
    if len(rows)>26:raise ContractError('MOS_SOURCE_NATIVE_SATELLITE_FACT_COUNT_INVALID')
    if sum(r['fact']['facts']['source_object_bytes'] for r in rows)>MAX_NATIVE_RAW_BYTES:
        raise ContractError('MOS_SOURCE_NATIVE_SATELLITE_RAW_BYTE_CAP')
    manifest=sealed({'schema':'mos_native_satellite_inventory_reference_v1','station_id':scope['station_id'],
        'event_date':scope['event_date'],'settlement_timezone':scope['settlement_timezone'],'product':product,
        'source_id':expected_source[0],'lineage_class':expected_source[1],'decoder_version':expected_source[2],
        'selection_as_of_utc':request['as_of_utc'],'selection_rule':'LATEST_DURABLE_PER_INTERVAL_SAME_NATIVE_SOURCE',
        'network_capture':False,'raw_verification':'REHASHED_BY_COMPLETE_PREFIX_VALIDATOR',
        'fact_keys':[r['fact']['fact_key_sha256'] for r in rows],
        'fact_content_sha256s':[r['fact']['content_sha256'] for r in rows],
        'raw_sha256s':[r['fact']['facts']['source_object_sha256'] for r in rows],
        'observed_durable_at_utc':[r['commit']['observed_durable_at_utc'] for r in rows],
        'collection_class':COLLECTION_CLASS,'formal_oos_eligible':False,'serving_eligible':False})
    return manifest['fact_keys'],manifest


class _BoundedAWCCursor(sqlite3.Cursor):
    def execute(self,*args,**kwargs):
        self._mos_rows=0
        return super().execute(*args,**kwargs)

    def _charged(self,row):
        if row is None:return None
        self._mos_rows=getattr(self,'_mos_rows',0)+1
        if self._mos_rows>MAX_AWC_QUERY_ROWS:raise ContractError('MOS_SOURCE_AWC_QUERY_ROW_CAP')
        self.connection._mos_bytes+=sum(len(v.encode()) if isinstance(v,str) else len(v) if isinstance(v,bytes) else 32 for v in row)
        if self.connection._mos_bytes>MAX_AWC_READ_BYTES:raise ContractError('MOS_SOURCE_AWC_READ_BYTE_CAP')
        _memory()
        if time.monotonic()>self.connection._mos_deadline:raise ContractError('MOS_SOURCE_AWC_READ_DEADLINE')
        return row

    def fetchone(self):return self._charged(super().fetchone())
    def __iter__(self):return self
    def __next__(self):
        row=self.fetchone()
        if row is None:raise StopIteration
        return row
    def fetchall(self):return list(self)
    def fetchmany(self,size=None):
        count=self.arraysize if size is None else size
        if type(count) is not int or not 0<=count<=MAX_AWC_QUERY_ROWS:raise ContractError('MOS_SOURCE_AWC_QUERY_ROW_CAP')
        rows=[]
        for _ in range(count):
            row=self.fetchone()
            if row is None:break
            rows.append(row)
        return rows


class _BoundedAWCConnection(sqlite3.Connection):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self._mos_bytes=0;self._mos_deadline=time.monotonic()+25
    def execute(self,*args,**kwargs):return self.cursor(factory=_BoundedAWCCursor).execute(*args,**kwargs)


def _awc_child(payload):
    """Runs only in a dedicated worker/child; local sqlite wrapping is restored on exit."""
    from . import awc_observation_builder as builder
    from .pr12_authority_scope_projection import validate_pr12_authority_scope_projection
    started=time.monotonic();source=Path(payload['archive_db']).resolve(strict=True)
    if sqlite3.sqlite_version_info<(3,51,3):raise ContractError('MOS_SOURCE_UNSAFE_SQLITE')
    _guard(source.parent,started,floor=MIN_TARGET_FREE_BYTES)
    projection=validate_pr12_authority_scope_projection(payload['projection'])
    registry={r['station_id']:{'station_id':r['station_id'],'settlement_definition':r['settlement_definition'],
                               'content_sha256':r['legacy_station_registry_content_sha256']} for r in projection['rows']}
    original=sqlite3.connect;prev_connect=builder.sqlite3.connect;prev_max_rows=builder.MAX_ROWS;connections=[]
    def connect(*args,**kwargs):
        kwargs['timeout']=2.;kwargs['factory']=_BoundedAWCConnection
        conn=original(*args,**kwargs);connections.append(conn)
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,256*1024)
        conn.execute('PRAGMA cache_size=-1024');conn.execute('PRAGMA mmap_size=0');conn.execute('PRAGMA temp_store=MEMORY')
        conn.set_progress_handler(lambda:int(time.monotonic()-started>25),1000)
        return conn
    builder.sqlite3.connect=connect;builder.MAX_ROWS=MAX_AWC_QUERY_ROWS
    try:
        return builder.export_awc_ingress_evidence_v4(source,station_registry=registry,authority_scope_projection=projection,
            station_ids=[payload['station_id']],as_of_utc=payload['export_as_of_utc'],since_valid_at_utc=payload['day_start_utc'])
    finally:
        builder.sqlite3.connect=prev_connect;builder.MAX_ROWS=prev_max_rows
        for conn in connections:conn.close()


def _awc(request,reference,cache_root,started):
    if request.get('awc_evidence') is not None:return _clone(request['awc_evidence'])
    source=Path(request['archive_db']).resolve(strict=True)
    _guard(source.parent,started,floor=MIN_TARGET_FREE_BYTES,reserve_seconds=33)
    from .pr12_authority_scope_projection import validate_pr12_authority_scope_projection
    proj_path=Path(request.get('authority_projection_path') or DEFAULT_PROJECTION)
    projection=_load_cached_authority_projection(proj_path,validate_pr12_authority_scope_projection)
    own=next((r for r in projection['rows'] if r['station_id']==reference['station_id']),None)
    if own is None or own['settlement_timezone']!=reference['settlement_timezone']:raise ContractError('MOS_SOURCE_AWC_AUTHORITY_SCOPE_MISMATCH')
    # Verify the exact current registry identity, without scanning other rows.
    with _readonly(request['target_db'],started) as conn:
        row=conn.execute('SELECT station_id,settlement_definition,content_sha256 FROM calibration_station_registry WHERE station_id=?',
                         (reference['station_id'],)).fetchone()
    if row is None or row['content_sha256']!=own['legacy_station_registry_content_sha256']:
        raise ContractError('MOS_SOURCE_AWC_REGISTRY_MISMATCH')
    cutoff=instant(request['as_of_utc']);boundary=cutoff.replace(microsecond=0)+timedelta(seconds=1)
    while instant(now_utc())<boundary:
        _guard(cache_root,started);time.sleep(.02)
    export_at=now_utc();zone=ZoneInfo(reference['settlement_timezone'])
    local=datetime.fromisoformat(reference['event_date']).replace(tzinfo=zone)
    payload={'archive_db':str(source),'projection':projection,'station_id':reference['station_id'],
             'export_as_of_utc':export_at,'day_start_utc':_stamp(local.astimezone(timezone.utc))}
    body=json.dumps(payload,separators=(',',':')).encode()
    if len(body)>MAX_METADATA:raise ContractError('MOS_SOURCE_AWC_REQUEST_BYTE_CAP')
    if _IN_DEDICATED_WORKER:
        response=_awc_child(_clone(payload))
        raw=json.dumps(_clone(response),sort_keys=True,separators=(',',':'),allow_nan=False).encode()
        if len(raw)>MAX_METADATA:raise ContractError('MOS_SOURCE_AWC_OUTPUT_BYTE_CAP')
        return response
    with tempfile.TemporaryDirectory(prefix='mos-awc-export-',dir=cache_root.parent) as directory:
        output=Path(directory)/'output.json';error=Path(directory)/'stderr.txt'
        with output.open('wb') as stdout,error.open('wb') as stderr:
            result=subprocess.run([sys.executable,'-m','bayes_basket_target.mos_production_sources','--awc-worker'],
                input=body,stdout=stdout,stderr=stderr,timeout=45,check=False,cwd=ROOT)
        if output.stat().st_size>MAX_METADATA or error.stat().st_size>16384:raise ContractError('MOS_SOURCE_AWC_OUTPUT_BYTE_CAP')
        response=_read_json(output)
        if result.returncode or response.get('state')=='WAITING_EVIDENCE':raise ContractError(response.get('reason','MOS_SOURCE_AWC_EXPORT_FAILED'))
        return response


def capture_production_scope(request,*,weather_store=None,model_store=None,cache_root=None,
                             forecast_capture=capture_hourly_reference,satellite_capture=capture_satellite_reference,
                             prefix_evaluator=None):
    """Assemble one real P0-bound candidate using the latest complete <=3h prefix."""
    started=time.monotonic();cache_root=Path(cache_root or DEFAULT_CACHE).absolute()
    result={'schema':SCHEMA,'state':'WAITING_EVIDENCE','collection_class':COLLECTION_CLASS,
            'serving_eligible':False,'formal_oos_eligible':False,'writes_ssot':False}
    try:
        request=_clone(request)
        allowed={'schema','as_of_utc','model_pair_key','metar_only_model_pair_key','satellite_product','fallback_satellite_product','satellite_publication_grace_minutes','target_db','archive_db','authority_projection_path',
                 'p0_reference','p0_row','p0_envelope','p0_committed_at_utc','p0_content_sha256','awc_evidence','native_shape_evidence','allow_network','continuous_obs_clock','shape_aggregation_mode','seb_feature_profile'}
        if request.get('schema')!=REQUEST_SCHEMA or set(request)-allowed:raise ContractError('MOS_SOURCE_REQUEST_FIELDS_INVALID')
        if 'allow_network' in request and type(request['allow_network']) is not bool:raise ContractError('MOS_SOURCE_ALLOW_NETWORK_INVALID')
        if 'continuous_obs_clock' in request and type(request['continuous_obs_clock']) is not bool:raise ContractError('MOS_SOURCE_CONTINUOUS_OBS_CLOCK_INVALID')
        if 'shape_aggregation_mode' in request:
            req_shape_agg=request['shape_aggregation_mode']
            if not isinstance(req_shape_agg,str) or req_shape_agg not in SHAPE_AGGREGATION_MODES:
                raise ContractError('MOS_SOURCE_SHAPE_AGGREGATION_INVALID')
        else:
            req_shape_agg=None
        if 'seb_feature_profile' in request:
            from .seb_bayes_p1 import SUPPORTED_FEATURE_PROFILES as _SEB_FEATURE_PROFILES
            req_seb_fp=request['seb_feature_profile']
            if not isinstance(req_seb_fp,str) or req_seb_fp not in _SEB_FEATURE_PROFILES:
                raise ContractError('MOS_SOURCE_SEB_FEATURE_PROFILE_INVALID')
        else:
            req_seb_fp=None
        continuous_obs_clock=bool(request.get('continuous_obs_clock', False))
        primary=request.get('satellite_product')
        fallback=request.get('fallback_satellite_product')
        if fallback is not None and (fallback not in {*SOURCE_IDS, *NATIVE_SOURCES} or fallback==primary):
            raise ContractError('MOS_SOURCE_FALLBACK_SATELLITE_PRODUCT_INVALID')
        station_grace_override=validate_satellite_publication_grace_minutes(
            request.get('satellite_publication_grace_minutes'),
        )
        cutoff=instant(request['as_of_utc'])
        pair=sha(request['model_pair_key'])
        metar_only_pair=sha(request['metar_only_model_pair_key']) if request.get('metar_only_model_pair_key') is not None else None
        if cutoff>instant(now_utc()):raise ContractError('MOS_SOURCE_CUTOFF_IN_FUTURE')
        _guard(cache_root,started);cache_root.mkdir(parents=True,exist_ok=True)
        if cache_root.is_symlink():raise ContractError('MOS_SOURCE_CACHE_DIRECTORY_INVALID')
        weather_store=weather_store or PhysicalSourceStore();model_store=model_store or ModelSnapshotStore()
        reference=_root(request,started);result['reference']=reference
        local=cutoff.astimezone(ZoneInfo(reference['settlement_timezone']))
        if local.date().isoformat()!=reference['event_date']:raise ContractError('MOS_SOURCE_NOT_CURRENT_LOCAL_DAY')
        has_supported_primary = primary in {*SOURCE_IDS, *NATIVE_SOURCES}
        if local.hour>=6 and not has_supported_primary and metar_only_pair is None:
            raise ContractError('MOS_SOURCE_SATELLITE_PRODUCT_NOT_SUPPORTED')
        model_reference=freeze_base_model_reference(model_store,pair,as_of_utc=request['as_of_utc'],computed_at_utc=now_utc())
        metar_only_reference=(
            freeze_base_model_reference(model_store,metar_only_pair,as_of_utc=request['as_of_utc'],computed_at_utc=now_utc())
            if metar_only_pair is not None else None
        )
        temp_ref_mode=model_reference.get('temperature_reference_mode',TEMPERATURE_REFERENCE_MODE_OM)
        if not isinstance(temp_ref_mode,str) or temp_ref_mode not in TEMPERATURE_REFERENCE_MODES:
            raise ContractError('MOS_SOURCE_TEMPERATURE_REFERENCE_MODE_INVALID')
        if metar_only_reference is not None:
            mo_ref_mode=metar_only_reference.get('temperature_reference_mode',TEMPERATURE_REFERENCE_MODE_OM)
            if mo_ref_mode!=temp_ref_mode:
                raise ContractError('MOS_SOURCE_TEMPERATURE_REFERENCE_MODE_MISMATCH')
        from .mos_base_model_reference import RMAX_OBSERVATION_SCOPES, RMAX_SCOPE_HOURLY
        rmax_scope=model_reference.get('rmax_observation_scope',RMAX_SCOPE_HOURLY)
        if not isinstance(rmax_scope,str) or rmax_scope not in RMAX_OBSERVATION_SCOPES:
            raise ContractError('MOS_SOURCE_RMAX_SCOPE_INVALID')
        if metar_only_reference is not None:
            mo_rmax_scope=metar_only_reference.get('rmax_observation_scope',RMAX_SCOPE_HOURLY)
            if mo_rmax_scope!=rmax_scope:
                raise ContractError('MOS_SOURCE_RMAX_SCOPE_MISMATCH')
        shape_agg_mode=model_reference.get('shape_aggregation_mode',SHAPE_AGGREGATION_MEDIAN)
        if not isinstance(shape_agg_mode,str) or shape_agg_mode not in SHAPE_AGGREGATION_MODES:
            raise ContractError('MOS_SOURCE_SHAPE_AGGREGATION_INVALID')
        if metar_only_reference is not None:
            mo_shape_agg=metar_only_reference.get('shape_aggregation_mode',SHAPE_AGGREGATION_MEDIAN)
            if mo_shape_agg!=shape_agg_mode:
                raise ContractError('MOS_SOURCE_SHAPE_AGGREGATION_MISMATCH')
        if req_shape_agg is not None:
            shape_agg_mode=req_shape_agg
        native_shape=None
        if temp_ref_mode==TEMPERATURE_REFERENCE_MODE_NATIVE:
            if request.get('native_shape_evidence') is not None:
                native_shape=validate_native_shape_evidence(
                    _clone(request['native_shape_evidence']),
                    station_id=reference['station_id'],
                    event_date=reference['event_date'],
                    settlement_timezone=reference['settlement_timezone'],
                    as_of_utc=request['as_of_utc'],
                    computed_at_utc=now_utc(),
                )
            else:
                skill_mae=(
                    load_shape_skill_mae(default_skill_path_for_mode(shape_agg_mode))
                    if shape_agg_mode in SHAPE_AGGREGATION_SKILL_MODES
                    else None
                )
                with _readonly(request['target_db'],started) as conn:
                    native_shape=extract_native_shape_from_conn(
                        conn,
                        station_id=reference['station_id'],
                        event_date=reference['event_date'],
                        settlement_timezone=reference['settlement_timezone'],
                        as_of_utc=request['as_of_utc'],
                        computed_at_utc=now_utc(),
                        aggregation_mode=shape_agg_mode,
                        skill_mae=skill_mae,
                    )
        elif request.get('native_shape_evidence') is not None:
            raise ContractError('MOS_NATIVE_SHAPE_UNEXPECTED_FOR_OM_MODEL')
        coordinates=station_coordinates(reference['station_id'])
        point={'latitude':coordinates['latitude'],'longitude':coordinates['longitude'],'settlement_timezone':reference['settlement_timezone']}
        scope={'station_id':reference['station_id'],'event_date':reference['event_date'],
               'settlement_timezone':reference['settlement_timezone'],'station':point}
        key,record,reused=_forecast(request,scope,weather_store,cache_root,started,forecast_capture)
        result.update(forecast_key=key,forecast_reused=reused)
        validate_record(record,as_of_utc=request['as_of_utc'])
        primary_error=None
        if local.hour<6:
            keys,manifest=[],None
            satellite_selection={'mode':'PRE_DAWN_NO_SATELLITE','configured_primary_product':primary,
                                 'selected_product':None,'selected_source_id':None,
                                 'selected_lineage_class':None,'fallback_reason':None}
        elif not has_supported_primary:
            keys,manifest=None,None
            primary_error='STATION_HAS_NO_SUPPORTED_SATELLITE_PRODUCT'
            satellite_selection=None
        else:
            try:
                keys,manifest=_satellite(request,scope,weather_store,cache_root,started,satellite_capture)
                satellite_selection={
                    'mode':'PRIMARY_NATIVE' if primary in NATIVE_SOURCES else 'PRIMARY_REPUBLISHER',
                    'configured_primary_product':primary,'selected_product':primary,
                    'selected_source_id':NATIVE_SOURCES[primary][0] if primary in NATIVE_SOURCES else SOURCE_IDS[primary],
                    'selected_lineage_class':NATIVE_SOURCES[primary][1] if primary in NATIVE_SOURCES else 'aggregator_republisher',
                    'fallback_reason':None}
            except ContractError as exc:
                if (fallback is None and metar_only_pair is None) or str(exc) not in {'MOS_SOURCE_NATIVE_SATELLITE_MISSING','MOS_SOURCE_SATELLITE_MISSING'}:
                    raise
                if (
                    local.hour == 6
                    and primary in NATIVE_SOURCES
                    and str(exc) == 'MOS_SOURCE_NATIVE_SATELLITE_MISSING'
                    and _satellite_lag_override_for_hour(
                        event_date=reference['event_date'],
                        settlement_timezone=reference['settlement_timezone'],
                        hour=6,
                        cutoff_utc_dt=cutoff,
                        sat_product=primary,
                        station_id=reference['station_id'],
                        station_grace_override=station_grace_override,
                    ) >= 1
                ):
                    expected_src = NATIVE_SOURCES[primary]
                    keys = []
                    manifest = sealed({
                        'schema': 'mos_native_satellite_inventory_reference_v1',
                        'station_id': scope['station_id'],
                        'event_date': scope['event_date'],
                        'settlement_timezone': scope['settlement_timezone'],
                        'product': primary,
                        'source_id': expected_src[0],
                        'lineage_class': expected_src[1],
                        'decoder_version': expected_src[2],
                        'selection_as_of_utc': request['as_of_utc'],
                        'selection_rule': 'DAWN_HOUR6_PUBLICATION_GRACE_EMPTY_SWR',
                        'network_capture': False,
                        'raw_verification': 'REHASHED_BY_COMPLETE_PREFIX_VALIDATOR',
                        'fact_keys': [],
                        'fact_content_sha256s': [],
                        'raw_sha256s': [],
                        'observed_durable_at_utc': [],
                        'collection_class': COLLECTION_CLASS,
                        'formal_oos_eligible': False,
                        'serving_eligible': False,
                    })
                    satellite_selection = {
                        'mode': 'PRIMARY_NATIVE',
                        'configured_primary_product': primary,
                        'selected_product': primary,
                        'selected_source_id': expected_src[0],
                        'selected_lineage_class': expected_src[1],
                        'fallback_reason': None,
                    }
                else:
                    primary_error=str(exc)
                    keys,manifest=None,None
                    satellite_selection=None
        sat_freshly_captured = False
        if isinstance(manifest, dict) and any(
            instant(t) > cutoff for t in (manifest.get('observed_durable_at_utc') or ())
        ):
            sat_freshly_captured = True
        awc=_awc(request,reference,cache_root,started)
        yday_err_c=0.0
        yday_err_gate=None
        upper_air_evidence=None
        if temp_ref_mode==TEMPERATURE_REFERENCE_MODE_NATIVE and request.get('target_db'):
            try:
                from .forecast_upper_air_asof import resolve_upper_air_hourly_as_of as _resolve_ua
                with _readonly(request['target_db'],started) as uconn:
                    ua_series,ua_rec=_resolve_ua(
                        uconn,
                        station_id=reference['station_id'],
                        local_date=reference['event_date'],
                        cutoff_utc=request['as_of_utc'],
                    )
                    if ua_series is not None and ua_rec.get('state')=='RESOLVED':
                        upper_air_evidence={'series':ua_series,'receipt':ua_rec}
                        try:
                            prev_ua_day=(date.fromisoformat(reference['event_date'])-timedelta(days=1)).isoformat()
                            yday_ua_series,yday_ua_rec=_resolve_ua(
                                uconn,
                                station_id=reference['station_id'],
                                local_date=prev_ua_day,
                                cutoff_utc=request['as_of_utc'],
                            )
                            if yday_ua_series is not None and yday_ua_rec.get('state')=='RESOLVED':
                                upper_air_evidence['yday_series']=yday_ua_series
                                upper_air_evidence['yday_receipt']=yday_ua_rec
                        except Exception:
                            pass
            except Exception:
                upper_air_evidence=None
        # v32 cleanup: remove hardcoded local.hour<=14 cliff; Stage-A phi[8] decays smoothly with rem=1-tau
        if temp_ref_mode==TEMPERATURE_REFERENCE_MODE_NATIVE:
            try:
                prev_day=(date.fromisoformat(reference['event_date'])-timedelta(days=1)).isoformat()
                yday_tmax=None
                yday_hourly={}
                if request.get('archive_db'):
                    with _readonly(request['archive_db'],started) as aconn:
                        bcols={r[1] for r in aconn.execute("PRAGMA table_info(reported_trajectory_canonical_station_day_bounds)").fetchall()}
                        if 'selected_source_lane' in bcols:
                            row=aconn.execute(
                                "SELECT observed_max_c, selected_source_lane FROM reported_trajectory_canonical_station_day_bounds"
                                " WHERE station_id=? AND event_date=?",
                                (reference['station_id'],prev_day),
                            ).fetchone()
                            yday_lane=str(row[1] or 'awc').lower() if row is not None else 'awc'
                        else:
                            row=aconn.execute(
                                "SELECT observed_max_c FROM reported_trajectory_canonical_station_day_bounds"
                                " WHERE station_id=? AND event_date=?",
                                (reference['station_id'],prev_day),
                            ).fetchone()
                            yday_lane='awc'
                        if row is not None and row[0] is not None:
                            yday_tmax=float(row[0])
                            tz_obj=ZoneInfo(reference['settlement_timezone'])
                            d0_loc=datetime.fromisoformat(prev_day+'T00:00:00').replace(tzinfo=tz_obj)
                            d1_loc=d0_loc+timedelta(days=1)
                            q_lo=(d0_loc.astimezone(timezone.utc)-timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%M:%SZ')
                            q_hi=(d1_loc.astimezone(timezone.utc)+timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%M:%SZ')
                            if yday_lane.startswith('asos'):
                                q_sql=(
                                    "SELECT valid_at, temperature_c FROM reported_trajectory_asos_one_minute_observations"
                                    " WHERE station_id=? AND valid_at>=? AND valid_at<=? AND temperature_c IS NOT NULL"
                                )
                            elif yday_lane.startswith('madis'):
                                q_sql=(
                                    "SELECT observed_at_utc, temperature_c FROM reported_trajectory_madis_hfmetar_observations"
                                    " WHERE station_id=? AND observed_at_utc>=? AND observed_at_utc<=?"
                                    " AND qc_eligible=1 AND temperature_c IS NOT NULL"
                                )
                            else:
                                q_sql=(
                                    "SELECT valid_at, reported_temperature_c FROM reported_trajectory_observations"
                                    " WHERE station_id=? AND valid_at>=? AND valid_at<=? AND reported_temperature_c IS NOT NULL"
                                )
                            try:
                                for va,tc in aconn.execute(q_sql,(reference['station_id'],q_lo,q_hi)).fetchall():
                                    dt_loc=instant(va).astimezone(tz_obj)
                                    if dt_loc.date().isoformat()==prev_day:
                                        hi=int(dt_loc.hour)
                                        tf=float(tc)
                                        prev_t=yday_hourly.get(hi)
                                        yday_hourly[hi]=tf if prev_t is None else max(prev_t,tf)
                            except sqlite3.OperationalError:
                                yday_hourly={}
                if yday_tmax is not None and request.get('target_db'):
                    from .materialization import rehydrate_lineage_documents as _rehydrate
                    from .mos_native_shape import p0_unmasked_mean_c as _p0_mu
                    from . import seb_bayes_p1 as _seb_p1
                    with _readonly(request['target_db'],started) as tconn:
                        prow=tconn.execute(
                            "SELECT bucket_ordinals_json, probabilities_json, lineage_json"
                            " FROM basket_probability_envelope"
                            " WHERE station_id=? AND event_date=? AND +stage='P0' AND state='COMMITTED'"
                            " ORDER BY decision_at_utc DESC LIMIT 1",
                            (reference['station_id'],prev_day),
                        ).fetchone()
                        if prow is not None:
                            ordinals=json.loads(prow[0])
                            probs=json.loads(prow[1])
                            lineage=_rehydrate(tconn,json.loads(prow[2]))
                            raw_intervals=lineage.get('bucket_intervals_c_json')
                            if isinstance(raw_intervals,str) and raw_intervals:
                                intervals=json.loads(raw_intervals)
                                ordered=sorted(ordinals,key=ordinals.__getitem__)
                                ref_like={
                                    'ordered_buckets':ordered,
                                    'bucket_intervals_c':intervals,
                                    'probabilities':probs,
                                    'lineage':lineage,
                                }
                                yday_ref=_p0_mu(ref_like)
                                raw_yday_err_c=max(-6.0,min(6.0,yday_tmax-float(yday_ref)))
                                yday_err_c,yday_err_gate=_seb_p1.filter_yday_err_for_peak_lock(
                                    raw_yday_err_c,yday_hourly
                                )
            except Exception:
                yday_err_c=0.0
                yday_err_gate=None
        computed=now_utc()
        from .mos_prefix_acceptance import accept_prefix as _default_accept_prefix
        if prefix_evaluator is None:
            prefix_evaluator=_default_accept_prefix
        def _eval_prefix(swr_keys,*,use_pair=pair,use_ref=model_reference,max_lag_hours=3,sat_product=None):
            tried=[]
            use_clock_lag_gate = bool(sat_product and use_pair==pair and prefix_evaluator is _default_accept_prefix)
            explicit_override = SATELLITE_LAG_HOURS_OVERRIDE.get(sat_product) if use_clock_lag_gate else None
            for hour in range(local.hour,max(-1,local.hour-max_lag_hours-1),-1):
                _guard(cache_root,started)
                if explicit_override is not None:
                    lag_override = explicit_override
                elif use_clock_lag_gate:
                    lag_override = (
                        _satellite_lag_override_for_hour(
                            event_date=reference['event_date'],
                            settlement_timezone=reference['settlement_timezone'],
                            hour=hour,
                            cutoff_utc_dt=cutoff,
                            sat_product=sat_product,
                            station_id=reference['station_id'],
                            station_grace_override=station_grace_override,
                        )
                        if hour == local.hour
                        else 0
                    )
                else:
                    lag_override = None
                args={'reference':reference,'model_key':use_pair,'forecast_key':key,'swr_keys':swr_keys,'awc_evidence':awc,
                      'as_of_utc':request['as_of_utc'],'hour':hour,'computed_at_utc':computed,
                      'm18_yday_evidence':None,'base_model_reference':use_ref}
                if native_shape is not None:
                    args['native_shape_evidence']=native_shape
                    args['yday_err_c']=yday_err_c
                if upper_air_evidence is not None:
                    args['upper_air_evidence']=upper_air_evidence
                if lag_override is not None:
                    args['sat_lag_hours_override']=lag_override
                if continuous_obs_clock:
                    args['continuous_obs_clock']=True
                if req_seb_fp is not None:
                    args['seb_feature_profile']=req_seb_fp
                candidate=prefix_evaluator(**args,model_store=model_store,weather_store=weather_store)
                tried.append({'hour':hour,'state':candidate['state'],'reasons':candidate.get('reasons',[])})
                if candidate['state']=='READY_CANDIDATE':
                    return candidate,args,tried
            return None,None,tried
        candidate=args=None;attempts=[]
        chosen_model_ref=model_reference
        if keys is not None:
            candidate,args,attempts=_eval_prefix(keys,sat_product=primary)
        primary_lagged = (
            candidate is None
            or candidate.get('hour', local.hour) < local.hour
            or (fallback in NATIVE_SOURCES and int(candidate.get('swr_lag_hours') or 0) > 0)
        )
        if primary_lagged and local.hour>=6 and fallback is not None:
            fb_reason=primary_error or ('MOS_SOURCE_PRIMARY_SATELLITE_LAGGED' if candidate is not None else 'MOS_SOURCE_NO_COMPLETE_PREFIX_WITHIN_3H')
            try:
                if fallback in NATIVE_SOURCES:
                    fb_keys,fb_manifest=_native_satellite(request,scope,weather_store,cache_root,started,product=fallback)
                else:
                    fb_keys,fb_manifest=_republisher_satellite(request,scope,weather_store,cache_root,started,satellite_capture,product=fallback)
                if isinstance(fb_manifest, dict) and any(
                    instant(t) > cutoff for t in (fb_manifest.get('observed_durable_at_utc') or ())
                ):
                    sat_freshly_captured = True
                fb_candidate,fb_args,fb_attempts=_eval_prefix(fb_keys,sat_product=fallback)
            except ContractError as exc:
                if metar_only_pair is None and candidate is None:
                    raise
                fb_candidate,fb_args,fb_attempts=None,None,[{'hour':local.hour,'state':'WAITING_EVIDENCE','reasons':[str(exc)]}]
                fb_keys,fb_manifest=None,None
            if fb_candidate is not None and (
                candidate is None
                or (
                    fb_candidate.get('hour', local.hour),
                    -int(fb_candidate.get('swr_lag_hours') or 0),
                ) > (
                    candidate.get('hour', local.hour),
                    -int(candidate.get('swr_lag_hours') or 0),
                )
            ):
                result['primary_satellite_attempts']=attempts
                keys,manifest=fb_keys,fb_manifest
                candidate,args,attempts=fb_candidate,fb_args,fb_attempts
                if fallback in NATIVE_SOURCES:
                    satellite_selection={
                        'mode':'FALLBACK_NATIVE','configured_primary_product':primary,
                        'selected_product':fallback,'selected_source_id':NATIVE_SOURCES[fallback][0],
                        'selected_lineage_class':NATIVE_SOURCES[fallback][1],'fallback_reason':fb_reason}
                else:
                    satellite_selection={
                        'mode':'FALLBACK_REPUBLISHER','configured_primary_product':primary,
                        'selected_product':fallback,'selected_source_id':SOURCE_IDS[fallback],
                        'selected_lineage_class':'aggregator_republisher','fallback_reason':fb_reason}
            elif candidate is None:
                result['primary_satellite_attempts']=attempts
                attempts=fb_attempts
        need_fresh_metar_only=(
            candidate is None
            or candidate.get('hour',local.hour)<local.hour
        )
        if local.hour>=6 and metar_only_pair is not None and need_fresh_metar_only:
            mo_reason=primary_error or ('MOS_SOURCE_SATELLITE_LAGGED_USE_FRESH_METAR_ONLY' if candidate is not None else 'MOS_SOURCE_SATELLITE_UNAVAILABLE_USE_METAR_ONLY')
            mo_candidate,mo_args,mo_attempts=_eval_prefix([],use_pair=metar_only_pair,use_ref=metar_only_reference)
            if mo_candidate is not None and (candidate is None or mo_candidate.get('hour',local.hour)>candidate.get('hour',local.hour)):
                if attempts:
                    result['satellite_attempts_before_metar_only']=attempts
                candidate,args,attempts=mo_candidate,mo_args,mo_attempts
                chosen_model_ref=metar_only_reference
                manifest=None
                satellite_selection={
                    'mode':'NO_SATELLITE_METAR_ONLY','configured_primary_product':primary,
                    'selected_product':None,'selected_source_id':None,
                    'selected_lineage_class':None,'fallback_reason':mo_reason}
            elif candidate is None:
                attempts=mo_attempts
        result.update(base_model_reference=chosen_model_ref,satellite_manifest=manifest,satellite_selection=satellite_selection)
        if sat_freshly_captured:
            result['satellite_freshly_captured']=True
        if native_shape is not None:
            result['native_shape_evidence']=native_shape
        if yday_err_gate is not None:
            result['yday_err_gate']=yday_err_gate
        if candidate is not None:
            result.update(state='READY_CANDIDATE',prefix=candidate,prefix_request=args,attempts=attempts)
        else:
            detail_reasons=['MOS_SOURCE_NO_COMPLETE_PREFIX_WITHIN_3H']
            first_attempt_reason=next(
                (str(a['reasons'][0]) for a in attempts if isinstance(a,dict) and a.get('reasons')),
                None,
            )
            if first_attempt_reason and first_attempt_reason not in detail_reasons:
                detail_reasons.append(first_attempt_reason[:128])
            result.update(reasons=detail_reasons,attempts=attempts)
        result['computed_at_utc']=now_utc();_clone(result)
        body=sealed(result)
        if len(json.dumps(body,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode())>MAX_METADATA:
            raise ContractError('MOS_SOURCE_RESULT_BYTE_CAP')
        return body
    except ContractError as exc:reason=str(exc)
    except subprocess.TimeoutExpired:reason='MOS_SOURCE_AWC_EXPORT_TIMEOUT'
    except (OSError,sqlite3.Error,ValueError,KeyError,TypeError,AttributeError,OverflowError) as exc:
        reason='MOS_SOURCE_CAPTURE_FAILED:'+type(exc).__name__
    # Do not echo a rejected source body; malformed or oversized input must
    # still produce a small, bounded failure receipt.
    return sealed({'schema':SCHEMA,'state':'WAITING_EVIDENCE','collection_class':COLLECTION_CLASS,
        'serving_eligible':False,'formal_oos_eligible':False,'writes_ssot':False,
        'reasons':[reason[:256]],'computed_at_utc':now_utc()})


def _worker_main():
    try:
        _limit_process_files()
        body=sys.stdin.buffer.read(MAX_METADATA+1)
        if len(body)>MAX_METADATA:raise ContractError('MOS_SOURCE_AWC_REQUEST_BYTE_CAP')
        response=_awc_child(_clone(json.loads(body)))
        raw=json.dumps(_clone(response),sort_keys=True,separators=(',',':'),allow_nan=False).encode()
        if len(raw)>MAX_METADATA:raise ContractError('MOS_SOURCE_AWC_OUTPUT_BYTE_CAP')
        sys.stdout.buffer.write(raw+b'\n');return 0
    except Exception as exc:
        reason=str(exc)[:256] if isinstance(exc,ContractError) else type(exc).__name__
        print(json.dumps({'state':'WAITING_EVIDENCE','reason':reason}));return 1


if __name__=='__main__':
    if sys.argv[1:]!=['--awc-worker']:raise SystemExit(2)
    raise SystemExit(_worker_main())
