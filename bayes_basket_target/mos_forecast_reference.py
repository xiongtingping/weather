"""Raw-bound independent best-match D1 reference; explicit requested quantities.

Temperature is an instant in Celsius. SWR is a preceding-hour mean. Consumers
select the fields they require; a missing quantity is never inferred from SWR.
The legacy 24h local axis is accepted only when it has one exact UTC mapping.
"""
from datetime import date, datetime, time, timedelta, timezone
import hashlib
from zoneinfo import ZoneInfo
from .contracts import ContractError
from .physical_increment_evidence import number
from .physical_source_receipts import validate_record
from .mos_model_snapshots import parse_model, _read_source

FORECAST_FIELDS = {'temp_c': ('temperature_2m_previous_day1', '°C'),
                   'dew_c': ('dew_point_2m_previous_day1', '°C'),
                   'rh_pct': ('relative_humidity_2m_previous_day1', '%'),
                   'wind_mps': ('wind_speed_10m_previous_day1', 'm/s'),
                   'sw': ('shortwave_radiation_previous_day1', 'W/m²')}
OPTIONAL_FORECAST_FIELDS = {'cloud_pct': ('cloud_cover_previous_day1', '%')}
ALL_FORECAST_FIELDS = {**FORECAST_FIELDS, **OPTIONAL_FORECAST_FIELDS}


def _stamp(t): return t.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def hourly_axis(event_date, zone_name):
    try:
        day = date.fromisoformat(event_date); zone = ZoneInfo(zone_name)
    except (ValueError, TypeError, KeyError) as exc: raise ContractError('MOS_LOCAL_DAY_INVALID') from exc
    start = datetime.combine(day, time(), zone)
    end = datetime.combine(day + timedelta(days=1), time(), zone)
    if (end.astimezone(timezone.utc) - start.astimezone(timezone.utc) != timedelta(hours=24)
            or start.utcoffset() != end.utcoffset()
            or start.utcoffset().total_seconds() % 1800):
        raise ContractError('MOS_LEGACY_24H_AXIS_AMBIGUOUS')
    return [datetime.combine(day, time(h), zone).astimezone(timezone.utc) for h in range(24)]



def read_forecast(store, key, station, event_date, zone, axis, cutoff, *, required_fields=None, optional_fields=()):
    if axis != hourly_axis(event_date,zone): raise ContractError('MOS_FORECAST_REQUEST_AXIS_MISMATCH')
    fields = tuple(FORECAST_FIELDS) if required_fields is None else tuple(required_fields)
    opt_fields = tuple(k for k in optional_fields if k not in fields)
    if not fields or len(set(fields)) != len(fields) or set(fields) - set(ALL_FORECAST_FIELDS):
        raise ContractError('MOS_FORECAST_FIELDS_INVALID')
    if len(set(opt_fields)) != len(opt_fields) or set(opt_fields) - set(ALL_FORECAST_FIELDS):
        raise ContractError('MOS_FORECAST_FIELDS_INVALID')
    record = store.load(key); validate_record(record, as_of_utc=_stamp(cutoff))
    f = record['fact']['facts']; q = f['quantity']
    if (f['source_id'] != 'OPEN_METEO_PREVIOUS_RUNS_BEST_MATCH_D1'
            or f['source_role'] != 'mos_hourly_forecast_reference' or f['lineage_class'] != 'aggregator_republisher'
            or station not in f['stations'] or q.get('forecast_vintage') != 'previous_day1'
            or q.get('target_local_date') != event_date or q.get('settlement_timezone') != zone):
        raise ContractError('MOS_HOURLY_REFERENCE_VERSION_NOT_BOUND')
    raw_path = store.root / 'objects' / (f['source_object_sha256'] + '.blob')
    # Model parser's duplicate-key/nonfinite and bounded JSON checks also apply to this small raw response.
    raw, _ = _read_source(raw_path)
    if len(raw) != f['source_object_bytes'] or hashlib.sha256(raw).hexdigest() != f['source_object_sha256']:
        raise ContractError('MOS_FORECAST_RAW_HASH_INVALID')
    payload = parse_model(raw)
    if payload.get('timezone') not in {'UTC', 'GMT'} or type(payload.get('utc_offset_seconds')) is not int or payload['utc_offset_seconds'] != 0:
        raise ContractError('MOS_FORECAST_UTC_AXIS_UNPROVEN')
    hourly = payload.get('hourly') or {}; units = payload.get('hourly_units') or {}; times = hourly.get('time')
    if not isinstance(times, list) or not 24 <= len(times) <= 96: raise ContractError('MOS_FORECAST_AXIS_INVALID')
    stamped = []
    for t in times:
        if not isinstance(t, str): raise ContractError('MOS_FORECAST_TIME_INVALID')
        try: at = datetime.fromisoformat(t)
        except ValueError as exc: raise ContractError('MOS_FORECAST_TIME_INVALID') from exc
        if at.tzinfo is None: at = at.replace(tzinfo=timezone.utc)
        at = at.astimezone(timezone.utc)
        if at.minute or at.second or at.microsecond: raise ContractError('MOS_FORECAST_TIME_OFF_GRID')
        stamped.append(at)
    if len(set(stamped)) != len(stamped) or any(b-a != timedelta(hours=1) for a,b in zip(stamped, stamped[1:])):
        raise ContractError('MOS_FORECAST_TIME_GAP_OR_DUPLICATE')
    index = {v:i for i,v in enumerate(stamped)}; rows = []
    half = timedelta(minutes=30)
    for at in axis:
        if at.minute == 0 and at.second == 0 and at.microsecond == 0:
            if at not in index: raise ContractError('MOS_FORECAST_LOCAL_DAY_INCOMPLETE')
            pair = (index[at], None)
        elif at.minute == 30 and at.second == 0 and at.microsecond == 0:
            lo, hi = at - half, at + half
            if lo not in index or hi not in index: raise ContractError('MOS_FORECAST_LOCAL_DAY_INCOMPLETE')
            pair = (index[lo], index[hi])
        else:
            raise ContractError('MOS_FORECAST_LOCAL_DAY_INCOMPLETE')
        row = {}
        for k in fields:
            source, unit = ALL_FORECAST_FIELDS[k]
            arr = hourly.get(source)
            if units.get(source) != unit or not isinstance(arr,list) or len(arr) != len(times):
                raise ContractError('MOS_FORECAST_FIELD_UNITS_OR_AXIS_INVALID')
            i0, i1 = pair
            if i1 is None:
                v = arr[i0]
                row[k] = None if v is None else number(v)
            else:
                v0, v1 = arr[i0], arr[i1]
                row[k] = None if (v0 is None or v1 is None) else 0.5 * (number(v0) + number(v1))
        for k in opt_fields:
            source, unit = ALL_FORECAST_FIELDS[k]
            arr = hourly.get(source)
            if units.get(source) != unit or not isinstance(arr, list) or len(arr) != len(times):
                row[k] = None
                continue
            i0, i1 = pair
            if i1 is None:
                v = arr[i0]
                row[k] = None if v is None else number(v)
            else:
                v0, v1 = arr[i0], arr[i1]
                row[k] = None if (v0 is None or v1 is None) else 0.5 * (number(v0) + number(v1))
        if row.get('rh_pct') is not None and not 0 <= row['rh_pct'] <= 100 or row.get('wind_mps') is not None and row['wind_mps'] < 0:
            raise ContractError('MOS_FORECAST_VALUE_INVALID')
        if row.get('cloud_pct') is not None and not 0 <= row['cloud_pct'] <= 100:
            raise ContractError('MOS_FORECAST_VALUE_INVALID')
        if row.get('sw') is not None and not 0 <= row['sw'] <= 2000: raise ContractError('MOS_FORECAST_VALUE_INVALID')
        rows.append(row)
    return rows, record

