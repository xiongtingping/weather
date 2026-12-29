"""One station's two live days, read for the board on demand.

User, 2026-10-05: 「前端增加zuuu单站点每日的概率分布（含模型run及权重、概率的分布
（温度竖）、概率的均值桶、众数桶，对比市场的均值桶、众数桶，以及p0、p1两阶段（P0-M 已退役，宪章 283）
的概率变化）以及温度桶概率变化的趋势。只显示第二日和今日。包括taf、metar、辐射偏
移、云雨等信息。这个区域增加刷新和渲染的频率，增加自动刷新和一键点击刷新」，并
「以及均值、方差、离散度等」.

A reader: everything here is what production already stored -- the committed
envelopes and their lineage receipts (model runs, weights, the radiation
shift, the TAF and METAR receipts), the official CLOB WS snapshots, the
archive's reports, the TAF captures and the hourly precipitation versions.
Nothing is fitted, compiled or re-judged.  The one production function
called is ``market_reference_v1`` -- the market vector rule itself, applied
to the stored books, so the market's mode here is the one charter 249 trades.

Served by ``scripts/live_control_server.py`` at ``GET /api/station-day``:
one station, two event days, a couple of seconds of short read-only reads,
so the board can poll it every minute instead of waiting for the page render.
"""

from __future__ import annotations

import json
import hashlib
import math
import os
import queue
import re
import sqlite3
import statistics
import sys
import threading
import time
from contextvars import ContextVar
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "bayes_basket_target_ssot.db"
ARCHIVE_DB = ROOT / "data" / "archive.db"
TAF_INBOX_PATH = ROOT / "data" / "bayes_basket_target_taf_revision_inbox.json"
# The fleet's one list of cities, and their display names (user 2026-10-10
# 「增加所有站，按照区域分区，比如欧洲、美国、亚洲等」).
CITY_CONTRACT_PATH = ROOT / "config" / "trading" / "awc_truth_ingress_v1.json"
CITY_NAMES_PATH = ROOT / "config" / "ui" / "station_city_names_v1.json"
REGIONS = ("中国", "亚洲", "欧洲", "美国", "美洲", "非洲·大洋洲")
#: The member packets production compiled each P0 from, one file per packet,
#: named by the first 16 hex of the snapshot sha the envelope's lineage keeps.
FORWARD_PACKET_ARCHIVE = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "forward_packet_archive"
SCHEMA = "station_day_board_v1"
#: Charter 267's listing-time forecast F, as the resident last wrote it every
#: ten minutes (user 2026-10-13 「增加目前已接入的"确定性预报模型"的数据」, on
#: the P0 card) -- read, never computed here.
LISTING_F_PATH = ROOT / "data" / "runtime" / "listing_forecast_f_v1.json"
_LISTING_F_CACHE: dict[str, Any] = {}
#: Charter 283: P0-M retired -- the board shows P0 and P1; P0-M rows already
#: committed are not drawn.
STAGES = ("P0", "P1")
#: One market point per this many minutes on the trend chart (plus the newest).
MARKET_TREND_STEP_MIN = 15
#: The newest P1 steps kept on the trend (a replayed day has hundreds).
P1_TREND_MAX = 160
#: Taker fee rate the calculator offers by default (Polymarket weather markets
#: charge 0% taker fee, feeRateBps = 0).
DEFAULT_TAKER_FEE_RATE = 0.0


def _utc(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _json(value: Any, default: Any) -> Any:
    if value in (None, "", "NONE"):
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _open_target_read_only(db: Path, *, timeout: float = 10.0) -> sqlite3.Connection:
    """Open target reads with the fail-closed official WS sidecar attached."""

    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=timeout)
    try:
        from .market_ws_store import attach_market_ws_store  # noqa: PLC0415
        from .regional_point_store import attach_regional_point_store  # noqa: PLC0415
        from .resource_bounds import install_wal_yield  # noqa: PLC0415

        attach_market_ws_store(conn, read_only=True)
        attach_regional_point_store(conn, read_only=True)
        conn.execute("PRAGMA query_only=ON")
        install_wal_yield(conn, db)
        return conn
    except Exception:
        conn.close()
        raise


def _float(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


# ---------------------------------------------------------------------------
# The ladder and the shape of a vector on it.


def ladder_axis(ordinals: Mapping[str, Any], intervals: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Each rung with its °C bounds and representative temperature, lowest first.

    Representative temperatures strictly match production Stage-A's canonical
    ``mos_increment_likelihood.finite_geometry`` (used by ``mos_native_shape.p0_curve_anchor_c``
    and ``p0_discrete_mean_c``): every finite rung sits at its midpoint, and open
    tails span one median finite bucket width (midpoint half a rung past the bound,
    e.g. ``15°C or higher`` ``[14.5, None]`` -> ``15.0°C``), so the board's ``分布均值``
    and P0's Stage-A handoff anchor ``p0_mu_c`` are bit-identical on every vector.
    Falls back to ``bucket_centers_from_intervals`` only for non-contiguous legacy axes.
    """

    from .center_width_calibration import bucket_centers_from_intervals  # noqa: PLC0415
    from .center_width_store import EDGE_WIDTH_C  # noqa: PLC0415
    from .contracts import ContractError  # noqa: PLC0415
    from .mos_increment_likelihood import finite_geometry  # noqa: PLC0415

    order = sorted(ordinals, key=lambda b: int(ordinals[b]))
    bounds = {}
    for b in order:
        lo, hi = (list(intervals.get(b) or [None, None]) + [None, None])[:2]
        bounds[b] = (_float(lo), _float(hi))
    centres: list[float | None]
    try:
        geom = finite_geometry(order, {b: [bounds[b][0], bounds[b][1]] for b in order})
        centres = [0.5 * (float(lo) + float(hi)) for lo, hi in zip(geom["slo"], geom["shi"])]
    except (ContractError, TypeError, ValueError):
        try:
            centres = bucket_centers_from_intervals(
                {b: list(v) for b, v in bounds.items()}, ordered_keys=order, edge_width_c=EDGE_WIDTH_C)
        except (TypeError, ValueError):
            centres = [None] * len(order)
    return [{"bucket": str(b), "ordinal": int(ordinals[b]), "lo_c": bounds[b][0], "hi_c": bounds[b][1],
             "centre_c": None if c is None else round(float(c), 4)} for b, c in zip(order, centres)]


def bucket_of(axis: Sequence[Mapping[str, Any]], celsius: float | None) -> str | None:
    if celsius is None:
        return None
    for row in axis:
        lo, hi = row["lo_c"], row["hi_c"]
        if (lo is None or celsius >= lo) and (hi is None or celsius < hi):
            return row["bucket"]
    return None


def skew_floor(mode: str | None, axis: Sequence[Mapping[str, Any]], running_high_c: float | None) -> bool:
    """A 「下界日」 (user 2026-10-16 「把众数压在已测下界上的站日单列为「下界日」，标签写
    「下界·待涨」，不计入左偏/右偏判对率」): the vector's mode is the rung holding the
    running observed high, so no rung below the mode can still settle and any
    lean the skew reading names is right by construction.  The one rule the
    board's card, the fleet tally and the settled skew reading all call."""

    if not mode or running_high_c is None:
        return False
    return bucket_of(axis, float(running_high_c)) == str(mode)


def _lineage_running_high(lineage: Mapping[str, Any], stage: str) -> float | None:
    """The running observed high a P1 envelope was decided on, from
    its own lineage; None for P0 (no observation stage)."""

    key = {"P1": "reported_high_c"}.get(stage)
    return _float(lineage.get(key)) if key else None


def vector_stats(vector: Mapping[str, float], axis: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Mean, variance, spread and the two summary rungs of a ladder vector.

    ``mode`` is the largest rung, the lower on a tie (the rule charter 249's
    market mode uses); ``mean_bucket`` is production's centre bucket
    (``mean_center_bucket_v1``, charter 75): the rung nearest the
    probability-weighted mean ordinal, ties to the heavier rung.
    ``entropy_bits`` and the 80 % central interval are the dispersion beside
    the standard deviation: the first counts rungs in play regardless of
    their order, the second is the span a reader would quote.
    """

    rows = [(r, float(vector.get(r["bucket"], 0.0) or 0.0)) for r in axis]
    mass = sum(p for _r, p in rows)
    if not (mass > 0.0):
        return None
    rows = [(r, p / mass) for r, p in rows]
    known = [(r["centre_c"], p) for r, p in rows if r["centre_c"] is not None]
    mean = sum(c * p for c, p in known) / (sum(p for _c, p in known) or 1.0)
    var = sum(p * (c - mean) ** 2 for c, p in known) / (sum(p for _c, p in known) or 1.0)
    # Continuous median (piecewise-uniform inverse CDF at 0.5) using open-tail upper-median width.
    widths = sorted(
        float(r["hi_c"]) - float(r["lo_c"])
        for r, _p in rows
        if r.get("lo_c") is not None and r.get("hi_c") is not None and float(r["hi_c"]) > float(r["lo_c"])
    )
    tail_w = widths[len(widths) // 2] if widths else 1.0
    median_c = mean
    cdf = 0.0
    for r, p in rows:
        lo_raw, hi_raw = r.get("lo_c"), r.get("hi_c")
        if lo_raw is None and hi_raw is not None:
            lo_v, hi_v = float(hi_raw) - tail_w, float(hi_raw)
        elif hi_raw is None and lo_raw is not None:
            lo_v, hi_v = float(lo_raw), float(lo_raw) + tail_w
        elif lo_raw is not None and hi_raw is not None:
            lo_v, hi_v = float(lo_raw), float(hi_raw)
        elif r.get("centre_c") is not None:
            lo_v, hi_v = float(r["centre_c"]) - 0.5 * tail_w, float(r["centre_c"]) + 0.5 * tail_w
        else:
            continue
        if cdf + p >= 0.5:
            frac = min(max((0.5 - cdf) / max(p, 1e-12), 0.0), 1.0)
            median_c = lo_v + frac * (hi_v - lo_v)
            break
        cdf += p
    mode_index = max(range(len(rows)), key=lambda i: (rows[i][1], -i))
    entropy = -sum(p * math.log2(p) for _r, p in rows if p > 0.0)
    cum = 0.0
    lo80 = hi80 = None
    for r, p in rows:
        cum += p
        if lo80 is None and cum >= 0.10:
            lo80 = r["bucket"]
        if hi80 is None and cum >= 0.90:
            hi80 = r["bucket"]
    mode_ord = rows[mode_index][0]["ordinal"]
    near_mode = sum(p for r, p in rows if abs(r["ordinal"] - mode_ord) <= 1)
    third = sum(p * (c - mean) ** 3 for c, p in known)
    sd = math.sqrt(var)
    from .basket_kernel.support import mean_center_bucket_v1, mean_mode_skew_reading_v1  # noqa: PLC0415

    # The skew is production's own reading (charters 55/75/131), by
    # probability rather than by rung identity (user 2026-10-11 「不要按照均值
    # 桶和众数桶为一个桶统计，而是按照概率来区分」): the probability-weighted
    # mean position minus the modal rung, read as a lean only past 0.35 sigma.
    skew = mean_mode_skew_reading_v1({r["bucket"]: p for r, p in rows},
                                     {r["bucket"]: r["ordinal"] for r, _p in rows})
    return {
        "mean_c": round(mean, 3), "median_c": round(median_c, 3), "var_c2": round(var, 4), "sd_c": round(sd, 3),
        "skew": None if sd <= 1e-9 else round(third / sd ** 3, 3),
        "mode": rows[mode_index][0]["bucket"], "mode_p": round(rows[mode_index][1], 4),
        # Production's centre bucket (user 2026-10-11 「均值桶也按照生产口径来计
        # 算」), not the rung the °C mean falls in: they part on 0.7 % of
        # vectors (a mean on a rung edge, an open edge's centre on F ladders).
        "mean_bucket": mean_center_bucket_v1({r["bucket"]: p for r, p in rows},
                                             {r["bucket"]: r["ordinal"] for r, _p in rows}),
        "skew_sign": int(skew["sign"]) if skew["readable"] else None,
        "skew_gap_buckets": skew["gap_buckets"],
        "skew_threshold_buckets": skew["threshold_buckets"],
        "entropy_bits": round(entropy, 3),
        "effective_rungs": round(2.0 ** entropy, 2),
        "interval80": [lo80, hi80],
        "mass_mode_pm1": round(near_mode, 4),
    }


def _norm(vector: Mapping[str, Any]) -> dict[str, float]:
    clean = {str(k): float(v) for k, v in vector.items() if _float(v) is not None}
    total = sum(clean.values())
    return {k: v / total for k, v in clean.items()} if total > 0 else clean


# ---------------------------------------------------------------------------
# Reads.


def station_timezone(conn: sqlite3.Connection, station: str) -> str | None:
    row = conn.execute(
        "SELECT settlement_timezone FROM calibration_station_market_timezone_binding"
        " WHERE station_id=? LIMIT 1", (station,),
    ).fetchone()
    return str(row[0]) if row and row[0] else None


def _region(station: str, tz_name: str) -> str:
    """The picker's group, from the settlement timezone: China apart from the
    rest of Asia, the US (ICAO K) apart from the rest of the Americas."""

    if tz_name == "Asia/Shanghai":
        return "中国"
    if tz_name.startswith("America/"):
        return "美国" if station.startswith("K") else "美洲"
    return {"Asia": "亚洲", "Europe": "欧洲"}.get(tz_name.split("/")[0], "非洲·大洋洲")


_FLEET_CACHE: dict[tuple[Any, ...], tuple[float, list[dict[str, Any]]]] = {}
_FLEET_TTL_SECONDS = 600.0


def fleet(conn: sqlite3.Connection, now: datetime | None = None) -> list[dict[str, Any]]:
    """Every station the settlement-source contract lists, grouped for the
    picker and ordered east to west inside a group; [] when unreadable."""

    now = now or datetime.now(timezone.utc)
    try:
        c_st = CITY_CONTRACT_PATH.stat()
        c_sig = (c_st.st_ino, c_st.st_mtime_ns, c_st.st_size)
    except OSError:
        return []
    ck = (_db_identity(conn), c_sig, int(now.timestamp() // 3600))
    hit = _FLEET_CACHE.get(ck)
    if hit is not None and time.monotonic() - hit[0] < _FLEET_TTL_SECONDS:
        return [dict(r) for r in hit[1]]
    try:
        cities = (json.loads(CITY_CONTRACT_PATH.read_text(encoding="utf-8"))
                  .get("settlement_source_contract") or {}).get("cities") or {}
    except (OSError, ValueError):
        return []
    try:
        names = json.loads(CITY_NAMES_PATH.read_text(encoding="utf-8")).get("names") or {}
    except (OSError, ValueError):
        names = {}
    out = []
    for slug, entry in cities.items():
        station = str((entry or {}).get("station_id") or "") if isinstance(entry, Mapping) else ""
        tz_name = station_timezone(conn, station) if station else None
        if not tz_name:
            continue
        coords = _station_lat_lon(conn, station)
        row: dict[str, Any] = {
            "station_id": station,
            "city_slug": slug,
            "name": names.get(slug) or slug.replace("-", " ").title(),
            "region": _region(station, tz_name),
            "timezone": tz_name,
            "utc_offset_h": now.astimezone(ZoneInfo(tz_name)).utcoffset().total_seconds() / 3600,
        }
        if coords is not None:
            row["lat"] = round(float(coords[0]), 4)
            row["lon"] = round(float(coords[1]), 4)
        out.append(row)
    result = sorted(out, key=lambda r: (REGIONS.index(r["region"]), -r["utc_offset_h"], r["station_id"]))
    _FLEET_CACHE[ck] = (time.monotonic(), [dict(r) for r in result])
    if len(_FLEET_CACHE) > 8:
        _FLEET_CACHE.pop(next(iter(_FLEET_CACHE)))
    return result


from .contracts import P0_MOS_POSTERIOR_VERSION


def _is_mos_bayes_p1_version(version: Any) -> bool:
    return str(version or "").startswith(("p0_mos_bayes_", "p0_seb_bayes_"))


def _envelope_head(conn, station: str, day: str, stage: str) -> dict[str, Any] | None:
    if stage == "P1":
        # Current production P1 is p0_seb_bayes_* only; legacy p0_mos_bayes_*
        # and p1_joint_likelihood_* rows are demoted to read-only observation sidecars.
        row = conn.execute(
            "SELECT checkpoint_id, decision_at_utc, fresh_until_utc, probabilities_json,"
            " bucket_ordinals_json, lineage_json, posterior_version"
            " FROM basket_probability_envelope WHERE station_id=? AND event_date=?"
            " AND +stage='P1' AND state='COMMITTED' AND posterior_version LIKE 'p0_seb_bayes_%'"
            " ORDER BY decision_at_utc DESC LIMIT 1",
            (station, day),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT checkpoint_id, decision_at_utc, fresh_until_utc, probabilities_json,"
            " bucket_ordinals_json, lineage_json, posterior_version"
            " FROM basket_probability_envelope WHERE station_id=? AND event_date=?"
            " AND +stage=? AND state='COMMITTED' ORDER BY decision_at_utc DESC LIMIT 1",
            (station, day, stage),
        ).fetchone()
    if row is None:
        return None
    raw_lineage = _json(row[5], {})
    if stage == "P1" and _is_mos_bayes_p1_version(row[6]) and isinstance(raw_lineage, dict):
        try:
            from .materialization import rehydrate_lineage_documents  # noqa: PLC0415

            raw_lineage = rehydrate_lineage_documents(conn, raw_lineage)
        except Exception:  # noqa: BLE001
            pass
    return {
        "checkpoint_id": row[0], "decided_at_utc": row[1], "fresh_until_utc": row[2],
        "vector": _norm(_json(row[3], {})), "ordinals": _json(row[4], {}),
        "lineage": raw_lineage, "version": row[6],
    }


def _legacy_mos_p1_head(conn, station: str, day: str) -> dict[str, Any] | None:
    """Demoted P1 (P0+MOS, p0_mos_bayes_*) retained as read-only observation sidecar."""

    row = conn.execute(
        "SELECT checkpoint_id, decision_at_utc, fresh_until_utc, probabilities_json,"
        " bucket_ordinals_json, lineage_json, posterior_version"
        " FROM basket_probability_envelope WHERE station_id=? AND event_date=?"
        " AND +stage='P1' AND state='COMMITTED' AND posterior_version LIKE 'p0_mos_bayes_%'"
        " ORDER BY decision_at_utc DESC LIMIT 1",
        (station, day),
    ).fetchone()
    if row is None:
        return None
    raw_lineage = _json(row[5], {})
    if isinstance(raw_lineage, dict):
        try:
            from .materialization import rehydrate_lineage_documents  # noqa: PLC0415

            raw_lineage = rehydrate_lineage_documents(conn, raw_lineage)
        except Exception:  # noqa: BLE001
            pass
    return {
        "checkpoint_id": row[0], "decided_at_utc": row[1], "fresh_until_utc": row[2],
        "vector": _norm(_json(row[3], {})), "ordinals": _json(row[4], {}),
        "lineage": raw_lineage, "version": row[6],
    }


def _legacy_p1_head(conn, station: str, day: str) -> dict[str, Any] | None:
    """Charter 285: retired P1 retained as read-only observation/hard-fact sidecar."""

    row = conn.execute(
        "SELECT checkpoint_id, decision_at_utc, fresh_until_utc, probabilities_json,"
        " bucket_ordinals_json, lineage_json, posterior_version"
        " FROM basket_probability_envelope WHERE station_id=? AND event_date=?"
        " AND +stage='P1' AND state='COMMITTED' AND posterior_version NOT LIKE 'p0_mos_bayes_%' AND posterior_version NOT LIKE 'p0_seb_bayes_%'"
        " ORDER BY decision_at_utc DESC LIMIT 1",
        (station, day),
    ).fetchone()
    if row is None:
        return None
    return {
        "checkpoint_id": row[0], "decided_at_utc": row[1], "fresh_until_utc": row[2],
        "vector": _norm(_json(row[3], {})), "ordinals": _json(row[4], {}),
        "lineage": _json(row[5], {}), "version": row[6],
    }


def _models(lineage: Mapping[str, Any], axis) -> list[dict[str, Any]]:
    weights = _json(lineage.get("system_weights_json"), {})
    families = _json(lineage.get("system_family_ids_json"), {})
    cycles = _json(lineage.get("run_cycle_by_system_json"), {})
    inits = _json(lineage.get("run_init_utc_by_system_json"), {})
    leads = _json(lineage.get("hour_lead_bucket_by_system_json"), {})
    arrivals = _json(lineage.get("archive_query_at_utc_by_system_json"), {})
    centres = _json(lineage.get("native_calibrated_system_centers_c_json"), {})
    vectors = _json(lineage.get("native_system_probabilities_json"), {})
    observed = _json(lineage.get("observed_ensemble_system_ids_json"), [])
    systems = sorted(set(weights) | set(observed) | set(vectors),
                     key=lambda s: -(float(weights.get(s) or 0.0)))
    out = []
    for system in systems:
        vec = _norm(vectors.get(system) or {})
        out.append({
            "system_id": system, "family": families.get(system),
            "weight": _float(weights.get(system)),
            "run_cycle": cycles.get(system), "run_init_utc": inits.get(system),
            "lead_bucket": leads.get(system), "arrived_at_utc": arrivals.get(system),
            "calibrated_centre_c": _float(centres.get(system)),
            "seated": system in weights,
            "vector": {k: round(v, 5) for k, v in vec.items()},
            "stats": vector_stats(vec, axis) if vec else None,
        })
    return out


def _previous_p0(conn, station: str, day: str, before_utc: str) -> dict[str, Any] | None:
    """The P0 decided just before ``before_utc`` for the same day."""

    row = conn.execute(
        "SELECT decision_at_utc, lineage_json FROM basket_probability_envelope"
        " WHERE station_id=? AND event_date=? AND +stage='P0' AND state='COMMITTED'"
        " AND decision_at_utc<? ORDER BY decision_at_utc DESC LIMIT 1",
        (station, day, before_utc),
    ).fetchone()
    if row is None:
        return None
    return {"decided_at_utc": row[0], "lineage": _json(row[1], {})}


def _model_history(conn, station: str, day: str, axis, n: int = 5) -> list[dict[str, Any]]:
    """Each model's calibrated distribution over the day's last ``n`` P0
    decisions, newest first (user 2026-10-16「模型 run 与权重……保留模型校准后5次的
    变化」): per system the calibrated mean, mode bucket and its probability,
    and the weight it sat at; ``mode_move_pt`` is that bucket's probability
    change, in points, against the decision before (user 「概率的变化，比如↓−0.1点
    或者 ↑+0.1点」) -- one extra decision is read so the oldest has one too."""

    rows = conn.execute(
        "SELECT decision_at_utc, json_extract(lineage_json,'$.system_weights_json'),"
        " json_extract(lineage_json,'$.native_system_probabilities_json')"
        " FROM basket_probability_envelope WHERE station_id=? AND event_date=?"
        " AND +stage='P0' AND state='COMMITTED' ORDER BY decision_at_utc DESC LIMIT ?",
        (station, day, n + 1),
    ).fetchall()
    decoded = [(str(at), _json(w, {}), {k: _norm(v or {}) for k, v in _json(v, {}).items()})
               for at, w, v in rows]
    out = []
    for i, (at, weights, vectors) in enumerate(decoded[:n]):
        before = decoded[i + 1][2] if i + 1 < len(decoded) else {}
        systems = {}
        for system, vec in vectors.items():
            stats = vector_stats(vec, axis) if vec else None
            if stats is None:
                continue
            prior = before.get(system)
            systems[system] = {
                "mean_c": stats["mean_c"], "mode": stats["mode"], "mode_p": stats["mode_p"],
                "weight": _float(weights.get(system)),
                "mode_move_pt": None if not prior else round(100 * (stats["mode_p"] - prior.get(stats["mode"], 0.0)), 2),
            }
        out.append({"at_utc": at, "systems": systems})
    return out


_SEATABLE_CYCLES_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, list[str]]]] = {}
_SEATABLE_LEAD_CACHE: dict[tuple[Any, ...], tuple[float, list[dict[str, Any]]]] = {}
_SEATABLE_CYCLES_TTL_SECONDS = 600.0


def _seatable_cycles(conn, station: str, lineage: Mapping[str, Any], at_utc: str) -> dict[str, list[str]]:
    """The cycles each system can sit at in this station's P0 right now: those
    of the valid cross-ensemble seats (``calibration_native_ensemble_activation``)
    for its season and the lead bucket each system is read at.  A run published
    at a cycle no seat carries is never seated (ICON-EPS 18Z has seats at
    h12_24/h24_48 only, so a day inside 12 h waits for 00Z -- user 2026-11-02
    「晚了4.4 h」 on a run that was never going to come)."""

    season = lineage.get("season_bin")
    leads = _json(lineage.get("hour_lead_bucket_by_system_json"), {}) or {}
    db_id = _db_identity(conn)
    day_key = str(at_utc)[:10]
    ck = (db_id, station, season, tuple(sorted((str(k), str(v)) for k, v in leads.items() if v)), day_key)
    now_m = time.monotonic()
    hit = _SEATABLE_CYCLES_CACHE.get(ck)
    if hit is not None and now_m - hit[0] < _SEATABLE_CYCLES_TTL_SECONDS:
        return {k: list(v) for k, v in hit[1].items()}
    out: dict[str, set[str]] = {}
    for lead in sorted({str(v) for v in leads.values() if v}):
        lck = (db_id, station, season, lead, day_key)
        lhit = _SEATABLE_LEAD_CACHE.get(lck)
        if lhit is not None and now_m - lhit[0] < _SEATABLE_CYCLES_TTL_SECONDS:
            mixes = lhit[1]
        else:
            rows = conn.execute(
                "SELECT DISTINCT run_cycle_by_system_json FROM calibration_native_ensemble_activation"
                " WHERE artifact_kind='CROSS_NATIVE_ENSEMBLE' AND station_id=? AND season_bin=? AND lead_bucket=?"
                " AND valid_from_utc<=? AND valid_until_utc>?",
                (station, season, lead, at_utc, at_utc),
            ).fetchall()
            mixes = [(_json(mix, {}) or {}) for (mix,) in rows]
            _SEATABLE_LEAD_CACHE[lck] = (now_m, mixes)
            if len(_SEATABLE_LEAD_CACHE) > 1024:
                _SEATABLE_LEAD_CACHE.pop(next(iter(_SEATABLE_LEAD_CACHE)))
        for mix_obj in mixes:
            for system, cycle in mix_obj.items():
                if leads.get(system) == lead and cycle:
                    out.setdefault(str(system), set()).add(str(cycle))
    result = {k: sorted(v) for k, v in out.items()}
    _SEATABLE_CYCLES_CACHE[ck] = (now_m, result)
    if len(_SEATABLE_CYCLES_CACHE) > 512:
        _SEATABLE_CYCLES_CACHE.pop(next(iter(_SEATABLE_CYCLES_CACHE)))
    return {k: list(v) for k, v in result.items()}


def _model_runs(conn, station: str, day: str, keep: int = 5,
                seatable: Mapping[str, Sequence[str]] | None = None) -> dict[str, dict[str, Any]]:
    """Each system's runs over the day's P0 decisions (user 2026-11-02 「增加每次模型
    run的增量变化。增加模型下一次run的当地时间」): per run its calibrated centre at
    the last P0 that seated it, the change against the run before, and when P0
    first used it; the next run is due one run gap after the newest (the
    shortest gap seen -- a missed run doubles a gap, never halves one), plus
    the median delay from issue to first use -- this station's own rhythm,
    never a schedule.  Newest run first, at most ``keep``."""

    rows = conn.execute(
        "SELECT decision_at_utc, json_extract(lineage_json,'$.run_init_utc_by_system_json'),"
        " json_extract(lineage_json,'$.native_calibrated_system_centers_c_json')"
        " FROM basket_probability_envelope WHERE station_id=? AND event_date=?"
        " AND +stage='P0' AND state='COMMITTED' ORDER BY decision_at_utc",
        (station, day),
    ).fetchall()
    runs: dict[str, dict[str, dict[str, Any]]] = {}
    for at, inits, centres in rows:
        centres = _json(centres, {}) or {}
        for system, init in (_json(inits, {}) or {}).items():
            if not init:
                continue
            run = runs.setdefault(str(system), {}).setdefault(str(init), {"init_utc": str(init), "first_used_utc": str(at)})
            if centres.get(system) is not None:
                run["centre_c"] = _float(centres.get(system))
    out = {}
    for system, by_init in runs.items():
        seq = sorted(by_init.values(), key=lambda r: r["init_utc"])
        for before, run in zip(seq, seq[1:]):
            if run.get("centre_c") is not None and before.get("centre_c") is not None:
                run["change_c"] = round(run["centre_c"] - before["centre_c"], 3)
        times = [(_utc(r["init_utc"]), _utc(r["first_used_utc"])) for r in seq]
        gaps = [(b[0] - a[0]).total_seconds() / 3600 for a, b in zip(times, times[1:]) if a[0] and b[0]]
        lags = [(u - i).total_seconds() / 3600 for i, u in times if i and u and u >= i]
        # Runs P0 met already late (the day's first) say nothing of the delay.
        lags = lags[1:] if len(lags) > 1 else lags
        cycle = min((g for g in gaps if g > 0), default=None)
        lag = statistics.median(lags) if lags else None
        newest = times[-1][0]
        # With the seats known, the next run is the first six-hourly cycle after
        # the newest that a seat carries; without them, one shortest gap on.
        hours = {int(c[:2]) for c in (seatable or {}).get(system, []) if c[:2].isdigit()}
        nxt = None
        if newest is not None and hours:
            nxt = next((newest + timedelta(hours=6 * k) for k in range(1, 9)
                        if (newest + timedelta(hours=6 * k)).hour in hours), None)
        elif newest is not None and cycle is not None:
            nxt = newest + timedelta(hours=cycle)
        due = None if nxt is None or lag is None else nxt + timedelta(hours=lag)
        out[system] = {
            "runs": [{k: v for k, v in r.items()} for r in reversed(seq[-keep:])],
            "cycle_hours": None if cycle is None else round(cycle, 2),
            "lag_hours": None if lag is None else round(lag, 2),
            "seatable_cycles": list((seatable or {}).get(system, [])),
            "next_init_utc": None if nxt is None else _iso(nxt),
            "next_due_utc": None if due is None else _iso(due),
        }
    return out


def _weight_cause(head: Mapping[str, Any], previous: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Why the served ensemble weights moved against the P0 before (user 2026-11-02
    「这里模型权重变化的原因是什么？」): the station mixture's daily refit
    (charter 199/242, ``fusion_blend``) and the seat's own weights, read off the
    two receipts."""

    if previous is None:
        return None
    now, before = _json(head.get("fusion_blend_json"), {}) or {}, _json(previous.get("fusion_blend_json"), {}) or {}
    days_now, days_before = now.get("days_by_system") or {}, before.get("days_by_system") or {}
    added = sorted({int(days_now[k]) - int(days_before[k]) for k in days_now if k in days_before
                    and days_now[k] is not None and days_before[k] is not None} - {0})
    return {
        "state": now.get("state"), "state_before": before.get("state"),
        "refit": now.get("params_id") != before.get("params_id"),
        "params_computed_at_utc": now.get("params_computed_at_utc"),
        "params_computed_before_utc": before.get("params_computed_at_utc"),
        "days_added": added,
        "seat_changed": (now.get("seat_weights") or {}) != (before.get("seat_weights") or {}),
    }


def _with_previous(models: list[dict[str, Any]], previous: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each model beside what the previous P0 had for it (user 2026-10-05
    「run的更新变化、权重的变化、校准中心、均值等变化在表里标注」); a model the
    previous P0 did not carry is marked new, one it carried and this one does
    not is listed as dropped."""

    before = {m["system_id"]: m for m in previous}
    out = []
    for m in models:
        p = before.get(m["system_id"])
        out.append({**m, "prev": None if p is None else {
            "run_init_utc": p["run_init_utc"], "run_cycle": p["run_cycle"],
            "weight": p["weight"], "calibrated_centre_c": p["calibrated_centre_c"],
            "seated": p["seated"],
            "mean_c": (p.get("stats") or {}).get("mean_c"),
            "sd_c": (p.get("stats") or {}).get("sd_c"),
            "mode": (p.get("stats") or {}).get("mode"),
        }})
    here = {m["system_id"] for m in models}
    for p in previous:
        if p["system_id"] not in here and p.get("seated"):
            out.append({**p, "dropped": True, "weight": 0.0, "seated": False,
                        "prev": {"weight": p["weight"], "run_init_utc": p["run_init_utc"]}})
    return out


_RAW_BY_SYSTEM_CACHE: dict[tuple[Any, ...], dict[str, dict[str, Any]]] = {}


def _raw_by_system(station: str, day: str, snapshot_sha: Any, axis) -> dict[str, dict[str, Any]]:
    """Each system's members before calibration (user 2026-10-05「增加显示模型
    校准前后的均值、众数桶和概率」): the very packet this P0 was compiled from,
    found by the snapshot sha its lineage keeps; the raw member highs, their
    mean and spread, and the share of members on each rung of the day's
    ladder.  A packet past retention is simply absent."""

    import gzip  # noqa: PLC0415

    sha = str(snapshot_sha or "")
    if len(sha) < 16:
        return {}
    axis_sig = tuple((str(r.get("bucket")), r.get("lower"), r.get("upper")) for r in (axis or ()))
    ck = (station, day, sha, axis_sig)
    cached = _RAW_BY_SYSTEM_CACHE.get(ck)
    if cached is not None:
        return cached
    path = FORWARD_PACKET_ARCHIVE / day / f"{station}-{sha[:16]}.json.gz"
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            packet = json.load(handle)
    except (OSError, ValueError):
        return {}
    packet = packet.get("packet", packet) if isinstance(packet, Mapping) else {}
    if str(packet.get("snapshot_content_sha256") or "") != sha:
        return {}
    out = {}
    for system in packet.get("systems") or []:
        values = [float(m["raw_tmax_c"]) for m in system.get("members") or []
                  if _float(m.get("raw_tmax_c")) is not None]
        if not values:
            continue
        counts: dict[str, float] = {}
        for value in values:
            bucket = bucket_of(axis, value)
            if bucket is not None:
                counts[bucket] = counts.get(bucket, 0.0) + 1.0
        n = len(values)
        mean = sum(values) / n
        vector = {b: c / n for b, c in counts.items()}
        stats = vector_stats(vector, axis) if vector else None
        out[str(system.get("ensemble_system_id"))] = {
            "members": n, "mean_c": round(mean, 3),
            "sd_c": round(math.sqrt(sum((v - mean) ** 2 for v in values) / n), 3),
            "min_c": round(min(values), 2), "max_c": round(max(values), 2),
            "mode": None if stats is None else stats["mode"],
            "mode_p": None if stats is None else stats["mode_p"],
            "vector": {k: round(v, 4) for k, v in vector.items()},
            "run_init_utc": system.get("run_init_utc"),
        }
    _RAW_BY_SYSTEM_CACHE[ck] = out
    if len(_RAW_BY_SYSTEM_CACHE) > 512:
        _RAW_BY_SYSTEM_CACHE.pop(next(iter(_RAW_BY_SYSTEM_CACHE)))
    return out


def _is_ngr_v3_plus(rule: str) -> bool:
    """Whether ``rule`` belongs to ``p0_ngr_v3`` or a newer NGR version (7 global + <=36h regional + L1/L2)."""

    match = re.fullmatch(r"p0_ngr_v(\d+)", str(rule).strip())
    return match is not None and int(match.group(1)) >= 3


def _ngr_det_details(
    station: str,
    receipt: Mapping[str, Any],
    *,
    day: str = "",
    decided_at_utc: str = "",
    s3b_bias_by_system: Mapping[str, float] | None = None,
    family_by_system: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve the active deterministic products and per-product L1+L2(+v17) offsets
    matching ``p0_ngr.serve`` so the station board and its trend curve stay on
    the exact same deterministic roster and debiasing as P0."""

    from . import listing_forecast_f_terrain as terrain  # noqa: PLC0415
    from . import p0_analog_shift as PAS  # noqa: PLC0415
    from . import p0_ngr as NGR  # noqa: PLC0415
    from .regional_point_lane import SYSTEM_IDS  # noqa: PLC0415

    receipt_det = receipt.get("deterministic") or {}
    rule = str(receipt.get("rule") or "")
    hours = _float(receipt.get("hours_to_settlement"))
    is_v3 = _is_ngr_v3_plus(rule)
    use_regional = bool(is_v3 and hours is not None and hours <= NGR.REGIONAL_MAX_HOURS)
    scope_products = (
        list(NGR.ALL_DET_PRODUCTS if use_regional else NGR.DET_PRODUCTS)
        if is_v3
        else list(receipt_det.keys())
    )
    fit = NGR.load_fit_artifact() or {}
    archived_ledger_obj: Mapping[str, Any] | None = None
    rec_fitted_at = str(receipt.get("fit_fitted_at_utc") or "").strip()
    cur_fitted_at = str(fit.get("fitted_at_utc") or "").strip()
    rec_v17_meta = receipt.get("v17_analog_shift") if isinstance(receipt.get("v17_analog_shift"), Mapping) else {}
    rec_led_ref = str((rec_v17_meta or {}).get("ledger_ref_day") or "").strip()
    if rec_fitted_at and rec_fitted_at != cur_fitted_at:
        # Load the exact immutable daily archived fit & ledger snapshot that compiled this historical receipt
        import gzip as _gzip  # noqa: PLC0415

        _arc_dir = Path("/Users/xiong/weather_hot/cache/p0_daily_fit_archive")
        _fit_day_key = rec_led_ref if len(rec_led_ref) == 10 else rec_fitted_at[:10]
        if len(_fit_day_key) == 10:
            _arc_fit_gz = _arc_dir / f"p0_fit_v17_{_fit_day_key}.json.gz"
            if _arc_fit_gz.is_file():
                try:
                    with _gzip.open(_arc_fit_gz, "rt", encoding="utf-8") as _fh_f:
                        _loaded_f = json.load(_fh_f)
                    if isinstance(_loaded_f, Mapping):
                        fit = dict(_loaded_f)
                except Exception:  # noqa: BLE001
                    pass
        if len(rec_led_ref) == 10:
            _arc_led_gz = _arc_dir / f"p0_ledger_v17_{rec_led_ref}.json.gz"
            if _arc_led_gz.is_file():
                try:
                    with _gzip.open(_arc_led_gz, "rt", encoding="utf-8") as _fh_l:
                        _loaded_l = json.load(_fh_l)
                    if isinstance(_loaded_l, Mapping):
                        archived_ledger_obj = _loaded_l
                except Exception:  # noqa: BLE001
                    archived_ledger_obj = None

    fleet_bias = fit.get("bias") or {}
    station_bias = fit.get("station_bias") or {}
    det_band_offset = fit.get("det_band_offset") or {}
    sflux_stations = {str(s).upper() for s in (fit.get("sflux_stations") or ())}
    ded_cfg = ((fit.get("station_dedicated") or {}).get(station)) if station else None
    rad_prior = _float(receipt.get("station_rad_prior"))
    if rad_prior is None and station:
        rad_prior = _float((fit.get("station_rad_prior") or {}).get(station))
    st_u = str(station).upper() if station else ""
    prefer_sflux = bool(st_u and st_u in sflux_stations and "GFS_SFLUX" in fleet_bias)
    use_sflux = bool(prefer_sflux and "GFS_SFLUX" in receipt_det)
    active_products = [p for p in scope_products if p in receipt_det or (p == "GFS" and use_sflux)]
    need_terrain = bool(
        is_v3
        and station
        and (
            station_bias
            or sflux_stations
            or any(p in NGR.LSM_VALVE_PRODUCTS for p in scope_products)
        )
    )
    t_table = NGR.load_terrain_table() if need_terrain else None
    band = NGR.lead_band(hours) if is_v3 else None

    station_mae = fit.get("station_mae") or {}
    fleet_mae = fit.get("fleet_mae") or {}
    inv_mae_power = float(fit.get("inv_mae_power") or 1.0)
    use_inv_mae = bool(station_mae or fleet_mae)
    has_any_age = any(
        isinstance((entry or {}).get("age_hours"), (int, float))
        and not isinstance((entry or {}).get("age_hours"), bool)
        for entry in receipt_det.values()
        if isinstance(entry, Mapping)
    )
    weight_mode = "inv_mae" if use_inv_mae else "median"

    v17_raw = receipt.get("v17_analog_shift") if isinstance(receipt.get("v17_analog_shift"), Mapping) else None
    is_v17 = bool(rule == NGR.RULE_VERSION_V17 or v17_raw is not None)
    v17_applied = bool(isinstance(v17_raw, Mapping) and v17_raw.get("applied"))
    v17_wb_explain: dict[str, Any] | None = None
    v17_coarse_map: dict[str, float] = {}
    b3a_det_map: dict[str, float] = {}
    b3a_ens_map: dict[str, float] = {}

    if is_v17 and isinstance(v17_raw, Mapping):
        raw_cs = v17_raw.get("coarse_shifts_c")
        if isinstance(raw_cs, Mapping):
            v17_coarse_map = {str(k): float(v) for k, v in raw_cs.items() if isinstance(v, (int, float)) and math.isfinite(float(v))}
        b3a_blk = v17_raw.get("b3a_band_shift") if isinstance(v17_raw.get("b3a_band_shift"), Mapping) else {}
        if isinstance(b3a_blk.get("det_shifts_c"), Mapping):
            b3a_det_map = {str(k): float(v) for k, v in b3a_blk["det_shifts_c"].items() if isinstance(v, (int, float)) and math.isfinite(float(v))}
        if isinstance(b3a_blk.get("ens_shifts_c"), Mapping):
            b3a_ens_map = {str(k): float(v) for k, v in b3a_blk["ens_shifts_c"].items() if isinstance(v, (int, float)) and math.isfinite(float(v))}

        if v17_applied and st_u and day and isinstance(v17_raw.get("target4_vec"), (list, tuple)):
            fit_v17_meta = fit.get("v17_analog_shift") if isinstance(fit.get("v17_analog_shift"), Mapping) else {}
            led_path = fit_v17_meta.get("analog_ledger_path") or fit.get("analog_ledger_path")
            ledger_obj = archived_ledger_obj if archived_ledger_obj is not None else NGR.load_v17_analog_ledger(led_path)
            if isinstance(ledger_obj, Mapping):
                dec_eff = str(decided_at_utc or f"{day}T00:00:00Z")
                if str(ledger_obj.get("ref_day") or "") > str(day):
                    # Causal slice guard when archived daily ledger snapshot is absent
                    causal_bcal = PAS.compute_causal_bcal_asof(
                        ledger=ledger_obj,
                        station_id=st_u,
                        target_day=str(day),
                        decision_at_utc=dec_eff,
                        fleet_bias_map=fleet_bias,
                    )
                    st_led_blk = dict(((ledger_obj.get("stations") or {}).get(st_u)) or {})
                    st_led_blk["b_cal_settled"] = causal_bcal
                    ledger_obj = {
                        **dict(ledger_obj),
                        "stations": {**dict(ledger_obj.get("stations") or {}), st_u: st_led_blk},
                    }
                air_obs = v17_raw.get("airmass_obs") if isinstance(v17_raw.get("airmass_obs"), Mapping) else None
                rec_moms = receipt.get("family_moments") if isinstance(receipt.get("family_moments"), Mapping) else {}
                focus_first = ["GFS_SFLUX" if use_sflux else "GFS", "IFS_HRES", "ECMWF", "AIFS"]
                v17_wb_explain = PAS.explain_station_analog_whitebox(
                    ledger=ledger_obj,
                    station_id=st_u,
                    target_day=str(day),
                    decision_at_utc=dec_eff,
                    target4_vec=v17_raw.get("target4_vec"),
                    airmass_obs=air_obs,
                    band=band,
                    ens_fams=tuple(str(k) for k in rec_moms.keys()),
                    det_prods=tuple(str(k) for k in receipt_det.keys()),
                    focus_models=focus_first,
                    known_anc_did_c=_float(v17_raw.get("anc_did_c")),
                    prev_fc_tmax_c=_float(v17_raw.get("prev_fc_tmax_c")),
                    dec_loc_fc_tmax_c=_float(v17_raw.get("dec_loc_fc_tmax_c")),
                    prev_fc_source=str(v17_raw.get("prev_fc_source") or "") or None,
                )
                if isinstance(v17_wb_explain, Mapping):
                    if not v17_coarse_map and isinstance(v17_wb_explain.get("coarse_shifts_c"), Mapping):
                        v17_coarse_map = {str(k): float(v) for k, v in v17_wb_explain["coarse_shifts_c"].items()}
                    wb_b3a = v17_wb_explain.get("b3a") if isinstance(v17_wb_explain.get("b3a"), Mapping) else {}
                    if not b3a_det_map and isinstance(wb_b3a.get("det_shifts"), Mapping):
                        b3a_det_map = {str(k): float(v) for k, v in wb_b3a["det_shifts"].items()}
                    if not b3a_ens_map and isinstance(wb_b3a.get("ens_shifts"), Mapping):
                        b3a_ens_map = {str(k): float(v) for k, v in wb_b3a["ens_shifts"].items()}

    det_offsets: dict[str, float] = {}
    det_l1: dict[str, float] = {}
    det_l2: dict[str, float] = {}
    det_v17_coarse: dict[str, float] = {}
    det_v17_b3a: dict[str, float] = {}
    det_highres_protected: dict[str, bool] = {}
    det_effective_raw: dict[str, float | None] = {}
    det_mae: dict[str, float] = {}
    det_weight_meta: dict[str, dict[str, Any]] = {}
    raw_weights: dict[str, float] = {}
    for product in scope_products:
        src_prod = "GFS_SFLUX" if (use_sflux and product == "GFS") else product
        src_entry_raw = receipt_det.get(src_prod) if isinstance(receipt_det, Mapping) else None
        if isinstance(src_entry_raw, Mapping):
            det_effective_raw[product] = _float(src_entry_raw.get("day_max_c"))
        l1 = 0.0
        if is_v3 and station and t_table is not None:
            sid = SYSTEM_IDS.get(src_prod)
            if sid:
                off = terrain.offset_c(t_table, system_id=sid, station_id=station)
                if off is not None:
                    l1 = float(off)
        b_fleet = float(fleet_bias.get(src_prod, 0.0))
        if is_v3 and station and src_prod in station_bias and station in station_bias[src_prod]:
            b_s, k = station_bias[src_prod][station]
            l2 = b_fleet + float(k) * (float(b_s) - b_fleet)
        else:
            l2 = b_fleet
        if band and det_band_offset:
            l2 += float(((det_band_offset.get(src_prod) or {}).get(band, 0.0)))
        v17_c = float(v17_coarse_map.get(src_prod, 0.0)) if (v17_applied and src_prod in PAS.COARSE_GLOBAL_DET) else 0.0
        b3a_c = float(b3a_det_map.get(src_prod, 0.0)) if (v17_applied and src_prod in PAS.B3A_DET_MODELS) else 0.0
        det_l1[product] = round(l1, 3)
        det_l2[product] = round(l2, 3)
        if is_v17:
            det_v17_coarse[product] = round(v17_c, 4)
            det_v17_b3a[product] = round(b3a_c, 4)
            det_highres_protected[product] = bool(src_prod not in PAS.COARSE_GLOBAL_DET)
            det_offsets[product] = round(l1 + l2 + v17_c + b3a_c, 4)
        else:
            det_offsets[product] = round(l1 + l2, 3)

        mae_src_map = station_mae.get(src_prod) if isinstance(station_mae, Mapping) else None
        raw_mae = None
        mae_source = None
        if isinstance(mae_src_map, Mapping):
            raw_mae = _float(mae_src_map.get(station))
            if raw_mae is None and st_u:
                raw_mae = _float(mae_src_map.get(st_u))
            if raw_mae is not None:
                mae_source = "station"
        if raw_mae is None and isinstance(fleet_mae, Mapping):
            raw_mae = _float(fleet_mae.get(src_prod))
            if raw_mae is not None:
                mae_source = "fleet"
        if raw_mae is not None:
            det_mae[product] = round(raw_mae, 3)

        if product not in active_products:
            continue
        retired = bool(is_v3 and NGR._product_retired_for_station(src_prod, station))
        lsm_w = float(NGR.det_lsm_weight(src_prod, station, t_table)) if is_v3 else 1.0
        meta: dict[str, Any] = {
            "source": weight_mode,
            "mae_c": None if raw_mae is None else round(raw_mae, 3),
            "mae_source": mae_source,
            "lsm_w": round(lsm_w, 4),
            "gfs_source": "GFS_SFLUX" if (use_sflux and product == "GFS") else None,
        }
        if retired:
            meta["excluded_reason"] = "retired"
            raw_weights[product] = 0.0
            det_weight_meta[product] = meta
            continue
        if lsm_w <= 0.0:
            meta["excluded_reason"] = "lsm_gate"
            raw_weights[product] = 0.0
            det_weight_meta[product] = meta
            continue
        if use_inv_mae:
            mae_eff = max(raw_mae if raw_mae is not None else 1.0, NGR.STATION_MAE_FLOOR_C)
            if 0.0 < lsm_w < 1.0:
                mae_eff = mae_eff / math.sqrt(lsm_w)
            w_val = (1.0 / mae_eff) ** inv_mae_power
            age_h = None
            src_entry = receipt_det.get(src_prod) if isinstance(receipt_det, Mapping) else None
            prod_entry = receipt_det.get(product) if isinstance(receipt_det, Mapping) else None
            for cand in (src_entry, prod_entry):
                if isinstance(cand, Mapping):
                    a_raw = cand.get("age_hours")
                    if isinstance(a_raw, (int, float)) and not isinstance(a_raw, bool):
                        age_h = float(a_raw)
                        break
            age_mult = 1.0
            if age_h is not None:
                age_mult = math.exp(
                    -min(max(age_h - NGR.DET_RUN_AGE_FREE_HOURS, 0.0), NGR.DET_RUN_AGE_CAP_HOURS)
                    / NGR.DET_RUN_AGE_DECAY_HOURS
                )
                w_val *= age_mult
            reg_mult = 1.0
            if (
                has_any_age
                and product in NGR.REGIONAL_PRODUCTS
                and hours is not None
                and hours <= NGR.REGIONAL_PROXIMITY_HOURS
            ):
                reg_mult = 1.0 + NGR.REGIONAL_PROXIMITY_BOOST * max(
                    0.0, (NGR.REGIONAL_PROXIMITY_HOURS - hours) / NGR.REGIONAL_PROXIMITY_HOURS
                )
                w_val *= reg_mult
            meta["mae_eff_c"] = round(mae_eff, 3)
            meta["age_hours"] = None if age_h is None else round(age_h, 2)
            meta["age_mult"] = round(age_mult, 4)
            meta["reg_mult"] = round(reg_mult, 4)
            raw_weights[product] = w_val
        det_weight_meta[product] = meta

    w_total = sum(raw_weights.values())
    det_weights = (
        {p: round(w / w_total, 6) for p, w in raw_weights.items()}
        if w_total > 0.0
        else {}
    )

    # Diagnostic ensemble family MAE (station -> fleet; GOOGLE_WN3 falls back
    # to its identically-calibrated WN3_0P05 station-head MAE) + skill multiplier.
    ens_station_mae = fit.get("ens_station_mae") or {}
    ens_fleet_mae = fit.get("ens_fleet_mae") or {}
    ens_skill_mult = fit.get("ens_skill_mult") or {}
    ens_mae: dict[str, float] = {}
    ens_mae_source: dict[str, str] = {}
    ens_skill_out: dict[str, float] = {}
    for fam in tuple(fit.get("families") or NGR.FAMILIES):
        fam_s = str(fam)
        st_map = ens_station_mae.get(fam_s) if isinstance(ens_station_mae, Mapping) else None
        mv = None
        msrc = None
        if isinstance(st_map, Mapping):
            mv = _float(st_map.get(station))
            if mv is None and st_u:
                mv = _float(st_map.get(st_u))
            if mv is not None:
                msrc = "station"
        if mv is None and isinstance(ens_fleet_mae, Mapping):
            mv = _float(ens_fleet_mae.get(fam_s))
            if mv is not None:
                msrc = "fleet"
        if mv is None and fam_s == NGR.WN3_FAMILY:
            w_map = station_mae.get(NGR.WN3_PRODUCT) if isinstance(station_mae, Mapping) else None
            if isinstance(w_map, Mapping):
                mv = _float(w_map.get(station))
                if mv is None and st_u:
                    mv = _float(w_map.get(st_u))
                if mv is not None:
                    msrc = "wn3_det_station"
            if mv is None and isinstance(fleet_mae, Mapping):
                mv = _float(fleet_mae.get(NGR.WN3_PRODUCT))
                if mv is not None:
                    msrc = "wn3_det_fleet"
        if mv is not None and msrc is not None:
            ens_mae[fam_s] = round(mv, 3)
            ens_mae_source[fam_s] = msrc
        sk_map = ens_skill_mult.get(fam_s) if isinstance(ens_skill_mult, Mapping) else None
        if isinstance(sk_map, Mapping):
            sk_v = _float(sk_map.get(station))
            if sk_v is None and st_u:
                sk_v = _float(sk_map.get(st_u))
            if sk_v is not None:
                ens_skill_out[fam_s] = round(sk_v, 4)

    ens_weights: dict[str, float] = {}
    receipt_moments = receipt.get("family_moments") if isinstance(receipt.get("family_moments"), Mapping) else {}
    receipt_priors = receipt.get("family_priors") if isinstance(receipt.get("family_priors"), Mapping) else {}
    fit_theta = fit.get("theta")
    fit_fams = fit.get("families") or list(NGR.FAMILIES)
    if receipt_moments and isinstance(fit_theta, (list, tuple)) and len(fit_theta) >= len(fit_fams):
        beta_map = {str(fit_fams[i]): float(fit_theta[i]) for i in range(len(fit_fams))}
        raw_ew: dict[str, float] = {}
        for fam_k in receipt_moments:
            fam_s = str(fam_k)
            if fam_s not in beta_map:
                continue
            pr_v = _float(receipt_priors.get(fam_s)) if receipt_priors else None
            prior_v = float(pr_v) if (pr_v is not None and pr_v > 0.0) else (1.0 if not receipt_priors else 0.0)
            if prior_v > 0.0:
                raw_ew[fam_s] = prior_v * math.exp(max(-8.0, min(8.0, beta_map[fam_s])))
        tot_ew = sum(raw_ew.values())
        if tot_ew > 0.0:
            ens_weights = {f: round(v / tot_ew, 6) for f, v in raw_ew.items()}

    # Ensemble family final centres & v17 whitebox accounting (ensures weighted sum == centre_terms.ensemble_c)
    ens_final_centres: dict[str, float] = {}
    ens_band_offsets_c: dict[str, float] = {}
    ens_v17_raw_c: dict[str, float] = {}
    ens_v17_net_c: dict[str, float] = {}
    ens_v17_s3b_deduct_c: dict[str, float] = {}
    ens_b3a_c: dict[str, float] = {}
    ens_highres_protected: dict[str, bool] = {}

    adj_moms_rec = receipt.get("adj_family_moments") if isinstance(receipt.get("adj_family_moments"), Mapping) else {}
    ens_bo_fit = fit.get("ens_band_offset") if isinstance(fit.get("ens_band_offset"), Mapping) else {}
    icon_cyc = str(receipt.get("icon_eps_cycle") or "").strip().upper()
    icon_cyc_map = fit.get("icon_eps_cycle_offsets_c") if isinstance(fit.get("icon_eps_cycle_offsets_c"), Mapping) else {}
    rec_net_ens = (v17_raw.get("ens_net_v17_shifts_c") if isinstance(v17_raw, Mapping) else None) or {}
    rec_s3b_ded = (v17_raw.get("ens_s3b_overlap_deduct_c") if isinstance(v17_raw, Mapping) else None) or {}

    s3b_by_fam: dict[str, list[float]] = {}
    rec_s3b_fam = (v17_raw.get("ens_s3b_by_fam_c") if isinstance(v17_raw, Mapping) else None) or {}
    if isinstance(rec_s3b_fam, Mapping) and rec_s3b_fam:
        for fam_k, sb_v in rec_s3b_fam.items():
            if str(fam_k) in PAS.CANONICAL_6_FAMS and isinstance(sb_v, (int, float)) and math.isfinite(float(sb_v)):
                s3b_by_fam[str(fam_k)] = [float(sb_v)]
    elif isinstance(s3b_bias_by_system, Mapping) and isinstance(family_by_system, Mapping):
        for sys_id, sb_v in s3b_bias_by_system.items():
            fam_m = family_by_system.get(str(sys_id))
            if fam_m in PAS.CANONICAL_6_FAMS and isinstance(sb_v, (int, float)) and math.isfinite(float(sb_v)):
                s3b_by_fam.setdefault(str(fam_m), []).append(float(sb_v))
    s3b_cap_c = float(
        receipt.get("half_bucket_llshift_soft_cap_c")
        or fit.get("half_bucket_llshift_soft_cap_c")
        or NGR.HALF_BUCKET_LLSHIFT_SOFT_CAP_C
    )

    for fam_k, mv in receipt_moments.items():
        fam_s = str(fam_k)
        if not (isinstance(mv, (list, tuple)) and len(mv) >= 1 and isinstance(mv[0], (int, float))):
            continue
        base_mu = float(mv[0])
        bo_v = 0.0
        if band:
            bo_v += float((ens_bo_fit.get(fam_s) or {}).get(band, 0.0))
        if fam_s == "DWD_ICON_EPS":
            if icon_cyc in ("06Z", "18Z"):
                bo_v += float(icon_cyc_map.get("delta_6h_c", 0.0))
            elif icon_cyc in ("00Z", "12Z"):
                bo_v += float(icon_cyc_map.get("delta_3h_c", 0.0))
        ens_band_offsets_c[fam_s] = round(bo_v, 4)

        orig_adj_mu = base_mu + bo_v
        raw_v17 = float(v17_coarse_map.get(fam_s, 0.0)) if (v17_applied and fam_s in PAS.CANONICAL_6_FAMS) else 0.0
        b3a_e = float(b3a_ens_map.get(fam_s, 0.0)) if (v17_applied and fam_s in PAS.B3A_ENS_MODELS) else 0.0
        if fam_s in rec_net_ens and isinstance(rec_net_ens[fam_s], (int, float)):
            net_v17 = float(rec_net_ens[fam_s])
            s3b_ded = float(rec_s3b_ded.get(fam_s, raw_v17 - net_v17))
        elif fam_s in adj_moms_rec and isinstance(adj_moms_rec[fam_s], (list, tuple)) and adj_moms_rec[fam_s]:
            fin_m = float(adj_moms_rec[fam_s][0])
            net_v17 = fin_m - (orig_adj_mu + b3a_e)
            s3b_ded = raw_v17 - net_v17 if abs(raw_v17 - net_v17) > 1e-4 else 0.0
        elif v17_applied and fam_s in PAS.CANONICAL_6_FAMS and abs(raw_v17) > 1e-9 and s3b_by_fam.get(fam_s):
            s3b_f = sum(s3b_by_fam[fam_s]) / len(s3b_by_fam[fam_s])
            mu_sh = PAS.apply_s3b_overlap_deduct(
                raw_mean=orig_adj_mu - s3b_f,
                b_cal=0.0,
                delta_b=raw_v17,
                orig_mu=orig_adj_mu,
                soft_cap_c=s3b_cap_c,
            )
            net_v17 = mu_sh - orig_adj_mu
            s3b_ded = raw_v17 - net_v17 if abs(raw_v17 - net_v17) > 1e-4 else 0.0
        else:
            net_v17 = raw_v17
            s3b_ded = 0.0

        if fam_s in adj_moms_rec and isinstance(adj_moms_rec[fam_s], (list, tuple)) and adj_moms_rec[fam_s]:
            fin_centre = float(adj_moms_rec[fam_s][0])
        else:
            fin_centre = orig_adj_mu + net_v17 + b3a_e
        ens_final_centres[fam_s] = round(fin_centre, 4)
        if is_v17:
            ens_v17_raw_c[fam_s] = round(raw_v17, 4)
            ens_v17_net_c[fam_s] = round(net_v17, 4)
            ens_v17_s3b_deduct_c[fam_s] = round(s3b_ded, 4)
            ens_b3a_c[fam_s] = round(b3a_e, 4)
            ens_highres_protected[fam_s] = bool(fam_s not in PAS.CANONICAL_6_FAMS)

    v17_whitebox: dict[str, Any] | None = None
    if is_v17 and isinstance(v17_raw, Mapping):
        det_v17_4_pull = sum(float(det_weights.get(p, 0.0)) * float(det_v17_coarse.get(p, 0.0)) for p in det_weights)
        det_b3a_pull = sum(float(det_weights.get(p, 0.0)) * float(det_v17_b3a.get(p, 0.0)) for p in det_weights)
        det_wx_pull = det_v17_4_pull + det_b3a_pull
        ens_v17_4_pull = sum(float(ens_weights.get(f, 0.0)) * float(ens_v17_net_c.get(f, 0.0)) for f in ens_weights)
        ens_b3a_pull = sum(float(ens_weights.get(f, 0.0)) * float(ens_b3a_c.get(f, 0.0)) for f in ens_weights)
        ens_wx_pull = ens_v17_4_pull + ens_b3a_pull
        ct_map = receipt.get("centre_terms") if isinstance(receipt.get("centre_terms"), Mapping) else {}
        fw_eff = _float(ct_map.get("f_weight"))
        mu_p0_wx_pull = (
            (fw_eff * det_wx_pull + (1.0 - fw_eff) * ens_wx_pull)
            if fw_eff is not None
            else det_wx_pull
        )
        b3a_blk = v17_raw.get("b3a_band_shift") if isinstance(v17_raw.get("b3a_band_shift"), Mapping) else {}
        t1_det = v17_raw.get("tier1_detail") or (v17_wb_explain.get("tier1_detail") if isinstance(v17_wb_explain, Mapping) else None)
        v17_whitebox = {
            "variant": str(v17_raw.get("variant") or PAS.VARIANT_V17_5),
            "applied": v17_applied,
            "reason": str(v17_raw.get("reason") or ""),
            "ledger_ref_day": str(v17_raw.get("ledger_ref_day") or (v17_wb_explain or {}).get("ledger_ref_day") or ""),
            "dtr_source": str(v17_raw.get("dtr_source") or ""),
            "metar_hit": bool(v17_raw.get("metar_hit")),
            "anc_did_c": _float(v17_raw.get("anc_did_c")) or 0.0,
            "mean_coarse_shift_c": _float(v17_raw.get("mean_coarse_shift_c")) or 0.0,
            "n_models_shifted": int(v17_raw.get("n_models_shifted") or len(v17_coarse_map)),
            "target4_vec": list(v17_raw.get("target4_vec") or ()),
            "scale_target4": list((v17_wb_explain or {}).get("scale_target4") or PAS.TARGET4_PHYS_FLOORS),
            "phys_floors_target4": list(PAS.TARGET4_PHYS_FLOORS),
            "tier1_detail": t1_det,
            "det_v17_4_pull_c": round(det_v17_4_pull, 4),
            "det_b3a_pull_c": round(det_b3a_pull, 4),
            "det_wx_pull_c": round(det_wx_pull, 4),
            "ens_v17_4_pull_c": round(ens_v17_4_pull, 4),
            "ens_b3a_pull_c": round(ens_b3a_pull, 4),
            "ens_wx_pull_c": round(ens_wx_pull, 4),
            "mu_p0_wx_pull_c": round(mu_p0_wx_pull, 4),
            "b3a": {
                "applied": bool(b3a_blk.get("applied")),
                "band": str(b3a_blk.get("band") or band or ""),
                "reason": str(b3a_blk.get("reason") or ""),
                "n_det_shifted": int(b3a_blk.get("n_det_shifted") or len(b3a_det_map)),
                "n_ens_shifted": int(b3a_blk.get("n_ens_shifted") or len(b3a_ens_map)),
                "mean_b3a_shift_c": _float(b3a_blk.get("mean_b3a_shift_c")) or 0.0,
            },
            "coarse_models": (v17_wb_explain or {}).get("coarse_models") or {},
            "duel_order": (v17_wb_explain or {}).get("duel_order") or [],
            "model_duels": (v17_wb_explain or {}).get("model_duels") or {},
        }

    out_details: dict[str, Any] = {
        "hours_to_settlement": hours,
        "det_regional_active": use_regional,
        "det_scope_products": scope_products,
        "det_active_products": active_products,
        "det_offsets": det_offsets,
        "det_l1_terrain": det_l1,
        "det_l2_bias": det_l2,
        "det_effective_raw": det_effective_raw,
        "det_mae": det_mae,
        "det_weights": det_weights,
        "det_weight_meta": det_weight_meta,
        "det_weight_mode": weight_mode,
        "det_inv_mae_power": inv_mae_power,
        "ens_mae": ens_mae,
        "ens_mae_source": ens_mae_source,
        "ens_skill_mult": ens_skill_out,
        "ens_weights": ens_weights,
        "ens_final_centres": ens_final_centres,
        "ens_band_offsets_c": ens_band_offsets_c,
        "det_gfs_source": "GFS_SFLUX" if use_sflux else ("GFS" if "GFS" in receipt_det else None),
        "station_rad_prior": rad_prior,
        "station_dedicated": dict(ded_cfg) if isinstance(ded_cfg, Mapping) else None,
    }
    if is_v17:
        out_details["det_v17_coarse"] = det_v17_coarse
        out_details["det_v17_b3a"] = det_v17_b3a
        out_details["det_highres_protected"] = det_highres_protected
        out_details["ens_v17_raw_c"] = ens_v17_raw_c
        out_details["ens_v17_net_c"] = ens_v17_net_c
        out_details["ens_v17_s3b_deduct_c"] = ens_v17_s3b_deduct_c
        out_details["ens_b3a_c"] = ens_b3a_c
        out_details["ens_highres_protected"] = ens_highres_protected
        out_details["v17_whitebox"] = v17_whitebox
    return out_details


def _ngr_brief(
    L: Mapping[str, Any],
    axis,
    *,
    station: str = "",
    day: str = "",
    decided_at_utc: str = "",
    s3b_bias_by_system: Mapping[str, float] | None = None,
) -> dict[str, Any] | None:
    """Charter 281: the regression's receipt without its vectors, and its move
    against the pure Layer-1 ensemble pool reference (or historical fallback)."""

    receipt = _json(L.get("p0_ngr_json"), {})
    if not receipt:
        return None
    ref_vec = receipt.get("pure_ensemble_pool_probabilities") or receipt.get("fallback_probabilities") or {}
    ngr = receipt.get("ngr_probabilities") or {}
    move = _vector_move({k: float(v) for k, v in ref_vec.items()}, {k: float(v) for k, v in ngr.items()}, axis) \
        if ref_vec and ngr else None
    buckets = [
        {"bucket": str(item["bucket"]), "post": float(ngr[item["bucket"]])}
        for item in (axis or ())
        if item.get("bucket") in ngr
    ] if ngr else []
    return {
        "state": receipt.get("state"), "reason": receipt.get("reason"), "mode": receipt.get("mode"),
        "rule": receipt.get("rule"), "df": _float(receipt.get("df")),
        "fit_fitted_at_utc": receipt.get("fit_fitted_at_utc"), "fit_verdict": receipt.get("fit_verdict"),
        "f_c": _float(receipt.get("f_c")), "z": _float(receipt.get("z")), "L": _float(receipt.get("L")),
        "sd_det_c": _float(receipt.get("sd_det_c")),
        "mu_c": _float(receipt.get("mu_c")), "sd_c": _float(receipt.get("sd_c")),
        "radiation_standardised": _float(receipt.get("radiation_standardised")),
        "cloud_lat_feature": _float(receipt.get("cloud_lat_feature")),
        "peak_off_noon_feature": _float(receipt.get("peak_off_noon_feature")),
        "lapse_rad_feature": _float(receipt.get("lapse_rad_feature")),
        "midnight_peak_rad_mult": _float(receipt.get("midnight_peak_rad_mult")),
        "icon_eps_cycle": receipt.get("icon_eps_cycle"),
        "copula_calibrated": (
            bool(receipt.get("copula_calibrated"))
            if receipt.get("copula_calibrated") is not None
            else None
        ),
        "wn3_family_seated": (
            bool(receipt.get("wn3_family_seated"))
            if receipt.get("wn3_family_seated") is not None
            else None
        ),
        "family_moments": receipt.get("family_moments") or {},
        "family_priors": receipt.get("family_priors") or {},
        "centre_terms": receipt.get("centre_terms") or None,
        "deterministic": {str(k): _float((v or {}).get("day_max_c")) for k, v in (receipt.get("deterministic") or {}).items()},
        # Each product's run as the regression read it (user 2026-11-02 「确定性模型是否进入了p0」).
        "deterministic_runs": {str(k): (v or {}).get("run_init_utc") for k, v in (receipt.get("deterministic") or {}).items()},
        **_ngr_det_details(
            station,
            receipt,
            day=day,
            decided_at_utc=decided_at_utc,
            s3b_bias_by_system=s3b_bias_by_system,
            family_by_system=_json(L.get("system_family_ids_json"), {}),
        ),
        "move": move,
        "buckets": buckets,
        "half_bucket_llshift_soft_cap_c": _float(receipt.get("half_bucket_llshift_soft_cap_c")),
        "full_day_ensemble_guard": (
            bool(receipt.get("full_day_ensemble_guard"))
            if receipt.get("full_day_ensemble_guard") is not None
            else None
        ),
        "post_midnight_filtered_systems": [
            str(x) for x in (receipt.get("post_midnight_filtered_systems") or ()) if x
        ],
        "full_day_replaced_systems": (
            dict(receipt.get("full_day_replaced_systems"))
            if isinstance(receipt.get("full_day_replaced_systems"), Mapping)
            else {}
        ),
    }


_P0_BRIEF_CACHE: dict[tuple[str, str, str, str, str], tuple[float, dict[str, Any]]] = {}
_P0_BRIEF_TTL_SECONDS = 120.0
_CLOSED_DAY_CACHE: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}
_CLOSED_DAY_TTL_SECONDS = 600.0
_FUTURE_DAY_TTL_SECONDS = 60.0


def _db_identity(conn) -> str:
    if conn is None:
        return ""
    try:
        for row in conn.execute("PRAGMA database_list"):
            if row[1] == "main":
                return str(row[2] or "")
    except sqlite3.Error:
        pass
    return ""


def _clone_p0_brief(doc: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(doc)
    if isinstance(out.get("taf_witness"), Mapping):
        out["taf_witness"] = dict(out["taf_witness"])
    if isinstance(out.get("radiation"), Mapping):
        out["radiation"] = dict(out["radiation"])
    return out


def _attach_model_rmse(conn, station: str, models: list[dict[str, Any]], as_of_utc: str) -> None:
    """Attach each seated native ensemble system's active ``train_rmse_c`` (display only)."""

    if conn is None or not station or not models:
        return
    try:
        rows = conn.execute(
            "SELECT a.ensemble_system_id_or_star, a.lead_bucket, a.run_cycle,"
            " a.valid_from_utc, a.generation, json_extract(f.spread_parameters_json, '$.train_rmse_c')"
            " FROM calibration_native_ensemble_activation a"
            " JOIN calibration_native_ensemble_system_artifact f"
            "   ON f.system_artifact_id=a.artifact_id"
            "  AND f.ensemble_system_id=a.ensemble_system_id_or_star"
            " WHERE a.station_id=? AND a.artifact_kind='NATIVE_ENSEMBLE_SYSTEM_CALIBRATION'"
            " AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY'"
            " AND a.valid_from_utc<=? AND a.valid_until_utc>?",
            (station, as_of_utc, as_of_utc),
        ).fetchall()
    except sqlite3.Error:
        return
    best: dict[tuple[str, str, str], tuple[tuple[str, int], float]] = {}
    for sys_id, lead, cyc, vf, gen, rmse_raw in rows:
        rv = _float(rmse_raw)
        if rv is None:
            continue
        k = (str(sys_id), str(lead), str(cyc))
        rk = (str(vf or ""), int(gen or 0))
        if k not in best or rk > best[k][0]:
            best[k] = (rk, rv)
    for m in models:
        sid = str(m.get("system_id") or "")
        lead = str(m.get("lead_bucket") or "")
        cyc = str(m.get("run_cycle") or "")
        hit = best.get((sid, lead, cyc))
        if hit is not None:
            m["rmse_c"] = round(hit[1], 3)


def _p0_brief(head: Mapping[str, Any], axis, previous: Mapping[str, Any] | None = None,
              *, station: str = "", day: str = "", conn=None) -> dict[str, Any]:
    cp = str(head.get("checkpoint_id") or "")
    prev_cp = "" if previous is None else str(previous.get("checkpoint_id") or "")
    db_id = _db_identity(conn)
    ck = (db_id, station, day, cp, prev_cp) if (station and day and cp) else None
    if ck is not None:
        hit = _P0_BRIEF_CACHE.get(ck)
        if hit and time.monotonic() - hit[0] < _P0_BRIEF_TTL_SECONDS:
            return _clone_p0_brief(hit[1])
    L = head["lineage"]
    rad = _json(L.get("synoptic_cooling_json"), {})
    width = _json(L.get("center_width_json"), {})
    bridge = _json(L.get("consensus_bridge_json"), {})
    taf_w = _json(L.get("taf_envelope_witness_json"), {})
    ceiling = _json(L.get("far_peak_ceiling_json"), {})
    models = _models(L, axis)
    raw = _raw_by_system(station, day, L.get("native_forward_snapshot_sha256"), axis)
    for m in models:
        m["raw"] = raw.get(m["system_id"])
    _attach_model_rmse(conn, station, models, str(head.get("decided_at_utc") or _iso(datetime.now(timezone.utc))))
    if previous is not None:
        models = _with_previous(models, _models(previous["lineage"], axis))
    out = {
        "models": models,
        "previous_decided_at_utc": None if previous is None else previous["decided_at_utc"],
        "model_history": _model_history(conn, station, day, axis) if conn is not None else [],
        "model_runs": _model_runs(conn, station, day, seatable=_seatable_cycles(
            conn, station, L, _iso(datetime.now(timezone.utc)))) if conn is not None else {},
        "weight_cause": _weight_cause(L, None if previous is None else previous["lineage"]),
        "run_cycle": L.get("run_cycle"), "lead_bucket": L.get("lead_bucket"),
        "season_bin": L.get("season_bin"),
        "model_center_c": _float(L.get("model_center_c")),
        "model_envelope": [L.get("model_envelope_lower_bucket"), L.get("model_envelope_upper_bucket")],
        "radiation": {
            "state": rad.get("state"), "method": rad.get("method_tag"),
            "side": rad.get("radiation_side"),
            "radiation_sum_mj": _float(rad.get("radiation_sum")),
            "extraterrestrial_mj": _float(rad.get("extraterrestrial_mj")),
            "clearness_index": _float(rad.get("clearness_index")),
            "clearness_mean": _float(rad.get("history_clearness_mean")),
            "clearness_sd": _float(rad.get("history_clearness_sd")),
            "standardised": _float(rad.get("standardised")),
            "shift_c": _float(rad.get("shift_c")),
            "sigma_warm": _float(rad.get("shift_sigma_per_unit_warm")),
            "sigma_cold": _float(rad.get("shift_sigma_per_unit_cold")),
        } if rad else None,
        "width": {
            "lambda": _float(width.get("width_lambda")),
            "sigma_c": _float(width.get("distribution_sigma_c")),
            "mean_c": _float(width.get("distribution_mean_c")),
            "seated": width.get("seated_system_count"),
            "hours_to_settlement": _float(width.get("hours_to_settlement")),
            "tail_weight": _float(width.get("width_slice_tail_weight")),
        } if width else None,
        "bridge": {"lambda": _float(bridge.get("lambda")),
                   "consensus_center_c": _float(bridge.get("consensus_center_c")),
                   "center_gap_c": _float(bridge.get("center_gap_c"))} if bridge else None,
        "taf_witness": {
            "forecast_revision_id": taf_w.get("forecast_revision_id"),
            "capture_content_sha256": taf_w.get("capture_content_sha256"),
            "issued_at_utc": taf_w.get("issued_at_utc"), "tx_c": _float(taf_w.get("tx_c")),
            "cloud_cover_fraction": _float(taf_w.get("cloud_cover_fraction")),
            "precipitation_probability": _float(taf_w.get("precipitation_probability")),
            "wind_speed_mps": _float(taf_w.get("wind_speed_mps")),
        } if taf_w else None,
        "far_peak_ceiling": ceiling or None,
        "ngr": _ngr_brief(
            L,
            axis,
            station=station,
            day=day,
            decided_at_utc=str(head.get("decided_at_utc") or ""),
        ),
    }
    if ck is not None:
        _P0_BRIEF_CACHE[ck] = (time.monotonic(), _clone_p0_brief(out))
        if len(_P0_BRIEF_CACHE) > 256:
            _P0_BRIEF_CACHE.pop(next(iter(_P0_BRIEF_CACHE)))
    return out


def _excluded(text: Any) -> list[str]:
    return [b for b in str(text or "").split(",") if b and b != "NONE"]


def _p1_brief(head: Mapping[str, Any]) -> dict[str, Any]:
    L = head["lineage"]
    if _is_mos_bayes_p1_version(head.get("version")):
        mos = _json(L.get("mos_bayes_update_json"), {})
        math_receipt = mos.get("math_receipt") if isinstance(mos.get("math_receipt"), Mapping) else {}
        seb_doc = mos.get("seb_bayes_p1") if isinstance(mos.get("seb_bayes_p1"), Mapping) else None
        is_seb = str(head.get("version") or "").startswith("p0_seb_bayes_") or seb_doc is not None
        post_median = None
        if isinstance(mos.get("geometry"), Mapping) and isinstance(math_receipt.get("probabilities"), list):
            try:
                from .mos_increment_likelihood import posterior_median_c  # noqa: PLC0415

                post_median = round(posterior_median_c(math_receipt["probabilities"], mos["geometry"]), 3)
            except Exception:  # noqa: BLE001
                post_median = None
        seb_src = seb_doc if isinstance(seb_doc, Mapping) else math_receipt
        mu_fut_v = _float(seb_src.get("mu_fut_c") if seb_src.get("mu_fut_c") is not None else math_receipt.get("mu_fut_c"))
        mix_pi_v = _float(seb_src.get("mixture_pi_break") if seb_src.get("mixture_pi_break") is not None else math_receipt.get("mixture_pi_break"))
        mix_dmu_v = _float(seb_src.get("mixture_dmu_break_c") if seb_src.get("mixture_dmu_break_c") is not None else math_receipt.get("mixture_dmu_break_c"))
        mix_lock_v = _float(seb_src.get("mixture_mu_lock_c"))
        if mix_lock_v is None:
            mix_lock_v = mu_fut_v
        mix_break_v = _float(seb_src.get("mixture_mu_break_c"))
        if mix_break_v is None and mix_lock_v is not None and mix_dmu_v is not None:
            mix_break_v = round(mix_lock_v + mix_dmu_v, 5)
        mix_pi_adv_v = _float(seb_src.get("mixture_pi_adv") if seb_src.get("mixture_pi_adv") is not None else math_receipt.get("mixture_pi_adv"))
        mix_dmu_adv_v = _float(seb_src.get("mixture_dmu_adv_c") if seb_src.get("mixture_dmu_adv_c") is not None else math_receipt.get("mixture_dmu_adv_c"))
        mix_adv_v = _float(seb_src.get("mixture_mu_adv_c"))
        if mix_adv_v is None and mix_lock_v is not None and mix_dmu_adv_v is not None:
            mix_adv_v = round(mix_lock_v + mix_dmu_adv_v, 5)
        b0_bucket_v = None
        geom_ordered = (mos.get("geometry") or {}).get("ordered_buckets") if isinstance(mos.get("geometry"), Mapping) else None
        b0_idx_raw = seb_src.get("b0_index")
        if isinstance(geom_ordered, list) and isinstance(b0_idx_raw, int) and 0 <= b0_idx_raw < len(geom_ordered):
            b0_bucket_v = str(geom_ordered[b0_idx_raw])
        from .seb_bayes_p1 import schema_version_num as _seb_ver_num  # noqa: PLC0415

        is_v11_flag = bool(_seb_ver_num(str(head.get("version") or "")) >= 11 or mix_pi_v is not None)
        seb_payload = (
            {
                "is_v11": is_v11_flag,
                "solar_phase": seb_src.get("solar_phase") or math_receipt.get("solar_phase"),
                "tau": _float(seb_src.get("tau") if seb_src.get("tau") is not None else math_receipt.get("tau")),
                "w_seb": _float(seb_src.get("w_seb") if seb_src.get("w_seb") is not None else math_receipt.get("w_seb")),
                "mu_fut_c": mu_fut_v,
                "sigma_fut_c": _float(seb_src.get("sigma_fut_c") if seb_src.get("sigma_fut_c") is not None else math_receipt.get("sigma_fut_c")),
                "mu_fut_eff_c": _float(seb_src.get("mu_fut_eff_c") if seb_src.get("mu_fut_eff_c") is not None else math_receipt.get("mu_fut_eff_c")),
                "sigma_fut_eff_c": _float(seb_src.get("sigma_fut_eff_c") if seb_src.get("sigma_fut_eff_c") is not None else math_receipt.get("sigma_fut_eff_c")),
                "mixture_mu_lock_c": mix_lock_v,
                "mixture_mu_break_c": mix_break_v,
                "mixture_pi_break": mix_pi_v,
                "mixture_dmu_break_c": mix_dmu_v,
                "mixture_mu_adv_c": mix_adv_v,
                "mixture_pi_adv": mix_pi_adv_v,
                "mixture_dmu_adv_c": mix_dmu_adv_v,
                "a2floor_w_tail": _float(seb_src.get("a2floor_w_tail") if seb_src.get("a2floor_w_tail") is not None else math_receipt.get("a2floor_w_tail")),
                "a2floor_loc_c": _float(seb_src.get("a2floor_loc_c") if seb_src.get("a2floor_loc_c") is not None else math_receipt.get("a2floor_loc_c")),
                "a2floor_sigma_c": _float(seb_src.get("a2floor_sigma_c") if seb_src.get("a2floor_sigma_c") is not None else math_receipt.get("a2floor_sigma_c")),
                "a2floor_nu": _float(seb_src.get("a2floor_nu") if seb_src.get("a2floor_nu") is not None else math_receipt.get("a2floor_nu")),
                "canonical_pseb_vec": (
                    [float(x) for x in seb_src["canonical_pseb_vec"]]
                    if isinstance(seb_src.get("canonical_pseb_vec"), list)
                    else (
                        [float(x) for x in math_receipt["canonical_pseb_vec"]]
                        if isinstance(math_receipt.get("canonical_pseb_vec"), list)
                        else None
                    )
                ),
                "posterior_version": str(head.get("version") or ""),
                "boxcar_mode": str(seb_src.get("boxcar_mode") or math_receipt.get("boxcar_mode") or "LEGACY"),
                "peak_hour_local": _float(seb_src.get("peak_hour_local")),
                "peak_hour_day_local": seb_src.get("peak_hour_day_local"),
                "peak_regime": seb_src.get("peak_regime"),
                "hours_to_peak": _float(seb_src.get("hours_to_peak")),
                "hours_to_peak_true": _float(seb_src.get("hours_to_peak_true")),
                "post_pk_adv": _float(seb_src.get("post_pk_adv")),
                "rho_effective": _float(seb_src.get("rho_effective")),
                "m4_convergence_gate": _float(seb_src.get("m4_convergence_gate")),
                "m4_rho_damp_kappa": _float(seb_src.get("m4_rho_damp_kappa")),
                "v32_1_h1_yday_gate": _float(seb_src.get("v32_1_h1_yday_gate")),
                "v32_1_a2b_peclet_mult": _float(seb_src.get("v32_1_a2b_peclet_mult")),
                "v32_1_dt_airmass_24h_c": _float(seb_src.get("v32_1_dt_airmass_24h_c")),
                "v32_1_wspd_obs_ms": _float(seb_src.get("v32_1_wspd_obs_ms")),
                "b0_bucket": b0_bucket_v,
                "nu": _float(seb_src.get("nu") if seb_src.get("nu") is not None else math_receipt.get("nu")),
                "rad_forcing_c": _float(seb_src.get("rad_forcing_c") if seb_src.get("rad_forcing_c") is not None else math_receipt.get("rad_forcing_c")),
                "wind_forcing_c": _float(seb_src.get("wind_forcing_c") if seb_src.get("wind_forcing_c") is not None else math_receipt.get("wind_forcing_c")),
                "upper_air_forcing_c": _float(seb_src.get("upper_air_forcing_c") if seb_src.get("upper_air_forcing_c") is not None else math_receipt.get("upper_air_forcing_c")),
                "shallow_inv_forcing_c": _float(seb_src.get("shallow_inv_forcing_c") if seb_src.get("shallow_inv_forcing_c") is not None else math_receipt.get("shallow_inv_forcing_c")),
                "entrain_forcing_c": _float(seb_src.get("entrain_forcing_c") if seb_src.get("entrain_forcing_c") is not None else math_receipt.get("entrain_forcing_c")),
                "pressure_forcing_c": _float(seb_src.get("pressure_forcing_c") if seb_src.get("pressure_forcing_c") is not None else math_receipt.get("pressure_forcing_c")),
                "p_peak_locked": _float(seb_src.get("p_peak_locked") if seb_src.get("p_peak_locked") is not None else math_receipt.get("p_peak_locked")),
                "raw_expected_tmax_c": _float(seb_src.get("raw_expected_tmax_c") if seb_src.get("raw_expected_tmax_c") is not None else math_receipt.get("mu_c")),
                "k_dis_cold_term": _float(seb_src.get("k_dis_cold_term") if seb_src.get("k_dis_cold_term") is not None else math_receipt.get("k_dis_cold_term")),
                "lam_lin": _float(seb_src.get("lam_lin") if seb_src.get("lam_lin") is not None else math_receipt.get("lam_lin")),
            }
            if is_seb
            else None
        )
        return {
            "probability_method": "P0_SEB_BAYES" if is_seb else "P0_MOS_BAYES",
            "model_center_c": _float(math_receipt.get("mu_c")) if math_receipt.get("mu_c") is not None else _float(L.get("model_center_c")),
            "posterior_median_c": post_median,
            "state": "SERVED",
            "update": "P0_SEB_BAYES" if is_seb else "P0_MOS_BAYES",
            "running_high_c": _float(L.get("metar_trajectory_running_high_c") or L.get("reported_high_c")),
            "evidence_hour": mos.get("evidence_hour"),
            "evidence_phase": mos.get("evidence_phase"),
            "delta_total_c": _float(mos.get("delta_total_c")),
            "forecast_tmax_c": _float(mos.get("forecast_tmax_c")),
            "cooling_from_peak_c": _float(math_receipt.get("cooling_from_peak_c")),
            "excluded": _excluded(L.get("hard_excluded_buckets")),
            "root_stage": L.get("prediction_root_stage") or "P0",
            "tx_shift": None,
            "evidence_mode": L.get("mos_bayes_evidence_mode") or (seb_doc.get("evidence_mode") if isinstance(seb_doc, Mapping) else None),
            "sky_forcing_c": (
                _float(L.get("mos_bayes_sky_forcing_c"))
                if L.get("mos_bayes_sky_forcing_c") is not None
                else _float(seb_src.get("sky_forcing_c") if seb_src.get("sky_forcing_c") is not None else math_receipt.get("sky_forcing_c"))
            ),
            "seb": seb_payload,
            "satellite_source_mode": L.get("mos_satellite_source_mode"),
            "satellite_primary_product": L.get("mos_satellite_primary_product"),
            "satellite_selected_product": L.get("mos_satellite_selected_product"),
            "satellite_selected_source_id": L.get("mos_satellite_selected_source_id"),
            "satellite_lineage_class": L.get("mos_satellite_lineage_class"),
            "satellite_fallback_reason": L.get("mos_satellite_fallback_reason"),
            "obs_source_lane": L.get("source_lane"),
            "obs_report_type": L.get("report_type"),
        }
    receipt = _json(L.get("p1_observation_likelihood_json"), {})
    return {
        "model_center_c": _float(L.get("model_center_c")),
        "state": receipt.get("state"), "update": receipt.get("update"),
        "running_high_c": _float(L.get("metar_trajectory_running_high_c")),
        "rise_probability": _float(receipt.get("rise_probability")),
        "alpha": _float(receipt.get("alpha")), "lambda": _float(receipt.get("lambda")),
        "features": receipt.get("features") or {},
        "likelihood_by_bucket": receipt.get("likelihood_by_bucket") or {},
        "excluded": _excluded(L.get("hard_excluded_buckets")),
        "root_stage": L.get("prediction_root_stage"),
        "tx_shift": _tx_shift_brief(L),
    }


def _tx_shift_brief(L: Mapping[str, Any]) -> dict[str, Any] | None:
    """Charter 282: the TX-revision move's receipt without its vectors; None while idle."""

    receipt = _json(L.get("tx_revision_shift_json"), {})
    if receipt.get("state") not in {"SERVED", "SHADOW"}:
        return None
    rev = receipt.get("revision") or {}
    fit = receipt.get("fit") or {}
    return {
        "state": receipt.get("state"), "reason": receipt.get("reason"),
        "delta_c": _float(receipt.get("delta_c")), "step_c": _float(rev.get("step_c")),
        "tx_c": _float(rev.get("tx_c")), "previous_tx_c": _float(rev.get("previous_tx_c")),
        "hours_since_issue": _float(rev.get("hours_since_issue")),
        "kappa": _float(fit.get("kappa")), "verdict": fit.get("verdict"),
    }


def _vector_move(
    before: Mapping[str, float],
    after: Mapping[str, float],
    axis,
    *,
    extra_seb: Mapping[str, float] | None = None,
    extra_exec: Mapping[str, float] | None = None,
    alpha_seb: float | None = None,
) -> dict[str, Any] | None:
    """Before -> after: each vector's mean, mode and its share, and the buckets carrying the mass."""

    pre, post = vector_stats(before, axis), vector_stats(after, axis)
    if pre is None or post is None:
        return None
    order = [k for k in after if k in before]
    keep = sorted(
        order,
        key=lambda k: -max(
            float(before[k]),
            float(after[k]),
            float(extra_seb.get(k, 0.0)) if extra_seb is not None else 0.0,
            float(extra_exec.get(k, 0.0)) if extra_exec is not None else 0.0,
        ),
    )[:5]
    buckets_out = []
    for k in order:
        if k not in keep:
            continue
        item: dict[str, Any] = {"bucket": k, "pre": float(before[k]), "post": float(after[k])}
        if extra_seb is not None and k in extra_seb:
            item["seb"] = round(float(extra_seb[k]), 6)
        if extra_exec is not None and k in extra_exec:
            item["p_exec"] = round(float(extra_exec[k]), 6)
        buckets_out.append(item)
    out_doc: dict[str, Any] = {
        "delta_c": round(post["mean_c"] - pre["mean_c"], 4),
        "pre": {"mean_c": pre["mean_c"], "mode": pre["mode"], "mode_p": pre.get("mode_p")},
        "post": {"mean_c": post["mean_c"], "mode": post["mode"], "mode_p": post.get("mode_p")},
        "buckets": buckets_out,
    }
    if alpha_seb is not None:
        out_doc["alpha_seb"] = round(float(alpha_seb), 5)
    return out_doc


def _seb_lineage_params(L: Mapping[str, Any]) -> dict[str, Any] | None:
    mos = _json(L.get("mos_bayes_update_json"), {})
    if not isinstance(mos, Mapping):
        return None
    geometry = mos.get("geometry")
    if not isinstance(geometry, Mapping):
        return None
    seb_doc = mos.get("seb_bayes_p1") if isinstance(mos.get("seb_bayes_p1"), Mapping) else {}
    math_rec = mos.get("math_receipt") if isinstance(mos.get("math_receipt"), Mapping) else {}
    mu_fut = _float(seb_doc.get("mu_fut_c") if seb_doc.get("mu_fut_c") is not None else math_rec.get("mu_fut_c"))
    sig_fut = _float(seb_doc.get("sigma_fut_c") if seb_doc.get("sigma_fut_c") is not None else math_rec.get("effective_noise_sd_c"))
    nu = _float(seb_doc.get("nu") if seb_doc.get("nu") is not None else math_rec.get("nu"))
    if mu_fut is None or sig_fut is None or nu is None:
        return None
    ex_idx = seb_doc.get("excluded_indices")
    if not isinstance(ex_idx, (list, tuple)):
        ex_idx = math_rec.get("excluded_indices") or ()
    hard_ex = _excluded(L.get("hard_excluded_buckets"))
    tau = _float(seb_doc.get("tau") if seb_doc.get("tau") is not None else math_rec.get("tau"))
    cool_c = _float(math_rec.get("cooling_from_peak_c")) or 0.0
    rad_f = _float(seb_doc.get("rad_forcing_c"))
    if rad_f is None:
        rad_f = _float(math_rec.get("sky_forcing_c")) or _float(mos.get("sky_forcing_c")) or 0.0
    wind_f = _float(seb_doc.get("wind_forcing_c"))
    if wind_f is None:
        wind_f = _float(math_rec.get("wind_forcing_c")) or 0.0
    ua_f = _float(seb_doc.get("upper_air_forcing_c")) or 0.0
    inv_f = _float(seb_doc.get("shallow_inv_forcing_c")) or 0.0
    snow_pin = _float(seb_doc.get("snow_melt_pin")) or 0.0
    rem_climb = _float(seb_doc.get("rem_climb_c"))
    mu_fut_eff = _float(seb_doc.get("mu_fut_eff_c") if seb_doc.get("mu_fut_eff_c") is not None else math_rec.get("mu_fut_eff_c"))
    sig_fut_eff = _float(seb_doc.get("sigma_fut_eff_c") if seb_doc.get("sigma_fut_eff_c") is not None else math_rec.get("sigma_fut_eff_c"))
    mix_pi_bk = _float(seb_doc.get("mixture_pi_break") if seb_doc.get("mixture_pi_break") is not None else math_rec.get("mixture_pi_break"))
    mix_dmu_bk = _float(seb_doc.get("mixture_dmu_break_c") if seb_doc.get("mixture_dmu_break_c") is not None else math_rec.get("mixture_dmu_break_c"))
    mix_pi_adv = _float(seb_doc.get("mixture_pi_adv") if seb_doc.get("mixture_pi_adv") is not None else math_rec.get("mixture_pi_adv")) or 0.0
    mix_dmu_adv = _float(seb_doc.get("mixture_dmu_adv_c") if seb_doc.get("mixture_dmu_adv_c") is not None else math_rec.get("mixture_dmu_adv_c")) or 0.0
    a2f_w = _float(seb_doc.get("a2floor_w_tail")) or 0.0
    a2f_loc = _float(seb_doc.get("a2floor_loc_c"))
    a2f_sig = _float(seb_doc.get("a2floor_sigma_c"))
    a2f_nu = _float(seb_doc.get("a2floor_nu"))
    boxcar_mode = str(seb_doc.get("boxcar_mode") or math_rec.get("boxcar_mode") or "LEGACY")
    p_peak_locked = _float(seb_doc.get("p_peak_locked") if seb_doc.get("p_peak_locked") is not None else math_rec.get("p_peak_locked"))
    peak_regime = str(seb_doc["peak_regime"]).strip().upper() if seb_doc.get("peak_regime") else None
    post_pk_adv = _float(seb_doc.get("post_pk_adv")) or 0.0
    canon_pseb = seb_doc.get("canonical_pseb_vec") if isinstance(seb_doc.get("canonical_pseb_vec"), (list, tuple)) else None
    p0_mu_c = _float(mos.get("forecast_tmax_c"))
    return {
        "geometry": geometry,
        "canonical_pseb_vec": canon_pseb,
        "p0_mu_c": p0_mu_c,
        "mu_fut": mu_fut,
        "sig_fut": sig_fut,
        "mu_fut_eff": mu_fut_eff,
        "sig_fut_eff": sig_fut_eff,
        "mixture_pi_break": mix_pi_bk,
        "mixture_dmu_break_c": mix_dmu_bk,
        "mixture_pi_adv": mix_pi_adv,
        "mixture_dmu_adv_c": mix_dmu_adv,
        "a2floor_w_tail": a2f_w,
        "a2floor_loc_c": a2f_loc,
        "a2floor_sigma_c": a2f_sig if a2f_sig is not None else 1.25,
        "a2floor_nu": a2f_nu if a2f_nu is not None else 5.0,
        "boxcar_mode": boxcar_mode,
        "p_peak_locked": p_peak_locked,
        "peak_regime": peak_regime,
        "post_pk_adv": post_pk_adv,
        "nu": nu,
        "ex_idx": ex_idx,
        "hard_ex": hard_ex,
        "tau": tau,
        "cool_c": cool_c,
        "rad_f": rad_f,
        "wind_f": wind_f,
        "ua_f": ua_f,
        "inv_f": inv_f,
        "snow_pin": snow_pin,
        "rem_climb": rem_climb,
    }


def _canonical_pseb_from_params(p: Mapping[str, Any]) -> tuple[list[str], dict[str, float]] | None:
    geom = p.get("geometry")
    ordered_geom = geom.get("ordered_buckets") if isinstance(geom, Mapping) else None
    canon_pseb = p.get("canonical_pseb_vec")
    if not isinstance(ordered_geom, (list, tuple)) or not isinstance(canon_pseb, (list, tuple)):
        return None
    if len(canon_pseb) != len(ordered_geom):
        return None
    try:
        ord_b = [str(b) for b in ordered_geom]
        hard_ex_set = set(p.get("hard_ex") or ())
        vals = [0.0 if ord_b[i] in hard_ex_set else max(0.0, float(canon_pseb[i])) for i in range(len(ord_b))]
        vsum = sum(vals)
        if vsum > 0.0 and all(math.isfinite(v) for v in vals):
            if abs(vsum - 1.0) > 1e-12:
                vals = [v / vsum for v in vals]
            return ord_b, {ord_b[i]: float(vals[i]) for i in range(len(ord_b))}
    except (TypeError, ValueError):
        return None
    return None


def _pure_seb_vector_from_lineage(
    L: Mapping[str, Any],
    *,
    scale_by_remaining_heating: bool = True,
) -> dict[str, float] | None:
    """Compute canonical ``P_seb`` bucket probabilities from P1 lineage (canonical_pseb_vec, v11 mixture, or legacy v9)."""
    p = _seb_lineage_params(L)
    if p is None:
        return None
    canon = _canonical_pseb_from_params(p)
    if canon is not None:
        return canon[1]
    try:
        if p.get("mixture_pi_break") is not None and p.get("mixture_dmu_break_c") is not None:
            from .seb_bayes_p1 import compute_canonical_mixture_seb_bucket_probabilities  # noqa: PLC0415

            computed = compute_canonical_mixture_seb_bucket_probabilities(
                geometry=p["geometry"],
                mu_lock_c=float(p["mu_fut_eff"] if p.get("mu_fut_eff") is not None else p["mu_fut"]),
                dmu_break_c=float(p["mixture_dmu_break_c"]),
                pi_break=float(p["mixture_pi_break"]),
                dmu_adv_c=float(p.get("mixture_dmu_adv_c") or 0.0),
                pi_adv=float(p.get("mixture_pi_adv") or 0.0),
                sigma_fut_eff_c=float(p["sig_fut_eff"] if p.get("sig_fut_eff") is not None else p["sig_fut"]),
                nu=float(p["nu"]),
                tau=p["tau"],
                excluded_indices=p["ex_idx"],
                hard_excluded_buckets=p["hard_ex"],
                w_tail=float(p.get("a2floor_w_tail") or 0.0),
                loc_tail_c=p.get("a2floor_loc_c"),
                sigma_tail_c=float(p.get("a2floor_sigma_c") or 1.25),
                nu_tail=float(p.get("a2floor_nu") or 5.0),
                boxcar_mode=str(p.get("boxcar_mode") or "LEGACY"),
            )
        else:
            from .seb_edge_stop_lane import compute_subint_seb_probabilities  # noqa: PLC0415

            computed = compute_subint_seb_probabilities(
                geometry=p["geometry"],
                mu_fut_c=p["mu_fut"],
                sigma_fut_c=p["sig_fut"],
                nu=p["nu"],
                tau=p["tau"],
                cooling_from_peak_c=p["cool_c"],
                rad_forcing_c=p["rad_f"],
                wind_forcing_c=p["wind_f"],
                upper_air_forcing_c=p["ua_f"],
                shallow_inv_forcing_c=p["inv_f"],
                excluded_indices=p["ex_idx"],
                hard_excluded_buckets=p["hard_ex"],
                scale_by_remaining_heating=scale_by_remaining_heating,
            )
    except Exception:  # noqa: BLE001
        return None
    return computed[1] if computed is not None else None


def _joint_exec_from_lineage(
    L: Mapping[str, Any],
    p1_vector: Mapping[str, float],
    p0_vector: Mapping[str, float] | None = None,
) -> tuple[dict[str, float] | None, float | None]:
    """Compute exact live ``seb_edge_stop`` conservative joint belief ``P_exec`` from P1 lineage."""
    p = _seb_lineage_params(L)
    if p is None:
        return None, None
    try:
        from .seb_bayes_p1 import compute_canonical_mixture_seb_bucket_probabilities  # noqa: PLC0415
        from .seb_edge_stop_lane import (  # noqa: PLC0415
            compute_pure_seb_probabilities,
            compute_seb_bsm_p1_joint_belief,
            compute_subint_seb_probabilities,
        )
        from .strategy_lanes import LANE_SEB_EDGE_STOP, SEB_EDGE_STOP_DEFAULT_SETTINGS, lane_settings  # noqa: PLC0415

        cfg = lane_settings(LANE_SEB_EDGE_STOP)
        comp = _canonical_pseb_from_params(p)
        if comp is not None:
            pass
        elif p.get("mixture_pi_break") is not None and p.get("mixture_dmu_break_c") is not None:
            comp = compute_canonical_mixture_seb_bucket_probabilities(
                geometry=p["geometry"],
                mu_lock_c=float(p["mu_fut_eff"] if p.get("mu_fut_eff") is not None else p["mu_fut"]),
                dmu_break_c=float(p["mixture_dmu_break_c"]),
                pi_break=float(p["mixture_pi_break"]),
                dmu_adv_c=float(p.get("mixture_dmu_adv_c") or 0.0),
                pi_adv=float(p.get("mixture_pi_adv") or 0.0),
                sigma_fut_eff_c=float(p["sig_fut_eff"] if p.get("sig_fut_eff") is not None else p["sig_fut"]),
                nu=float(p["nu"]),
                tau=p["tau"],
                excluded_indices=p["ex_idx"],
                hard_excluded_buckets=p["hard_ex"],
                w_tail=float(p.get("a2floor_w_tail") or 0.0),
                loc_tail_c=p.get("a2floor_loc_c"),
                sigma_tail_c=float(p.get("a2floor_sigma_c") or 1.25),
                nu_tail=float(p.get("a2floor_nu") or 5.0),
                boxcar_mode=str(p.get("boxcar_mode") or "LEGACY"),
            )
        elif bool(cfg.get("enable_subint_quantization", True)):
            comp = compute_subint_seb_probabilities(
                geometry=p["geometry"],
                mu_fut_c=p["mu_fut"],
                sigma_fut_c=p["sig_fut"],
                nu=p["nu"],
                tau=p["tau"],
                cooling_from_peak_c=p["cool_c"],
                rad_forcing_c=p["rad_f"],
                wind_forcing_c=p["wind_f"],
                upper_air_forcing_c=p["ua_f"],
                shallow_inv_forcing_c=p["inv_f"],
                excluded_indices=p["ex_idx"],
                hard_excluded_buckets=p["hard_ex"],
                scale_by_remaining_heating=False,
            )
        else:
            comp = compute_pure_seb_probabilities(
                geometry=p["geometry"],
                mu_fut_c=p["mu_fut"],
                sigma_fut_c=p["sig_fut"],
                nu=p["nu"],
                excluded_indices=p["ex_idx"],
                hard_excluded_buckets=p["hard_ex"],
            )
        if comp is None:
            return None, None
        ordered, p_seb_hyb = comp
        p0_probs_map = (
            {str(k): float(v) for k, v in p0_vector.items()}
            if isinstance(p0_vector, Mapping) and p0_vector
            else None
        )
        joint = compute_seb_bsm_p1_joint_belief(
            ordered_buckets=ordered,
            geometry=p["geometry"],
            p1_probabilities={str(k): float(v) for k, v in p1_vector.items()},
            p_seb=p_seb_hyb,
            mu_fut_c=p["mu_fut"],
            tau=p["tau"],
            cooling_from_peak_c=p["cool_c"],
            rad_forcing_c=p["rad_f"],
            wind_forcing_c=p["wind_f"],
            upper_air_forcing_c=p["ua_f"],
            shallow_inv_forcing_c=p["inv_f"],
            snow_melt_pin=p["snow_pin"],
            rem_climb_c=p["rem_climb"],
            p_peak_locked=p.get("p_peak_locked"),
            peak_regime=p.get("peak_regime"),
            post_pk_adv=p.get("post_pk_adv"),
            hard_excluded_buckets=p["hard_ex"],
            disagree_penalty_k=float(cfg.get("disagree_penalty_k", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("disagree_penalty_k", 0.0))),
            sigma_fut_eff_c=p.get("sig_fut_eff") if p.get("sig_fut_eff") is not None else p.get("sig_fut"),
            p0_mu_c=p.get("p0_mu_c"),
            brake_mode=str(cfg.get("brake_mode", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("brake_mode", "p1_entropy_brake"))),
            brake_entropy_c=float(cfg.get("brake_entropy_c", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("brake_entropy_c", 0.055))),
            brake_lcb_lambda=float(cfg.get("brake_lcb_lambda", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("brake_lcb_lambda", 0.75))),
            brake_var_c0=float(cfg.get("brake_var_c0", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("brake_var_c0", 0.06))),
            brake_center_c1=float(cfg.get("brake_center_c1", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("brake_center_c1", 0.02))),
            p0_probabilities=p0_probs_map,
        )
        if joint is None:
            return None, None
        return dict(joint["p_exec"]), float(joint["alpha_seb"])
    except Exception:  # noqa: BLE001
        return None, None


def _stage_move(conn, head: Mapping[str, Any], station: str, day: str, axis, stage: str) -> dict[str, Any] | None:
    """P1's own update -- the root it multiplied against what it serves (user
    2026-10-25 「…应该体现…挪动效果」).  The root is P0 since charter 283; a P1
    of the history before it rooted on P0-M and multiplied that root's
    proportional vector (charter 241), which is what it is compared with."""

    L = head["lineage"]
    root = _envelope_row(conn, L.get("prediction_root_checkpoint_id"), L.get("prediction_root_content_sha256"),
                         station, day, str(L.get("prediction_root_stage")))
    if root is None or not root["vector"]:
        return None
    vector = root["vector"]
    proportional = False
    if str(L.get("prediction_root_stage")) == "P0-M":
        from .observed_floor_censoring import OBSERVED_FLOOR_CENSORING_LINEAGE_KEY  # noqa: PLC0415

        censoring = _json(root["lineage"].get(OBSERVED_FLOOR_CENSORING_LINEAGE_KEY), {})
        if censoring.get("proportional_probabilities"):
            vector, proportional = censoring["proportional_probabilities"], True
    extra_seb = _pure_seb_vector_from_lineage(L, scale_by_remaining_heating=True) if stage == "P1" else None
    extra_exec, alpha_seb = _joint_exec_from_lineage(L, head["vector"], p0_vector=vector) if stage == "P1" else (None, None)
    move = _vector_move(
        {k: float(v) for k, v in vector.items()},
        head["vector"],
        axis,
        extra_seb=extra_seb,
        extra_exec=extra_exec,
        alpha_seb=alpha_seb,
    )
    if move is not None:
        move["root_stage"] = L.get("prediction_root_stage")
        move["root_proportional"] = proportional
    return move


def _envelope_row(conn, checkpoint: Any, digest: Any, station: str, day: str, stage: str):
    if not checkpoint or not digest:
        return None
    row = conn.execute(
        "SELECT probabilities_json, lineage_json, decision_at_utc FROM basket_probability_envelope"
        " WHERE checkpoint_id=? AND content_sha256=? AND station_id=? AND event_date=?"
        " AND stage=? AND state='COMMITTED' LIMIT 1",
        (checkpoint, digest, station, day, stage),
    ).fetchone()
    if row is None:
        return None
    return {"vector": _json(row[0], {}), "lineage": _json(row[1], {}), "decided_at_utc": str(row[2])}


def _p1_root_center(conn, head: Mapping[str, Any], station: str, day: str) -> float | None:
    """Read the exact committed prediction root, never the latest stage head."""
    lineage = head["lineage"]
    checkpoint = lineage.get("prediction_root_checkpoint_id")
    digest = lineage.get("prediction_root_content_sha256")
    stage = lineage.get("prediction_root_stage")
    if not checkpoint or not digest or stage not in {"P0", "P0-M"}:
        return None
    row = conn.execute(
        "SELECT lineage_json, decision_at_utc FROM basket_probability_envelope"
        " WHERE checkpoint_id=? AND content_sha256=? AND station_id=? AND event_date=?"
        " AND stage=? AND state='COMMITTED' LIMIT 1",
        (checkpoint, digest, station, day, stage),
    ).fetchone()
    if row is None:
        return None
    root_time, head_time = _utc(row[1]), _utc(head["decided_at_utc"])
    # Millisecond and microsecond strings are not lexically comparable:
    # .844Z is earlier than .844006Z even though it sorts after it.
    if root_time is None or head_time is None or root_time > head_time:
        return None
    return _float(_json(row[0], {}).get("model_center_c"))


def _p1_timeline_meta(upd_raw: Any, rep_type: Any, reported_high_c: Any) -> dict[str, Any]:
    """Extract compact physical state fields and canonical P_seb vector from a P1 row."""
    upd = _json(upd_raw, {}) or {}
    sb = upd.get("seb_bayes_p1") if isinstance(upd.get("seb_bayes_p1"), Mapping) else {}
    ev_h = upd.get("evidence_hour")
    try:
        ev_h_int = int(ev_h) if ev_h is not None else None
    except (TypeError, ValueError):
        ev_h_int = None
    rmax = _float(sb.get("rmax_c"))
    if rmax is None:
        rmax = _float(reported_high_c)
    raw_pseb = sb.get("canonical_pseb_bucket_probabilities")
    seb_vec: dict[str, float] | None = None
    if isinstance(raw_pseb, Mapping) and raw_pseb:
        norm_seb = _norm(raw_pseb)
        if norm_seb:
            seb_vec = {str(k): round(float(v), 5) for k, v in norm_seb.items()}
    return {
        "ev_h": ev_h_int,
        "rep_type": str(rep_type or "").strip().upper(),
        "fc_c": _float(upd.get("forecast_tmax_c") if upd.get("forecast_tmax_c") is not None else sb.get("forecast_tmax_c")),
        "mu_fut_c": _float(sb.get("mu_fut_c")),
        "t_imp_c": _float(sb.get("raw_expected_tmax_c")),
        "tau": _float(sb.get("tau")),
        "w_seb": _float(sb.get("w_seb")),
        "p_lock": _float(sb.get("p_peak_locked")),
        "rad_c": _float(sb.get("rad_forcing_c")),
        "wind_c": _float(sb.get("wind_forcing_c")),
        "ua_c": _float(sb.get("upper_air_forcing_c")),
        "ent_c": _float(sb.get("entrain_forcing_c")),
        "pi_brk": _float(sb.get("mixture_pi_break")),
        "pi_adv": _float(sb.get("mixture_pi_adv")),
        "rmax_c": rmax,
        "seb_vector": seb_vec,
    }


def _p1_detailed_cause(
    now: Mapping[str, Any],
    before: Mapping[str, Any],
    *,
    root_changed: bool,
    p0_root_cause: Sequence[str] | None,
    has_sat_event: bool,
    has_sky_shift: bool,
    has_rmax_shift: bool,
) -> list[str]:
    """Concrete, plain-Chinese P1 change breakdown: exact trigger + physical deltas."""
    out: list[str] = []

    ev0, ev1 = before.get("ev_h"), now.get("ev_h")
    tau0, tau1 = before.get("tau"), now.get("tau")
    fc0, fc1 = before.get("fc_c"), now.get("fc_c")
    mu0, mu1 = before.get("mu_fut_c"), now.get("mu_fut_c")
    w0, w1 = before.get("w_seb"), now.get("w_seb")
    pl0, pl1 = before.get("p_lock"), now.get("p_lock")
    pb0, pb1 = before.get("pi_brk"), now.get("pi_brk")
    pa0, pa1 = before.get("pi_adv"), now.get("pi_adv")
    rep1 = str(now.get("rep_type") or "")

    # 1) Identify upstream P0 root update with concrete P0 reason & baseline shift
    if root_changed:
        p0_bits = [
            c for c in (p0_root_cause or ())
            if c and c not in {"同一批 run 重算", "当日首次决策"}
        ]
        detail_parts: list[str] = []
        if p0_bits:
            detail_parts.append("、".join(p0_bits[:2]))
        if fc0 is not None and fc1 is not None and abs(fc1 - fc0) >= 0.01:
            detail_parts.append(f"盘前基准 {fc0:.2f}→{fc1:.2f}°C")
        elif fc1 is not None and not detail_parts:
            detail_parts.append(f"盘前基准 {fc1:.2f}°C 持平")
        out.append(f"P0 根更新（{'；'.join(detail_parts)}）" if detail_parts else "P0 根更新")

    # 2) Detect real observation advancement vs unchanged periodic re-check
    hour_advanced = ev0 is not None and ev1 is not None and ev1 != ev0
    tau_advanced = tau0 is not None and tau1 is not None and abs(tau1 - tau0) >= 0.002
    forcing_deltas: list[tuple[float, str]] = []
    for key, label in (
        ("rad_c", "辐射"),
        ("wind_c", "风场"),
        ("ua_c", "高空"),
        ("ent_c", "破雾夹卷"),
    ):
        v0, v1 = before.get(key), now.get(key)
        if v0 is not None and v1 is not None and abs(v1 - v0) >= 0.02:
            if key == "rad_c" and has_sky_shift:
                continue
            forcing_deltas.append((abs(v1 - v0), f"{label} {v0:+.2f}→{v1:+.2f}°C"))
    forcing_deltas.sort(key=lambda x: -x[0])

    mu_changed = mu0 is not None and mu1 is not None and abs(mu1 - mu0) >= 0.005
    obs_moved = hour_advanced or tau_advanced or has_rmax_shift or mu_changed or bool(forcing_deltas)

    if hour_advanced and ev1 is not None:
        if rep1 == "SPECI":
            out.append(f"{ev1:02d}h 突发报 SPECI")
        else:
            out.append(f"{ev1:02d}:00 整点报")
    elif obs_moved:
        h_lbl = f"{ev1:02d}h " if ev1 is not None else ""
        if rep1 == "SPECI":
            out.append(f"{h_lbl}突发报 SPECI")
        elif rep1 == "ASOS_HF":
            out.append(f"{h_lbl}加密观测")
        else:
            out.append(f"{h_lbl}区间新报（半点/更新）")
    elif not root_changed and not has_sat_event and not has_sky_shift:
        out.append("定时巡检复算（实况与物理输入未变）")

    # 3) Quantify key physical state movements that actually moved probabilities
    if mu0 is not None and mu1 is not None and abs(mu1 - mu0) >= 0.02:
        out.append(f"物理中心 {mu0:.2f}→{mu1:.2f}°C ({mu1 - mu0:+.2f}°)")
    for _, txt in forcing_deltas[:2]:
        out.append(txt)
    if pb0 is not None and pb1 is not None and abs(pb1 - pb0) >= 0.015:
        out.append(f"破云率 {pb0 * 100:.0f}%→{pb1 * 100:.0f}%")
    if pa0 is not None and pa1 is not None and abs(pa1 - pa0) >= 0.015:
        out.append(f"平流突破 {pa0 * 100:.0f}%→{pa1 * 100:.0f}%")
    if w0 is not None and w1 is not None and abs(w1 - w0) >= 0.015:
        out.append(f"实况权重 {w0 * 100:.0f}%→{w1 * 100:.0f}%")
    if pl0 is not None and pl1 is not None and abs(pl1 - pl0) >= 0.03:
        out.append(f"封顶概率 {pl0 * 100:.0f}%→{pl1 * 100:.0f}%")

    return out


def _timeline(conn, station: str, day: str, axis) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT stage, decision_at_utc, probabilities_json, posterior_version,"
        " json_extract(lineage_json,'$.model_center_c'),"
        " json_extract(lineage_json,'$.run_init_utc_by_system_json'),"
        " json_extract(lineage_json,'$.forecast_revision_id'),"
        " json_extract(lineage_json,'$.taf_observed_tx_c'),"
        " json_extract(lineage_json,'$.reported_high_c'),"
        " coalesce(json_extract(lineage_json,'$.prediction_root_checkpoint_id'),"
        "          json_extract(lineage_json,'$.p0_root_checkpoint_id')),"
        # P0's NGR inputs besides the ensemble runs (charter 281's receipt, stored as text).
        " json_extract(json_extract(lineage_json,'$.p0_ngr_json'),'$.deterministic'),"
        " json_extract(json_extract(lineage_json,'$.p0_ngr_json'),'$.L'),"
        " json_extract(json_extract(lineage_json,'$.p0_ngr_json'),'$.radiation_standardised'),"
        " json_extract(json_extract(lineage_json,'$.fusion_blend_json'),'$.params_computed_at_utc'),"
        # P1 MOS satellite / evidence-mode inputs (charter 285): mode switches and sky forcing shifts.
        " json_extract(lineage_json,'$.mos_bayes_evidence_mode'),"
        " json_extract(lineage_json,'$.mos_satellite_source_mode'),"
        " json_extract(lineage_json,'$.mos_satellite_selected_product'),"
        " json_extract(lineage_json,'$.mos_bayes_sky_forcing_c'),"
        " checkpoint_id,"
        " json_extract(lineage_json,'$.report_type'),"
        " CASE WHEN stage='P1' THEN json_extract(lineage_json,'$.mos_bayes_update_json') ELSE NULL END"
        " FROM basket_probability_envelope WHERE station_id=? AND event_date=?"
        " AND state='COMMITTED' AND (stage='P0' OR (stage='P1' AND posterior_version LIKE 'p0_seb_bayes_%'))"
        " ORDER BY decision_at_utc",
        (station, day),
    ).fetchall()
    # A P1 decision second replays the day's prefix: only the last of a
    # second was served (the station Bayes card's rule).
    keep: dict[tuple[str, str], tuple] = {}
    for row in rows:
        keep[(str(row[0]), str(row[1])[:19])] = row
    p1 = [k for k in keep if k[0] == "P1"]
    drop = set(sorted(p1, key=lambda k: k[1])[:-P1_TREND_MAX]) if len(p1) > P1_TREND_MAX else set()
    out = []
    before: dict[str, tuple] = {}
    before_ver: dict[str, str] = {}
    before_p1_meta: dict[str, Any] | None = None
    p0_cause_by_ckpt: dict[str, list[str]] = {}
    p0_vec_by_ckpt: dict[str, dict[str, float]] = {}
    last_p0_vec: dict[str, float] | None = None
    for key, row in sorted(keep.items(), key=lambda kv: str(kv[1][1])):
        stage, at, probs, version, center = row[0], row[1], row[2], row[3], row[4]
        why = row[5:18]
        ckpt_id = str(row[18] or "")
        rep_type = row[19]
        upd_raw = row[20]
        vec_pre = _norm(_json(probs, {}))
        p1_meta = _p1_timeline_meta(upd_raw, rep_type, why[3]) if stage == "P1" else None
        root_ckpt = str(why[4] or "") if len(why) > 4 else ""
        cause = _timeline_cause(
            stage,
            why,
            before.get(stage),
            p1_now=p1_meta,
            p1_prev=before_p1_meta if stage == "P1" else None,
            p0_root_cause=p0_cause_by_ckpt.get(root_ckpt) if (stage == "P1" and root_ckpt) else None,
        )
        prev_v = before_ver.get(stage)
        cur_v = str(version or "")
        if stage == "P1" and prev_v and cur_v and prev_v != cur_v:
            ver_note = f"模型切换 {prev_v}→{cur_v}"
            if cause in (["新报文"], ["前序阶段更新"], ["定时巡检复算（实况与物理输入未变）"]):
                cause = [ver_note]
            else:
                cause = [ver_note] + cause
        before[stage] = tuple(why)
        before_ver[stage] = cur_v
        if stage == "P0":
            if ckpt_id:
                p0_cause_by_ckpt[ckpt_id] = list(cause)
            if vec_pre:
                rounded_p0 = {k: round(v, 5) for k, v in vec_pre.items()}
                if ckpt_id:
                    p0_vec_by_ckpt[ckpt_id] = rounded_p0
                last_p0_vec = rounded_p0
        if stage == "P1":
            before_p1_meta = p1_meta
        if key in drop:
            continue
        vec = vec_pre
        stats = vector_stats(vec, axis)
        if stats is None:
            continue
        item = {"stage": stage, "at_utc": str(at), "version": version,
                "center_c": _float(center), "cause": cause,
                "vector": {k: round(v, 5) for k, v in vec.items()}, "stats": stats}
        if stage == "P1" and len(why) > 9 and why[9]:
            item["evidence_mode"] = str(why[9])
        if stage == "P1" and p1_meta is not None:
            item["p1_meta"] = {
                k: p1_meta[k]
                for k in ("ev_h", "mu_fut_c", "w_seb", "p_lock", "pi_brk", "pi_adv", "rmax_c")
                if p1_meta.get(k) is not None
            }
            if p1_meta.get("seb_vector"):
                item["seb_vector"] = p1_meta["seb_vector"]
            p0_vec_bound = p0_vec_by_ckpt.get(root_ckpt) if root_ckpt else None
            if p0_vec_bound is None:
                p0_vec_bound = last_p0_vec
            if p0_vec_bound:
                item["p0_vector"] = p0_vec_bound
        out.append(item)
    out.sort(key=lambda e: (e["at_utc"], STAGES.index(e["stage"]) if e["stage"] in STAGES else 9))
    return out


#: Short names for the ensemble systems a P0 seats.
_SYSTEM_SHORT = {"ECMWF_IFS_ENS_OPEN_PF50": "IFS", "ECMWF_AIFS_ENS_GLOBAL": "AIFS", "DWD_ICON_GLOBAL_EPS": "ICON",
                 "NOAA_GEFS_05": "GEFS", "ECCC_GEM_GLOBAL_ENS": "GEM", "NOAA_AIGEFS_OPS_025": "AIGEFS"}


def _timeline_cause(
    stage: str,
    why: Sequence[Any],
    prev: tuple | None,
    *,
    p1_now: Mapping[str, Any] | None = None,
    p1_prev: Mapping[str, Any] | None = None,
    p0_root_cause: Sequence[str] | None = None,
) -> list[str]:
    """What changed into this decision against the stage's one before (user
    2026-10-18 「曲线上增加曲线变化原因，比如模型run更新等」), read off the two
    lineages: the runs each system was read at, the TAF revision, the reported
    high, the root it was built on, and for P1 the concrete SEB physical deltas."""

    runs_now = _json(why[0], {}) or {}
    if prev is None:
        return ["当日首次决策"]
    runs_before = _json(prev[0], {}) or {}
    out = []
    for system in sorted(set(runs_now) | set(runs_before)):
        name = _SYSTEM_SHORT.get(system, system)
        a, b = runs_before.get(system), runs_now.get(system)
        if a == b:
            continue
        if b is None:
            out.append(f"{name} 退出")
        elif a is None:
            out.append(f"{name} {str(b)[11:13]}Z 入座")
        else:
            out.append(f"{name} {str(a)[11:13]}Z→{str(b)[11:13]}Z")
    if stage == "P0":
        out += _ngr_cause(why[5:9], prev[5:9])
    sat_causes: list[str] = []
    sat_sky_causes: list[str] = []
    if stage == "P1":
        raw_sat = _mos_satellite_cause(why[9:], prev[9:])
        for c in raw_sat:
            if c.startswith("天空强迫 "):
                sat_sky_causes.append(c)
            else:
                sat_causes.append(c)
        out += sat_causes
    rmax_changed = bool(stage == "P1" and why[3] != prev[3] and why[3] is not None)
    if rmax_changed:
        out.append(f"已报最高 {prev[3] if prev[3] is not None else '—'}→{why[3]}°C")
    root_changed = bool(stage != "P0" and len(why) > 4 and len(prev) > 4 and why[4] != prev[4])
    if stage == "P1" and p1_now is not None and p1_prev is not None:
        has_sky_shift = bool(sat_sky_causes)
        has_sat_event = bool(sat_causes)
        det = _p1_detailed_cause(
            p1_now,
            p1_prev,
            root_changed=root_changed,
            p0_root_cause=p0_root_cause,
            has_sat_event=has_sat_event,
            has_sky_shift=has_sky_shift,
            has_rmax_shift=rmax_changed,
        )
        if det and sat_sky_causes:
            out += [det[0]] + sat_sky_causes + det[1:]
        else:
            out += det + sat_sky_causes
    else:
        out += sat_sky_causes
        if root_changed and not out:
            out.append("前序阶段更新")
        if stage == "P1" and not out:
            out.append("新报文")
    if stage == "P0" and not out:
        out.append("同一批 run 重算")
    return out


#: Short labels for P1 MOS satellite products in timeline causes.
_SAT_PRODUCT_SHORT = {
    "jaxa_himawari_l3_swr": "Himawari",
    "eumetsat_lsa_saf_iodc": "IODC",
    "lsa_saf_iodc_mdssftd": "IODC",
    "himawari_l1b_heliosat_v1": "Himawari-L1b",
    "dwd_sis_europe_africa_v4": "DWD SIS",
    "dwd_sis_ea_v4": "DWD SIS",
    "dwd_sis_fd_v3": "DWD SIS",
    "eumetsat_lsa_saf_msg": "MSG",
    "noaa_goes_abi_dsrf": "GOES",
    "noaa_goes_abi_l2_dsrf": "GOES",
}


def _sat_product_label(code: Any) -> str:
    text = str(code or "").strip()
    if not text or text == "NONE":
        return ""
    return _SAT_PRODUCT_SHORT.get(text, text)


def _mos_satellite_cause(now: Sequence[Any], before: Sequence[Any]) -> list[str]:
    """Satellite mode transitions and sky-forcing shifts between consecutive P1 rows."""

    if len(now) < 4 or len(before) < 4:
        return []
    ev0 = str(before[0] or "").strip()
    ev1 = str(now[0] or "").strip()
    sm0 = str(before[1] or "").strip()
    sm1 = str(now[1] or "").strip()
    sp0 = _sat_product_label(before[2])
    sp1 = _sat_product_label(now[2])
    sky0, sky1 = _float(before[3]), _float(now[3])

    out: list[str] = []
    mode_changed = bool(ev0 and ev1 and ev0 != ev1)
    if mode_changed:
        if ev0 == "METAR_ONLY_NO_SAT" and ev1 == "FULL_SAT_MOS":
            src = f"，{sp1}" if sp1 else ""
            out.append(f"卫星恢复（无卫星→卫星＋报文{src}）")
        elif ev0 == "FULL_SAT_MOS" and ev1 == "METAR_ONLY_NO_SAT":
            out.append("丢星降级（卫星＋报文→无卫星）")
        else:
            out.append(f"模式 {ev0}→{ev1}")
    elif ev1 == "FULL_SAT_MOS":
        if sm0 and sm1 and sm0 != sm1:
            if sm1 == "PRIMARY_NATIVE":
                out.append(f"卫星回切原生{(' ' + sp1) if sp1 else ''}")
            elif sm1 == "FALLBACK_REPUBLISHER":
                out.append(f"卫星切备选{(' ' + sp1) if sp1 else ''}")
            elif sp0 and sp1 and sp0 != sp1:
                out.append(f"卫星源 {sp0}→{sp1}")
        elif sp0 and sp1 and sp0 != sp1:
            out.append(f"卫星源 {sp0}→{sp1}")

    if sky0 is not None and sky1 is not None:
        thresh = 0.05 if mode_changed else 0.08
        if abs(sky1 - sky0) >= thresh:
            out.append(f"天空强迫 {sky0:+.2f}→{sky1:+.2f}°C")
    return out


def _ngr_cause(now: Sequence[Any], before: Sequence[Any]) -> list[str]:
    """P0's other NGR inputs (charter 281): the ten deterministic forecasts'
    runs, the lead hour and the radiation score (user 2026-11-02 「模型没有run
    更新，为什么p0变化了呢」 -- the ensemble runs alone left these moves unnamed)."""

    if len(now) < 3 or len(before) < 3:
        return []
    out = []
    det_now, det_before = _json(now[0], {}) or {}, _json(before[0], {}) or {}
    moved = []
    for product in sorted(set(det_now) | set(det_before)):
        a = (det_before.get(product) or {}).get("run_init_utc")
        b = (det_now.get(product) or {}).get("run_init_utc")
        if a == b:
            continue
        run = lambda t, other: f"{str(t)[5:10]} {str(t)[11:13]}Z" if str(t)[:10] != str(other)[:10] else f"{str(t)[11:13]}Z"  # noqa: E731
        if b is None:
            moved.append(f"{product} 退出")
        elif a is None:
            moved.append(f"{product} {run(b, b)} 入座")
        else:
            moved.append(f"{product} {run(a, b)}→{run(b, a)}")
    if moved:
        out.append("确定性 " + "、".join(moved))
    L0, L1 = _float(before[1]), _float(now[1])
    if L0 is not None and L1 is not None and L0 != L1:
        out.append(f"提前量 {round(36 + 24 * L0)}→{round(36 + 24 * L1)} 小时")
    r0, r1 = _float(before[2]), _float(now[2])
    if r0 is not None and r1 is not None and abs(r1 - r0) >= 0.005:
        out.append(f"辐射分 {r0:+.2f}→{r1:+.2f}")
    # The station's ensemble weights refit daily (charter 199/242).
    if len(now) > 3 and len(before) > 3 and now[3] and before[3] and now[3] != before[3]:
        out.append("集合权重日拟合更新")
    return out


_WS_ROOT_UNSET = object()
_BOARD_WS_MANIFEST_CACHE: dict[str, tuple[float, tuple[int, int, int], Mapping[str, Any] | None]] = {}
_BOARD_WS_MANIFEST_TTL_SECONDS = 2.0
_MARKET_TREND_CACHE: dict[tuple[Any, str, str], dict[str, Any]] = {}
_MARKET_TREND_LOCK = threading.Lock()
_MARKET_TREND_DISK_LOADED = False
_MARKET_TREND_DISK: dict[str, list[dict[str, Any]]] = {}
_MARKET_TREND_LAST_FLUSH = 0.0
_MARKET_TREND_MAX_POINTS = 192
_MARKET_TREND_MIN_GAP_SEC = 300.0
_HOT_RUNTIME_DIR = Path("/Users/xiong/weather_hot/runtime")
MARKET_TREND_PERSIST_PATH = (
    (_HOT_RUNTIME_DIR / "market_trend_cache_v1.json")
    if _HOT_RUNTIME_DIR.is_dir()
    else (ROOT / "data" / "runtime" / "market_trend_cache_v1.json")
)


def _market_trend_load_disk() -> None:
    global _MARKET_TREND_DISK_LOADED
    if _MARKET_TREND_DISK_LOADED:
        return
    _MARKET_TREND_DISK_LOADED = True
    try:
        if not MARKET_TREND_PERSIST_PATH.is_file():
            return
        raw = json.loads(MARKET_TREND_PERSIST_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            cutoff = (datetime.now(timezone.utc).date() - timedelta(days=3)).isoformat()
            for k, v in raw.items():
                if not isinstance(k, str) or "|" not in k or not isinstance(v, list):
                    continue
                _st, ev_day = k.split("|", 1)
                if ev_day < cutoff:
                    continue
                _MARKET_TREND_DISK[k] = [p for p in v if isinstance(p, dict) and p.get("at_utc")][-_MARKET_TREND_MAX_POINTS:]
    except Exception:  # noqa: BLE001
        pass


def _market_trend_save_disk(key: str, pts: list[dict[str, Any]], *, force: bool = False) -> None:
    global _MARKET_TREND_LAST_FLUSH
    now_m = time.monotonic()
    with _MARKET_TREND_LOCK:
        _market_trend_load_disk()
        _MARKET_TREND_DISK[key] = list(pts[-_MARKET_TREND_MAX_POINTS:])
        if not force and (now_m - _MARKET_TREND_LAST_FLUSH) < 30.0:
            return
        cutoff = (datetime.now(timezone.utc).date() - timedelta(days=3)).isoformat()
        payload = {
            k: v[-_MARKET_TREND_MAX_POINTS:]
            for k, v in _MARKET_TREND_DISK.items()
            if "|" in k and k.split("|", 1)[1] >= cutoff and v
        }
        _MARKET_TREND_LAST_FLUSH = now_m
    try:
        MARKET_TREND_PERSIST_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = MARKET_TREND_PERSIST_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, MARKET_TREND_PERSIST_PATH)
    except Exception:  # noqa: BLE001
        pass


def _merge_market_trend_point(trend: list[dict[str, Any]], pt: dict[str, Any]) -> bool:
    """Append a new trend point every >=5m, or update the latest point in-place within 5m."""
    at_new = str(pt.get("at_utc") or "")
    if not at_new:
        return False
    if not trend:
        trend.append(pt)
        return True
    last = trend[-1]
    at_last = str(last.get("at_utc") or "")
    if at_new <= at_last:
        return False
    t_new = _utc(at_new)
    t_last = _utc(at_last)
    if len(trend) >= 2 and t_new is not None and t_last is not None:
        t_prev = _utc(str(trend[-2].get("at_utc") or ""))
        if t_prev is not None and (t_new - t_prev).total_seconds() < _MARKET_TREND_MIN_GAP_SEC:
            trend[-1] = pt
            return True
    elif len(trend) == 1 and t_new is not None and t_last is not None:
        if (t_new - t_last).total_seconds() < 60.0:
            trend[-1] = pt
            return True
    trend.append(pt)
    if len(trend) > _MARKET_TREND_MAX_POINTS:
        del trend[:-_MARKET_TREND_MAX_POINTS]
    return True


def _board_ws_manifest_root() -> Mapping[str, Any] | None:
    """Fast read-only WS manifest reader for the UI board (2s soft cache, skips 245k-node shape walk)."""
    try:
        from .database import resolve_target_ws_manifest  # noqa: PLC0415

        resolved = resolve_target_ws_manifest(os.environ.get("PM_TARGET_MARKET_MANIFEST") or None)
        key = str(resolved)
        now_m = time.monotonic()
        hit = _BOARD_WS_MANIFEST_CACHE.get(key)
        if hit is not None and (now_m - hit[0]) < _BOARD_WS_MANIFEST_TTL_SECONDS:
            return hit[2]
        st = resolved.stat()
        sig = (st.st_ino, st.st_mtime_ns, st.st_size)
        if hit is not None and hit[1] == sig:
            _BOARD_WS_MANIFEST_CACHE[key] = (now_m, sig, hit[2])
            return hit[2]
        if st.st_size <= 0 or st.st_size > 32 * 1024 * 1024:
            return None
        doc = json.loads(resolved.read_bytes().decode("utf-8"))
        root = doc if (isinstance(doc, Mapping) and doc.get("state") == "connected") else None
        _BOARD_WS_MANIFEST_CACHE[key] = (now_m, sig, root)
        if len(_BOARD_WS_MANIFEST_CACHE) > 4:
            _BOARD_WS_MANIFEST_CACHE.pop(next(iter(_BOARD_WS_MANIFEST_CACHE)))
        return root
    except Exception:  # noqa: BLE001
        return None


def _market(conn, station: str, day: str, axis, *, ws_root: Any = _WS_ROOT_UNSET) -> dict[str, Any]:
    from bayes_basket_target.basket_kernel.valuation_v1 import market_reference_v1  # noqa: PLC0415

    db_id = _db_identity(conn)
    mkey = (db_id, station, day)
    disk_key = f"{station}|{day}"
    use_disk = (str(db_id) == str(DEFAULT_DB) or str(db_id) == str(DEFAULT_DB.resolve()))
    cached_m = _MARKET_TREND_CACHE.get(mkey)
    disk_pts: list[dict[str, Any]] = []
    if cached_m is None and use_disk:
        with _MARKET_TREND_LOCK:
            _market_trend_load_disk()
            disk_pts = list(_MARKET_TREND_DISK.get(disk_key) or [])
    min_rowid = int(cached_m["last_rowid"]) if cached_m is not None else 0
    if min_rowid > 0:
        stamps = conn.execute(
            "SELECT rowid, observed_at FROM basket_official_ws_snapshot"
            " WHERE station_id=? AND event_date=? AND state='COMMITTED' AND rowid>? ORDER BY observed_at",
            (station, day, min_rowid),
        ).fetchall()
    else:
        stamps = conn.execute(
            "SELECT rowid, observed_at FROM basket_official_ws_snapshot"
            " WHERE station_id=? AND event_date=? AND state='COMMITTED' ORDER BY observed_at",
            (station, day),
        ).fetchall()
    had_snapshot = bool(stamps) or (cached_m is not None) or bool(disk_pts)
    trend = list(cached_m["trend"]) if cached_m is not None else list(disk_pts)
    latest = cached_m["latest"] if cached_m is not None else None
    last_slot = cached_m["last_slot"] if cached_m is not None else None
    if stamps:
        picked: list[int] = []
        for rowid, at in stamps:
            when = _utc(at)
            if when is None:
                continue
            slot = int(when.timestamp() // (MARKET_TREND_STEP_MIN * 60))
            if slot != last_slot:
                picked.append(int(rowid))
                last_slot = slot
        newest_rowid = int(stamps[-1][0])
        if newest_rowid not in picked:
            picked.append(newest_rowid)
        for start in range(0, len(picked), 200):
            chunk = picked[start:start + 200]
            for rowid, at, buckets_json, source in conn.execute(
                "SELECT rowid, observed_at, buckets_json, quote_source FROM basket_official_ws_snapshot"
                f" WHERE rowid IN ({','.join('?' * len(chunk))}) ORDER BY observed_at", chunk,
            ):
                buckets = _json(buckets_json, [])
                ref = market_reference_v1(buckets)
                if rowid == newest_rowid:
                    latest = (at, buckets, ref, source)
                if ref.get("state") != "complete":
                    continue
                vec = {str(k): float(v) for k, v in ref["vector"].items()}
                stats = vector_stats(vec, axis)
                if stats:
                    trend.append({"at_utc": str(at), "vector": {k: round(v, 5) for k, v in vec.items()},
                                  "stats": stats})
        _MARKET_TREND_CACHE[mkey] = {
            "last_rowid": newest_rowid,
            "last_slot": last_slot,
            "trend": list(trend),
            "latest": latest,
        }
        if len(_MARKET_TREND_CACHE) > 256:
            _MARKET_TREND_CACHE.pop(next(iter(_MARKET_TREND_CACHE)))
    # The book shown and priced is the WS publisher's own when it has this
    # day -- the committed snapshot is the resident's once-a-cycle copy.
    try:
        from .lane_common import _ws_manifest_root, live_ws_snapshot  # noqa: PLC0415

        root = _ws_manifest_root(None) if ws_root is _WS_ROOT_UNSET else ws_root
        live = live_ws_snapshot(
            conn, root, station_id=station, event_date=day,
            now_utc=_iso(datetime.now(timezone.utc)), include_listing_days=True,
        )
    except Exception:  # noqa: BLE001 -- no live book falls back to the snapshot
        live = None
    if live is not None:
        live_ref = market_reference_v1(live["buckets"])
        latest = (live["observed_at"], live["buckets"], live_ref, "WS_PUBLISHER_LIVE")
        if live_ref.get("state") == "complete":
            vec = {str(k): float(v) for k, v in live_ref["vector"].items()}
            stats = vector_stats(vec, axis)
            if stats:
                pt = {"at_utc": str(live["observed_at"]),
                      "vector": {k: round(v, 5) for k, v in vec.items()}, "stats": stats}
                if _merge_market_trend_point(trend, pt):
                    _MARKET_TREND_CACHE[mkey] = {
                        "last_rowid": int(cached_m["last_rowid"]) if cached_m is not None else 0,
                        "last_slot": last_slot,
                        "trend": list(trend[-_MARKET_TREND_MAX_POINTS:]),
                        "latest": latest,
                    }
                    if len(_MARKET_TREND_CACHE) > 256:
                        _MARKET_TREND_CACHE.pop(next(iter(_MARKET_TREND_CACHE)))
                    if use_disk:
                        _market_trend_save_disk(disk_key, trend)
    if latest is None:
        if not had_snapshot:
            return {"available": False, "reason": "no_ws_snapshot"}
        return {"available": False, "reason": "newest_snapshot_unreadable", "trend": trend}
    at, buckets, ref, source = latest
    book = []
    for row in buckets:
        asks = sorted(
            ((float(l["price"]), float(l["shares"])) for l in (row.get("ask_levels") or [])
             if _float(l.get("price")) and _float(l.get("shares"))),
            key=lambda x: x[0])
        bids = sorted(
            ((float(l["price"]), float(l["shares"])) for l in (row.get("bid_levels") or [])
             if _float(l.get("price")) and _float(l.get("shares"))),
            key=lambda x: -x[0])
        book.append({
            "bucket": str(row.get("bucket")), "ordinal": row.get("ordinal"),
            "best_ask": asks[0][0] if asks and row.get("ask_available", True) else None,
            "best_bid": bids[0][0] if bids else (_float(row.get("bid_price")) or None),
            "ask_levels": [[p, s] for p, s in asks],
            "bid_levels": [[p, s] for p, s in bids],
            "tick": _float(row.get("price_tick_size")),
            "min_order_size": _float(row.get("min_order_size")),
            "book_observed_at": row.get("book_observed_at"),
        })
    vec = {str(k): float(v) for k, v in (ref.get("vector") or {}).items()}
    return {
        "available": True, "observed_at_utc": str(at), "quote_source": source,
        "reference_state": ref.get("state"), "reference_reason": ref.get("reason"),
        "mid_sum": ref.get("mid_sum"), "max_spread": ref.get("max_spread"),
        "vector": {k: round(v, 5) for k, v in vec.items()},
        "stats": vector_stats(vec, axis) if vec else None,
        "book": book, "trend": trend,
    }


def _local_window(day: str, zone: ZoneInfo) -> tuple[str, str]:
    d = datetime.fromisoformat(day).date()
    start = datetime.combine(d, dtime(0), zone)
    return _iso(start), _iso(start + timedelta(days=1))


# ---------------------------------------------------------------------------
# Tropical rules (user 2026-10-18 「把热带站的规律在热带站显示评判出来」):
# docs/research/tropical_tmax_regimes_20261018.  At these stations the day's
# maximum barely moves; what moves it is when rain or thunder starts, how warm
# the morning is against the days before, and yesterday against the ten-day
# median.  The rates are that study's (IEM reports 2022-01..2026-10, held out
# by year); the market had all three by 10:00 local (its section 五), so the
# card explains the day and is never a probability.

TROPICAL_STATIONS = ("WSSS", "WMKK", "RPLL", "ZGGG")
#: The study's market check (its 五) covered these two only; RPLL and ZGGG
#: came in by its 扩站 section (user 2026-10-18 「把热带规律研究扩展到 RPLL、
#: ZGGG、ZGSZ、OEJN、MPMG、MMMX……规律成立的站才显示卡片」): extend.py, all
#: four pre-registered conditions held.  ZGSZ, MPMG and MMMX failed the
#: late-rain breakout condition, OEJN has almost no rain: no card.
TROPICAL_MARKET_CHECKED = ("WSSS", "WMKK")
#: Rain counts from this local hour on (user 2026-10-18 「只统计白天开始的降雨，
#: 夜里的残雨不算"10 点前下雨"，先用研究数据重算比例再改」): a shower before it
#: is the night's leftover; rain still falling at it counts from it.  Set
#: before sunrise (~07:00 at both) from the clock, not picked off the table:
#: daytime_rain.py shows 05/06/07 -- the night-only days read like any day at
#: WSSS (降 33% 破 24% against 31/28), mildly cool at WMKK (41/15).
TROPICAL_DAY_FROM = "06:00"
#: (cooling %, breakout %) for each reading, per station; the rain rows are
#: daytime_rain.py's 06:00 table.
TROPICAL_RATES: dict[str, dict[str, tuple[int, int]]] = {
    "WSSS": {"base": (31, 28), "rain_lt10": (62, 9), "rain_10_13": (55, 8), "rain_13_16": (23, 31),
             "rain_ge16": (12, 43), "morning_cold": (70, 4), "morning_usual": (22, 31), "morning_warm": (12, 58),
             "prev_low": (43, 18), "prev_usual": (29, 24), "prev_high": (19, 48)},
    "WMKK": {"base": (33, 28), "rain_lt10": (59, 10), "rain_10_13": (75, 3), "rain_13_16": (33, 22),
             "rain_ge16": (23, 40), "morning_cold": (61, 9), "morning_usual": (30, 29), "morning_warm": (10, 50),
             "prev_low": (46, 18), "prev_usual": (32, 24), "prev_high": (19, 49)},
    # extend.py → extend_rates.json, each station's own table.
    "RPLL": {"base": (33, 32), "rain_lt10": (59, 15), "rain_10_13": (68, 11), "rain_13_16": (37, 30),
             "rain_ge16": (24, 41), "morning_cold": (67, 7), "morning_usual": (28, 29), "morning_warm": (6, 67),
             "prev_low": (57, 15), "prev_usual": (30, 26), "prev_high": (12, 59)},
    "ZGGG": {"base": (41, 42), "rain_lt10": (65, 21), "rain_10_13": (67, 20), "rain_13_16": (43, 36),
             "rain_ge16": (28, 54), "morning_cold": (80, 9), "morning_usual": (34, 36), "morning_warm": (10, 77),
             "prev_low": (72, 12), "prev_usual": (35, 41), "prev_high": (15, 71)},
}
#: Each month's (cooling %, breakout %).
TROPICAL_MONTH_RATES: dict[str, tuple[tuple[int, int], ...]] = {
    "WSSS": ((25, 33), (22, 33), (23, 36), (32, 29), (34, 28), (36, 23), (28, 27), (31, 18), (33, 28), (31, 31),
             (38, 20), (38, 29)),
    "WMKK": ((31, 33), (31, 32), (30, 35), (31, 31), (32, 30), (43, 13), (35, 26), (29, 28), (34, 28), (30, 30),
             (38, 22), (33, 31)),
    "RPLL": ((34, 22), (25, 39), (23, 39), (18, 35), (41, 21), (42, 27), (34, 31), (32, 34), (31, 40), (40, 33),
             (29, 35), (43, 23)),
    "ZGGG": ((43, 42), (41, 48), (33, 54), (37, 50), (37, 49), (39, 45), (41, 43), (45, 34), (33, 36), (48, 30),
             (49, 35), (43, 44)),
}
_WET = re.compile(r"^[-+]?(?:VC)?(?:TS|SH)?(?:RA|DZ)|^[-+]?(?:VC)?TS")


def _wet_report(raw: str) -> bool:
    tokens = str(raw).split()
    body = tokens[:tokens.index("RMK")] if "RMK" in tokens else tokens
    return any(_WET.match(t) and not t.startswith("RE") for t in body[2:])


def _tropical_rules(conn, station: str, day: str, zone: ZoneInfo,
                    metar: Sequence[Mapping[str, Any]], now: datetime | None = None) -> dict[str, Any] | None:
    """The day read against the tropical study's rules; None elsewhere."""

    if station not in TROPICAL_STATIONS:
        return None
    # A day not begun has none of the readings: no card (D+1, D+2).
    if day > (now or datetime.now(timezone.utc)).astimezone(zone).date().isoformat():
        return None
    from .canonical_contract import FORMAL_TRUTH_LANES_SQL  # noqa: PLC0415
    from statistics import mean, median  # noqa: PLC0415

    rates = TROPICAL_RATES[station]
    d = datetime.fromisoformat(day).date()
    truth: dict[str, float] = {}
    for local_date, value in conn.execute(
        "SELECT local_date, official_tmax_c FROM calibration_station_daily_high_truth"
        f" WHERE station_id=? AND local_date>=? AND local_date<? AND source_lane IN {FORMAL_TRUTH_LANES_SQL}"
        " AND qc_status='ACCEPTED' ORDER BY revision_no",
        (station, (d - timedelta(days=15)).isoformat(), day),
    ):
        truth[str(local_date)] = round(float(value))
    # The base is the ten days before (the OOS gate's climatology); the
    # curve shows fifteen (user 2026-10-18「热带站增加一个过去15天的最高温曲线」).
    ten = [v for k, v in truth.items() if k >= (d - timedelta(days=10)).isoformat()]
    base = median(ten) if len(ten) >= 8 else None
    prev = truth.get((d - timedelta(days=1)).isoformat())
    prev_anom = None if prev is None or base is None else prev - base
    # The morning: 08–09 local today against the same hours of the ten days before.
    lo, _ = _local_window((d - timedelta(days=10)).isoformat(), zone)
    hours: dict[str, list[float]] = {}
    try:
        archive = sqlite3.connect(f"file:{ARCHIVE_DB}?mode=ro", uri=True, timeout=5)
        try:
            for at, temp in archive.execute(
                "SELECT valid_at, reported_temperature_c FROM reported_trajectory_observations"
                " WHERE station_id=? AND valid_at>=? AND valid_at<? AND reported_temperature_c IS NOT NULL",
                (station, lo[:19], _local_window(day, zone)[1][:19]),
            ):
                when = _utc(at)
                if when is None:
                    continue
                local = when.astimezone(zone)
                if local.hour in (8, 9):
                    hours.setdefault(local.date().isoformat(), []).append(float(temp))
        finally:
            archive.close()
    except sqlite3.Error:
        hours = {}
    past = [mean(v) for k, v in hours.items() if k < day]
    morning_anom = (round(mean(hours[day]) - median(past), 1)
                    if hours.get(day) and len(past) >= 6 else None)
    wet = [m for m in metar if _wet_report(m.get("raw") or "")]
    night = [m for m in wet if str(m["local"]) < TROPICAL_DAY_FROM]
    wet = [m for m in wet if str(m["local"]) >= TROPICAL_DAY_FROM]
    first_wet = wet[0]["local"] if wet else None
    first_h = None if first_wet is None else int(first_wet[:2]) + int(first_wet[3:5]) / 60
    now_local = (now or datetime.now(timezone.utc)).astimezone(zone)
    rain_before_10 = first_h is not None and first_h < 10

    def word(c: int, w: int) -> str:
        return "偏降温" if c >= w + 15 else "偏突破" if w >= c + 15 else "平常"

    if first_h is not None and first_h < 13:
        key, why = ("rain_lt10" if first_h < 10 else "rain_10_13"), f"{first_wet} 已开始下雨/雷暴"
    elif morning_anom is not None:
        key = "morning_cold" if morning_anom <= -1 else "morning_warm" if morning_anom >= 1 else "morning_usual"
        why = f"早上 8–9 点比往常 {morning_anom:+.1f}°C"
    elif prev_anom is not None:
        key = "prev_low" if prev_anom <= -1 else "prev_high" if prev_anom >= 1 else "prev_usual"
        why = f"昨天比基准 {prev_anom:+.0f}°C（早上 8–9 点报文未到）"
    else:
        key, why = "base", "没有可用信号"
    cool, warm = rates[key]
    return {
        "station_id": station, "verdict": word(cool, warm), "basis": why, "cool_pct": cool, "warm_pct": warm,
        "base_c": base, "cool_at_or_below_c": None if base is None else base - 1,
        "warm_at_or_above_c": None if base is None else base + 1,
        "prev_c": prev, "prev_anom_c": prev_anom, "morning_anom_c": morning_anom,
        "morning_due": now_local.date().isoformat() == day and now_local.hour < 10 and morning_anom is None,
        "rain_before_10": rain_before_10, "first_wet_local": first_wet,
        "night_wet_local": night[0]["local"] if night else None, "day_from_local": TROPICAL_DAY_FROM,
        "month": TROPICAL_MONTH_RATES[station][d.month - 1], "rates": rates,
        "history": [{"date": k, "tmax_c": truth[k]} for k in sorted(truth)],
        "running_high_c": _settled_high(metar),
        "research": "docs/research/tropical_tmax_regimes_20261018",
        "market_checked": station in TROPICAL_MARKET_CHECKED,
    }


#: The report's low cloud on Open-Meteo's footing (user 2026-10-19 「报文云只算
#: 云底 ≤ 3 km（约 10000 ft）的云层，与 Open-Meteo 低云口径一致」): Open-Meteo's
#: ``cloud_cover_low`` is cloud and fog up to 3 km.  Layer covers are the
#: board's own (report_explain: FEW 19%, SCT 44%, BKN 75%, OVC 100%).
LOW_CLOUD_TOP_FT = 10000
_LAYER_COVER = {"FEW": 0.19, "SCT": 0.44, "BKN": 0.75, "OVC": 1.0}
_LAYER = re.compile(r"(FEW|SCT|BKN|OVC)(\d{3}|///)(?:CB|TCU|///)?")
_VV = re.compile(r"VV(\d{3}|///)")


def _low_cloud_cover(body: Sequence[str]) -> float | None:
    """The thickest layer with its base at or below 10000 ft; vertical
    visibility (fog hiding the sky) as overcast; a clear-sky group as 0.  A
    layer whose base is not reported (///) is not counted -- its height is
    unknown.  None when the report says nothing of the sky."""

    cover, said = 0.0, False
    for t in body:
        if t in ("CAVOK", "NSC", "NCD", "SKC", "CLR"):
            said = True
        elif (m := _LAYER.fullmatch(t)):
            said = True
            if m.group(2) != "///" and int(m.group(2)) * 100 <= LOW_CLOUD_TOP_FT:
                cover = max(cover, _LAYER_COVER[m.group(1)])
        elif _VV.fullmatch(t):
            said, cover = True, 1.0
    return cover if said else None


def _settled_high(metar: Sequence[Mapping[str, Any]]) -> float | None:
    """The day's reported high over the reports that settle it (charter 276:
    a SPECI does not from its city's switch date)."""

    return max((m["temp_c"] for m in metar if m.get("temp_c") is not None and m.get("settles", True)),
               default=None)


_METAR_CACHE: dict[tuple[str, str, str, str], tuple[float, list[dict[str, Any]]]] = {}
_METAR_CACHE_TTL_SECONDS = 15.0
_METAR_PAST_DAY_TTL_SECONDS = 3600.0


def _metar(station: str, day: str, zone: ZoneInfo) -> list[dict[str, Any]]:
    ck = (str(ARCHIVE_DB), station, day, getattr(zone, "key", str(zone)))
    now_m = time.monotonic()
    hit = _METAR_CACHE.get(ck)
    if hit is not None:
        today_local = datetime.now(zone).date().isoformat()
        ttl = _METAR_PAST_DAY_TTL_SECONDS if day < today_local else _METAR_CACHE_TTL_SECONDS
        if (now_m - hit[0]) < ttl:
            return list(hit[1])
    try:
        sys.path.insert(0, str(ROOT / "scripts"))
        import report_explain as rex  # noqa: PLC0415
        archive = sqlite3.connect(f"file:{ARCHIVE_DB}?mode=ro", uri=True, timeout=5)
    except (ImportError, sqlite3.Error):
        return []
    lo, hi = _local_window(day, zone)
    try:
        rows = archive.execute(
            "SELECT valid_at, raw_text, reported_temperature_c, report_type, correction_suspected"
            " FROM reported_trajectory_observations WHERE station_id=? AND valid_at>=? AND valid_at<?"
            " AND raw_text IS NOT NULL AND raw_text<>'' ORDER BY valid_at",
            # Compared on the bare second: stored stamps carry milliseconds
            # ("...16:00:00.000Z" sorts before "...16:00:00Z"), which dropped
            # the local-midnight report from its own day.
            (station, lo[:19], hi[:19]),
        ).fetchall()
    finally:
        archive.close()
    out = []
    seen = set()
    running = None
    from .settlement_basis import report_settles  # noqa: PLC0415
    for at, raw, temp, kind, cor in rows:
        key = (str(at), str(raw))
        if key in seen:
            continue
        seen.add(key)
        parsed = rex.explain_metar(str(raw))
        t = _float(temp) if temp is not None else _float(parsed.get("temp_c"))
        # Charter 276: from a city's switch date a SPECI does not settle, so it
        # neither raises the reported high nor counts toward it here.
        settles = report_settles(station, day, parsed.get("kind") or kind)
        if t is not None and settles:
            running = t if running is None else max(running, t)
        when = _utc(at)
        tokens = str(raw).split()
        body = tokens[:tokens.index("RMK")] if "RMK" in tokens else tokens
        vis = 10000.0 if "CAVOK" in body else next(
            (float(t) for t in body[2:8] if len(t) == 4 and t.isdigit()), None)
        # Observed rain (user 2026-10-09「云雨 · 逐小时降水预报：增加实时的数据显示」):
        # US ASOS reports the last hour's amount in its remarks as Pnnnn
        # (hundredths of an inch; P0000 a trace); recent rain since the last
        # report as RE groups.  Nothing is inferred where neither is reported.
        remarks = tokens[tokens.index("RMK") + 1:] if "RMK" in tokens else []
        p_group = next((t for t in remarks if re.fullmatch(r"P\d{4}", t)), None)
        # Taiwan's CAA writes the amount in millimetres: "RA AMT 2.6MM".
        amount = re.search(r"\bAMT (\d+(?:\.\d+)?)MM\b", " ".join(remarks))
        recent = [t for t in body if re.fullmatch(r"RE(?:SH|TS|FZ)?(?:RA|DZ|SN|GR|GS|PL|UP)+", t)]
        out.append({
            "valid_at_utc": str(at),
            "local": when.astimezone(zone).strftime("%H:%M") if when else "",
            "raw": str(raw), "kind": parsed.get("kind") or kind, "settles": settles,
            "clouds": [t for t in body if t[:3] in ("FEW", "SCT", "BKN", "OVC", "VV/")
                       or t in ("CAVOK", "NSC", "NCD", "SKC", "CLR")],
            "visibility_m": vis,
            "correction_suspected": bool(cor),
            "temp_c": t, "dew_c": _float(parsed.get("dew_c")),
            "cloud_cover": _float(parsed.get("cover")),
            "cloud_cover_low": _low_cloud_cover(body),
            "wind_mps": _float(parsed.get("wind_mps")),
            "precip": bool(parsed.get("precip")),
            "weathers": parsed.get("weathers") or [],
            "recent_precip": recent,
            "precip_1h_mm": (round(int(p_group[1:]) * 0.254, 2) if p_group is not None
                             else float(amount.group(1)) if amount else None),
            "precip_1h_trace": p_group == "P0000",
            "running_high_c": running,
            # The table's groups, each raw code with a few words (user
            # 2026-10-10「metar改为表格形式，拆分报文及对应简要说明和趋势」).
            "groups": rex.metar_groups(str(raw)),
        })
    _METAR_CACHE[ck] = (time.monotonic(), list(out))
    if len(_METAR_CACHE) > 512:
        _METAR_CACHE.pop(next(iter(_METAR_CACHE)))
    return out


# ---------------------------------------------------------------------------
# 逐小时云与辐射：实况对预报 (user 2026-10-07「实况观测的云和辐射对比预测的差异
# 在哪里，标注出来」).  The forecast is Open-Meteo's hourly model output -- an
# aggregator republisher, read here for display only, nothing downstream
# reads it -- in two versions: the newest run and the one issued a day
# before.  The airport does not measure radiation, so the "observed" side is
# inferred from the report's cloud and the sun's height: clear-sky GHI
# (Haurwitz) x (1 - 0.75 N^3.4) (Kasten-Czeplak), N the reported cover.  A
# METAR reports the low layers only (CAVOK/NSC: nothing below 1,500 m), so
# it is compared with the forecast's LOW cloud, and the inferred radiation
# is an upper bound under high cloud.

FORECAST_CACHE_SECONDS = 1800.0
CLOSED_DAY_CACHE_SECONDS = 6 * 3600.0
# Every station's best_match pulled once an hour (user 2026-10-27 「best_match每个小时都要去拉取一次」,
# bayes_basket_target/best_match_hourly.py): each pull is kept on disk, so a board opened within
# the hour reads it instead of asking again.
BEST_MATCH_DIR = ROOT / "data" / "runtime" / "best_match_hourly"
BEST_MATCH_DISK_SECONDS = 3600.0
_FORECAST_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
OPEN_METEO_PREVIOUS_RUNS = "https://previous-runs-api.open-meteo.com/v1/forecast"
# The forecast call shares the egress address's daily allowance with the
# relay lanes (2026-10-11: a research pull spent the day at 09:41Z and this
# panel read 「HTTP Error 429: Too Many Requests」 until midnight).  It is
# charged to its own lane of the shared ledger (open_meteo_quota), so the
# board's spend is counted and bounded, and a spent day is answered from the
# ledger without a request.  The board never marks the day spent for the
# production lanes; a daily refusal it meets itself is held here, in process,
# until the next UTC midnight or one cache period, whichever is sooner.
QUOTA_LANE = "station_day_board"
# A reader recomputing closed days through this module charges its own lane
# (2026-10-23: the estimate-hit readings' MOS recompute and a convergence study
# spent the board's 500 by 07:35Z and the live MOS card went blank).
quota_lane: ContextVar[str] = ContextVar("station_day_board_quota_lane", default=QUOTA_LANE)
# Bulk static snapshot exporters (publish_vercel_dashboard.py) read on-disk
# caches written by best_match_hourly / live views without spending the
# interactive dashboard's daily Open-Meteo budget (2026-12-02: 48-station
# 2-hourly exports exhausted station_day_board and station_day_board_aerosol
# 500/500).
open_meteo_cache_only: ContextVar[bool] = ContextVar(
    "station_day_board_open_meteo_cache_only", default=False
)
_DAY_REFUSED_UNTIL: list[str] = []
# A concurrency / per-minute refusal is asked again this many times in all.
MINUTE_REFUSAL_ATTEMPTS = 3
# Measured sunshine (user 2026-10-09「实况日照数据源是什么？感觉有点高了」): the
# METAR-inferred figure read 483-807 W/m2 at ZUUU 10-09 10-13h against a
# satellite 83-254 -- the report sees only low cloud, and haze and the
# clean-air clear-sky model add more.  The geostationary products below
# (Open-Meteo's satellite archive, a republisher: board only) are measured
# irradiance; the product follows the longitude the way the 2026-10-07 source
# check picked it per station.  West of 60W none is real (the default there
# is forecast-filled); those stations read NOAA's own GOES DSR instead
# (goes_surface_radiation, user ruling「全部都用卫星实测日照」).
OPEN_METEO_SATELLITE = "https://satellite-api.open-meteo.com/v1/archive"
SATELLITE_CACHE_SECONDS = 180.0
SATELLITE_SNAP_DIR = ROOT / "data" / "runtime" / "board_satellite_cache"
_SATELLITE_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
SATELLITE_PRODUCTS = {
    # East of 90E the column reads JAXA's own copy of the product it used to
    # read here republished (user 2026-10-15 「接入：http://hokusai.eorc.jaxa.jp/」,
    # jaxa_ptree_radiation): same quantity, official source, about 45 minutes
    # sooner.
    "jaxa_ptree_himawari": "JAXA Himawari（P-Tree 官方）",
    "lsa_saf_iodc_mdssftd": "EUMETSAT 印度洋 IODC（LSA SAF 官方原生）",
    "himawari_l1b_heliosat_v1": "Himawari-9 L1b 物理反演（NOAA AWS）",
    "eumetsat_lsa_saf_iodc": "EUMETSAT 印度洋（IODC）",
    "dwd_sis_ea_v4": "DWD SIS 欧洲/非洲（官方原生）",
    "dwd_sis_fd_v3": "DWD SIS 全圆盘（官方原生）",
    "dwd_sis_europe_africa_v4": "DWD SIS 欧洲/非洲",
    "eumetsat_lsa_saf_msg": "EUMETSAT MSG",
    "noaa_goes_dsr": "NOAA GOES-19/18 DSR",
}


#: How each source reaches the board and how late an hour lands.
SATELLITE_VIA = {
    "jaxa_ptree_himawari": "JAXA P-Tree 官方，整点后约 15 分钟",
    "lsa_saf_iodc_mdssftd": "EUMETSAT LSA SAF 官方原生，整点后约 20–35 分钟",
    "himawari_l1b_heliosat_v1": "NOAA AWS Himawari-9 L1b（Heliosat-2 六帧全取均值），整点后约 10–15 分钟",
    "dwd_sis_ea_v4": "DWD Open Data 官方原生，整点后约 15–25 分钟",
    "dwd_sis_fd_v3": "DWD Open Data 官方原生，整点后约 10–20 分钟",
    "noaa_goes_dsr": "NOAA 官方（全 6 帧 10 分钟均值），整点后约 20–25 分钟",
}
SATELLITE_VIA_DEFAULT = "经 Open-Meteo 转发，约晚 1 小时"
_FALLBACK_PRIMARY_NAMES: dict[str, tuple[str, str]] = {
    "jaxa_ptree_himawari": ("JAXA", "JAXA P-Tree"),
    "himawari_l1b_heliosat_v1": ("Himawari-9 L1b", "NOAA AWS Himawari-9 L1b"),
    "lsa_saf_iodc_mdssftd": ("LSA SAF 原生", "EUMETSAT LSA SAF 原生"),
    "dwd_sis_ea_v4": ("DWD 原生", "DWD Open Data 原生"),
    "dwd_sis_fd_v3": ("DWD 原生", "DWD Open Data 原生"),
    "noaa_goes_dsr": ("GOES 原生", "NOAA GOES-19/18 原生"),
}


def _satellite_product(lon: float) -> str | None:
    if lon >= 90.0 or lon <= -150.0:
        return "jaxa_ptree_himawari"
    if lon >= 45.0:
        return "eumetsat_lsa_saf_iodc"
    if lon >= -20.0:
        return "dwd_sis_europe_africa_v4"
    if lon >= -60.0:
        return "eumetsat_lsa_saf_msg"
    return None
CLOUD_DIFF = 0.375          # three oktas
RADIATION_DIFF_FRAC = 0.08
RADIATION_DIFF_MIN_WM2 = 50.0
TEMP_DIFF_C = 1.0
HAZE_VISIBILITY_M = 8000.0
# The per-variable ΔT lines (sun, low cloud, dew point, humidity, wind) are
# retired (user 2026-10-21 「其他卡片不再拟合温度……只对比实况vs预报的数值」): the
# composite card carries how each pulls the maximum.  Their research dirs and
# fits stay as records; the M3 evaluator still reads the sun and humidity
# fits as its baseline arms.
def polar_wind_component(direction_deg: float | None, speed_mps: float | None, lat: float) -> float | None:
    """The wind's component from the pole, m/s: northerly in the north and
    southerly in the south positive, equatorward negative, east-west 0
    (熊先生 2026-10-19 「北风好像才降温？」).  Calm is 0; a variable (or
    unknown) direction with wind is None."""

    import math  # noqa: PLC0415

    if speed_mps is None:
        return None
    if speed_mps == 0:
        return 0.0
    if direction_deg is None:
        return None
    return round(float(speed_mps) * math.cos(math.radians(float(direction_deg))) * (1.0 if lat >= 0 else -1.0), 3)


def relative_humidity(temp_c: float | None, dew_c: float | None) -> float | None:
    """Relative humidity (%) from temperature and dew point, Magnus over water
    (6.112 hPa, 17.62, 243.12 °C); None without both."""

    import math  # noqa: PLC0415

    if temp_c is None or dew_c is None:
        return None
    es = lambda t: 6.112 * math.exp(17.62 * t / (243.12 + t))  # noqa: E731
    return round(min(100.0, 100.0 * es(float(dew_c)) / es(float(temp_c))), 1)


# Composite ΔT (user 2026-10-21 「用分站的合成 ΔT 卡……分项显示气温差、湿度、日照等
# 贡献，只上看板」, then 「别替换，增加」): arm ⑥ of the M3 protocol
# (docs/research/tmax_physics_m3_eval_20261021, judgement d344a979), one line per
# last measured hour 9..17 and station.  Each feature is the fit's own: report
# against the day-ahead forecast (``*_d1``), measured shortwave against the
# day-ahead one.  The parts add up to the total with the station's bias.
COMPOSITE_TMAX_SHIFT_PATH = ROOT / "config" / "ui" / "tmax_composite_shift_v1.json"
# The daily refresh's newest refit (scripts/tmax_composite_daily.sh) first;
# the committed fit when there is none yet.
COMPOSITE_TMAX_SHIFT_RUNTIME = ROOT / "data" / "runtime" / "tmax_composite" / "tmax_composite_shift_v1.json"
COMPOSITE_TMAX_SHIFT_METAR_ONLY_PATH = ROOT / "config" / "ui" / "tmax_composite_shift_metar_only_v1.json"
COMPOSITE_TMAX_SHIFT_METAR_ONLY_RUNTIME = ROOT / "data" / "runtime" / "tmax_composite" / "tmax_composite_shift_metar_only_v1.json"
COMPOSITE_TMAX_SHIFT_NATIVE_V4_PATH = ROOT / "config" / "ui" / "tmax_composite_shift_native_v4.json"
COMPOSITE_TMAX_SHIFT_NATIVE_METAR_ONLY_V4_PATH = ROOT / "config" / "ui" / "tmax_composite_shift_native_metar_only_v4.json"
COMPOSITE_TMAX_SHIFT_NATIVE_V5_PATH = ROOT / "config" / "ui" / "tmax_composite_shift_native_v5.json"
COMPOSITE_TMAX_SHIFT_NATIVE_METAR_ONLY_V5_PATH = ROOT / "config" / "ui" / "tmax_composite_shift_native_metar_only_v5.json"
COMPOSITE_TMAX_SHIFT_NATIVE_V7_PATH = ROOT / "config" / "ui" / "tmax_composite_shift_native_v7.json"
COMPOSITE_TMAX_SHIFT_NATIVE_METAR_ONLY_V7_PATH = ROOT / "config" / "ui" / "tmax_composite_shift_native_metar_only_v7.json"
COMPOSITE_TMAX_SHIFT_NATIVE_V10_PATH = ROOT / "config" / "ui" / "tmax_composite_shift_native_v10.json"
COMPOSITE_TMAX_SHIFT_NATIVE_METAR_ONLY_V10_PATH = ROOT / "config" / "ui" / "tmax_composite_shift_native_metar_only_v10.json"
COMPOSITE_FORWARD_PATH = ROOT / "data" / "runtime" / "tmax_composite" / "forward_summary.json"
COMPOSITE_FIRST_HOUR = 6
SAT_SUBSAT_LON_DEG = {
    "jaxa_ptree_himawari": 140.7,
    "lsa_saf_iodc_mdssftd": 45.5,
    "himawari_l1b_heliosat_v1": 140.7,
    "eumetsat_lsa_saf_iodc": 45.5,
    "eumetsat_lsa_saf_msg": 0.0,
    "dwd_sis_europe_africa_v4": 0.0,
    "dwd_sis_ea_v4": 0.0,
    "dwd_sis_fd_v3": 0.0,
}
SAT_LIMB_VZA_WARN_DEG = 70.0


def _sat_viewing_zenith_deg(lat: float, lon: float, product: str | None) -> float | None:
    """Geostationary viewing zenith angle (deg) from (lat, lon) to the named satellite."""

    prod_s = str(product or "")
    if prod_s in ("noaa_goes_dsr", "noaa_goes_abi_l2_dsrf"):
        sat_lon: float | None = -137.2 if (lon < -110.0 or lon > 150.0) else -75.2
    else:
        sat_lon = SAT_SUBSAT_LON_DEG.get(prod_s)
    if sat_lon is None:
        return None
    re_km, rs_km = 6371.0, 42164.0
    lat_r = math.radians(float(lat))
    dlon_r = math.radians(float(lon) - sat_lon)
    cos_g = math.cos(lat_r) * math.cos(dlon_r)
    sin_g = math.sqrt(max(0.0, 1.0 - cos_g * cos_g))
    elev_deg = math.degrees(math.atan2(cos_g - re_km / rs_km, sin_g))
    return round(90.0 - elev_deg, 1)
# Low cloud and sunshine ahead at 9..17 h (PROTOCOL_M13, user 2026-11-06 「日照/辐射和低云对于温度的影响最大」;
# reading_m13: weights x2/x3 were worse, MAE +0.006/+0.023 C; low cloud + sunshine ahead -0.0046 C, 95% [-0.0059, -0.0032]).
LOW_CLOUD_FT = 6500.0
LOW_CLOUD_COVER = {"FEW": 1.5, "SCT": 3.5, "BKN": 6.0, "OVC": 8.0, "VV": 8.0}


def low_cloud_fraction(layers: Sequence[Any] | None) -> float:
    """The largest cover of the layers based at or under 6500 ft, in eighths / 8: METAR groups
    ("BKN033", "VV002") or [cover, base_ft] pairs; 0 for none, NSC/CLR/CAVOK or unknown."""

    frac = 0.0
    for layer in layers or []:
        if isinstance(layer, str):
            m = re.match(r"^(FEW|SCT|BKN|OVC|VV)(\d{3})", layer)
            cover, base = (m.group(1), int(m.group(2)) * 100.0) if m else (None, None)
        else:
            cover, base = (layer[0], layer[1]) if len(layer) > 1 else (None, None)
        if cover in LOW_CLOUD_COVER and base is not None and float(base) <= LOW_CLOUD_FT:
            frac = max(frac, LOW_CLOUD_COVER[cover] / 8.0)
    return frac


def eff_cloud_fraction(layers: Sequence[Any] | None) -> float:
    """Altitude-weighted effective optical cloud cover matching awc_meteorology.mos_eff_cloud_proxy:
    <=6500ft weight 1.0, <=15000ft weight 0.75, >15000ft weight 0.35."""

    frac = 0.0
    for layer in layers or []:
        if isinstance(layer, str):
            m = re.match(r"^(FEW|SCT|BKN|OVC|VV)(\d{3})", layer)
            cover, base = (m.group(1), int(m.group(2)) * 100.0) if m else (None, None)
        else:
            cover, base = (layer[0], layer[1]) if len(layer) > 1 else (None, None)
        if cover in LOW_CLOUD_COVER and base is not None:
            b_ft = float(base)
            w = 1.0 if b_ft <= 6500.0 else (0.75 if b_ft <= 15000.0 else 0.35)
            frac = max(frac, (LOW_CLOUD_COVER[cover] / 8.0) * w)
    return frac


def optical_obscuration_fraction(weathers: Sequence[Any] | None, visibility_m: float | None) -> float:
    """Optical aerosol/fog/mist/haze obscuration proxy in [0, 1] matching awc_meteorology."""

    wx_str = " ".join(str(t).upper() for t in (weathers or []))
    score = 0.0
    if "FG" in wx_str:
        score = max(score, 1.0)
    elif any(k in wx_str for k in ("BR", "HZ", "FU", "DU", "SA", "VA")):
        score = max(score, 0.6)
    if visibility_m is not None:
        v = float(visibility_m)
        if v < 1000.0:
            score = max(score, 1.0)
        elif v < 3000.0:
            score = max(score, 0.75)
        elif v < 5000.0:
            score = max(score, 0.5)
        elif v < 8000.0:
            score = max(score, 0.25)
    return score


def sun_ahead(sw_obs: Sequence[float | None], sw_fc: Sequence[float | None], H: int) -> float:
    """06..17 h arrays: at the newest hour <= H whose day-ahead shortwave is over 50 W/m2, measured/forecast
    (clipped 0..1.5) minus 1, times the day-ahead shortwave energy of H+1..17 h (MJ/m2): what the rest of
    the day loses (gains) if this hour's sky holds."""

    k = None
    for h in range(min(H, 17), COMPOSITE_FIRST_HOUR - 1, -1):
        f, o = sw_fc[h - COMPOSITE_FIRST_HOUR], sw_obs[h - COMPOSITE_FIRST_HOUR]
        if f is not None and f > 50 and o is not None:
            k = h
            break
    if k is None:
        return 0.0
    ratio = min(max(sw_obs[k - COMPOSITE_FIRST_HOUR] / sw_fc[k - COMPOSITE_FIRST_HOUR], 0.0), 1.5)
    rest = sum(v for v in sw_fc[H + 1 - COMPOSITE_FIRST_HOUR:] if v is not None) * 0.0036 if H < 17 else 0.0
    return (ratio - 1.0) * rest
# Night and early-morning intercepts that follow recent days (PROTOCOL_M12, user 2026-11-06
# 「为什么观测更新型 MOS 的夜间……几乎都是在"暖侧"，重新拟合夜间清晨的数据」): the whole-window
# intercept is what 0..8 h read almost alone, and it ran +0.12 C warm out of sample; EW30 cut
# the MAE 1.144 -> 1.079 C; EW7 since M16 (2026-11-13, 1.088 -> 1.077 C at the store's 3-day lag).  Written daily by night_icpt.py, keyed by the first day it may serve.
COMPOSITE_NIGHT_ICPT_PATH = ROOT / "data" / "runtime" / "tmax_composite" / "night_icpt_v1.json"
# M17 (2026-11-13): 9..23 h as well, the weighted median of the card's recent errors (MAE 0.422 -> 0.396 C).
COMPOSITE_NIGHT_HOURS = range(0, 24)


_NIGHT_ICPT_CACHE: dict[str, Any] = {"mtime": None, "entries": {}}


def yday_error_c(station: str, lat: float, lon: float, day: str, zone: ZoneInfo) -> float | None:
    """Yesterday's settled high minus yesterday's day-ahead forecast maximum (M18), from what is on this
    machine only: the report archive and the hourly pull's snapshot of that day.  None without both whole."""

    prev = (datetime.fromisoformat(day).date() - timedelta(days=1)).isoformat()
    try:
        hourly = json.loads(_best_match_snapshot((f"{lat:.3f},{lon:.3f}", prev)).read_text(encoding="utf-8")).get("hourly") or {}
    except (OSError, ValueError):
        return None
    d1 = [_float(v) for v in hourly.get("temperature_2m_previous_day1") or []]
    high = _settled_high(_metar(station, prev, zone))
    if len(d1) < 24 or any(v is None for v in d1) or high is None:
        return None
    return float(high) - max(d1)


def with_night_intercepts(fit: Mapping[str, Any], station: str, day: str | None,
                          yday_error: float | None = None) -> Mapping[str, Any]:
    """``fit`` with ``station``'s recent-following intercepts (0..8 h M12/M16, 9..23 h M17) from the newest night entry keyed on or
    before ``day`` and computed on this fit's coefficients (an entry reads only days before
    its key); unchanged without one."""

    if not day:
        return fit
    try:
        mtime = COMPOSITE_NIGHT_ICPT_PATH.stat().st_mtime_ns
        if _NIGHT_ICPT_CACHE["mtime"] != mtime:
            _NIGHT_ICPT_CACHE.update(mtime=mtime, entries=json.loads(
                COMPOSITE_NIGHT_ICPT_PATH.read_text(encoding="utf-8")).get("entries") or {})
    except (OSError, ValueError):
        return fit
    entries = _NIGHT_ICPT_CACHE["entries"]
    version = fit.get("version") or str(fit.get("fitted_at_utc") or "").replace(":", "").replace("-", "")
    keys = [k for k, v in entries.items() if k <= day and v.get("fit_version") == version
            and station in (v.get("stations") or {})]
    if not keys:
        return fit
    key = max(keys)
    own = entries[key]["stations"][station]
    # M18 (reading_m18_20261113*): at 0..8 h, beta x yesterday's maximum error against the station's recent
    # mean error, capped (MAE 1.071 -> 1.047 C).  Folded into the intercept; 0 without yesterday's error.
    ar = entries[key].get("ar") or {}
    mean = (ar.get("ymean") or {}).get(station)
    cap = float(ar.get("cap_c") or 0.0)
    dev = None if yday_error is None or mean is None else max(-cap, min(cap, float(yday_error) - float(mean)))
    by_hour = dict(fit.get("by_hour") or {})
    for h in COMPOSITE_NIGHT_HOURS:
        line = by_hour.get(str(h))
        if not line or str(h) not in own or station not in (line.get("stations") or {}):
            continue
        stations = dict(line["stations"])
        yday = 0.0 if dev is None else float((ar.get("beta") or {}).get(str(h), 0.0)) * dev
        stations[station] = {**stations[station], "icpt_c": round(own[str(h)] + yday, 4),
                             "icpt_whole_window_c": stations[station]["icpt_c"], "icpt_night_entry": key,
                             "icpt_yday_c": round(yday, 4)}
        by_hour[str(h)] = {**line, "stations": stations}
    return {**fit, "by_hour": by_hour}


def _composite_at(by_hour: Mapping[int, Mapping[str, Any]], station: str, fit: Mapping[str, Any],
                  H: int, *, temp_fc_key: str = "temp_c_d1",
                  include_intra_hour_max: bool = False) -> dict[str, Any] | None:
    """The composite as of hour H: reports, satellite and day-ahead forecast
    up to H only (what the card read at H); None when 06..H shortwave is not
    whole for a satellite-dependent model."""

    import math  # noqa: PLC0415

    line = fit["by_hour"][str(H)]
    names = line.get("features") or fit.get("features") or []
    sky_line = (fit.get("sky_by_hour") or {}).get(str(H))
    sky_names = list(sky_line.get("features") or []) if isinstance(sky_line, Mapping) else []
    all_names = set(names) | set(sky_names)
    needs_sat = bool(all_names & {"sw", "phys", "phys_pers", "sw_ratio_anom", "sunahead", "sat_sw_abs", "sw_jump"})
    allow_sat_lag = int(fit.get("allow_sat_lag_hours") or 0)
    # Sunshine 06..H, held at 06..17 after 17 h (PROTOCOL_M7); none through 6 h,
    # the sunrise hour counting as night (PROTOCOL_M10). With allow_sat_lag_hours > 0
    # (v10 partial-lag decoupling), accept continuous 06..H_sat when H_sat >= min(H,17)-lag.
    full_span = list(range(COMPOSITE_FIRST_HOUR, min(H, 17) + 1)) if H > 6 and needs_sat else []
    swobs_map: dict[int, float] = {}
    sw_lag_hours = 0
    if needs_sat and full_span:
        sat_target_end = full_span[-1]
        sat_min_end = max(COMPOSITE_FIRST_HOUR, sat_target_end - allow_sat_lag) if allow_sat_lag > 0 else sat_target_end
        for h_s in full_span:
            ov = by_hour.get(h_s, {}).get("sat_sw_wm2")
            fv = (by_hour.get(h_s, {}).get("forecast") or {}).get("sw_d1")
            if fv is None:
                return None
            if ov is None:
                if allow_sat_lag > 0 and h_s > sat_min_end and (h_s - 1) in swobs_map:
                    break
                return None
            swobs_map[h_s] = float(ov)
        if not swobs_map:
            return None
        sw_lag_hours = sat_target_end - max(swobs_map)
    span = [h_s for h_s in full_span if h_s in swobs_map]
    sw_obs = [swobs_map[h_s] for h_s in span]
    sw_fc = [float((by_hour.get(h_s, {}).get("forecast") or {}).get("sw_d1")) for h_s in span]
    # 9..17 h read reports from 06 h (M3); 0..8 h from 00 h (PROTOCOL_M6).
    first_report = COMPOSITE_FIRST_HOUR if H >= 9 else 0

    def newest(obs_key: str, fc_key: str) -> float | None:
        for h in range(H, first_report - 1, -1):
            r = by_hour.get(h) or {}
            o, f = (r.get("obs") or {}).get(obs_key), (r.get("forecast") or {}).get(fc_key)
            if o is not None and f is not None:
                return float(o) - float(f)
        return None

    rh = newest("rh_pct", "rh_pct_d1")
    x = {
        "sw": max(-300.0, min(300.0, sum(o - f for o, f in zip(sw_obs, sw_fc)) / len(sw_obs))) if sw_obs else 0.0,
        "rh": None if rh is None else max(-20.0, min(20.0, rh)),
        "dew": newest("dew_c", "dew_c_d1"),
        "wind": newest("wind_mps", "wind_mps_d1"),
        "tdev": newest("temp_c", temp_fc_key),
        "rain": float(sum(1 for h in range(first_report, H + 1) if ((by_hour.get(h) or {}).get("obs") or {}).get("precip"))),
    }
    phys = fit.get("phys") or {}
    peak = int(phys.get("peak_hour", 15))
    station_c = float((phys.get("c") or {}).get(station, phys.get("fleet_c", 0.0)))
    if needs_sat:
        fc_all = [(by_hour.get(h, {}).get("forecast") or {}).get("sw_d1") for h in range(COMPOSITE_FIRST_HOUR, peak + 1)]
        if any(v is None for v in fc_all):
            return None
        mixed = [(swobs_map[h] if (6 < H and h in swobs_map and h <= min(H, 17)) else float(fc_all[h - COMPOSITE_FIRST_HOUR]))
                 for h in range(COMPOSITE_FIRST_HOUR, peak + 1)]
        x["phys"] = 0.0 if H <= 6 else station_c * (math.sqrt(max(0.0036 * sum(mixed), 0.0)) - math.sqrt(max(0.0036 * sum(float(v) for v in fc_all), 0.0)))
    else:
        x["phys"] = 0.0
    if "phys_pers" in all_names or "sw_ratio_anom" in all_names:
        if "sw_ratio_anom" in all_names:
            obs_sum = sum(sw_obs)
            fc_sum = sum(sw_fc)
            x["sw_ratio_anom"] = max(-1.0, min(0.8, (obs_sum - fc_sum) / max(fc_sum, 150.0))) if (H > 6 and fc_sum >= 60.0) else 0.0
        if "phys_pers" in all_names:
            obs_end = max((h_p for h_p in swobs_map if h_p <= peak), default=None)
            if H <= 6 or obs_end is None:
                x["phys_pers"] = 0.0
            else:
                rec_o = sum(swobs_map[h_p] for h_p in range(max(COMPOSITE_FIRST_HOUR, obs_end - 1), obs_end + 1)
                            if h_p in swobs_map and (by_hour.get(h_p, {}).get("forecast") or {}).get("sw_d1") is not None)
                rec_f = sum(float((by_hour.get(h_p, {}).get("forecast") or {}).get("sw_d1"))
                            for h_p in range(max(COMPOSITE_FIRST_HOUR, obs_end - 1), obs_end + 1)
                            if h_p in swobs_map and (by_hour.get(h_p, {}).get("forecast") or {}).get("sw_d1") is not None)
                rel_anom = max(-0.85, min(0.60, rec_o / rec_f - 1.0)) if rec_f >= 50.0 else 0.0
                q_fc = 0.0
                q_proj = 0.0
                for h_p in range(COMPOSITE_FIRST_HOUR, peak + 1):
                    fv_raw = (by_hour.get(h_p, {}).get("forecast") or {}).get("sw_d1")
                    f_val = float(fv_raw) if fv_raw is not None else 0.0
                    q_fc += f_val
                    if h_p <= obs_end and h_p in swobs_map:
                        q_proj += swobs_map[h_p]
                    elif h_p > obs_end:
                        q_proj += max(0.0, f_val * (1.0 + (0.65 ** (h_p - obs_end)) * rel_anom))
                    else:
                        q_proj += f_val
                raw_pers = station_c * (math.sqrt(max(0.0036 * q_proj, 0.0)) - math.sqrt(max(0.0036 * q_fc, 0.0)))
                x["phys_pers"] = max(-8.0, min(8.0, raw_pers))
    if all_names & {"cloud_surplus_sw", "mid_cloud_obs", "obsc_clear", "bowen_wet"}:
        sw_day_vals = [
            float((by_hour.get(h_s, {}).get("forecast") or {}).get("sw_d1"))
            for h_s in range(COMPOSITE_FIRST_HOUR, 16)
            if (by_hour.get(h_s, {}).get("forecast") or {}).get("sw_d1") is not None
        ]
        sw_day_scale = max(0.2, min(1.8, sum(sw_day_vals) / 3000.0)) if sw_day_vals else 0.5
        if "mid_cloud_obs" in all_names:
            ob_h = (by_hour.get(H) or {}).get("obs") or {}
            if 7 <= H <= 17 and ob_h:
                co = float(ob_h["eff_cloud_frac"]) if ob_h.get("eff_cloud_frac") is not None else eff_cloud_fraction(ob_h.get("clouds"))
                lo = float(ob_h["low_cloud_frac"]) if ob_h.get("low_cloud_frac") is not None else low_cloud_fraction(ob_h.get("clouds"))
                x["mid_cloud_obs"] = max(0.0, min(1.0, max(0.0, co - lo)))
            else:
                x["mid_cloud_obs"] = 0.0
        if "cloud_surplus_sw" in all_names:
            surps = []
            if 7 <= H <= 17:
                for h_c in range(max(COMPOSITE_FIRST_HOUR, H - 3), min(H, 17) + 1):
                    ob_c = (by_hour.get(h_c) or {}).get("obs")
                    cf_pct = ((by_hour.get(h_c) or {}).get("forecast") or {}).get("cloud_d1")
                    if ob_c and cf_pct is not None:
                        co = float(ob_c["eff_cloud_frac"]) if ob_c.get("eff_cloud_frac") is not None else eff_cloud_fraction(ob_c.get("clouds"))
                        surps.append(max(0.0, co - float(cf_pct) / 100.0))
            x["cloud_surplus_sw"] = max(0.0, min(1.8, (sum(surps) / len(surps)) * sw_day_scale)) if surps else 0.0
        if "obsc_clear" in all_names:
            ob_vals = []
            if 7 <= H <= 17:
                for h_o in range(max(COMPOSITE_FIRST_HOUR, H - 2), min(H, 17) + 1):
                    ob_o = (by_hour.get(h_o) or {}).get("obs")
                    if ob_o:
                        obsc = (
                            float(ob_o["optical_obscuration"])
                            if ob_o.get("optical_obscuration") is not None
                            else optical_obscuration_fraction(ob_o.get("weathers"), ob_o.get("visibility_m"))
                        )
                        cf_pct = ((by_hour.get(h_o) or {}).get("forecast") or {}).get("cloud_d1")
                        cf_frac = float(cf_pct) / 100.0 if cf_pct is not None else 0.5
                        ob_vals.append(obsc * (1.0 - 0.6 * cf_frac))
            x["obsc_clear"] = max(0.0, min(1.8, (sum(ob_vals) / len(ob_vals)) * sw_day_scale)) if ob_vals else 0.0
        if "bowen_wet" in all_names:
            wet_vals = []
            if 7 <= H <= 16:
                for h_w in range(COMPOSITE_FIRST_HOUR, min(H, 17) + 1):
                    ob_w = (by_hour.get(h_w) or {}).get("obs")
                    if ob_w is not None and ob_w.get("precip") is not None:
                        wet_vals.append(1.0 if ob_w.get("precip") else 0.0)
            x["bowen_wet"] = max(0.0, min(1.8, (sum(wet_vals) / len(wet_vals)) * sw_day_scale)) if wet_vals else 0.0
    own = (line.get("stations") or {}).get(station)
    coef = own["coef"] if own else line["fleet_coef"]
    bias = float(own["icpt_c"]) if own else 0.0
    # An hour may carry its own list (12..23 h add rmax): the day's running
    # settling-report maximum (including sub-hourly reports) against the
    # day-ahead / P0+shape maximum.
    if "rmax" in names:
        seen = [float(((by_hour.get(h) or {}).get("obs") or {}).get("temp_c"))
                for h in range(0, H + 1) if ((by_hour.get(h) or {}).get("obs") or {}).get("temp_c") is not None]
        for h in range(0, H + 1):
            rh = by_hour.get(h) or {}
            if rh.get("obs_max_c_at_hour") is not None:
                seen.append(float(rh["obs_max_c_at_hour"]))
            if include_intra_hour_max and h == H and rh.get("obs_max_c_in_hour") is not None:
                seen.append(float(rh["obs_max_c_in_hour"]))
        day_d1 = [((by_hour.get(h) or {}).get("forecast") or {}).get(temp_fc_key) for h in range(24)]
        if not seen or any(v is None for v in day_d1):
            return None
        x["rmax"] = max(seen) - max(float(v) for v in day_d1)
    if "lowcloud" in names:
        ob = (by_hour.get(H) or {}).get("obs") or {}
        x["lowcloud"] = float(ob["low_cloud_frac"]) if ob.get("low_cloud_frac") is not None else low_cloud_fraction(ob.get("clouds"))
    if "sunahead" in names:
        day = range(COMPOSITE_FIRST_HOUR, 18)
        so = [by_hour.get(h, {}).get("sat_sw_wm2") if h <= H else None for h in day]
        sf = [(by_hour.get(h, {}).get("forecast") or {}).get("sw_d1") for h in day]
        x["sunahead"] = sun_ahead(so, sf, H)
    if "slope_obs" in names or "slope_anom" in names:
        t_h = ((by_hour.get(H) or {}).get("obs") or {}).get("temp_c")
        t_07 = ((by_hour.get(7) or {}).get("obs") or {}).get("temp_c")
        s_obs = max(-10.0, min(20.0, float(t_h) - float(t_07))) if (t_h is not None and t_07 is not None) else 0.0
        if "slope_obs" in names:
            x["slope_obs"] = s_obs
        if "slope_anom" in names:
            fc_h = ((by_hour.get(H) or {}).get("forecast") or {}).get(temp_fc_key)
            fc_07 = ((by_hour.get(7) or {}).get("forecast") or {}).get(temp_fc_key)
            if s_obs != 0.0 and fc_h is not None and fc_07 is not None:
                x["slope_anom"] = max(-10.0, min(10.0, s_obs - (float(fc_h) - float(fc_07))))
            else:
                x["slope_anom"] = 0.0
    if "dew_dep" in names:
        ob_h = (by_hour.get(H) or {}).get("obs") or {}
        t_h, td_h = ob_h.get("temp_c"), ob_h.get("dew_c")
        x["dew_dep"] = max(0.0, min(25.0, float(t_h) - float(td_h))) if (t_h is not None and td_h is not None) else 0.0
    if "yday_err" in names:
        x["yday_err"] = 0.0
    if "sat_sw_abs" in names:
        sw_vals = [float(v) for v in sw_obs if v is not None]
        x["sat_sw_abs"] = max(0.0, min(10.0, (sum(sw_vals) / len(sw_vals)) / 100.0)) if sw_vals else 0.0
    if "lowcloud_drop" in names:
        raw_ob_h = (by_hour.get(H) or {}).get("obs")
        raw_ob_07 = (by_hour.get(7) or {}).get("obs")
        if raw_ob_h is not None and raw_ob_07 is not None:
            lc_h = float(raw_ob_h["low_cloud_frac"]) if raw_ob_h.get("low_cloud_frac") is not None else low_cloud_fraction(raw_ob_h.get("clouds"))
            lc_07 = float(raw_ob_07["low_cloud_frac"]) if raw_ob_07.get("low_cloud_frac") is not None else low_cloud_fraction(raw_ob_07.get("clouds"))
            x["lowcloud_drop"] = max(-1.0, min(1.0, float(lc_07) - float(lc_h)))
        else:
            x["lowcloud_drop"] = 0.0
    if "sw_jump" in names:
        sat_end_h = max(swobs_map) if (allow_sat_lag > 0 and swobs_map) else H
        sw_h = swobs_map.get(sat_end_h) if sat_end_h <= 17 else None
        sw_prev = swobs_map.get(sat_end_h - 1) if COMPOSITE_FIRST_HOUR <= (sat_end_h - 1) <= 17 else None
        x["sw_jump"] = max(-5.0, min(8.0, (float(sw_h) - float(sw_prev)) / 100.0)) if (sw_h is not None and sw_prev is not None) else 0.0
    sky_forcing_c = 0.0
    if sky_names and isinstance(sky_line, Mapping):
        sown = (sky_line.get("stations") or {}).get(station)
        scoef = sown["coef"] if (isinstance(sown, Mapping) and "coef" in sown) else sky_line["fleet_coef"]
        raw_sky = sum(float(k) * float(x.get(n) or 0.0) for n, k in zip(sky_names, scoef))
        sky_forcing_c = round(max(-5.0, min(5.0, raw_sky)), 3)
    target_mode = str(line.get("target_mode") or "delta_tmax")
    linear_total = bias + sum(float(k) * float(x[n] or 0.0) for n, k in zip(names, coef))
    parts_c = {n: round(float(k) * float(x[n] or 0.0), 2) for n, k in zip(names, coef)}
    if target_mode == "remaining_nonneg":
        if "rmax" not in x or x["rmax"] is None:
            return None
        rem_raw = linear_total
        rem_pos = max(0.0, rem_raw)
        total = float(x["rmax"]) + rem_pos
        rmax_coef = float(coef[names.index("rmax")]) if "rmax" in names else 0.0
        parts_c["rmax"] = round((1.0 + rmax_coef) * float(x["rmax"]), 2)
        if rem_raw < 0.0:
            parts_c["floor"] = round(-rem_raw, 2)
    else:
        total = linear_total
    out = {"hour": H, "station_fit": own is not None, "total_c": round(total, 2), "station_bias_c": round(bias, 2),
           "parts_c": parts_c,
           "x": {k: (None if v is None else round(float(v), 2)) for k, v in x.items()},
           "resid_sd_c": own["resid_sd_c"] if own else line.get("fleet_resid_sd_c"), "t_df": line.get("t_df"),
           "target_mode": target_mode, "sky_forcing_c": sky_forcing_c, "swr_lag_hours": sw_lag_hours}
    if target_mode == "remaining_nonneg":
        out["remaining_rise_c"] = round(max(0.0, linear_total), 2)
    return out


def _composite_tmax_shift(rows: Sequence[Mapping[str, Any]], station: str, day: str | None = None,
                          yday_error: float | None = None, *, metar_only: bool = False,
                          temp_ref_meta: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    use_native_p0 = (
        len(rows) == 24
        and all((r.get("forecast") or {}).get("temp_c_p0") is not None for r in rows)
    )
    temp_fc_key = "temp_c_p0" if use_native_p0 else "temp_c_d1"
    fit = None
    if use_native_p0:
        paths: tuple[Path, ...] = (
            (
                COMPOSITE_TMAX_SHIFT_NATIVE_METAR_ONLY_V10_PATH,
                COMPOSITE_TMAX_SHIFT_NATIVE_METAR_ONLY_V7_PATH,
                COMPOSITE_TMAX_SHIFT_NATIVE_METAR_ONLY_V5_PATH,
                COMPOSITE_TMAX_SHIFT_NATIVE_METAR_ONLY_V4_PATH,
            )
            if metar_only
            else (
                COMPOSITE_TMAX_SHIFT_NATIVE_V10_PATH,
                COMPOSITE_TMAX_SHIFT_NATIVE_V7_PATH,
                COMPOSITE_TMAX_SHIFT_NATIVE_V5_PATH,
                COMPOSITE_TMAX_SHIFT_NATIVE_V4_PATH,
            )
        )
    else:
        paths = (
            (COMPOSITE_TMAX_SHIFT_METAR_ONLY_RUNTIME, COMPOSITE_TMAX_SHIFT_METAR_ONLY_PATH)
            if metar_only
            else (COMPOSITE_TMAX_SHIFT_RUNTIME, COMPOSITE_TMAX_SHIFT_PATH)
        )
    for path in paths:
        try:
            fit = json.loads(path.read_text(encoding="utf-8"))
            break
        except (OSError, ValueError):
            continue
    if fit is None:
        return {"state": "unfitted"}
    # Native v4 runs FROZEN_BASE_ONLY (Charter 285): never apply night/M18 dynamic intercepts.
    if not use_native_p0 and not metar_only:
        fit = with_night_intercepts(fit, station, day, yday_error)
    table = fit.get("by_hour") or {}
    hours = sorted(int(h) for h in table)
    by_hour = {int(r["hour"]): r for r in rows}
    reported = [h for h, r in by_hour.items() if r.get("obs") and r["obs"].get("temp_c") is not None]
    if not hours or not reported:
        return None
    last = max(reported)
    if last < hours[0]:
        return {"state": "too_early", "from_hour": hours[0]}
    # Every fitted hour up to the newest report, each as of its own hour
    # (user 2026-10-21 「做成带时间轴的趋势图」): the satellite lags the reports
    # by about an hour, so the newest point is the newest hour it covers.
    series = [
        p for h in hours if h <= min(last, hours[-1])
        for p in [_composite_at(
            by_hour, station, fit, h, temp_fc_key=temp_fc_key,
            include_intra_hour_max=(h == last),
        )] if p
    ]
    if not series:
        return {"state": "waiting_satellite", "hour": min(last, hours[-1])}
    now = series[-1]
    now_row = by_hour.get(now["hour"]) or {}
    obs_ts_candidates = []
    for raw_ts in (
        now_row.get("valid_at_utc"),
        now_row.get("obs_latest_in_hour_utc") if now["hour"] == last else None,
    ):
        ts_dt = _utc(raw_ts)
        if ts_dt is not None:
            obs_ts_candidates.append(ts_dt)
    as_of_utc = (
        max(obs_ts_candidates).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if obs_ts_candidates
        else None
    )
    tmax_ref_vals = [(r.get("forecast") or {}).get(temp_fc_key) for r in rows]
    tmax_ref_vals = [float(v) for v in tmax_ref_vals if v is not None]
    om_d1_vals = [(r.get("forecast") or {}).get("temp_c_d1") for r in rows]
    om_d1_vals = [float(v) for v in om_d1_vals if v is not None]
    if use_native_p0:
        ref_tmax = round(max(tmax_ref_vals), 2) if len(tmax_ref_vals) == len(rows) and tmax_ref_vals else None
        om_d1_tmax = round(max(om_d1_vals), 1) if len(om_d1_vals) == len(rows) and om_d1_vals else None
        temp_ref_mode = "P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE"
        base_policy = "FROZEN_BASE_ONLY"
    else:
        ref_tmax = round(max(tmax_ref_vals), 1) if len(tmax_ref_vals) == len(rows) and tmax_ref_vals else None
        om_d1_tmax = ref_tmax
        temp_ref_mode = "OPEN_METEO_BEST_MATCH_D1"
        base_policy = "FULL_SAT_NIGHT_M18" if not metar_only else "METAR_ONLY_BASE"
    return {"state": "ok", **now, "line_hour": now["hour"], "as_of_utc": as_of_utc,
            "evidence_mode": "METAR_ONLY_NO_SAT" if metar_only else "FULL_SAT_MOS",
            "temperature_reference_mode": temp_ref_mode,
            "base_policy": base_policy,
            "series": [{"hour": p["hour"], "total_c": p["total_c"], "resid_sd_c": p["resid_sd_c"],
                        "parts_c": p["parts_c"]} for p in series],
            "projection": _composite_projection(
                by_hour, station, fit, hours, now["hour"],
                temp_fc_key=temp_fc_key,
                include_intra_hour_max=(now["hour"] == last),
            ),
            # The same what-if as made at each earlier hour, on what was known then
            # (user 2026-10-26 「曲线增加虚线和实线对比（虚线是推导，实线是实际走势）」).
            "past_projections": {str(p["hour"]): _composite_projection(_as_of(by_hour, p["hour"]), station, fit,
                                                                        hours, p["hour"], temp_fc_key=temp_fc_key)["points"]
                                 for p in series[:-1]},
            "forecast_tmax_ref_c": ref_tmax,
            "forecast_tmax_d1_c": ref_tmax,
            "om_d1_tmax_c": om_d1_tmax,
            "native_shape_systems": list((temp_ref_meta or {}).get("native_systems") or []),
            "p0_checkpoint_id": (temp_ref_meta or {}).get("p0_checkpoint_id"),
            "verdict": fit.get("verdict"), "window": fit.get("window"), "fitted_at_utc": fit.get("fitted_at_utc"),
            "version": fit.get("version") or str(fit.get("fitted_at_utc") or "").replace(":", "").replace("-", ""),
            "forward": _composite_forward()}


# How the dashed projection carries today's report-vs-forecast difference
# (docs/research/tmax_physics_m3_eval_20261021/RESULTS_M11.md): over which
# reported hours it is averaged ("last3" or "since" the morning) and the
# e-folding hours it fades back to the forecast with (None: it does not fade).
_TREND_RULES: dict[str, tuple[str, float | None]] = {
    "sw": ("last3", 3.0), "temp_c": ("last3", 6.0), "dew_c": ("last3", 6.0), "rh_pct": ("last3", 6.0),
    "wind_mps": ("since", None), "rain": ("last3", 6.0),
}


def _composite_trend(by_hour: Mapping[int, Mapping[str, Any]], from_hour: int,
                     *, temp_fc_key: str = "temp_c_d1") -> dict[str, Any]:
    """Today's reports against the hourly day-ahead / P0+shape forecast up to ``from_hour``, the way
    ``_TREND_RULES`` averages them: shortwave (satellite minus forecast),
    temperature, dew point, humidity and wind as mean differences, rain as the
    share of reported hours with rain."""

    lo = 6 if from_hour >= 9 else 0

    def pairs(key: str) -> list[float]:
        got = []
        for h in range(from_hour, lo - 1, -1):
            r = by_hour.get(h) or {}
            f = r.get("forecast") or {}
            if key == "sw":
                o, v = r.get("sat_sw_wm2"), f.get("sw_d1")
            elif key == "rain":
                ob = r.get("obs") or {}
                o, v = (None if ob.get("temp_c") is None else float(bool(ob.get("precip")))), 0.0
            elif key == "temp_c":
                o, v = (r.get("obs") or {}).get(key), f.get(temp_fc_key)
            else:
                o, v = (r.get("obs") or {}).get(key), f.get(key.replace("_c", "_c_d1") if key.endswith("_c") else key + "_d1")
            if o is not None and v is not None:
                got.append(o - v)
        return got

    out: dict[str, Any] = {}
    for key, (window, _tau) in _TREND_RULES.items():
        d = pairs(key)
        if window == "last3":
            d = d[:3]
        out[key] = (sum(d) / len(d)) if d else None
    return out


def _as_of(by_hour: Mapping[int, Mapping[str, Any]], hour: int) -> dict[int, dict[str, Any]]:
    """The hours as they stood at ``hour``: every later hour keeps its day-ahead
    forecast and loses its report and its satellite reading, so a projection
    made from them reads nothing that arrived after it."""

    out: dict[int, dict[str, Any]] = {}
    for h, r in by_hour.items():
        if h < hour:
            out[h] = {k: v for k, v in r.items() if k not in {"obs_max_c_in_hour", "obs_latest_in_hour_utc"}}
        elif h == hour:
            out[h] = {k: v for k, v in r.items() if k not in {"obs_max_c_in_hour", "obs_latest_in_hour_utc"}}
        else:
            out[h] = {
                k: v
                for k, v in r.items()
                if k not in {"obs", "sat_sw_wm2", "obs_max_c_at_hour", "obs_max_c_in_hour", "obs_latest_in_hour_utc"}
            }
    return out


def _composite_projection(by_hour: Mapping[int, Mapping[str, Any]], station: str, fit: Mapping[str, Any],
                          hours: Sequence[int], from_hour: int,
                          *, temp_fc_key: str = "temp_c_d1",
                          include_intra_hour_max: bool = False) -> dict[str, Any]:
    """The dashed line on the board: the hours after the latest reading, if the
    way today runs against the forecast carries on and fades back to it as it
    did historically (``_TREND_RULES``).  A later hour without its report takes
    the hourly reference forecast (the one the fit compares against) plus the trend times exp(-hours ahead / fade); rain is
    on while the faded share is at least one half; hours already reported keep
    their reports.  Then the same fit, hour by hour.  Unverified: a what-if,
    never scored."""

    trend = _composite_trend(by_hour, from_hour, temp_fc_key=temp_fc_key)

    def carry(key: str, base: float | None, ahead: int) -> float | None:
        if base is None:
            return None
        d = trend[key]
        if d is None:
            return base
        tau = _TREND_RULES[key][1]
        return base + d * (1.0 if tau is None else math.exp(-ahead / tau))

    filled: dict[int, dict[str, Any]] = {}
    for h in range(24):
        r = dict(by_hour.get(h) or {"hour": h})
        if include_intra_hour_max and h == from_hour and r.get("obs_max_c_in_hour") is not None:
            at_h = r.get("obs_max_c_at_hour")
            in_h = float(r["obs_max_c_in_hour"])
            r["obs_max_c_at_hour"] = in_h if at_h is None else max(float(at_h), in_h)
        f = r.get("forecast") or {}
        ahead = h - from_hour
        if ahead > 0:
            if r.get("sat_sw_wm2") is None and f.get("sw_d1") is not None:
                r["sat_sw_wm2"] = max(carry("sw", f["sw_d1"], ahead), 0.0)
            if (r.get("obs") or {}).get("temp_c") is None and f.get(temp_fc_key) is not None:
                rh = carry("rh_pct", f.get("rh_pct_d1"), ahead)
                wind = carry("wind_mps", f.get("wind_mps_d1"), ahead)
                rain = carry("rain", 0.0, ahead)
                low_now = ((by_hour.get(from_hour) or {}).get("obs") or {})
                r["obs"] = {"low_cloud_frac": low_now.get("low_cloud_frac", low_cloud_fraction(low_now.get("clouds"))),
                            "temp_c": carry("temp_c", f[temp_fc_key], ahead),
                            "dew_c": carry("dew_c", f.get("dew_c_d1"), ahead),
                            "rh_pct": None if rh is None else min(max(rh, 0.0), 100.0),
                            "wind_mps": None if wind is None else max(wind, 0.0),
                            "precip": rain is not None and rain >= 0.5}
        filled[h] = r
    points = []
    for h in hours:
        if h <= from_hour:
            continue
        p = _composite_at(filled, station, fit, h, temp_fc_key=temp_fc_key)
        if p is not None:
            points.append({"hour": h, "total_c": p["total_c"], "resid_sd_c": p["resid_sd_c"], "parts_c": p["parts_c"]})
    return {"trend": trend, "points": points}


def _composite_forward() -> dict[str, Any] | None:
    """The daily refresh's forward record (each version scored on the days after
    its fit), read only."""

    try:
        return json.loads(COMPOSITE_FORWARD_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_STATION_LAT_LON_CACHE: dict[tuple[Any, str], tuple[float, tuple[float, float] | None]] = {}
_STATION_LAT_LON_TTL_SECONDS = 1800.0


def _station_lat_lon(conn, station: str) -> tuple[float, float] | None:
    db_id = _db_identity(conn)
    ck = (db_id, station)
    hit = _STATION_LAT_LON_CACHE.get(ck)
    if hit is not None and time.monotonic() - hit[0] < _STATION_LAT_LON_TTL_SECONDS:
        return hit[1]
    row = conn.execute(
        "SELECT latitude, longitude FROM calibration_station_forecast_physics_version"
        " WHERE station_id=? AND latitude IS NOT NULL ORDER BY captured_at_utc DESC LIMIT 1",
        (station,),
    ).fetchone()
    val = None if row is None else (float(row[0]), float(row[1]))
    _STATION_LAT_LON_CACHE[ck] = (time.monotonic(), val)
    if len(_STATION_LAT_LON_CACHE) > 256:
        _STATION_LAT_LON_CACHE.pop(next(iter(_STATION_LAT_LON_CACHE)))
    return val


def _served_peaks(sky: dict[str, Any] | None) -> tuple[str | None, float | None, float | None]:
    """(fetched_at_utc, latest run's day maximum, day-before run's) of the hourly forecast the
    page shows -- the best_match card's rule: a maximum only over a whole day of hours."""

    rows = (sky or {}).get("rows") or []

    def peak(name: str) -> float | None:
        vals = [(r.get("forecast") or {}).get(name) for r in rows]
        return round(max(vals), 1) if vals and all(v is not None for v in vals) else None

    return (sky or {}).get("fetched_at_utc"), peak("temp_c"), peak("temp_c_d1")


_BM_HISTORY_CACHE: dict[str, Any] = {
    "path": None, "ino": None, "mtime_ns": None, "size": 0, "offset": 0, "by_key": {},
}


def _best_match_pulls(station: str, day: str) -> list[dict[str, Any]]:
    from .best_match_hourly import HISTORY_PATH  # noqa: PLC0415

    try:
        st = HISTORY_PATH.stat()
    except OSError:
        return []
    path_s = str(HISTORY_PATH)
    c = _BM_HISTORY_CACHE
    if c["path"] == path_s and c["ino"] == st.st_ino and c["mtime_ns"] == st.st_mtime_ns and c["size"] == st.st_size:
        return list(c["by_key"].get((station, day)) or ())
    incremental = (
        c["path"] == path_s and c["ino"] == st.st_ino
        and c["offset"] > 0 and st.st_size >= c["offset"]
    )
    by_key: dict[tuple[str, str], list[dict[str, Any]]] = c["by_key"] if incremental else {}
    start_offset = c["offset"] if incremental else 0
    new_offset = start_offset
    try:
        with HISTORY_PATH.open("rb") as fh:
            if start_offset:
                fh.seek(start_offset)
            while True:
                raw = fh.readline()
                if not raw:
                    break
                if not raw.endswith(b"\n"):
                    break
                new_offset = fh.tell()
                try:
                    r = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                s_id, ev = r.get("station_id"), r.get("event_date")
                if s_id and ev:
                    by_key.setdefault((str(s_id), str(ev)), []).append(r)
    except OSError:
        if not incremental:
            by_key = {}
            new_offset = 0
    c.update(path=path_s, ino=st.st_ino, mtime_ns=st.st_mtime_ns, size=st.st_size,
             offset=new_offset, by_key=by_key)
    return list(by_key.get((station, day)) or ())


def _best_match_track(station: str, day: str, zone: ZoneInfo,
                      sky: dict[str, Any] | None = None) -> list[list[Any]]:
    """best_match's day maximum for the curves (user 2026-10-27 「曲线汇总：各估计放在一起」):
    the run two days before at local midnight - 48 h, the run one day before at - 24 h, then
    every hourly pull of the latest run -- [at_utc, °C, which].

    One forecast on the page (user 2026-10-28 「数据保持一致」): with ``sky`` (the hourly table
    the card reads) the track stops at that fetch and ends on its maximum, and the day-before
    point is its day-before maximum -- a pull newer than the table, or the board's own fetch
    the pulls never logged, would otherwise leave the curve's end off the card's number."""

    from .best_match_hourly import load_first  # noqa: PLC0415

    midnight = datetime.combine(date.fromisoformat(day), dtime(0), zone)
    out: list[list[Any]] = []
    d2 = (((load_first().get(station) or {}).get("days")) or {}).get(day)
    if d2 is not None:
        out.append([_iso(midnight - timedelta(hours=48)), d2, "d2"])
    pulls = _best_match_pulls(station, day)
    served_at, served_now, served_d1 = _served_peaks(sky)
    d1 = served_d1 if served_d1 is not None else next(
        (r.get("tmax_d1_c") for r in pulls if r.get("tmax_d1_c") is not None), None)
    if d1 is not None:
        out.append([_iso(midnight - timedelta(hours=24)), d1, "d1"])
    latest = [[r["fetched_at_utc"], r["tmax_latest_c"], "latest"] for r in pulls if r.get("tmax_latest_c") is not None]
    if served_at and served_now is not None:
        latest = [p for p in latest if _utc(p[0]) is not None and _utc(p[0]) < _utc(served_at)]
        latest.append([served_at, served_now, "latest"])
    return out + latest


def _best_match_snapshot(key: tuple[str, str]) -> Path:
    return BEST_MATCH_DIR / f"{key[0]}_{key[1]}.json"


def _hourly_sw_mj(hourly: Mapping[str, Any], field: str = "shortwave_radiation") -> float | None:
    vals = hourly.get(field) or []
    nums = [float(v) for v in vals if v is not None]
    return round(sum(nums) * 0.0036, 2) if nums else None


def _hourly_tmax_c(hourly: Mapping[str, Any], field: str = "temperature_2m") -> float | None:
    vals = hourly.get(field) or []
    nums = [float(v) for v in vals if v is not None]
    return round(max(nums), 2) if nums else None


def _daylight_over(lat: float, lon: float, tz: str, day: str, now_utc: datetime) -> bool:
    """True once every non-negative solar-elevation hour of ``day`` is in the past."""
    zone = ZoneInfo(tz)
    now_local = now_utc.astimezone(zone)
    today = now_local.date().isoformat()
    if day < today:
        return True
    if day > today:
        return False
    d = date.fromisoformat(day)
    for h in range(now_local.hour + 1, 24):
        at_utc = datetime.combine(d, dtime(h), zone).astimezone(timezone.utc)
        if _solar_elevation_deg(lat, lon, at_utc) >= 0.0:
            return False
    return True


def _merge_causal_hourly(
    prev_doc: Mapping[str, Any] | None,
    new_doc: Mapping[str, Any],
    *,
    day: str,
    tz: str,
    now_utc: datetime,
) -> dict[str, Any]:
    """Causally freeze already-elapsed local hours against retroactive Open-Meteo
    overwrites (e.g. a 15:44 run rewriting 07..15h into 100% overcast after the
    day's peak has passed) and track when sw/tmax actually changed."""

    out = dict(new_doc)
    new_h = dict(new_doc.get("hourly") or {})
    fetched = str(new_doc.get("fetched_at_utc") or _iso(now_utc))
    if not prev_doc or not prev_doc.get("available") or not isinstance(prev_doc.get("hourly"), Mapping):
        out["hourly"] = new_h
        out["sw_changed_at_utc"] = fetched
        out["tmax_changed_at_utc"] = fetched
        return out

    prev_h = prev_doc["hourly"]
    now_local = now_utc.astimezone(ZoneInfo(tz))
    today = now_local.date().isoformat()
    freeze_until = 23 if day < today else (now_local.hour if day == today else -1)

    merged: dict[str, Any] = {}
    for k, new_arr in new_h.items():
        if k == "time" or not isinstance(new_arr, list):
            merged[k] = new_arr
            continue
        prev_arr = prev_h.get(k)
        if not isinstance(prev_arr, list) or len(prev_arr) != len(new_arr):
            merged[k] = new_arr
            continue
        if k.endswith("_previous_day1"):
            # D1 is day-ahead fixed; keep new unless missing, fall back to prior.
            merged[k] = [nv if nv is not None else pv for pv, nv in zip(prev_arr, new_arr)]
        elif freeze_until >= 0:
            merged[k] = [
                (pv if (idx <= freeze_until and pv is not None) else nv)
                for idx, (pv, nv) in enumerate(zip(prev_arr, new_arr))
            ]
        else:
            merged[k] = new_arr

    out["hourly"] = merged
    old_sw, new_sw = _hourly_sw_mj(prev_h), _hourly_sw_mj(merged)
    old_tm, new_tm = _hourly_tmax_c(prev_h), _hourly_tmax_c(merged)
    prev_sw_at = prev_doc.get("sw_changed_at_utc") or prev_doc.get("fetched_at_utc") or fetched
    prev_tm_at = prev_doc.get("tmax_changed_at_utc") or prev_doc.get("fetched_at_utc") or fetched
    out["sw_changed_at_utc"] = (
        prev_sw_at if (old_sw is not None and new_sw is not None and abs(new_sw - old_sw) < 0.05) else fetched
    )
    out["tmax_changed_at_utc"] = (
        prev_tm_at if (old_tm is not None and new_tm is not None and abs(new_tm - old_tm) < 0.05) else fetched
    )
    return out


def _open_meteo_hourly(lat: float, lon: float, tz: str, day: str, *, force: bool = False) -> dict[str, Any]:
    """``force``: ask Open-Meteo whatever the caches hold (the hourly pull)."""
    import ssl  # noqa: PLC0415
    import time  # noqa: PLC0415
    from urllib.parse import urlencode  # noqa: PLC0415
    from urllib.request import Request, urlopen  # noqa: PLC0415

    from urllib.error import HTTPError  # noqa: PLC0415

    from . import open_meteo_quota as quota  # noqa: PLC0415

    key = (f"{lat:.3f},{lon:.3f}", day)
    hit = _FORECAST_CACHE.get(key)
    now_utc = datetime.now(timezone.utc)
    daylight_ended = _daylight_over(lat, lon, tz, day, now_utc)
    # A closed local day (yesterday's column) no longer changes: kept six hours.
    ttl = CLOSED_DAY_CACHE_SECONDS if day < now_utc.astimezone(ZoneInfo(tz)).date().isoformat() else FORECAST_CACHE_SECONDS
    prev_disk: dict[str, Any] | None = None
    try:
        disk = json.loads(_best_match_snapshot(key).read_text(encoding="utf-8"))
        if disk.get("available"):
            prev_disk = disk
    except (OSError, ValueError, KeyError, TypeError):
        prev_disk = None
    if not force:
        # Once daylight has ended for this day, keep the frozen snapshot instead
        # of repeatedly pulling retroactive evening overwrites from Open-Meteo.
        if daylight_ended and prev_disk is not None:
            _FORECAST_CACHE[key] = (time.monotonic(), prev_disk)
            return prev_disk
        # The hourly pull's snapshot when it is newer than this process's copy, so the table,
        # the card and the curve's end (history.jsonl) read the same run (2026-10-28).
        if prev_disk is not None:
            try:
                age = (now_utc - datetime.fromisoformat(str(prev_disk["fetched_at_utc"]).replace("Z", "+00:00"))).total_seconds()
                if (0 <= age < max(ttl, BEST_MATCH_DISK_SECONDS)
                        and not (hit and str(hit[1].get("fetched_at_utc") or "") >= str(prev_disk["fetched_at_utc"]))):
                    _FORECAST_CACHE[key] = (time.monotonic(), prev_disk)
                    return prev_disk
            except (ValueError, KeyError, TypeError):
                pass
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
    elif daylight_ended and prev_disk is not None and day <= now_utc.astimezone(ZoneInfo(tz)).date().isoformat():
        # Hourly pull after sunset: day's daylight hours are already frozen; skip
        # network overwrite so post-sunset Open-Meteo model flips cannot rewrite the day.
        _FORECAST_CACHE[key] = (time.monotonic(), prev_disk)
        return prev_disk
    if not force and open_meteo_cache_only.get():
        cached = hit[1] if hit and hit[1].get("available") else None
        if prev_disk is not None and not (
            cached and str(cached.get("fetched_at_utc") or "") >= str(prev_disk.get("fetched_at_utc") or "")
        ):
            cached = prev_disk
        if cached is not None:
            _FORECAST_CACHE[key] = (time.monotonic(), cached)
            return cached
        return {"available": False, "reason": "静态快照仅读本地缓存（待每小时拉取更新）"}

    def _fallback_cached(reason: str) -> dict[str, Any]:
        if not force:
            cached = hit[1] if hit and hit[1].get("available") else None
            if prev_disk is not None and not (
                cached and str(cached.get("fetched_at_utc") or "") >= str(prev_disk.get("fetched_at_utc") or "")
            ):
                cached = prev_disk
            if cached is not None:
                return {**cached, "reason": f"本次未取到（{reason}），显示上一次的预报"}
        return {"available": False, "reason": reason}

    now_iso = datetime.now(timezone.utc).isoformat()
    if _DAY_REFUSED_UNTIL and now_iso < _DAY_REFUSED_UNTIL[0]:
        return _fallback_cached("Open-Meteo 当日额度已满，00:00Z 恢复")
    try:
        quota.charge(quota_lane.get(), 1)
    except quota.QuotaRefused as exc:
        spent_day = str(exc) == "open_meteo_day_exhausted"
        reason = (
            "Open-Meteo 当日额度已满，00:00Z 恢复" if spent_day
            else f"看板当日 Open-Meteo 份额已用完（{str(exc).rsplit(':', 1)[-1]}）"
        )
        return _fallback_cached(reason)
    # Ten variables, one call's weight: dew point, wind and rain for the cards
    # beside the sun (user 2026-10-15「增加露点、风、雨等信息卡片」) take the place
    # of the day-before total cloud nothing read.
    fields = ["cloud_cover", "cloud_cover_low", "shortwave_radiation", "temperature_2m"]
    # Soil temperature at the surface and 6 cm (user 2026-10-24「增加土壤温度」);
    # the previous-runs archive keeps no soil temperature, so latest run only.
    extra = ["dew_point_2m", "wind_speed_10m", "precipitation", "relative_humidity_2m",
             "soil_temperature_0cm", "soil_temperature_6cm"]
    query = urlencode({
        "latitude": lat, "longitude": lon, "timezone": tz, "start_date": day, "end_date": day,
        # The composite ΔT reads the day-ahead dew point, humidity and wind
        # (user 2026-10-21, docs/research/tmax_physics_m3_eval_20261021).
        "hourly": ",".join(fields + extra + [f + "_previous_day1" for f in fields if f != "cloud_cover_low"]
                           + [f + "_previous_day1" for f in ("dew_point_2m", "relative_humidity_2m", "wind_speed_10m")]),
        "wind_speed_unit": "ms",
    })
    try:
        import certifi  # noqa: PLC0415

        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        context = ssl.create_default_context()
    # A per-minute / concurrency refusal is the shared egress being busy for a
    # few seconds (2026-11-03 「预报读不到（HTTPError 429: Too many concurrent
    # requests）」 while a single request a minute later answered 200): waited
    # out with the relay's pauses, each retry charged like any request.
    for attempt in range(MINUTE_REFUSAL_ATTEMPTS):
        try:
            with urlopen(Request(f"{OPEN_METEO_PREVIOUS_RUNS}?{query}",
                                 headers={"User-Agent": "weather-board-station-day"}),
                         timeout=20, context=context) as resp:  # noqa: S310 -- fixed https host
                data = json.loads(resp.read().decode("utf-8"))
            out = {"available": "hourly" in data, "hourly": data.get("hourly") or {},
                   "fetched_at_utc": _iso(datetime.now(timezone.utc))}
        except HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 -- the status line still says something
                body = ""
            kind = quota.classify(body, exc.code)
            if kind == "day":
                now = datetime.now(timezone.utc)
                midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                # Asked again after one cache period at most: if the aggregator's
                # day does not turn at 00:00Z the panel is dark for half an hour,
                # not a day.
                _DAY_REFUSED_UNTIL[:] = [min(midnight, now + timedelta(seconds=FORECAST_CACHE_SECONDS)).isoformat()]
                out = {"available": False, "reason": "Open-Meteo 当日额度已满，00:00Z 恢复"}
            else:
                out = {"available": False, "reason": f"HTTPError {exc.code}: {(body or str(exc))[:120]}"}
                if kind == "minute" and attempt + 1 < MINUTE_REFUSAL_ATTEMPTS:
                    try:
                        quota.charge(quota_lane.get(), 1)
                    except quota.QuotaRefused:
                        break
                    quota.throttle_pause(attempt)
                    continue
        except Exception as exc:  # noqa: BLE001 -- the timeline says why it is empty
            out = {"available": False, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
        break
    if not out.get("available") and not force:
        # Still refused: the last run this process or the hourly pull read, dated
        # by its own fetched_at_utc (the panel prints 取于), rather than a blank panel.
        # Not for the hourly pull, whose history line must be a pull of its own.
        last = hit[1] if hit else None
        try:
            disk = json.loads(_best_match_snapshot(key).read_text(encoding="utf-8"))
            if disk.get("available") and not (last and str(last.get("fetched_at_utc") or "") >= str(disk.get("fetched_at_utc") or "")):
                last = disk
        except (OSError, ValueError, TypeError):
            pass
        if last and last.get("available"):
            return {**last, "reason": f"本次未取到（{out.get('reason')}），显示上一次的预报"}
    if out.get("available"):
        prior_doc = prev_disk if prev_disk is not None else (hit[1] if hit and hit[1].get("available") else None)
        out = _merge_causal_hourly(prior_doc, out, day=day, tz=tz, now_utc=datetime.now(timezone.utc))
        _FORECAST_CACHE[key] = (time.monotonic(), out)
        try:
            BEST_MATCH_DIR.mkdir(parents=True, exist_ok=True)
            snap = _best_match_snapshot(key)
            tmp = snap.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(out), encoding="utf-8")
            tmp.replace(snap)
        except OSError:
            pass
    return out


def _satellite_snapshot_path(key: tuple[str, str, str]) -> Path:
    safe_coord = key[0].replace(",", "_").replace(".", "p").replace("-", "m")
    safe_model = re.sub(r"[^A-Za-z0-9_]+", "_", key[2])
    return SATELLITE_SNAP_DIR / f"{safe_coord}_{key[1]}_{safe_model}.json"


def _open_meteo_satellite(lat: float, lon: float, tz: str, day: str, model: str) -> dict[str, Any]:
    """Hourly measured shortwave (W/m2, the mean of the hour ending at the
    stamp, local time) from the named satellite product; cached briefly."""

    import ssl  # noqa: PLC0415
    import time  # noqa: PLC0415
    from urllib.parse import urlencode  # noqa: PLC0415
    from urllib.request import Request, urlopen  # noqa: PLC0415

    key = (f"{lat:.3f},{lon:.3f}", day, model)
    now_utc = datetime.now(timezone.utc)
    try:
        closed_day = day < now_utc.astimezone(ZoneInfo(tz)).date().isoformat()
    except Exception:  # noqa: BLE001
        closed_day = False
    ttl = CLOSED_DAY_CACHE_SECONDS if closed_day else SATELLITE_CACHE_SECONDS
    hit = _SATELLITE_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    prev_disk: dict[str, Any] | None = None
    snap = _satellite_snapshot_path(key)
    try:
        disk = json.loads(snap.read_text(encoding="utf-8"))
        if isinstance(disk, dict) and disk.get("available"):
            prev_disk = disk
            if hit is None and disk.get("fetched_at_utc"):
                age = (now_utc - datetime.fromisoformat(str(disk["fetched_at_utc"]).replace("Z", "+00:00"))).total_seconds()
                if 0 <= age < ttl:
                    _SATELLITE_CACHE[key] = (time.monotonic() - max(0.0, age), disk)
                    return disk
    except (OSError, ValueError, KeyError, TypeError):
        prev_disk = None
    if open_meteo_cache_only.get():
        cached = hit[1] if (hit and hit[1].get("available")) else prev_disk
        if cached and cached.get("available"):
            return cached
        return {"available": False, "values": [], "reason": "静态快照仅读本地缓存"}
    query = urlencode({"latitude": lat, "longitude": lon, "timezone": tz, "start_date": day,
                       "end_date": day, "hourly": "shortwave_radiation", "models": model})
    try:
        import certifi  # noqa: PLC0415

        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        context = ssl.create_default_context()
    out: dict[str, Any] = {"available": False, "values": []}
    for attempt in range(2):
        try:
            with urlopen(Request(f"{OPEN_METEO_SATELLITE}?{query}", headers={"User-Agent": "weather-board-station-day"}),
                         timeout=15, context=context) as resp:  # noqa: S310 -- fixed https host
                data = json.loads(resp.read().decode("utf-8"))
            values = (data.get("hourly") or {}).get("shortwave_radiation") or []
            out = {"available": any(v is not None for v in values), "values": [_float(v) for v in values],
                   "fetched_at_utc": _iso(datetime.now(timezone.utc))}
            break
        except Exception as exc:  # noqa: BLE001 -- retry once on transient drop, then fall back
            out = {"available": False, "values": [], "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
            if attempt == 0:
                time.sleep(0.5)
    if out.get("available"):
        _SATELLITE_CACHE[key] = (time.monotonic(), out)
        try:
            SATELLITE_SNAP_DIR.mkdir(parents=True, exist_ok=True)
            tmp = snap.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(out), encoding="utf-8")
            tmp.replace(snap)
        except OSError:
            pass
    else:
        fallback_good = hit[1] if (hit and hit[1].get("available")) else prev_disk
        if fallback_good and fallback_good.get("available"):
            # Keep the last good reading across a transient refresh drop so the sky
            # table and MOS card do not flash 采集异常 / 超期未取; retry after 60 s.
            _SATELLITE_CACHE[key] = (time.monotonic() - ttl + 60.0, fallback_good)
            return fallback_good
    return out


def _satellite_ahead_of_utc(lat: float, lon: float, day: str, zone: ZoneInfo, model: str) -> dict[str, Any]:
    """A local day that has begun while UTC is still on the day before.

    The archive's range ends at UTC today, so asking for the local date
    answers 400 (2026-10-13: every East Asian station from local midnight
    to 08/09 local, the morning sun included).  Every hour of that local
    day so far lies on UTC today: read that UTC day and fold it back onto
    local hours.  A zone off by a fraction of an hour has no whole UTC hour
    to fold onto; it says when the local date opens instead.
    """

    start = datetime.combine(datetime.fromisoformat(day).date(), dtime(0), zone)
    offset = start.utcoffset() or timedelta(0)
    opens = int(offset.total_seconds() // 3600)
    if offset.total_seconds() % 3600:
        return {"available": False, "values": [None] * 24,
                "reason": f"卫星档案按 UTC 日期开放，当地 {opens:02d}:{int(offset.total_seconds() % 3600 // 60):02d} 后可取"}
    utc_day = start.astimezone(timezone.utc).date().isoformat()
    raw = _open_meteo_satellite(lat, lon, "GMT", utc_day, model)
    got = raw.get("values") or []
    values: list[float | None] = [None] * 24
    for h in range(24):
        index = 24 - opens + h  # local hour h ends at UTC (h - offset) on utc_day
        if 0 <= index < len(got):
            values[h] = got[index]
    out = dict(raw, values=values, available=any(v is not None for v in values))
    if not out["available"] and not out.get("reason"):
        out["reason"] = f"卫星档案按 UTC 日期开放，当地 {opens:02d}:00 后按当地日期取"
    return out


JAXA_LATE_AFTER = timedelta(hours=1)   # beyond PUBLISH_AFTER: the hour is late, not pending


def _nearest_10min_utc(when: datetime) -> datetime:
    utc = when.astimezone(timezone.utc)
    return datetime.fromtimestamp(round(utc.timestamp() / 600.0) * 600, tz=timezone.utc)


def _jaxa_hours(station: str, lat: float, lon: float, day: str, zone: ZoneInfo,
                *, subhourly_scans: Sequence[datetime] = ()) -> dict[str, Any]:
    """The local day's hourly JAXA Himawari SWR, as far as the background
    reader has it: hour h (the mean of the hour ending at h:00, the forecast
    column's stamp) reads the UTC hour file whose hour holds h-0:30 -- the
    same hour in a whole-hour zone; night hours are zero; a published hour not
    read yet is absent and arrives on a later refresh."""

    from . import jaxa_ptree_radiation as jaxa  # noqa: PLC0415

    d = datetime.fromisoformat(day).date()
    now_utc = datetime.now(timezone.utc)
    values: list[float | None] = [None] * 24
    wanted: dict[int, datetime] = {}
    for h in range(24):
        middle = (datetime.combine(d, dtime(h), zone) - timedelta(minutes=30)).astimezone(timezone.utc)
        start = jaxa.hour_start(middle)
        if start + jaxa.PUBLISH_AFTER > now_utc:
            continue  # the hour's file is not public yet
        if _clear_sky_ghi(lat, lon, middle) <= 0.0:
            values[h] = 0.0
            continue
        wanted[h] = start
    try:
        got = jaxa.measured(station, list(wanted.values()))
    except Exception as exc:  # noqa: BLE001 -- the column says why
        return {"available": False, "values": values, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
    for h, start in wanted.items():
        values[h] = got.get(start.strftime("%Y-%m-%dT%H:00Z"))
    # Cloud seen from above (user 2026-10-15 「接云」): the scan at the hour's
    # middle, h-0:30, day-time hours that are public only.
    clouds: list[dict[str, Any] | None] = [None] * 24
    scans: dict[int, datetime] = {}
    for h in wanted:
        middle = (datetime.combine(d, dtime(h), zone) - timedelta(minutes=30)).astimezone(timezone.utc)
        scan = middle.replace(minute=middle.minute - middle.minute % 10, second=0, microsecond=0)
        if scan + jaxa.CLP_PUBLISH_AFTER <= now_utc:
            scans[h] = scan
    try:
        seen = jaxa.clouds(station, list(scans.values()))
    except Exception:  # noqa: BLE001 -- the column stays empty, the sunshine stands
        seen = {}
    for h, scan in scans.items():
        reading = seen.get(scan.strftime("%Y-%m-%dT%H:%MZ"))
        if reading:
            clouds[h] = {**reading, "scan_utc": scan.strftime("%Y-%m-%dT%H:%MZ"),
                         "type_name": jaxa.CLP_TYPES.get(reading.get("type"))}
    l2_values: dict[str, float | None] = {}
    l2_pending: list[str] = []
    if subhourly_scans:
        wanted_l2: dict[str, datetime] = {}
        keep_cutoff = now_utc - timedelta(hours=jaxa.KEEP_HOURS)
        for raw_scan in subhourly_scans:
            scan = _nearest_10min_utc(raw_scan)
            scan_key = scan.strftime("%Y-%m-%dT%H:%MZ")
            if scan_key in l2_values or scan_key in wanted_l2:
                continue
            if scan + jaxa.L2_PUBLISH_AFTER > now_utc or scan < keep_cutoff:
                continue
            if _clear_sky_ghi(lat, lon, scan) <= 0.0:
                l2_values[scan_key] = 0.0
                continue
            wanted_l2[scan_key] = scan
        if wanted_l2:
            try:
                got_l2 = jaxa.l2_scans(station, list(wanted_l2.values()))
            except Exception:  # noqa: BLE001 -- board-only optional sub-hourly scans
                got_l2 = {}
            for scan_key in sorted(wanted_l2):
                val = got_l2.get(scan_key)
                if val is not None:
                    l2_values[scan_key] = val
                else:
                    l2_pending.append(scan_key)
    reader = jaxa.status()
    newest_hr = jaxa.newest_hour()
    has_daytime = any(v for v in values)
    day_start_utc = datetime.combine(d, dtime(0), zone).astimezone(timezone.utc)
    newest_dt = _utc(newest_hr) if newest_hr else None
    upstream_suspended = bool(
        not has_daytime
        and wanted
        and (newest_dt is None or (day_start_utc - newest_dt) > timedelta(hours=24))
    )
    if upstream_suspended:
        l2_pending = []
    # Hours an hour past their due time with nothing on the server are late,
    # not "about an hour behind" (2026-11-13: JAXA published nothing after
    # 11-12 22Z for six hours; Open-Meteo relays the same feed, so it has no
    # fallback to offer): the cell says so and names the last hour JAXA sent.
    late = sorted(h for h, start in wanted.items()
                  if values[h] is None and start + jaxa.PUBLISH_AFTER + JAXA_LATE_AFTER <= now_utc)
    # The newest 10-minute scan, today only (user 2026-10-15 「加L2」): 「此刻」.
    today = d == now_utc.astimezone(zone).date()
    return {"available": has_daytime, "values": values, "fetched_at_utc": reader.get("last_read_at_utc"),
            "pending_hours": sum(1 for h in wanted if values[h] is None), "reason": reader.get("last_error"),
            "latest": jaxa.latest(station) if (today and not upstream_suspended) else None, "clouds": clouds,
            "l2_scans": l2_values, "l2_pending_scans": l2_pending,
            "upstream_suspended": upstream_suspended,
            "late_hours": late, "newest_hour_utc": newest_hr if (late or upstream_suspended) else None}


def _dwd_sis_hours(
    native_product: str,
    station: str,
    lat: float,
    lon: float,
    day: str,
    zone: ZoneInfo,
    *,
    subhourly_scans: Sequence[datetime] | None = None,
) -> dict[str, Any]:
    """The local day's hourly native DWD Open Data SIS (EAv4 10-min / FDv3 15-min),
    as far as the background reader has it, plus sub-hourly scans and latest."""

    from . import dwd_sis_radiation as dwd_sis  # noqa: PLC0415

    spec = dwd_sis.PRODUCT_SPECS[native_product]
    d = datetime.fromisoformat(day).date()
    now_utc = datetime.now(timezone.utc)
    values: list[float | None] = [None] * 24
    wanted: dict[int, datetime] = {}
    for h in range(24):
        end_utc = datetime.combine(d, dtime(h), zone).astimezone(timezone.utc)
        start_utc = (end_utc - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        middle = start_utc + timedelta(minutes=30)
        if start_utc + spec["publish_after_hour_start"] > now_utc:
            continue
        if _clear_sky_ghi(lat, lon, middle) <= 0.0:
            values[h] = 0.0
            continue
        wanted[h] = start_utc
    try:
        got = dwd_sis.measured(native_product, station, list(wanted.values()))
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "values": values, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
    for h, start_utc in wanted.items():
        values[h] = got.get(start_utc.strftime("%Y-%m-%dT%H:00Z"))
    l2_values: dict[str, float | None] = {}
    l2_pending: list[str] = []
    if subhourly_scans and native_product == dwd_sis.NATIVE_EA_PRODUCT:
        wanted_l2: dict[str, datetime] = {}
        keep_cutoff = now_utc - timedelta(hours=dwd_sis.KEEP_HOURS)
        for raw_scan in subhourly_scans:
            scan = _nearest_10min_utc(raw_scan)
            scan_key = scan.strftime("%Y-%m-%dT%H:%MZ")
            if scan_key in l2_values or scan_key in wanted_l2:
                continue
            if scan + spec["publish_after_frame"] > now_utc or scan < keep_cutoff:
                continue
            if _clear_sky_ghi(lat, lon, scan) <= 0.0:
                l2_values[scan_key] = 0.0
                continue
            wanted_l2[scan_key] = scan
        if wanted_l2:
            try:
                got_l2 = dwd_sis.subhourly_scans(native_product, station, list(wanted_l2.values()))
            except Exception:  # noqa: BLE001
                got_l2 = {}
            for scan_key in sorted(wanted_l2):
                val = got_l2.get(scan_key)
                if val is not None:
                    l2_values[scan_key] = val
                else:
                    l2_pending.append(scan_key)
    st_info = dwd_sis.status(native_product)
    today = d == now_utc.astimezone(zone).date()
    return {
        "available": any(v for v in values),
        "values": values,
        "fetched_at_utc": st_info.get("last_read_at_utc"),
        "pending_hours": sum(1 for h in wanted if values[h] is None),
        "reason": st_info.get("last_error"),
        "latest": dwd_sis.latest_scan(native_product, station) if today else None,
        "l2_scans": l2_values,
        "l2_pending_scans": l2_pending,
    }


def _lsa_saf_iodc_hours(station: str, lat: float, lon: float, day: str, zone: ZoneInfo) -> dict[str, Any]:
    """The local day's hourly native EUMETSAT LSA SAF IODC MDSSFTD (15-min mean)."""
    from . import lsa_saf_iodc_radiation as iodc  # noqa: PLC0415

    d = datetime.fromisoformat(day).date()
    now_utc = datetime.now(timezone.utc)
    values: list[float | None] = [None] * 24
    wanted: dict[int, datetime] = {}
    for h in range(24):
        end_utc = datetime.combine(d, dtime(h), zone).astimezone(timezone.utc)
        start_utc = (end_utc - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        middle = start_utc + timedelta(minutes=30)
        if start_utc + iodc.PUBLISH_AFTER_HOUR_START > now_utc:
            continue
        if _clear_sky_ghi(lat, lon, middle) <= 0.0:
            values[h] = 0.0
            continue
        wanted[h] = start_utc
    try:
        got = iodc.measured(station, list(wanted.values()))
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "values": values, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
    for h, start_utc in wanted.items():
        values[h] = got.get(start_utc.strftime("%Y-%m-%dT%H:00Z"))
    st_info = iodc.status()
    today = d == now_utc.astimezone(zone).date()
    return {
        "available": any(v for v in values),
        "values": values,
        "fetched_at_utc": st_info.get("last_read_at_utc"),
        "pending_hours": sum(1 for h in wanted if values[h] is None),
        "reason": st_info.get("last_error"),
        "latest": iodc.latest_scan(station) if today else None,
    }


def _himawari_l1b_hours(
    station: str,
    lat: float,
    lon: float,
    day: str,
    zone: ZoneInfo,
    *,
    subhourly_scans: Sequence[datetime] | None = None,
) -> dict[str, Any]:
    """The local day's hourly NOAA AWS Himawari-9 L1b Heliosat-2 SWR (6-scan mean) plus 10-min sub-hourly scans."""
    from . import himawari_l1b_radiation as hima  # noqa: PLC0415
    from .seb_bsm import l2_swr as seb_l2  # noqa: PLC0415

    d = datetime.fromisoformat(day).date()
    now_utc = datetime.now(timezone.utc)
    values: list[float | None] = [None] * 24
    wanted: dict[int, datetime] = {}
    for h in range(24):
        end_utc = datetime.combine(d, dtime(h), zone).astimezone(timezone.utc)
        start_utc = (end_utc - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        middle = start_utc + timedelta(minutes=30)
        if start_utc + hima.PUBLISH_AFTER_HOUR_START > now_utc:
            continue
        if _clear_sky_ghi(lat, lon, middle) <= 0.0:
            values[h] = 0.0
            continue
        wanted[h] = start_utc
    try:
        got = hima.measured(station, list(wanted.values()))
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "values": values, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
    for h, start_utc in wanted.items():
        values[h] = got.get(start_utc.strftime("%Y-%m-%dT%H:00Z"))

    l2_values: dict[str, float | None] = {}
    l2_pending: list[str] = []
    if subhourly_scans:
        wanted_l2: dict[str, datetime] = {}
        keep_cutoff = now_utc - timedelta(hours=hima.KEEP_HOURS)
        for raw_scan in subhourly_scans:
            scan = _nearest_10min_utc(raw_scan)
            scan_key = scan.strftime("%Y-%m-%dT%H:%MZ")
            if scan_key in l2_values or scan_key in wanted_l2:
                continue
            if scan + hima.PUBLISH_AFTER_FRAME > now_utc or scan < keep_cutoff:
                continue
            if _clear_sky_ghi(lat, lon, scan) <= 0.0:
                l2_values[scan_key] = 0.0
                continue
            wanted_l2[scan_key] = scan
        if wanted_l2:
            try:
                got_l2 = seb_l2.subhourly_l1b_scans(station, list(wanted_l2.values()))
            except Exception:  # noqa: BLE001
                got_l2 = {}
            for scan_key in sorted(wanted_l2):
                val = got_l2.get(scan_key)
                if val is not None:
                    l2_values[scan_key] = val
                else:
                    l2_pending.append(scan_key)

    st_info = hima.status()
    today = d == now_utc.astimezone(zone).date()
    latest_doc = None
    if today:
        try:
            latest_doc = seb_l2.latest_l1b_scan(station)
        except Exception:  # noqa: BLE001
            latest_doc = None
        if latest_doc is None:
            latest_doc = hima.latest_scan(station)
    return {
        "available": any(v for v in values),
        "values": values,
        "fetched_at_utc": st_info.get("last_read_at_utc"),
        "pending_hours": sum(1 for h in wanted if values[h] is None),
        "reason": st_info.get("last_error"),
        "latest": latest_doc,
        "l2_scans": l2_values,
        "l2_pending_scans": l2_pending,
    }


def _goes_hours(station: str, lat: float, lon: float, day: str, zone: ZoneInfo) -> dict[str, Any]:
    """The local day's hourly GOES DSR (mean of all 6x10-min scans in each hour),
    as far as the background reader has it; night hours are zero."""

    from . import goes_surface_radiation as goes  # noqa: PLC0415

    d = datetime.fromisoformat(day).date()
    now_utc = datetime.now(timezone.utc)
    values: list[float | None] = [None] * 24
    wanted: dict[int, datetime] = {}
    for h in range(24):
        end_utc = datetime.combine(d, dtime(h), zone).astimezone(timezone.utc)
        start_utc = (end_utc - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        middle = start_utc + timedelta(minutes=30)
        if start_utc + goes.PUBLISH_AFTER_HOUR_START > now_utc:
            continue  # the hour's last scan (:50) is not public yet
        if _clear_sky_ghi(lat, lon, middle) <= 0.0:
            values[h] = 0.0
            continue
        wanted[h] = start_utc
    try:
        got = goes.measured(station, lat, lon, sorted(wanted.values(), reverse=True), kind="dsr_hour")
    except Exception as exc:  # noqa: BLE001 -- the column says why
        return {"available": False, "values": values, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
    for h, start_utc in wanted.items():
        values[h] = got.get(start_utc.isoformat())
    return {"available": any(v for v in values), "values": values,
            "fetched_at_utc": _iso(now_utc), "pending_hours": sum(1 for h in wanted if values[h] is None)}


#: Aerosol (user 2026-10-25「增加气溶胶的数据」): the CAMS forecast through
#: Open-Meteo's air-quality API (its own quota lane, kept three hours: CAMS runs
#: twice a day), set against the satellite's measured optical depth -- JAXA
#: Himawari over Asia and Oceania, GOES over the Americas; Europe, Africa and
#: the Middle East have no open geostationary aerosol, forecast only there.
OPEN_METEO_AIR_QUALITY = "https://air-quality-api.open-meteo.com/v1/air-quality"
AEROSOL_QUOTA_LANE = "station_day_board_aerosol"
AEROSOL_CACHE_SECONDS = 3 * 3600.0
_AEROSOL_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_AEROSOL_LOCK = threading.Lock()
_AEROSOL_QUEUE: queue.Queue = queue.Queue(maxsize=8)
_AEROSOL_PENDING: set[tuple[str, str]] = set()
_AEROSOL_WORKER: threading.Thread | None = None


def _aerosol_worker(work: queue.Queue) -> None:
    while True:
        key, args = work.get()
        try:
            from .resource_bounds import assert_process_memory_budget  # noqa: PLC0415

            assert_process_memory_budget(projected_bytes=64 * 1024**2, limit=512 * 1024**2)
            out = _fetch_open_meteo_aerosol(*args)
            assert_process_memory_budget(limit=512 * 1024**2)
        except Exception as exc:  # noqa: BLE001 -- reference failure cannot stop decisions
            out = {"available": False, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
        with _AEROSOL_LOCK:
            _AEROSOL_CACHE[key] = (time.monotonic(), out)
            _AEROSOL_PENDING.discard(key)
            if len(_AEROSOL_CACHE) > 256:
                del _AEROSOL_CACHE[min(_AEROSOL_CACHE, key=lambda k: _AEROSOL_CACHE[k][0])]
        work.task_done()


def _open_meteo_aerosol(lat: float, lon: float, tz: str, day: str) -> dict[str, Any]:
    """Read the reference cache; one bounded background queue fetches CAMS.

    A failed 20-second request on each of four days used to hold back all
    newly committed probabilities. Failed pulls wait 60 seconds before retry.
    """
    global _AEROSOL_WORKER
    key = (f"{lat:.3f},{lon:.3f}", day)
    with _AEROSOL_LOCK:
        hit = _AEROSOL_CACHE.get(key)
        ttl = AEROSOL_CACHE_SECONDS if hit and hit[1].get("available") else 60.0
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        if open_meteo_cache_only.get():
            return hit[1] if (hit and hit[1].get("available")) else {
                "available": False, "reason": "静态快照跳过实时气溶胶拉取",
            }
        if key not in _AEROSOL_PENDING and len(_AEROSOL_PENDING) < 8:
            _AEROSOL_QUEUE.put_nowait((key, (lat, lon, tz, day)))
            _AEROSOL_PENDING.add(key)
            if _AEROSOL_WORKER is None:
                _AEROSOL_WORKER = threading.Thread(
                    target=_aerosol_worker, args=(_AEROSOL_QUEUE,), name="board-aerosol", daemon=True,
                )
                _AEROSOL_WORKER.start()
        reason = "气溶胶预报后台读取中" if key in _AEROSOL_PENDING else "气溶胶预报读取繁忙，稍后重试"
        return {**(hit[1] if hit else {"available": False}), "reason": reason}


def _fetch_open_meteo_aerosol(lat: float, lon: float, tz: str, day: str) -> dict[str, Any]:
    """The local day's hourly CAMS aerosol optical depth (550 nm) and dust
    (µg/m³); ``{"available": False, "reason"}`` when refused or failed."""

    import ssl  # noqa: PLC0415
    import time  # noqa: PLC0415
    from urllib.parse import urlencode  # noqa: PLC0415
    from urllib.request import Request, urlopen  # noqa: PLC0415

    from . import open_meteo_quota as quota  # noqa: PLC0415

    if _DAY_REFUSED_UNTIL and datetime.now(timezone.utc).isoformat() < _DAY_REFUSED_UNTIL[0]:
        return {"available": False, "reason": "Open-Meteo 当日额度已满，00:00Z 恢复"}
    try:
        quota.charge(AEROSOL_QUOTA_LANE, 1)
    except quota.QuotaRefused as exc:
        return {"available": False, "reason": f"气溶胶预报当日份额已用完（{str(exc).rsplit(':', 1)[-1]}）"}
    query = urlencode({"latitude": lat, "longitude": lon, "timezone": tz, "start_date": day, "end_date": day,
                       "hourly": "aerosol_optical_depth,dust"})
    try:
        import certifi  # noqa: PLC0415

        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        context = ssl.create_default_context()
    try:
        with urlopen(Request(f"{OPEN_METEO_AIR_QUALITY}?{query}", headers={"User-Agent": "weather-board-station-day"}),
                     timeout=20, context=context) as resp:  # noqa: S310 -- fixed https host
            raw = resp.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise ValueError("aerosol response exceeds 2 MiB")
            hourly = json.loads(raw.decode("utf-8")).get("hourly") or {}
            if any(len(hourly.get(k) or []) > 25 for k in ("time", "aerosol_optical_depth", "dust")):
                raise ValueError("aerosol response exceeds one local day")
    except Exception as exc:  # noqa: BLE001 -- the card says why
        return {"available": False, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
    out = {"available": bool(hourly.get("time")), "aod": [_float(v) for v in hourly.get("aerosol_optical_depth") or []],
           "dust": [_float(v) for v in hourly.get("dust") or []], "fetched_at_utc": _iso(datetime.now(timezone.utc))}
    return out


def _at(values: Sequence[Any] | None, index: int) -> Any:
    return values[index] if values and index < len(values) else None


def _satellite_aerosol(station: str, lat: float, lon: float, day: str, zone: ZoneInfo) -> dict[str, Any]:
    """The local day's measured aerosol optical depth per hour h: Himawari's
    hourly file starting at h:00 (JAXA, Asia/Oceania) or the GOES scan at h:00
    (the Americas); clear daylight only, a scan not read yet arrives later."""

    from . import goes_surface_radiation as goes  # noqa: PLC0415
    from . import jaxa_ptree_radiation as jaxa  # noqa: PLC0415

    d = datetime.fromisoformat(day).date()
    now_utc = datetime.now(timezone.utc)
    starts = {h: datetime.combine(d, dtime(h), zone).astimezone(timezone.utc) for h in range(24)}
    values: list[float | None] = [None] * 24
    try:
        if jaxa.clp_cell(lat, lon) is not None:
            wanted = {h: at for h, at in starts.items()
                      if at + jaxa.ARP_PUBLISH_AFTER <= now_utc and _solar_elevation_deg(lat, lon, at) > 10.0}
            got = jaxa.aerosol(station, list(wanted.values()))
            for h, at in wanted.items():
                rec = got.get(at.strftime("%Y-%m-%dT%H:00Z"))
                values[h] = (rec or {}).get("aod")
            label = jaxa.ARP_LABEL
        elif SKIN_LON_WEST < lon < SKIN_LON_EAST:
            wanted = {h: at for h, at in starts.items()
                      if at + timedelta(minutes=20) <= now_utc and _solar_elevation_deg(lat, lon, at) > 10.0}
            got = goes.measured(station, lat, lon, sorted(wanted.values(), reverse=True), kind="aod")
            for h, at in wanted.items():
                values[h] = got.get(at.isoformat())
            label = goes.AOD_LABEL
        else:
            return {"covered": False, "values": values, "reason": "no_open_geostationary_aerosol"}
    except Exception as exc:  # noqa: BLE001 -- the card says why
        return {"covered": True, "values": values, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
    return {"covered": True, "values": values, "label": label, "fetched_at_utc": _iso(now_utc)}


#: GOES-East/West see the Americas fleet; elsewhere no geostationary skin
#: temperature is open without an account (user 2026-10-24「先接地表皮温」).
SKIN_LON_WEST, SKIN_LON_EAST = -170.0, -30.0


def _goes_skin_hours(station: str, lat: float, lon: float, day: str, zone: ZoneInfo) -> dict[str, Any]:
    """The local day's GOES land surface skin temperature (°C): hour h is the
    hourly scan nearest h:00 (the forecast's soil 0 cm is the value at the
    stamp); cloudy hours have none; a scan not read yet arrives later."""

    from . import goes_surface_radiation as goes  # noqa: PLC0415

    if not SKIN_LON_WEST < lon < SKIN_LON_EAST:
        return {"available": False, "values": [None] * 24, "reason": "no_open_skin_temperature_here"}
    d = datetime.fromisoformat(day).date()
    now_utc = datetime.now(timezone.utc)
    wanted = {h: datetime.combine(d, dtime(h), zone).astimezone(timezone.utc) for h in range(24)}
    # Published about 15 minutes after the scan.
    wanted = {h: at for h, at in wanted.items() if at + timedelta(minutes=20) <= now_utc}
    values: list[float | None] = [None] * 24
    try:
        got = goes.measured(station, lat, lon, sorted(wanted.values(), reverse=True), kind="lst")
    except Exception as exc:  # noqa: BLE001 -- the card says why
        return {"available": False, "values": values, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
    for h, instant in wanted.items():
        values[h] = got.get(instant.isoformat())
    return {"available": any(v is not None for v in values), "values": values, "label": goes.LST_LABEL,
            "fetched_at_utc": _iso(now_utc), "asked_hours": len(wanted)}


#: The skin card's usual offset (user 2026-10-24「卡片按本站近 7 天同一整点的
#: 「卫星皮温−预报地表」常态差扣掉后再判冷暖」): the same local hour on the
#: seven days before, at least this many clear pairs.
SKIN_NORMAL_DAYS, SKIN_NORMAL_MIN_PAIRS = 7, 3
_SOIL_HISTORY_CACHE: dict[tuple[str, str], tuple[float, list[float | None]]] = {}


def _open_meteo_soil_history(lat: float, lon: float, tz: str, first: str, last: str) -> list[float | None] | None:
    """Hourly soil temperature at 0 cm over closed local days ``first``..``last``
    (latest run, one call, kept six hours); None when refused or failed."""

    import ssl  # noqa: PLC0415
    import time  # noqa: PLC0415
    from urllib.parse import urlencode  # noqa: PLC0415
    from urllib.request import Request, urlopen  # noqa: PLC0415

    from . import open_meteo_quota as quota  # noqa: PLC0415

    key = (f"{lat:.3f},{lon:.3f}", f"{first}..{last}")
    hit = _SOIL_HISTORY_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < CLOSED_DAY_CACHE_SECONDS:
        return hit[1]
    if open_meteo_cache_only.get():
        return hit[1] if hit else None
    if _DAY_REFUSED_UNTIL and datetime.now(timezone.utc).isoformat() < _DAY_REFUSED_UNTIL[0]:
        return None
    try:
        quota.charge(quota_lane.get(), 1)
    except quota.QuotaRefused:
        return None
    query = urlencode({"latitude": lat, "longitude": lon, "timezone": tz, "start_date": first,
                       "end_date": last, "hourly": "soil_temperature_0cm"})
    try:
        import certifi  # noqa: PLC0415

        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        context = ssl.create_default_context()
    try:
        with urlopen(Request(f"{OPEN_METEO_PREVIOUS_RUNS}?{query}",
                             headers={"User-Agent": "weather-board-station-day"}),
                     timeout=20, context=context) as resp:  # noqa: S310 -- fixed https host
            values = [_float(v) for v in (json.loads(resp.read().decode("utf-8")).get("hourly") or {}).get("soil_temperature_0cm") or []]
    except Exception:  # noqa: BLE001 -- the card shows the raw difference
        return None
    _SOIL_HISTORY_CACHE[key] = (time.monotonic(), values)
    return values


def _skin_normal(station: str, lat: float, lon: float, day: str, zone: ZoneInfo, hour: int) -> dict[str, Any]:
    """The mean of (GOES skin - forecast surface) at local ``hour`` over the
    seven days before ``day``; scans not read yet are queued and counted."""

    from . import goes_surface_radiation as goes  # noqa: PLC0415

    d = datetime.fromisoformat(day).date()
    days = [d - timedelta(days=k) for k in range(SKIN_NORMAL_DAYS, 0, -1)]
    soil = _open_meteo_soil_history(lat, lon, str(zone.key), days[0].isoformat(), days[-1].isoformat())
    instants = [datetime.combine(x, dtime(hour), zone).astimezone(timezone.utc) for x in days]
    got = goes.measured(station, lat, lon, instants, kind="lst")
    pairs = []
    for i, at in enumerate(instants):
        skin_c = got.get(at.isoformat())
        fc = soil[i * 24 + hour] if soil is not None and i * 24 + hour < len(soil) else None
        if skin_c is not None and fc is not None:
            pairs.append(skin_c - fc)
    ok = len(pairs) >= SKIN_NORMAL_MIN_PAIRS
    return {"hour": hour, "offset_c": round(sum(pairs) / len(pairs), 2) if ok else None,
            "pairs": len(pairs), "days": SKIN_NORMAL_DAYS, "forecast_read": soil is not None,
            "unread": sum(1 for at in instants if at.isoformat() not in got)}


def _clear_sky_ghi(lat: float, lon: float, when_utc: datetime) -> float:
    """Haurwitz clear-sky global horizontal irradiance, W/m^2."""

    cosz = _solar_cosz(lat, lon, when_utc)
    return 0.0 if cosz <= 0.01 else 1098.0 * cosz * math.exp(-0.057 / cosz)


def _solar_elevation_deg(lat: float, lon: float, when_utc: datetime) -> float:
    """The sun's elevation above the horizon, degrees (negative below it)."""

    return math.degrees(math.asin(max(-1.0, min(1.0, _solar_cosz(lat, lon, when_utc)))))


def _solar_cosz(lat: float, lon: float, when_utc: datetime) -> float:
    """Cosine of the solar zenith angle (NOAA's Fourier-series declination and
    equation of time)."""

    n = when_utc.timetuple().tm_yday
    hour = when_utc.hour + when_utc.minute / 60.0
    gamma = 2 * math.pi / 365 * (n - 1 + (hour - 12) / 24)
    decl = (0.006918 - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma)
            - 0.006758 * math.cos(2 * gamma) + 0.000907 * math.sin(2 * gamma)
            - 0.002697 * math.cos(3 * gamma) + 0.00148 * math.sin(3 * gamma))
    eot = 229.18 * (0.000075 + 0.001868 * math.cos(gamma) - 0.032077 * math.sin(gamma)
                    - 0.014615 * math.cos(2 * gamma) - 0.040849 * math.sin(2 * gamma))
    solar_minutes = hour * 60 + eot + 4 * lon
    ha = math.radians(solar_minutes / 4 - 180)
    phi = math.radians(lat)
    return math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(ha)


# How much the maximum moves per 1% of sunshine against the forecast, sunshine alone (user 2026-11-06
# 「在这里卡片里把对温度的影响显式出来」): docs/research/tmax_physics_m3_eval_20261021/sun_pct_slope.py.
SUN_PCT_SLOPE_PATH = ROOT / "config" / "ui" / "sun_pct_tmax_slope_v1.json"


def _sun_pct_slope(station: str) -> dict[str, Any] | None:
    try:
        fit = json.loads(SUN_PCT_SLOPE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    own = (fit.get("stations") or {}).get(station)
    return {"c_per_pct": own["c_per_pct"] if own else fit.get("fleet_c_per_pct"), "station_fit": own is not None,
            "fleet_c_per_pct": fit.get("fleet_c_per_pct"), "n": own["n"] if own else None, "window": fit.get("window")}


_P0_HEAD_UNSET = object()


def _p0_native_temp_curve(
    conn,
    station: str,
    day: str,
    zone: ZoneInfo,
    *,
    p0_head: Any = _P0_HEAD_UNSET,
) -> tuple[list[float] | None, dict[str, Any]]:
    """Compute ``mu_P0 + Nat_Roll`` 24-hour temperature curve matching ``p0_mos_bayes_v4``."""

    from .contracts import ContractError  # noqa: PLC0415
    from .mos_native_shape import (  # noqa: PLC0415
        SHAPE_AGGREGATION_DELTA_STITCH_V4_P5,
        TEMPERATURE_REFERENCE_MODE_NATIVE,
        TEMPERATURE_REFERENCE_MODE_OM,
        default_skill_path_for_mode,
        extract_native_shape_from_conn,
        load_shape_skill_mae,
        p0_curve_anchor_c,
    )

    if conn is None:
        return None, {"mode": TEMPERATURE_REFERENCE_MODE_OM, "reason": "no_db_connection"}
    if p0_head is _P0_HEAD_UNSET:
        try:
            p0_head = _envelope_head(conn, station, day, "P0")
        except sqlite3.Error:
            return None, {"mode": TEMPERATURE_REFERENCE_MODE_OM, "reason": "p0_query_unavailable"}
    if not isinstance(p0_head, Mapping):
        return None, {"mode": TEMPERATURE_REFERENCE_MODE_OM, "reason": "p0_envelope_missing"}
    ordinals = p0_head.get("ordinals") or {}
    ordered = [k for k, _ in sorted(ordinals.items(), key=lambda kv: int(kv[1]))]
    lineage = p0_head.get("lineage") or {}
    intervals = _json(lineage.get("bucket_intervals_c_json"), {})
    try:
        mu_p0_c = p0_curve_anchor_c({
            "ordered_buckets": ordered,
            "bucket_intervals_c": intervals,
            "probabilities": p0_head.get("vector") or {},
            "lineage": lineage,
        }, shape_aggregation_mode=SHAPE_AGGREGATION_DELTA_STITCH_V4_P5)
        now_utc = datetime.now(timezone.utc)
        end_of_day_utc = datetime.combine(date.fromisoformat(day) + timedelta(days=1), dtime(0), zone).astimezone(timezone.utc)
        as_of_dt = min(now_utc, end_of_day_utc)
        as_of_utc = as_of_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        computed_at_utc = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        shape_doc = extract_native_shape_from_conn(
            conn,
            station_id=station,
            event_date=day,
            settlement_timezone=str(zone.key),
            as_of_utc=as_of_utc,
            computed_at_utc=computed_at_utc,
            aggregation_mode=SHAPE_AGGREGATION_DELTA_STITCH_V4_P5,
            skill_mae=load_shape_skill_mae(default_skill_path_for_mode(SHAPE_AGGREGATION_DELTA_STITCH_V4_P5)),
        )
    except (ContractError, sqlite3.Error, ValueError, TypeError) as exc:
        return None, {"mode": TEMPERATURE_REFERENCE_MODE_OM, "reason": str(exc)}
    curve_24 = [round(mu_p0_c + float(s), 2) for s in shape_doc["shape_c_24"]]
    return curve_24, {
        "mode": TEMPERATURE_REFERENCE_MODE_NATIVE,
        "p0_mu_c": round(mu_p0_c, 2),
        "p0_checkpoint_id": p0_head.get("checkpoint_id"),
        "p0_decided_at_utc": p0_head.get("decided_at_utc"),
        "p0_version": p0_head.get("version"),
        "native_systems": list(shape_doc["systems_used"]),
        "as_of_utc": as_of_utc,
        "reason": None,
    }


def _hourly_vs_forecast(conn, station: str, day: str, zone: ZoneInfo,
                        metar: list[dict[str, Any]], *, extras: bool = True,
                        fast_sky_only: bool = False,
                        p0_head: Any = _P0_HEAD_UNSET) -> dict[str, Any]:
    """``extras=False`` leaves out the cards no reading needs (skin temperature,
    aerosol): the estimate-hit MOS recompute walks closed days and must not
    fetch their satellite files or spend the aerosol quota."""
    where = _station_lat_lon(conn, station)
    if where is None:
        return {"available": False, "reason": "no_station_coordinates"}
    lat, lon = where
    fc = _open_meteo_hourly(lat, lon, str(zone.key), day)
    product = _satellite_product(lon)
    started = datetime.fromisoformat(day).date() <= datetime.now(timezone.utc).astimezone(zone).date()
    settling_metar = [m for m in metar if m.get("settles", True)]
    by_hour: dict[int, dict[str, Any]] = {}
    for m in settling_metar:
        when = _utc(m["valid_at_utc"])
        if when is None:
            continue
        local = when.astimezone(zone)
        if local.minute <= 10:             # the routine report at the hour
            by_hour[local.hour] = m
    # US ASOS stations file the routine report at :51-:56 (KSEA :53, KSFO :56), never within ten minutes
    # after the hour: every hour of their table was empty and the MOS card unread or read on a stray
    # special (2026-11-13: MOS hit rate 24% at the F stations at every hour, 86% at the C ones).  An hour
    # without its own report takes the nearest one within 30 minutes of the hour, as the fit's store does.
    stamped = [(w, m) for m in settling_metar for w in [_utc(m["valid_at_utc"])] if w is not None]
    day0 = datetime.fromisoformat(day).date()
    for h in range(24):
        if h in by_hour:
            continue
        at = datetime.combine(day0, dtime(h), zone)
        near = min(stamped, key=lambda x: abs((x[0] - at).total_seconds()), default=None)
        if near is not None and abs((near[0] - at).total_seconds()) < 1800:
            by_hour[h] = near[1]
    matched_ids = {id(m) for m in by_hour.values()}
    matched_valid_by_hour = {h: str(m.get("valid_at_utc") or "") for h, m in by_hour.items()}
    day_high_c = _settled_high(metar)
    stamped_temps = [
        (w, w.astimezone(zone), float(m["temp_c"]))
        for w, m in stamped
        if m.get("temp_c") is not None
    ]
    subhourly_metar: list[tuple[datetime, datetime, datetime, dict[str, Any]]] = []
    for m in settling_metar:
        if id(m) in matched_ids:
            continue
        when = _utc(m.get("valid_at_utc"))
        if when is None:
            continue
        local = when.astimezone(zone)
        if local.date().isoformat() != day:
            continue
        if str(m.get("valid_at_utc") or "") == matched_valid_by_hour.get(local.hour):
            continue
        subhourly_metar.append((when, local, _nearest_10min_utc(when), m))
    # A day not begun has nothing measured yet (the archive answers 400).
    from . import dwd_sis_radiation as dwd_sis  # noqa: PLC0415
    from . import lsa_saf_iodc_radiation as iodc  # noqa: PLC0415

    dwd_native_prod = dwd_sis.product_for_station(station)
    sat_fallback_from: str | None = None
    if product == "jaxa_ptree_himawari" and started:
        subhourly_scans = [scan_dt for _w, _loc, scan_dt, _m in subhourly_metar]
        sat = _jaxa_hours(station, lat, lon, day, zone, subhourly_scans=subhourly_scans)
        from . import himawari_l1b_radiation as hima  # noqa: PLC0415
        if (
            not sat.get("available")
            and station in hima.EAST_ASIA_STATIONS
            and (datetime.now(timezone.utc).date() - datetime.fromisoformat(day).date()).days <= 3
        ):
            fb_hima = _himawari_l1b_hours(station, lat, lon, day, zone, subhourly_scans=subhourly_scans)
            if (
                fb_hima.get("available")
                or fb_hima.get("pending_hours", 0) > 0
                or any(v is not None and v > 0 for v in (fb_hima.get("values") or []))
                or ((fb_hima.get("latest") or {}).get("sw_wm2") or 0) > 0
                or any((v or 0) > 0 for v in (fb_hima.get("l2_scans") or {}).values())
            ):
                sat_fallback_from = product
                product = "himawari_l1b_heliosat_v1"
                sat = fb_hima
        if sat_fallback_from is None and not sat.get("available") and station in {
            "WMKK", "WSSS", "ZGGG", "ZGSZ", "ZHHH", "ZUCK", "ZUUU",
        }:
            if iodc.has_credentials() and (datetime.now(timezone.utc).date() - datetime.fromisoformat(day).date()).days <= 3:
                fb_native = _lsa_saf_iodc_hours(station, lat, lon, day, zone)
                if fb_native.get("available") or any(v is not None and v > 0 for v in (fb_native.get("values") or [])):
                    sat_fallback_from = product
                    product = iodc.NATIVE_PRODUCT
                    sat = fb_native
            if sat_fallback_from is None:
                fb_product = "eumetsat_lsa_saf_iodc"
                fb_sat = (
                    _satellite_ahead_of_utc(lat, lon, day, zone, fb_product)
                    if day > datetime.now(timezone.utc).date().isoformat()
                    else _open_meteo_satellite(lat, lon, str(zone.key), day, fb_product)
                )
                if fb_sat.get("available") or any(v is not None and v > 0 for v in (fb_sat.get("values") or [])):
                    sat_fallback_from = product
                    product = fb_product
                    sat = fb_sat
        elif sat_fallback_from is None and not sat.get("available") and station == "NZWN":
            fb_goes = _goes_hours(station, lat, lon, day, zone)
            if fb_goes.get("available") or fb_goes.get("pending_hours", 0) > 0 or any(v is not None and v > 0 for v in (fb_goes.get("values") or [])):
                sat_fallback_from = product
                product = "noaa_goes_dsr"
                sat = fb_goes
    elif station in iodc.PRIMARY_STATIONS and started and iodc.has_credentials() and (datetime.now(timezone.utc).date() - datetime.fromisoformat(day).date()).days <= 3:
        subhourly_scans = [scan_dt for _w, _loc, scan_dt, _m in subhourly_metar]
        sat = _lsa_saf_iodc_hours(station, lat, lon, day, zone)
        if sat.get("available") or any(v is not None and v > 0 for v in (sat.get("values") or [])):
            product = iodc.NATIVE_PRODUCT
        else:
            if station in dwd_sis.EA_STATIONS and (datetime.now(timezone.utc).date() - datetime.fromisoformat(day).date()).days <= 2:
                fb_dwd = _dwd_sis_hours(dwd_sis.NATIVE_EA_PRODUCT, station, lat, lon, day, zone, subhourly_scans=subhourly_scans)
                if fb_dwd.get("available") or any(v is not None and v > 0 for v in (fb_dwd.get("values") or [])):
                    sat_fallback_from = iodc.NATIVE_PRODUCT
                    product = dwd_sis.NATIVE_EA_PRODUCT
                    sat = fb_dwd
            if sat_fallback_from is None:
                fb_product = "eumetsat_lsa_saf_iodc"
                fb_sat = (
                    _satellite_ahead_of_utc(lat, lon, day, zone, fb_product)
                    if day > datetime.now(timezone.utc).date().isoformat()
                    else _open_meteo_satellite(lat, lon, str(zone.key), day, fb_product)
                )
                if fb_sat.get("available") or any(v is not None and v > 0 for v in (fb_sat.get("values") or [])):
                    sat_fallback_from = iodc.NATIVE_PRODUCT
                    product = fb_product
                    sat = fb_sat
                else:
                    product = iodc.NATIVE_PRODUCT
    elif dwd_native_prod == dwd_sis.NATIVE_FD_PRODUCT and started:
        subhourly_scans = [scan_dt for _w, _loc, scan_dt, _m in subhourly_metar]
        sat = _goes_hours(station, lat, lon, day, zone)
        if sat.get("available") or sat.get("pending_hours", 0) > 0 or any(v is not None and v > 0 for v in (sat.get("values") or [])):
            product = "noaa_goes_dsr"
        elif (datetime.now(timezone.utc).date() - datetime.fromisoformat(day).date()).days <= 2:
            fb_fd = _dwd_sis_hours(dwd_native_prod, station, lat, lon, day, zone, subhourly_scans=subhourly_scans)
            if fb_fd.get("available") or any(v is not None and v > 0 for v in (fb_fd.get("values") or [])):
                sat_fallback_from = "noaa_goes_dsr"
                product = dwd_native_prod
                sat = fb_fd
            else:
                product = "noaa_goes_dsr"
        else:
            fb_product = product or "eumetsat_lsa_saf_msg"
            fb_sat = _open_meteo_satellite(lat, lon, str(zone.key), day, fb_product)
            if fb_sat.get("available") or any(v is not None and v > 0 for v in (fb_sat.get("values") or [])):
                sat_fallback_from = "noaa_goes_dsr"
                product = fb_product
                sat = fb_sat
            else:
                product = "noaa_goes_dsr"
    elif dwd_native_prod and started and (datetime.now(timezone.utc).date() - datetime.fromisoformat(day).date()).days <= 2:
        subhourly_scans = [scan_dt for _w, _loc, scan_dt, _m in subhourly_metar]
        sat = _dwd_sis_hours(dwd_native_prod, station, lat, lon, day, zone, subhourly_scans=subhourly_scans)
        if sat.get("available") or any(v is not None and v > 0 for v in (sat.get("values") or [])):
            product = dwd_native_prod
        else:
            if station in iodc.EMEA_FALLBACK_STATIONS and iodc.has_credentials():
                fb_iodc = _lsa_saf_iodc_hours(station, lat, lon, day, zone)
                if fb_iodc.get("available") or any(v is not None and v > 0 for v in (fb_iodc.get("values") or [])):
                    sat_fallback_from = dwd_native_prod
                    product = iodc.NATIVE_PRODUCT
                    sat = fb_iodc
            if sat_fallback_from is None:
                fb_product = product or "dwd_sis_europe_africa_v4"
                fb_sat = (
                    _satellite_ahead_of_utc(lat, lon, day, zone, fb_product)
                    if day > datetime.now(timezone.utc).date().isoformat()
                    else _open_meteo_satellite(lat, lon, str(zone.key), day, fb_product)
                )
                if fb_sat.get("available") or any(v is not None and v > 0 for v in (fb_sat.get("values") or [])):
                    sat_fallback_from = dwd_native_prod
                    product = fb_product
                    sat = fb_sat
                else:
                    product = dwd_native_prod
    elif product and started and day > datetime.now(timezone.utc).date().isoformat():
        sat = _satellite_ahead_of_utc(lat, lon, day, zone, product)
    elif product and started:
        sat = _open_meteo_satellite(lat, lon, str(zone.key), day, product)
    elif started:
        product, sat = "noaa_goes_dsr", _goes_hours(station, lat, lon, day, zone)
    else:
        product = product or "noaa_goes_dsr"
        sat = {"available": False, "reason": "day_not_started"}
    sat_values = sat.get("values") or []
    skin = (_goes_skin_hours(station, lat, lon, day, zone) if started and extras
            else {"available": False, "values": [None] * 24, "reason": "day_not_started" if extras else "not_read"})
    aerosol_fc = _open_meteo_aerosol(lat, lon, str(zone.key), day) if extras else {"available": False}
    aerosol_sat = (_satellite_aerosol(station, lat, lon, day, zone) if started and extras
                   else {"covered": None, "values": [None] * 24, "reason": "day_not_started" if extras else "not_read"})
    hourly = fc.get("hourly") or {}
    times = hourly.get("time") or []
    p0_temp_curve, temp_ref_meta = _p0_native_temp_curve(
        conn, station, day, zone, p0_head=p0_head
    )
    now_utc_dt = datetime.now(timezone.utc)
    now_local = now_utc_dt.astimezone(zone)
    d = datetime.fromisoformat(day).date()
    day_start_local = datetime.combine(d, dtime(0), zone)

    def _valid_24h(seq: Any) -> list[float] | None:
        if not isinstance(seq, (list, tuple)) or len(seq) < 24:
            return None
        vals = [_float(seq[i]) for i in range(24)]
        return [float(v) for v in vals] if all(v is not None for v in vals) else None

    _tau_curve = (
        _valid_24h(p0_temp_curve)
        or _valid_24h(hourly.get("temperature_2m_previous_day1"))
        or _valid_24h(hourly.get("temperature_2m"))
        or [0.0] * 24
    )

    def _solar_tau_at(h_float: float) -> float | None:
        try:
            from .seb_bayes_p1 import compute_solar_progress  # noqa: PLC0415

            sp = compute_solar_progress(
                lat_deg=float(lat),
                lon_deg=float(lon),
                event_date=day,
                tz_name=str(zone.key),
                c_nat_24h=_tau_curve,
                local_hour=max(0.0, min(24.0, float(h_float))),
            )
            return round(float(sp["tau"]), 4)
        except Exception:  # noqa: BLE001
            return None

    rows = []
    for h in range(24):
        start = datetime.combine(d, dtime(h), zone)
        next_hour = start + timedelta(hours=1)
        obs_max_at = max(
            (t for _w, loc, t in stamped_temps if day_start_local <= loc <= start),
            default=None,
        )
        obs_max_in = max(
            (t for w, loc, t in stamped_temps if start < loc < next_hour and w <= now_utc_dt),
            default=None,
        )
        obs_latest_in_utc = max(
            (w for w, loc, _t in stamped_temps if start < loc < next_hour and w <= now_utc_dt),
            default=None,
        )
        def val(name: str, prev: bool = False) -> float | None:
            arr = hourly.get(name + ("_previous_day1" if prev else "")) or []
            return _float(arr[h]) if h < len(arr) else None
        fc_row = {
            "cloud": val("cloud_cover"), "cloud_low": val("cloud_cover_low"),
            "sw": val("shortwave_radiation"), "temp_c": val("temperature_2m"),
            "cloud_d1": val("cloud_cover", True),
            "dew_c": val("dew_point_2m"), "wind_mps": val("wind_speed_10m"), "precip_mm": val("precipitation"),
            "rh_pct": val("relative_humidity_2m"),
            "sw_d1": val("shortwave_radiation", True), "temp_c_d1": val("temperature_2m", True),
            "dew_c_d1": val("dew_point_2m", True), "rh_pct_d1": val("relative_humidity_2m", True),
            "wind_mps_d1": val("wind_speed_10m", True),
            "soil0_c": val("soil_temperature_0cm"), "soil6_c": val("soil_temperature_6cm"),
        } if times else {}
        if p0_temp_curve is not None:
            fc_row["temp_c_p0"] = p0_temp_curve[h]
        obs = by_hour.get(h)
        sat_sw = sat_values[h] if h < len(sat_values) else None
        sat_cloud = (sat.get("clouds") or [None] * 24)[h]
        row: dict[str, Any] = {"hour": h, "past": start <= now_local, "forecast": fc_row, "obs": None,
                               "sat_sw_wm2": None if sat_sw is None else round(sat_sw, 0),
                               "sat_cloud": sat_cloud, "diffs": [],
                               "sat_skin_c": skin["values"][h],
                               "sat_aod": aerosol_sat["values"][h],
                               "aod_fc": _at(aerosol_fc.get("aod"), h), "dust_fc": _at(aerosol_fc.get("dust"), h),
                               # The sun's height at h:00 (user 2026-10-17 「增加一列太阳高度角」)
                               # and solar heating progress tau in [0, 1] (user 2026-12-11 「在METAR 实况列增加这个」).
                               "sun_elev_deg": _solar_elevation_deg(lat, lon, start.astimezone(timezone.utc)),
                               "solar_tau": _solar_tau_at(float(h))}
        if obs_max_at is not None:
            row["obs_max_c_at_hour"] = obs_max_at
        if obs_max_in is not None:
            row["obs_max_c_in_hour"] = obs_max_in
        if obs_latest_in_utc is not None:
            row["obs_latest_in_hour_utc"] = obs_latest_in_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if obs is not None:
            obs_when = _utc(obs.get("valid_at_utc"))
            row["obs_local"] = obs.get("local") or (obs_when.astimezone(zone).strftime("%H:%M") if obs_when else "")
            row["valid_at_utc"] = obs.get("valid_at_utc")
            # A routine report assigned to an hour can fall on the other side of sunrise.
            row["obs_sun_elev_deg"] = _solar_elevation_deg(lat, lon, obs_when) if obs_when is not None else None
            row["is_day_high"] = bool(
                day_high_c is not None
                and obs.get("temp_c") is not None
                and float(obs["temp_c"]) >= day_high_c - 1e-9
            )
            prev = by_hour.get(h - 1)
            covers = [x["cloud_cover"] for x in (prev, obs) if x and x.get("cloud_cover") is not None]
            cover = sum(covers) / len(covers) if covers else None
            # Open-Meteo's radiation at hh:00 is the mean over the hour before.
            clear = _clear_sky_ghi(lat, lon, (start - timedelta(minutes=30)).astimezone(timezone.utc))
            inferred = None if cover is None else clear * (1 - 0.75 * cover ** 3.4)
            row["obs"] = {
                "temp_c": obs.get("temp_c"), "cloud_cover": obs.get("cloud_cover"),
                "cloud_cover_low": obs.get("cloud_cover_low"),
                "clouds": obs.get("clouds") or [], "weathers": obs.get("weathers") or [],
                "visibility_m": obs.get("visibility_m"), "precip": obs.get("precip"),
                "dew_c": obs.get("dew_c"), "wind_mps": obs.get("wind_mps"),
                # 熊先生 2026-10-19 「卡片增加湿度并拟合」: from the report's own pair.
                "rh_pct": relative_humidity(obs.get("temp_c"), obs.get("dew_c")),
                "clear_sky_wm2": round(clear, 0), "inferred_sw_wm2": None if inferred is None else round(inferred, 0),
            }
            diffs = row["diffs"]
            # Align hourly diffs to D1 (same day-ahead ruler as MOS) so a late
            # best_match flip to 100% low cloud does not mask real midday cloud
            # dimming or mark every hour falsely warm. Fall back to latest when
            # D1 is absent.
            # Sun / cloud shading diffs only apply in daylight (sun_elev_deg >= 0):
            # nighttime cloud insulates rather than shades, and Open-Meteo D1 only
            # archives total cloud (low+mid+high) while METAR reports low cloud
            # (<= 3 km), so obs_low < cloud_d1 at night or under mid/high cloud is
            # NOT a valid "clearer than D1" signal (user 2026-11-25).
            sw_ref = fc_row.get("sw_d1")
            sw_tag = "D1 预报"
            if sw_ref is None:
                sw_ref = fc_row.get("sw")
                sw_tag = "最新预报"
            # Only use real satellite measurements for solar radiation diffs;
            # never fall back to METAR low-cloud inferred solar radiation.
            seen, basis = (sat_sw, "卫星实测") if product else (None, "无卫星")
            daytime = row["sun_elev_deg"] is None or row["sun_elev_deg"] > 0
            cloud_d1 = fc_row.get("cloud_d1")
            cloud_low_fc = fc_row.get("cloud_low")
            use_d1_total = cloud_low_fc is None and cloud_d1 is not None
            cloud_ref = cloud_low_fc if cloud_low_fc is not None else cloud_d1
            cloud_label = "D1 总云" if use_d1_total else "预报低云"
            if daytime and cloud_ref is not None and obs.get("cloud_cover_low") is not None:
                gap = obs["cloud_cover_low"] - cloud_ref / 100.0
                if gap >= CLOUD_DIFF:
                    diffs.append({"kind": "cloud", "dir": "more", "text": f"比{' D1 ' if use_d1_total else '预报'}多云（低云实况 {obs['cloud_cover_low']:.0%} 对{cloud_label} {cloud_ref:.0f}%）"})
                elif gap <= -CLOUD_DIFF:
                    # When comparing against low-cloud forecast (same <=3 km ceiling),
                    # obs_low < cloud_low_fc is already same-layer. Only guard against
                    # mid/high cloud when falling back to D1 total cloud.
                    high_cloud_only = (
                        use_d1_total
                        and cloud_low_fc is not None
                        and cloud_low_fc <= cloud_d1 - 25.0
                    )
                    sat_still_cloudy = (
                        use_d1_total
                        and isinstance(sat_cloud, dict)
                        and sat_cloud.get("state") == "ok"
                        and sat_cloud.get("cover") is not None
                        and (sat_cloud["cover"] - cloud_d1 / 100.0) > -CLOUD_DIFF
                    )
                    sun_still_dimmed = (
                        use_d1_total
                        and sw_ref is not None
                        and sw_ref >= RADIATION_DIFF_MIN_WM2
                        and seen is not None
                        and seen < 0.9 * sw_ref
                    )
                    if not (high_cloud_only or sat_still_cloudy or sun_still_dimmed):
                        diffs.append({"kind": "cloud", "dir": "less", "text": f"比{' D1 ' if use_d1_total else '预报'}偏晴（低云实况 {obs['cloud_cover_low']:.0%} 对{cloud_label} {cloud_ref:.0f}%）"})
            if seen is not None and sw_ref is not None and max(seen, sw_ref) >= RADIATION_DIFF_MIN_WM2:
                gap = seen - sw_ref
                if abs(gap) >= RADIATION_DIFF_MIN_WM2 and abs(gap) >= RADIATION_DIFF_FRAC * max(sw_ref, 1.0):
                    pct = 100.0 * gap / max(sw_ref, 1.0)
                    diffs.append({"kind": "sw", "dir": "more" if gap > 0 else "less",
                                  "text": f"日照{'强于' if gap > 0 else '弱于'}{sw_tag} {pct:+.0f}%（{basis} {seen:.0f} 对 {sw_ref:.0f} W/m²）"})
            t_ref = fc_row.get("temp_c_p0")
            t_tag = " P0 基准"
            if t_ref is None:
                t_ref = fc_row.get("temp_c_d1")
                t_tag = "D1 预报"
            if t_ref is None:
                t_ref = fc_row.get("temp_c")
                t_tag = "最新预报"
            if t_ref is not None and obs.get("temp_c") is not None:
                gap = obs["temp_c"] - t_ref
                if abs(gap) >= TEMP_DIFF_C:
                    diffs.append({"kind": "temp", "dir": "more" if gap > 0 else "less",
                                  "text": f"比{t_tag}{'暖' if gap > 0 else '冷'} {abs(gap):.2f}°C"})
            vis = obs.get("visibility_m")
            if vis is not None and vis < HAZE_VISIBILITY_M:
                diffs.append({"kind": "haze", "dir": "less", "text": f"能见度 {vis:.0f} m（霾/雾，削弱日照）"})
            if obs.get("precip"):
                diffs.append({"kind": "rain", "dir": "less", "text": "有降水"})
        rows.append(row)
    sums = {k: (round(sum(r["forecast"].get(k) or 0 for r in rows) * 0.0036, 2) if times else None)
            for k in ("sw", "sw_d1")}
    # Full-day forecast radiation (user 2026-11-25): freeze at local noon from
    # SSOT's pre-noon forward capture (same cutoff as capture_station_forecast_physics)
    # so post-noon Open-Meteo retroactive overwrites (e.g. ZUUU 12.6 -> 8.1 MJ/m2)
    # never corrupt today's or historical days' "预报日照" card.
    noon_local = datetime.combine(d, dtime(12), zone)
    past_noon = now_local >= noon_local
    pre_noon_sw = _pre_noon_radiation_forecast(conn, station, day, zone) if (past_noon and not fast_sky_only) else None
    pre_noon_tmax = _pre_noon_tmax_forecast(station, day, zone) if (past_noon and not fast_sky_only) else None
    raw_tmax = max((r["forecast"].get("temp_c") for r in rows if (r.get("forecast") or {}).get("temp_c") is not None), default=None)
    forecast_sw_mj = pre_noon_sw[0] if pre_noon_sw is not None else sums["sw"]
    forecast_sw_at = pre_noon_sw[1] if pre_noon_sw is not None else (fc.get("sw_changed_at_utc") or fc.get("fetched_at_utc"))
    forecast_tmax_c = pre_noon_tmax[0] if pre_noon_tmax is not None else (None if raw_tmax is None else round(float(raw_tmax), 1))
    forecast_tmax_at = pre_noon_tmax[1] if pre_noon_tmax is not None else (fc.get("tmax_changed_at_utc") or fc.get("fetched_at_utc"))
    forecast_frozen = past_noon or _daylight_over(lat, lon, str(zone.key), day, now_local.astimezone(timezone.utc))
    hourly_snapshot_overwritten = bool(
        past_noon and (
            (pre_noon_sw is not None and sums["sw"] is not None and abs(sums["sw"] - pre_noon_sw[0]) >= 0.8)
            or (pre_noon_tmax is not None and raw_tmax is not None and abs(float(raw_tmax) - pre_noon_tmax[0]) >= 0.8)
        )
    )
    skin_last = next((r for r in reversed(rows) if r["sat_skin_c"] is not None
                      and (r["forecast"] or {}).get("soil0_c") is not None), None)
    skin_normal = _skin_normal(station, lat, lon, day, zone, skin_last["hour"]) if skin_last and extras else None
    past = [r for r in rows if r["obs"] and r["obs"]["inferred_sw_wm2"] is not None]
    measured = [r for r in rows if r["past"] and r["sat_sw_wm2"] is not None]
    measured_d1 = [r["forecast"].get("sw_d1") for r in measured]
    past_d1 = [r["forecast"].get("sw_d1") for r in past]
    vza_deg = _sat_viewing_zenith_deg(lat, lon, product)
    limb_biased = bool(
        sat_fallback_from == "jaxa_ptree_himawari"
        and vza_deg is not None
        and vza_deg >= SAT_LIMB_VZA_WARN_DEG
    )
    # Charter 285 v10 (2026-12-01): Asia-Pacific 7 stations use EUMETSAT IODC
    # satellite fallback for FULL_SAT_MOS; only fall back to METAR_ONLY_NO_SAT
    # when no usable satellite observation is available.
    use_metar_only_mos = bool(
        not sat.get("available")
        and not any(v is not None and v > 0 for v in sat_values)
    )
    l2_by_scan = sat.get("l2_scans") or {}
    l2_pending_set = set(sat.get("l2_pending_scans") or [])
    cloud_by_scan = {
        c["scan_utc"]: c
        for c in (sat.get("clouds") or [])
        if isinstance(c, dict) and c.get("scan_utc")
    }
    _subhourly_10m_prods = ("jaxa_ptree_himawari", "himawari_l1b_heliosat_v1", "dwd_sis_ea_v4")
    subhourly_obs: list[dict[str, Any]] = []
    for when, local, scan_dt, m in subhourly_metar:
        scan_key = scan_dt.strftime("%Y-%m-%dT%H:%MZ")
        sat_sw = l2_by_scan.get(scan_key) if product in _subhourly_10m_prods else None
        sat_cloud = cloud_by_scan.get(scan_key) if product == "jaxa_ptree_himawari" else None
        next_h = local.hour + 1
        fc_sw_ref = None
        fc_sw_hour = None
        if 0 <= next_h < len(rows):
            f_next = rows[next_h].get("forecast") or {}
            fc_sw_ref = f_next.get("sw_d1") if f_next.get("sw_d1") is not None else f_next.get("sw")
            if fc_sw_ref is not None:
                fc_sw_hour = next_h
        subhourly_obs.append({
            "hour": local.hour,
            "minute": local.minute,
            "local": local.strftime("%H:%M"),
            "valid_at_utc": m["valid_at_utc"],
            "kind": str(m.get("kind") or "METAR"),
            "settles": True,
            "sun_elev_deg": _solar_elevation_deg(lat, lon, when),
            "solar_tau": _solar_tau_at(float(local.hour) + float(local.minute) / 60.0),
            "is_day_high": bool(
                day_high_c is not None
                and m.get("temp_c") is not None
                and float(m["temp_c"]) >= day_high_c - 1e-9
            ),
            "sat_sw_wm2": None if sat_sw is None else round(float(sat_sw), 0),
            "sat_sw_scan_utc": scan_key if sat_sw is not None else None,
            "sat_sw_kind": "l2_scan" if (sat_sw is not None and float(sat_sw) > 0) else None,
            "sat_sw_pending": bool(product in _subhourly_10m_prods and sat_sw is None and scan_key in l2_pending_set),
            "sat_cloud": sat_cloud,
            "forecast_sw_ref_wm2": None if fc_sw_ref is None else round(float(fc_sw_ref), 0),
            "forecast_sw_ref_hour": fc_sw_hour,
            "obs": {
                "temp_c": m.get("temp_c"),
                "dew_c": m.get("dew_c"),
                "rh_pct": relative_humidity(m.get("temp_c"), m.get("dew_c")),
                "wind_mps": m.get("wind_mps"),
                "cloud_cover": m.get("cloud_cover"),
                "cloud_cover_low": m.get("cloud_cover_low"),
                "clouds": m.get("clouds") or [],
                "weathers": m.get("weathers") or [],
                "visibility_m": m.get("visibility_m"),
                "precip": bool(m.get("precip")),
            },
        })
    return {
        "available": bool(times), "reason": fc.get("reason"),
        "source": "Open-Meteo 逐小时（aggregator_republisher，仅作参考，不进任何层）",
        "temp_ref_mode": temp_ref_meta["mode"],
        "temp_ref_p0_mu_c": temp_ref_meta.get("p0_mu_c"),
        "temp_ref_p0_checkpoint_id": temp_ref_meta.get("p0_checkpoint_id"),
        "temp_ref_p0_decided_at_utc": temp_ref_meta.get("p0_decided_at_utc"),
        "temp_ref_native_systems": temp_ref_meta.get("native_systems") or [],
        "temp_ref_unavailable_reason": temp_ref_meta.get("reason"),
        "fetched_at_utc": fc.get("fetched_at_utc"), "rows": rows,
        "subhourly_obs": subhourly_obs,
        "settled_high_c": day_high_c,
        "sun_pct_slope": _sun_pct_slope(station),
        "forecast_sw_mj": forecast_sw_mj, "forecast_sw_d1_mj": sums["sw_d1"],
        "forecast_sw_changed_at_utc": forecast_sw_at,
        "forecast_tmax_c": forecast_tmax_c,
        "forecast_tmax_changed_at_utc": forecast_tmax_at,
        "forecast_frozen": forecast_frozen,
        "forecast_sw_source": "pre_noon_ssot" if pre_noon_sw is not None else "hourly_causal",
        "hourly_snapshot_overwritten": hourly_snapshot_overwritten,
        "satellite": {"product": product,
                      "label": (f"{SATELLITE_PRODUCTS.get(product or '', '')}（备选 · {_FALLBACK_PRIMARY_NAMES.get(sat_fallback_from, (sat_fallback_from, sat_fallback_from))[0]} 暂不可用）"
                                if sat_fallback_from else SATELLITE_PRODUCTS.get(product or "", "")),
                      "via": (f"{SATELLITE_VIA.get(product or '', SATELLITE_VIA_DEFAULT)}（备选，主源 {_FALLBACK_PRIMARY_NAMES.get(sat_fallback_from, (sat_fallback_from, sat_fallback_from))[1]} 暂不可用）"
                              if sat_fallback_from else SATELLITE_VIA.get(product or "", SATELLITE_VIA_DEFAULT)),
                      "fallback_from": sat_fallback_from,
                      "vza_deg": vza_deg,
                      "limb_biased": limb_biased,
                      "latest": sat.get("latest"),
                      "late_hours": sat.get("late_hours") or [], "newest_hour_utc": sat.get("newest_hour_utc"),
                      "upstream_suspended": bool(sat.get("upstream_suspended")),
                      "available": bool(sat.get("available")), "reason": sat.get("reason"),
                      "fetched_at_utc": sat.get("fetched_at_utc"),
                      "last_hour": max((r["hour"] for r in measured), default=None)},
        "aerosol": {"forecast_available": bool(aerosol_fc.get("available")), "forecast_reason": aerosol_fc.get("reason"),
                    "forecast_fetched_at_utc": aerosol_fc.get("fetched_at_utc"),
                    "covered": aerosol_sat.get("covered"), "label": aerosol_sat.get("label"),
                    "reason": aerosol_sat.get("reason"), "fetched_at_utc": aerosol_sat.get("fetched_at_utc")},
        "skin": {"covered": SKIN_LON_WEST < lon < SKIN_LON_EAST, "label": skin.get("label"),
                 "available": bool(skin.get("available")), "reason": skin.get("reason"),
                 "normal": skin_normal,
                 "fetched_at_utc": skin.get("fetched_at_utc")},
        "sat_sw_mj_so_far": round(sum(r["sat_sw_wm2"] for r in measured) * 0.0036, 2) if measured else None,
        "sat_forecast_sw_mj_so_far": round(sum(r["forecast"].get("sw") or 0 for r in measured) * 0.0036, 2) if measured and times else None,
        "sat_forecast_sw_d1_mj_so_far": round(sum(measured_d1) * 0.0036, 2) if measured and times and all(v is not None for v in measured_d1) else None,
        "inferred_sw_mj_so_far": round(sum(r["obs"]["inferred_sw_wm2"] for r in past) * 0.0036, 2) if past else None,
        "forecast_sw_mj_so_far": round(sum(r["forecast"].get("sw") or 0 for r in past) * 0.0036, 2) if past and times else None,
        "forecast_sw_d1_mj_so_far": round(sum(past_d1) * 0.0036, 2) if past and times and all(v is not None for v in past_d1) else None,
        "composite_tmax_shift": None if (fast_sky_only or not times) else _composite_tmax_shift(
            rows, station, day, yday_error_c(station, lat, lon, day, zone),
            metar_only=use_metar_only_mos, temp_ref_meta=temp_ref_meta,
        ),
    }


def _taf(conn, station: str, day: str, inbox: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The station-day's TAFs by availability: the forward capture table, and the revision inbox's
    official receipts it does not hold (the table stopped on 10-27 with the retired P0-M)."""
    rows = conn.execute(
        "SELECT issued_at_utc, provider_available_at_utc, revision_kind, revision_sequence,"
        " valid_from_utc, valid_until_utc, tx_c, tx_available, cloud_cover_fraction,"
        " precipitation_probability, wind_speed_mps FROM calibration_forward_taf_capture"
        " WHERE station_id=? AND event_date=? ORDER BY provider_available_at_utc, revision_sequence",
        (station, day),
    ).fetchall()
    captures = [{
        "issued_at_utc": r[0], "available_at_utc": r[1], "kind": r[2], "sequence": r[3],
        "valid_from_utc": r[4], "valid_until_utc": r[5], "tx_c": _float(r[6]),
        "tx_available": bool(r[7]), "cloud_cover_fraction": _float(r[8]),
        "precipitation_probability": _float(r[9]), "wind_speed_mps": _float(r[10]),
    } for r in rows]
    held = {c["issued_at_utc"] for c in captures}
    for c in (inbox or {}).get("captures") or []:
        rev, f = c.get("forecast_revision") or {}, c.get("taf_fields") or {}
        if (c.get("station_id"), c.get("event_date")) != (station, day) or c.get("source_class") != "official_forward_native_receipt":
            continue
        issued = rev.get("issued_at_utc")
        if not issued or issued in held:
            continue
        held.add(issued)
        captures.append({
            "issued_at_utc": issued, "available_at_utc": c.get("provider_available_at_utc"), "kind": c.get("native_revision_kind"),
            "sequence": rev.get("sequence"), "valid_from_utc": rev.get("valid_from_utc"), "valid_until_utc": rev.get("valid_until_utc"),
            "tx_c": _float(f.get("tx_c")), "tx_available": f.get("tx_c") is not None,
            "cloud_cover_fraction": _float(f.get("cloud_cover_fraction")),
            "precipitation_probability": _float(f.get("precipitation_probability")), "wind_speed_mps": _float(f.get("wind_speed_mps"))})
    captures.sort(key=lambda c: (str(c.get("available_at_utc") or ""), c.get("sequence") or 0))
    return {"captures": captures}


_TAF_INBOX_CACHE: dict[str, tuple[tuple[int, int, int], dict[str, Any]]] = {}


def _taf_inbox() -> dict[str, Any]:
    """A bounded read shared by the raw-text and exact cloud-height displays."""
    try:
        st = TAF_INBOX_PATH.stat()
    except OSError:
        return {}
    sig = (st.st_ino, st.st_mtime_ns, st.st_size)
    key = str(TAF_INBOX_PATH)
    hit = _TAF_INBOX_CACHE.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1]
    try:
        with TAF_INBOX_PATH.open("rb") as handle:
            blob = handle.read(8 * 1024 * 1024 + 1)
        if len(blob) > 8 * 1024 * 1024:
            return {}
        inbox = json.loads(blob)
    except (OSError, ValueError):
        return {}
    if not isinstance(inbox, dict) or not isinstance(inbox.get("captures"), list) or len(inbox["captures"]) > 2048:
        return {}
    _TAF_INBOX_CACHE[key] = (sig, inbox)
    if len(_TAF_INBOX_CACHE) > 4:
        _TAF_INBOX_CACHE.pop(next(iter(_TAF_INBOX_CACHE)))
    return inbox


def _taf_cloud_layers(raw: str) -> list[dict[str, Any]]:
    """Display cloud bases from report tokens, without deriving new cloud fractions."""
    layers = []
    seen = set()
    for token in raw.split():
        match = re.fullmatch(r"(FEW|SCT|BKN|OVC|VV)(\d{3}|///)(CB|TCU)?", token)
        if match is None or token in seen:
            continue
        seen.add(token)
        cover, height, convective = match.groups()
        feet = None if height == "///" else int(height) * 100
        metres = None if feet is None else feet * 0.3048
        band = "vertical_visibility" if cover == "VV" else "unknown" if metres is None else (
            "below_2km" if metres < 2000 else "2_to_6km" if metres < 6000 else "at_or_above_6km")
        layers.append({"code": token, "cover": cover, "height_ft_agl": feet,
                       "height_m_agl": None if metres is None else round(metres, 1),
                       "base_band": band, "convective": convective})
    return layers


def _taf_cloud_evidence(conn, station: str, day: str, witness: Mapping[str, Any], inbox: Mapping[str, Any]) -> dict[str, Any]:
    """Bind report-height facts to the capture the P0 actually witnessed."""
    absent = {"state": "unavailable", "layers": []}
    revision, digest = witness.get("forecast_revision_id"), witness.get("capture_content_sha256")
    if not revision or not digest:
        return absent
    row = conn.execute(
        "SELECT source_object_sha256 FROM calibration_forward_taf_capture"
        " WHERE station_id=? AND event_date=? AND revision_id=? AND content_sha256=?"
        " AND source_class='official_forward_native_receipt' LIMIT 1",
        (station, day, revision, digest),
    ).fetchone()
    if row is None:
        return absent
    for capture in inbox.get("captures") or []:
        if not isinstance(capture, Mapping):
            continue
        reference = capture.get("forecast_revision") or {}
        if not isinstance(reference, Mapping) or (
            reference.get("station_id"), reference.get("event_date"), reference.get("revision_id"),
            reference.get("source_object_sha256")) != (station, day, revision, row[0]):
            continue
        raw = capture.get("raw_taf")
        if not isinstance(raw, str) or len(raw) > 16384 or hashlib.sha256(raw.encode("utf-8")).hexdigest() != row[0]:
            return absent
        return {"state": "matched", "source_object_sha256": row[0], "layers": _taf_cloud_layers(raw)}
    return absent


def _taf_groups(raw: str, issued_at_utc: str | None) -> dict[str, Any] | None:
    try:
        sys.path.insert(0, str(ROOT / "scripts"))
        import report_explain as rex  # noqa: PLC0415
    except ImportError:
        return None
    return rex.taf_groups(raw, issued_at_utc)


def _taf_raw(station: str, inbox: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    inbox = _taf_inbox() if inbox is None else inbox
    out: dict[str, dict[str, Any]] = {}
    for capture in inbox.get("captures") or []:
        revision = capture.get("forecast_revision") or {}
        if str(revision.get("station_id") or "") != station:
            continue
        raw = str(capture.get("raw_taf") or "").strip()
        if not raw:
            continue
        issued = revision.get("issued_at_utc") or capture.get("issued_at_utc")
        out[str(capture.get("raw_taf_sha256") or raw)] = {
            "issued_at_utc": issued, "raw": raw,
            # Base forecast and change groups, as the METAR table (「TAF 同理」).
            "groups": _taf_groups(raw, issued),
        }
    return sorted(out.values(), key=lambda r: str(r.get("issued_at_utc") or ""))[-3:][::-1]


def _precip(conn, station: str, day: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT source_id, captured_at_utc, capture_mode, hourly_precip_mm_json, precip_sum_mm,"
        " wet_hours, first_wet_hour, peak_hour FROM calibration_station_forecast_precip_hourly_version"
        " WHERE station_id=? AND local_date=? ORDER BY captured_at_utc DESC LIMIT 1",
        (station, day),
    ).fetchone()
    if row is None:
        return None
    return {"source_id": row[0], "captured_at_utc": row[1], "capture_mode": row[2],
            "hourly_mm": _json(row[3], None), "sum_mm": _float(row[4]),
            "wet_hours": row[5], "first_wet_hour": row[6], "peak_hour": row[7],
            "lineage": "aggregator_republisher（参考，不进任何层）"}


def _precip_sat(station: str, day: str, zone: ZoneInfo) -> dict[str, Any] | None:
    """The day's measured rain from space, JAXA GSMaP_NOW (user 2026-10-15
    「云雨数据呢」 → 「可以」): local hour h (the forecast column's stamp, the
    hour ending at h:00) reads the half-hour file that starts at h-1:00 local
    -- exact in whole- and half-hour zones; hours whose file is not public yet
    are absent.  None off the 60N..60S band."""

    from . import jaxa_gsmap as gsmap  # noqa: PLC0415

    where = _COORDINATES_FOR_BOARD(station)
    if where is None or gsmap.cell(*where) is None:
        return None
    d = datetime.fromisoformat(day).date()
    now_utc = datetime.now(timezone.utc)
    starts: dict[int, datetime] = {}
    # Keyed like the forecast's hourly series: stamp HH is the hour ending HH:00.
    for h in range(24):
        start = (datetime.combine(d, dtime(0), zone) + timedelta(hours=h - 1)).astimezone(timezone.utc)
        if start + gsmap.PUBLISH_AFTER <= now_utc:
            starts[h] = start
    try:
        got = gsmap.rain(station, list(starts.values()))
    except Exception as exc:  # noqa: BLE001 -- the card says why
        return {"available": False, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
    hours = {}
    for h, start in starts.items():
        reading = got.get(gsmap.slot_key(start))
        if reading:
            hours[f"{h:02d}"] = reading
    reader = gsmap.status()
    return {"available": bool(hours), "source": gsmap.LABEL, "hours": hours,
            "pending_hours": len(starts) - len(hours), "fetched_at_utc": reader.get("last_read_at_utc"),
            "reason": reader.get("last_error"),
            "sum_mm": round(sum((v.get("mm") or 0.0) for v in hours.values()), 1) if hours else None}


def _COORDINATES_FOR_BOARD(station: str) -> tuple[float, float] | None:
    from .station_registry import _COORDINATES  # noqa: PLC0415

    got = _COORDINATES.get(station.upper())
    return None if got is None else (float(got[0]), float(got[1]))


def _day(conn, station: str, day: str, role: str, zone: ZoneInfo, *, taf_inbox: Mapping[str, Any] | None = None, ws_root: Any = _WS_ROOT_UNSET) -> dict[str, Any]:
    heads = {stage: _envelope_head(conn, station, day, stage) for stage in STAGES}
    newest = max((h for h in heads.values() if h), key=lambda h: str(h["decided_at_utc"]), default=None)
    if newest is None:
        # No envelope (WSSS behind its OOS gate): no probabilities, but the
        # reports, TAF, rain, sky and the read-only models stand on their own
        # (user 2026-10-18 「不要影响其他内容显示，比如taf、metar、实况等」), and
        # the market's book with the order ticket on the day's own ladder --
        # the registry's, else the one its last decision was priced on
        # (「新加坡没有下单器」).
        axis = _registry_axis(conn, station, day)
        market = _market(conn, station, day, axis, ws_root=ws_root) if axis else {"available": False, "reason": "no_ladder"}
        day_obj = _with_composite_buckets({"role": role, "event_date": day, "available": False, "stages": {}, "timeline": [],
                                           **({"axis": axis} if axis else {}), "market": market,
                                           **_day_observed(conn, station, day, role, zone, taf_inbox=taf_inbox)})
        day_obj["obs_vs_fc_shift"] = _obs_vs_fc_shift_view(conn, station, day_obj)
        return day_obj
    axis = ladder_axis(newest["ordinals"],
                       _json(newest["lineage"].get("bucket_intervals_c_json"), {}))
    metar = _metar(station, day, zone)
    running_high = _settled_high(metar)
    stages = {}
    for stage, head in heads.items():
        if head is None:
            continue
        stats = vector_stats(head["vector"], axis)
        if stats is not None:
            stats["skew_floor"] = skew_floor(stats["mode"], axis, running_high)
        entry = {
            "decided_at_utc": head["decided_at_utc"], "fresh_until_utc": head["fresh_until_utc"],
            "version": head["version"], "checkpoint_id": head["checkpoint_id"],
            "vector": {k: round(v, 5) for k, v in head["vector"].items()},
            "stats": stats,
        }
        if stage == "P0":
            entry.update(_p0_brief(head, axis, _previous_p0(
                conn, station, day, str(head["decided_at_utc"])), station=station, day=day, conn=conn))
            if entry.get("taf_witness"):
                entry["taf_witness"]["cloud_evidence"] = _taf_cloud_evidence(
                    conn, station, day, entry["taf_witness"], taf_inbox or {})
            if entry.get("radiation"):
                entry["radiation"].update(_radiation_capture(
                    conn, station, day, str(head["decided_at_utc"]), entry["radiation"].get("radiation_sum_mj"),
                    include_history=True))
        else:
            entry.update(_p1_brief(head))
            entry["root_center_c"] = _p1_root_center(conn, head, station, day)
            entry["stage_move"] = _stage_move(conn, head, station, day, axis, "P1")
        stages[stage] = entry
    head_stage = day_word(stages)
    market = _market(conn, station, day, axis, ws_root=ws_root)
    if isinstance(market.get("stats"), dict):
        market["stats"]["skew_floor"] = skew_floor(market["stats"]["mode"], axis, running_high)
    legacy_mos_head = _legacy_mos_p1_head(conn, station, day)
    legacy_mos_p1 = None
    if legacy_mos_head is not None:
        legacy_mos_stats = vector_stats(legacy_mos_head["vector"], axis)
        legacy_mos_p1 = {
            "retired": True,
            "role": "read_only_observation_sidecar",
            "decided_at_utc": legacy_mos_head["decided_at_utc"],
            "version": legacy_mos_head["version"],
            "checkpoint_id": legacy_mos_head["checkpoint_id"],
            "vector": {k: round(v, 5) for k, v in legacy_mos_head["vector"].items()},
            "stats": legacy_mos_stats,
            **_p1_brief(legacy_mos_head),
        }
    legacy_p1_head = _legacy_p1_head(conn, station, day)
    legacy_p1 = None
    if legacy_p1_head is not None:
        legacy_stats = vector_stats(legacy_p1_head["vector"], axis)
        legacy_p1 = {
            "retired": True,
            "role": "read_only_observation_sidecar",
            "decided_at_utc": legacy_p1_head["decided_at_utc"],
            "version": legacy_p1_head["version"],
            "checkpoint_id": legacy_p1_head["checkpoint_id"],
            "vector": {k: round(v, 5) for k, v in legacy_p1_head["vector"].items()},
            "stats": legacy_stats,
            **_p1_brief(legacy_p1_head),
        }
    day_obj = {
        "role": role, "event_date": day, "available": True, "axis": axis,
        "head_stage": head_stage, "stages": stages,
        "legacy_mos_p1": legacy_mos_p1,
        "legacy_p1": legacy_p1,
        "timeline": _timeline(conn, station, day, axis),
        "market": market,
        **_day_observed(conn, station, day, role, zone, metar, taf_inbox=taf_inbox, p0_head=heads.get("P0")),
    }
    _upgrade_composite_to_seb_v5(conn, station, day, day_obj)
    day_obj = _with_composite_buckets(day_obj)
    day_obj["obs_vs_fc_shift"] = _obs_vs_fc_shift_view(conn, station, day_obj)
    day_obj["inversion_fog"] = _inversion_fog_brief(conn, station, day, role=role, tz_name=zone.key)
    day_obj["premarket_priors"] = _premarket_priors_brief(
        conn, station, day, inv_fog=day_obj["inversion_fog"], hourly_sky=day_obj.get("hourly_sky"),
    )
    return day_obj


def composite_bucket_probabilities(axis: Sequence[Mapping[str, Any]], mean_c: float, sd_c: float,
                                   t_df: float | None) -> list[dict[str, Any]]:
    """The composite card's maximum on the day's own ladder (M4,
    docs/research/tmax_physics_m3_eval_20261021/PROTOCOL_M4.md and
    reading_m4_20261021T020156Z: Student-t beat the normal at every hour):
    a t with the fit's degrees of freedom scaled to the card's variance (a
    normal without them), each rung floored at 1e-3 and renormalised."""

    import math  # noqa: PLC0415

    def cdf(x: float | None) -> float:
        if x is None:
            return 0.0
        if t_df and t_df > 2:
            try:
                from scipy import stats  # noqa: PLC0415

                return float(stats.t.cdf((x - mean_c) / (sd_c * math.sqrt((t_df - 2) / t_df)), t_df))
            except ImportError:
                pass
        return 0.5 * (1.0 + math.erf((x - mean_c) / (sd_c * math.sqrt(2.0))))

    raw = []
    for row in axis:
        lo = 0.0 if row.get("lo_c") is None else cdf(row["lo_c"])
        hi = 1.0 if row.get("hi_c") is None else cdf(row["hi_c"])
        raw.append(max(hi - lo, 1e-3))
    total = sum(raw) or 1.0
    return [{"bucket": row["bucket"], "p": round(v / total, 4)} for row, v in zip(axis, raw)]


def _upgrade_composite_to_seb_v5(
    conn: sqlite3.Connection,
    station: str,
    day: str,
    day_obj: dict[str, Any],
) -> None:
    """Upgrade ``hourly_sky.composite_tmax_shift`` (观测更新型 MOS card & hourly curve)
    to live committed ``p0_seb_bayes_*`` envelopes when present for ``(station, day)``.
    Falls back cleanly to legacy MOS on historical days without SEB envelopes.
    """
    hs = day_obj.get("hourly_sky")
    if not isinstance(hs, dict):
        return
    rows = conn.execute(
        "SELECT decision_at_utc, posterior_version, lineage_json"
        " FROM basket_probability_envelope"
        " WHERE station_id=? AND event_date=? AND +stage='P1' AND state='COMMITTED'"
        " AND posterior_version LIKE 'p0_seb_bayes_%'"
        " ORDER BY decision_at_utc ASC",
        (station, day),
    ).fetchall()
    if not rows:
        return

    by_hour: dict[int, dict[str, Any]] = {}
    for decided_utc, post_ver, lin_raw in rows:
        L = _json(lin_raw, {})
        mos = _json(L.get("mos_bayes_update_json"), {})
        if not isinstance(mos, Mapping):
            continue
        ev_h_raw = mos.get("evidence_hour")
        fc_c = _float(mos.get("forecast_tmax_c"))
        d_tot = _float(mos.get("delta_total_c"))
        if ev_h_raw is None or fc_c is None or d_tot is None:
            continue
        try:
            ev_h = int(ev_h_raw)
        except (TypeError, ValueError):
            continue
        seb_doc = mos.get("seb_bayes_p1") if isinstance(mos.get("seb_bayes_p1"), Mapping) else {}
        math_rec = mos.get("math_receipt") if isinstance(mos.get("math_receipt"), Mapping) else {}
        mu_fut = _float(seb_doc.get("mu_fut_c") if seb_doc.get("mu_fut_c") is not None else math_rec.get("mu_fut_c"))
        sig_fut = _float(seb_doc.get("sigma_fut_c") if seb_doc.get("sigma_fut_c") is not None else math_rec.get("effective_noise_sd_c"))
        nu = _float(seb_doc.get("nu") if seb_doc.get("nu") is not None else math_rec.get("nu"))
        rad_f = _float(seb_doc.get("rad_forcing_c") if seb_doc.get("rad_forcing_c") is not None else math_rec.get("sky_forcing_c")) or 0.0
        wind_f = _float(seb_doc.get("wind_forcing_c") if seb_doc.get("wind_forcing_c") is not None else math_rec.get("wind_forcing_c")) or 0.0
        ua_f = _float(seb_doc.get("upper_air_forcing_c") if seb_doc.get("upper_air_forcing_c") is not None else math_rec.get("upper_air_forcing_c")) or 0.0
        ent_f = _float(seb_doc.get("entrain_forcing_c") if seb_doc.get("entrain_forcing_c") is not None else math_rec.get("entrain_forcing_c")) or 0.0
        prs_f = _float(seb_doc.get("pressure_forcing_c") if seb_doc.get("pressure_forcing_c") is not None else math_rec.get("pressure_forcing_c")) or 0.0
        tdev_rem = round(d_tot - (rad_f + wind_f + ua_f + ent_f + prs_f), 3)
        parts_c = {
            "tdev": tdev_rem,
            "rad": round(rad_f, 3),
            "wind": round(wind_f, 3),
            "ua": round(ua_f, 3),
            "entrain": round(ent_f, 3),
            "pressure": round(prs_f, 3),
        }
        by_hour[ev_h] = {
            "hour": ev_h,
            "decided_at_utc": str(decided_utc),
            "version": str(post_ver or "p0_seb_bayes_v9"),
            "forecast_tmax_c": round(fc_c, 3),
            "total_c": round(d_tot, 3),
            "resid_sd_c": round(sig_fut if sig_fut is not None else 0.75, 3),
            "t_df": round(nu, 2) if nu is not None else None,
            "mu_fut_c": round(mu_fut, 3) if mu_fut is not None else round(fc_c + d_tot, 3),
            "sky_forcing_c": round(rad_f, 3),
            "tau": _float(seb_doc.get("tau")),
            "w_seb": _float(seb_doc.get("w_seb")),
            "p_peak_locked": _float(seb_doc.get("p_peak_locked")),
            "solar_phase": seb_doc.get("solar_phase"),
            "evidence_mode": str(L.get("mos_bayes_evidence_mode") or "UNKNOWN"),
            "parts_c": parts_c,
            "lineage": L,
        }

    if not by_hour:
        return
    ordered_hours = sorted(by_hour)
    latest = by_hour[ordered_hours[-1]]
    series = [
        {
            "hour": h,
            "total_c": by_hour[h]["total_c"],
            "resid_sd_c": by_hour[h]["resid_sd_c"],
            "parts_c": by_hour[h]["parts_c"],
            "mu_fut_c": by_hour[h]["mu_fut_c"],
            "tau": by_hour[h]["tau"],
            "p_peak_locked": by_hour[h]["p_peak_locked"],
        }
        for h in ordered_hours
    ]
    p_seb_map = _pure_seb_vector_from_lineage(latest["lineage"])
    axis = day_obj.get("axis") or []
    buckets_out = (
        [{"bucket": row["bucket"], "p": round(float(p_seb_map.get(row["bucket"], 0.0)), 4)} for row in axis]
        if p_seb_map and axis
        else None
    )
    existing = hs.get("composite_tmax_shift") if isinstance(hs.get("composite_tmax_shift"), Mapping) else {}
    cx_new: dict[str, Any] = {
        "state": "ok",
        "engine": "p0_seb_bayes",
        "version": latest["version"],
        "temperature_reference_mode": "P0_SEB_BAYES_V5",
        "station_fit": True,
        "hour": latest["hour"],
        "as_of_utc": latest["decided_at_utc"],
        "forecast_tmax_d1_c": latest["forecast_tmax_c"],
        "forecast_tmax_ref_c": latest["forecast_tmax_c"],
        "om_d1_tmax_c": existing.get("om_d1_tmax_c"),
        "native_shape_systems": existing.get("native_shape_systems") or [],
        "total_c": latest["total_c"],
        "mu_fut_c": latest["mu_fut_c"],
        "resid_sd_c": latest["resid_sd_c"],
        "t_df": latest["t_df"],
        "sky_forcing_c": latest["sky_forcing_c"],
        "tau": latest["tau"],
        "w_seb": latest["w_seb"],
        "p_peak_locked": latest["p_peak_locked"],
        "solar_phase": latest["solar_phase"],
        "evidence_mode": latest["evidence_mode"],
        "parts_c": latest["parts_c"],
        "station_bias_c": 0.0,
        "x": {},
        "series": series,
        "projection": None,
        "past_projections": {},
    }
    if buckets_out is not None:
        cx_new["buckets"] = buckets_out
    hs["composite_tmax_shift"] = cx_new


def _with_composite_buckets(day: dict[str, Any]) -> dict[str, Any]:
    """Attach the composite card's rung probabilities when the day has a ladder."""

    cx = (day.get("hourly_sky") or {}).get("composite_tmax_shift")
    axis = day.get("axis")
    if (isinstance(cx, dict) and cx.get("state") == "ok" and axis and cx.get("forecast_tmax_d1_c") is not None
            and cx.get("resid_sd_c")):
        if not (cx.get("engine") == "p0_seb_bayes" and cx.get("buckets")):
            cx["buckets"] = composite_bucket_probabilities(
                axis, float(cx["forecast_tmax_d1_c"]) + float(cx["total_c"]), float(cx["resid_sd_c"]), cx.get("t_df"))
        cx["mode_side"] = composite_mode_side(cx, axis, ((day.get("market") or {}).get("stats") or {}).get("mode"))
    return day


def _obs_vs_fc_shift_view(
    conn: sqlite3.Connection | None,
    station: str,
    day_obj: Mapping[str, Any],
) -> dict[str, Any]:
    """Read-only 实况偏移线 (obs_vs_fc_shift) threshold & live S5 reading for the
    station-day board's 「逐小时实况对预报」 section.  Reads active lane settings
    and production's exact zone/pairing helpers; never writes."""

    from .obs_vs_fc_shift_lane import (  # noqa: PLC0415
        EVALUATION_TABLE,
        ZONE_LABELS,
        afternoon_pair_indices,
        classify_shift_zone,
        resolve_sigma_adaptive_thresholds_a,
        small_stake_taker_take,
    )
    from .seb_bayes_p1 import censored_bucket_logprobs  # noqa: PLC0415
    from .strategy_lanes import LANE_OBS_VS_FC_SHIFT, lane_settings  # noqa: PLC0415

    cfg = lane_settings(LANE_OBS_VS_FC_SHIFT)
    heavy_neg = float(cfg.get("heavy_neg_threshold", -1.60))
    mod_neg = float(cfg.get("mod_neg_threshold", -0.55))
    mod_pos = float(cfg.get("mod_pos_threshold", 0.85))
    heavy_pos = float(cfg.get("heavy_pos_threshold", 1.50))
    baseline_a_raw = str(cfg.get("baseline_a") or "p0_mu_bucket").strip().lower()
    use_mu_bucket_a = baseline_a_raw == "p0_mu_bucket"
    baseline_a = "p0_mu_bucket" if use_mu_bucket_a else "p0_mode"
    threshold_mode_a_cfg = str(cfg.get("threshold_mode_a") or "sigma_fut_v1").strip().lower()
    sigma_buffer_mod_a = float(cfg.get("sigma_buffer_mod_a", 0.15))
    sigma_buffer_heavy_neg_a = float(cfg.get("sigma_buffer_heavy_neg_a", 0.55))
    raw_sigma_clip = cfg.get("sigma_tilde_clip_a")
    sigma_tilde_clip_a = (
        [float(raw_sigma_clip[0]), float(raw_sigma_clip[1])]
        if isinstance(raw_sigma_clip, Sequence) and not isinstance(raw_sigma_clip, (str, bytes)) and len(raw_sigma_clip) >= 2
        else [0.55, 1.60]
    )
    heavy_neg_a = float(cfg.get("heavy_neg_threshold_a", heavy_neg))
    mod_neg_a = float(cfg.get("mod_neg_threshold_a", mod_neg))
    mod_pos_a = float(cfg.get("mod_pos_threshold_a", mod_pos))
    heavy_pos_a = float(cfg.get("heavy_pos_threshold_a", heavy_pos))

    use_cal_seb_cfg = (
        bool(cfg["use_calibrated_seb_shift_a"])
        if "use_calibrated_seb_shift_a" in cfg
        else bool(cfg.get("use_calibrated_seb_mode_a", True))
    )
    min_edge_10h_a_cfg = (
        float(cfg["min_seb_edge_10h_a"])
        if "min_seb_edge_10h_a" in cfg
        else float(cfg.get("min_net_edge_10h_a", 0.11))
    )
    min_edge_a_cfg = (
        float(cfg["min_seb_edge_a"])
        if "min_seb_edge_a" in cfg
        else float(cfg.get("min_net_edge_a", 0.09))
    )
    dedup_mode_cfg = str(
        cfg.get("dedup_mode") or cfg.get("cross_lane_seb_dedup_mode") or "residual_station_day"
    )
    walk_ticks_a_cfg = int(cfg.get("walk_ticks", 1))

    settings = {
        "enabled": bool(cfg.get("enabled")),
        "stake_usdc": float(cfg.get("stake_usdc", 1.0)),
        "stake_usdc_a": cfg.get("stake_usdc_a"),
        "stake_usdc_b": cfg.get("stake_usdc_b"),
        "enable_sub_lane_a": bool(cfg.get("enable_sub_lane_a", True)),
        "enable_sub_lane_b": bool(cfg.get("enable_sub_lane_b", True)),
        "enable_sub_lane_c": bool(cfg.get("enable_sub_lane_c", False)),
        "min_tau_pos_a": cfg.get("min_tau_pos_a"),
        "max_h2p_pos_a": cfg.get("max_h2p_pos_a"),
        "min_tau_neg_a": cfg.get("min_tau_neg_a"),
        "max_h2p_neg_a": cfg.get("max_h2p_neg_a"),
        "max_tau_a": cfg.get("max_tau_a"),
        "tau_edge_k_a": cfg.get("tau_edge_k_a"),
        "tau_mature_a": cfg.get("tau_mature_a"),
        "min_tau_b": cfg.get("min_tau_b"),
        "near_peak_tau_b": cfg.get("near_peak_tau_b"),
        "near_peak_h2p_b": cfg.get("near_peak_h2p_b"),
        "use_entangled_pair_b": bool(cfg.get("use_entangled_pair_b", False)),
        "min_entangle_ratio_b": cfg.get("min_entangle_ratio_b"),
        "min_leg_prob_b": cfg.get("min_leg_prob_b"),
        "max_bypassed_b0_mass_b": cfg.get("max_bypassed_b0_mass_b"),
        "max_upper_tail_prob_b": cfg.get("max_upper_tail_prob_b"),
        "forbid_cold_underdog_b": bool(cfg.get("forbid_cold_underdog_b", False)),
        "allow_b_after_dead_a": bool(cfg.get("allow_b_after_dead_a", False)),
        "kelly_sizing_enabled": bool(cfg.get("kelly_sizing_enabled", False)),
        "kelly_bankroll_usdc": cfg.get("kelly_bankroll_usdc"),
        "kelly_fraction": cfg.get("kelly_fraction"),
        "kelly_min_stake_usdc": cfg.get("kelly_min_stake_usdc"),
        "kelly_max_leg_notional_usdc": cfg.get("kelly_max_leg_notional_usdc"),
        "max_evidence_lag_hours": cfg.get("max_evidence_lag_hours"),
        "use_calibrated_seb_shift_a": use_cal_seb_cfg,
        "use_calibrated_seb_mode_a": use_cal_seb_cfg,
        "min_seb_shift_lead_a": float(cfg.get("min_seb_shift_lead_a", 0.0)),
        "min_kelly_f_a": cfg.get("min_kelly_f_a"),
        "min_kelly_f_b": cfg.get("min_kelly_f_b"),
        "require_zone_zero_b": bool(cfg.get("require_zone_zero_b", False)),
        "min_seb_pair_edge_b": cfg.get("min_seb_pair_edge_b"),
        "min_seb_edge_10h_a": min_edge_10h_a_cfg,
        "min_net_edge_10h_a": min_edge_10h_a_cfg,
        "min_seb_edge_a": min_edge_a_cfg,
        "min_net_edge_a": min_edge_a_cfg,
        "walk_ticks": walk_ticks_a_cfg,
        "max_spread_a": float(cfg.get("max_spread_a", 0.10)),
        "spread_penalty_frac_a": float(cfg.get("spread_penalty_frac_a", 0.50)),
        "spread_penalty_free_a": float(cfg.get("spread_penalty_free_a", 0.0)),
        "min_abs_obs_vs_p0_b_a": (
            float(cfg["min_abs_obs_vs_p0_b_a"])
            if cfg.get("min_abs_obs_vs_p0_b_a") is not None
            else None
        ),
        "forbid_mkt_mode_a": bool(cfg.get("forbid_mkt_mode_a", False)),
        "require_sky_agreement_a": bool(cfg.get("require_sky_agreement_a", False)),
        "require_wind_agreement_a": bool(cfg.get("require_wind_agreement_a", True)),
        "dedup_mode": dedup_mode_cfg,
        "cross_lane_seb_dedup_mode": dedup_mode_cfg,
        "entry_local_hours_a": [int(h) for h in (cfg.get("entry_local_hours_a") or [10, 11, 12])],
        "entry_local_hours_b": [int(h) for h in (cfg.get("entry_local_hours_b") or [13, 14, 15, 16, 17])],
        "entry_local_hours_c": [int(h) for h in (cfg.get("entry_local_hours_c") or [14, 15, 16, 17])],
        "live_zones_a": [int(z) for z in (cfg.get("live_zones_a") or [-2, -1, 1, 2])],
        "live_zones_b": [int(z) for z in ([0] if cfg.get("live_zones_b") is None else cfg.get("live_zones_b"))],
        "require_lower_bound_locked_b": bool(cfg.get("require_lower_bound_locked_b", True)),
        "require_current_evidence_hour": bool(cfg.get("require_current_evidence_hour", True)),
        "require_non_negative_seb_edge_a": bool(cfg.get("require_non_negative_seb_edge_a", True)),
        "record_zone_zero_control": bool(cfg.get("record_zone_zero_control", True)),
        "baseline_a": baseline_a,
        "threshold_mode_a": threshold_mode_a_cfg,
        "sigma_buffer_mod_a": sigma_buffer_mod_a,
        "sigma_buffer_heavy_neg_a": sigma_buffer_heavy_neg_a,
        "sigma_tilde_clip_a": sigma_tilde_clip_a,
        "thresholds_a": {
            "heavy_neg": heavy_neg_a,
            "mod_neg": mod_neg_a,
            "mod_pos": mod_pos_a,
            "heavy_pos": heavy_pos_a,
        },
        "thresholds": {
            "heavy_neg": heavy_neg,
            "mod_neg": mod_neg,
            "mod_pos": mod_pos,
            "heavy_pos": heavy_pos,
        },
        "zone_labels": {str(k): str(v) for k, v in ZONE_LABELS.items()},
        "min_ask_a": float(cfg.get("min_ask_a", 0.05)),
        "max_ask_a": float(cfg.get("max_ask_a", 0.55)),
        "min_ask_depth_usdc_a": float(cfg.get("min_ask_depth_usdc_a", 2.0)),
        "max_leg_notional_usdc_a": float(cfg.get("max_leg_notional_usdc_a", 2.75)),
        "require_consistent_sat_mode_a": bool(cfg.get("require_consistent_sat_mode_a", True)),
        "enable_persistence_gate_a": bool(cfg.get("enable_persistence_gate_a", False)),
        "min_prev_aligned_s_10h_a": float(cfg.get("min_prev_aligned_s_10h_a", 0.40)),
        "min_prev_aligned_s_a": float(cfg.get("min_prev_aligned_s_a", 0.20)),
        "afternoon_max_pair_cost": float(cfg.get("afternoon_max_pair_cost", 0.86)),
        "afternoon_min_leg_ask": float(cfg.get("afternoon_min_leg_ask", 0.03)),
        "afternoon_min_leg_depth_usdc": float(cfg.get("afternoon_min_leg_depth_usdc", 2.0)),
        "afternoon_max_leg_notional_usdc": float(cfg.get("afternoon_max_leg_notional_usdc", 4.5)),
        "afternoon_max_pair_notional_usdc": float(cfg.get("afternoon_max_pair_notional_usdc", 5.5)),
        "postpeak_min_cooling_c": float(cfg.get("postpeak_min_cooling_c", 0.4)),
        "postpeak_max_signal_s_c": float(cfg.get("postpeak_max_signal_s_c", 0.35)),
        "postpeak_max_taker_ask_c": float(cfg.get("postpeak_max_taker_ask_c", 0.75)),
        "postpeak_max_maker_bid_c": float(cfg.get("postpeak_max_maker_bid_c", 0.72)),
    }

    axis = list(day_obj.get("axis") or [])
    ordered = [str(r["bucket"]) for r in axis if r.get("bucket")]
    widths = sorted(
        float(r["hi_c"]) - float(r["lo_c"])
        for r in axis
        if r.get("lo_c") is not None and r.get("hi_c") is not None and float(r["hi_c"]) > float(r["lo_c"])
    )
    bucket_width_c = widths[len(widths) // 2] if widths else None

    stages = day_obj.get("stages") or {}
    p0 = stages.get("P0") or {}
    p1 = stages.get("P1") or {}
    p1_mos = p1 if p1.get("probability_method") in ("P0_MOS_BAYES", "P0_SEB_BAYES") else None
    cx = (day_obj.get("hourly_sky") or {}).get("composite_tmax_shift") or {}
    cx_p0 = (
        cx.get("state") == "ok"
        and cx.get("temperature_reference_mode") in ("P0_CENTRE_PLUS_NATIVE_ROLL_SHAPE", "P0_SEB_BAYES_V5")
        and cx.get("total_c") is not None
    )

    p0_stats = p0.get("stats") or {}
    p0_mu_c = _float(p1_mos.get("forecast_tmax_c")) if p1_mos else None
    if p0_mu_c is None:
        p0_mu_c = _float(p0_stats.get("mean_c"))
    if p0_mu_c is None and cx_p0:
        p0_mu_c = _float(cx.get("forecast_tmax_ref_c"))
    p0_mode = p0_stats.get("mode")

    delta_v10_c: float | None = None
    delta_source: str | None = None
    evidence_hour: int | None = None
    if p1_mos and _float(p1_mos.get("delta_total_c")) is not None:
        delta_v10_c = _float(p1_mos.get("delta_total_c"))
        delta_source = "P1"
        evidence_hour = int(p1_mos["evidence_hour"]) if p1_mos.get("evidence_hour") is not None else None
    elif cx_p0:
        delta_v10_c = _float(cx.get("total_c"))
        delta_source = "MOS"
        evidence_hour = int(cx["hour"]) if cx.get("hour") is not None else None

    market = day_obj.get("market") or {}
    mkt_stats = market.get("stats") or {}
    mkt_mu_c = _float(mkt_stats.get("mean_c"))
    mkt_mode = mkt_stats.get("mode")
    initial_mkt_mode: str | None = None
    initial_mkt_mode_at_utc: str | None = None
    for _tr in (market.get("trend") or []):
        _tr_mode = ((_tr.get("stats") or {}).get("mode")) if isinstance(_tr, Mapping) else None
        if _tr_mode:
            initial_mkt_mode = str(_tr_mode)
            initial_mkt_mode_at_utc = str(_tr.get("at_utc")) if _tr.get("at_utc") else None
            break
    book_by = {str(b.get("bucket")): b for b in (market.get("book") or []) if b.get("bucket")}

    min_live_idx = 0
    if ordered:
        excluded = {str(b) for b in (p1_mos.get("excluded") or [])} if p1_mos else set()
        if excluded:
            live_indices = [i for i, b in enumerate(ordered) if b not in excluded]
            if live_indices:
                min_live_idx = live_indices[0]
        elif _float(day_obj.get("running_high_c")) is not None:
            rh = float(day_obj["running_high_c"])
            live_indices = [
                i for i, r in enumerate(axis)
                if r.get("hi_c") is None or float(r["hi_c"]) > rh
            ]
            if live_indices:
                min_live_idx = live_indices[0]

    reading: dict[str, Any] = {"available": False, "reason": None}
    if not ordered or bucket_width_c is None or bucket_width_c <= 0.0:
        reading["reason"] = "no_ladder"
    elif p0_mu_c is None:
        reading["reason"] = "no_p0"
    elif delta_v10_c is None:
        reading["reason"] = "no_delta_v10"
    elif mkt_mu_c is None:
        reading["reason"] = "no_market"
    else:
        implied_tmax_c = float(p0_mu_c) + float(delta_v10_c)
        bw = float(bucket_width_c)

        def _axis_center_c(idx: int) -> float | None:
            row_a = axis[idx]
            lo_v, hi_v = _float(row_a.get("lo_c")), _float(row_a.get("hi_c"))
            if lo_v is not None and hi_v is not None:
                return 0.5 * (lo_v + hi_v)
            if lo_v is None and hi_v is not None:
                return hi_v - 0.5 * bw
            if hi_v is None and lo_v is not None:
                return lo_v + 0.5 * bw
            return None

        def _temp_axis_idx(temp_c: float) -> int:
            k_end = len(axis) - 1
            for idx in range(k_end):
                hi_v = _float(axis[idx].get("hi_c"))
                if hi_v is not None and float(temp_c) < hi_v:
                    return idx
            return max(0, k_end)

        p0_mode_idx = ordered.index(str(p0_mode)) if p0_mode in ordered else None
        p0_mu_idx = _temp_axis_idx(float(p0_mu_c)) if axis else None
        p0_base_idx = p0_mu_idx if use_mu_bucket_a else p0_mode_idx
        if p0_base_idx is None:
            p0_base_idx = p0_mu_idx if p0_mu_idx is not None else p0_mode_idx
        mkt_mode_idx = ordered.index(str(mkt_mode)) if mkt_mode in ordered else None
        initial_mkt_mode_idx = (
            ordered.index(str(initial_mkt_mode))
            if initial_mkt_mode and initial_mkt_mode in ordered
            else None
        )
        p0_mode_center_c = _axis_center_c(p0_mode_idx) if p0_mode_idx is not None else float(p0_mu_c)
        p0_mu_bucket_center_c = _axis_center_c(p0_mu_idx) if p0_mu_idx is not None else float(p0_mu_c)
        p0_base_center_c = _axis_center_c(p0_base_idx) if p0_base_idx is not None else float(p0_mu_c)
        p0_mu_bucket = ordered[p0_mu_idx] if p0_mu_idx is not None else None
        p0_base_bucket = ordered[p0_base_idx] if p0_base_idx is not None else p0_mode
        mkt_mode_center_c = _axis_center_c(mkt_mode_idx) if mkt_mode_idx is not None else float(mkt_mu_c)

        seb_p1 = (p1_mos or {}).get("seb") if isinstance((p1_mos or {}).get("seb"), Mapping) else {}
        sigma_fut_c = _float(seb_p1.get("sigma_fut_c"))
        if sigma_fut_c is None and isinstance(p1_mos, Mapping):
            sigma_fut_c = _float(p1_mos.get("sigma_fut_c"))
        mu_fut_c = _float(seb_p1.get("mu_fut_c"))
        nu_seb = _float(seb_p1.get("nu"))
        tau_seb = _float(seb_p1.get("tau"))
        sky_forcing_c = _float((p1_mos or {}).get("sky_forcing_c"))
        if sky_forcing_c is None:
            sky_forcing_c = _float(seb_p1.get("rad_forcing_c"))
        wind_forcing_c = _float(seb_p1.get("wind_forcing_c"))
        upper_air_forcing_c = _float(seb_p1.get("upper_air_forcing_c"))
        shallow_inv_forcing_c = _float(seb_p1.get("shallow_inv_forcing_c")) or 0.0
        running_high_c = _float((p1_mos or {}).get("running_high_c"))
        if running_high_c is None:
            running_high_c = _float(day_obj.get("running_high_c"))
        cooling_from_peak_c = _float((p1_mos or {}).get("cooling_from_peak_c"))

        # Compute exact production B1 P_seb distribution (matching obs_vs_fc_shift_lane.py)
        seb_probs_by_b: dict[str, float] = {}
        seb_prob_kind: str | None = None
        sig_sub_c: float | None = None
        peak_bias_c: float | None = None
        is_int_m = bool(bw < 1.05)
        _canon_pseb_board = seb_p1.get("canonical_pseb_vec") if isinstance(seb_p1.get("canonical_pseb_vec"), Sequence) else None
        if isinstance(ordered, Sequence) and _canon_pseb_board is not None and len(_canon_pseb_board) == len(ordered):
            try:
                _ex_set_b = {str(b) for b in ((p1_mos or {}).get("excluded") or [])}
                _cvals_b = [0.0 if str(ordered[i]) in _ex_set_b else max(0.0, float(_canon_pseb_board[i])) for i in range(len(ordered))]
                _csum_b = sum(_cvals_b)
                if _csum_b > 0.0 and all(math.isfinite(v) for v in _cvals_b):
                    if abs(_csum_b - 1.0) > 1e-12:
                        _cvals_b = [v / _csum_b for v in _cvals_b]
                    seb_probs_by_b = {str(ordered[i]): float(_cvals_b[i]) for i in range(len(ordered))}
                    seb_prob_kind = "seb_canonical_pseb_vec"
                    peak_bias_c = 0.0
                    _sig_b_v = _float(seb_p1.get("sigma_fut_eff_c")) or _float(sigma_fut_c)
                    if _sig_b_v is not None:
                        _tau_b_v = min(max(float(tau_seb if tau_seb is not None else 0.5), 0.0), 1.0)
                        sig_sub_c = (
                            math.hypot(float(_sig_b_v), math.sqrt((1.0 / 12.0) * (1.0 - _tau_b_v)))
                            if is_int_m
                            else float(_sig_b_v)
                        )
            except (TypeError, ValueError):
                seb_probs_by_b = {}
                seb_prob_kind = None
        if not seb_probs_by_b and mu_fut_c is not None and sigma_fut_c is not None and sigma_fut_c > 0.0 and nu_seb is not None and nu_seb > 1.0:
            try:
                from .seb_bayes_p1 import (  # noqa: PLC0415
                    compute_canonical_mixture_seb_bucket_probabilities,
                    compute_subint_seb_bucket_probabilities,
                    schema_version_num as _seb_ver_num_axis,
                )

                geom_axis = {
                    "ordered_buckets": list(ordered),
                    "bucket_intervals_c": {str(r["bucket"]): (_float(r.get("lo_c")), _float(r.get("hi_c"))) for r in axis},
                    "open_tail_width_c": bw,
                }
                ex_idx_axis = [i for i in range(len(ordered)) if i < min_live_idx]
                excluded_names = [str(b) for b in ((p1_mos or {}).get("excluded") or [])]
                tau_c = min(max(float(tau_seb if tau_seb is not None else 0.5), 0.0), 1.0)
                cool_v = max(0.0, float(cooling_from_peak_c or 0.0))
                mix_pi_b = _float(seb_p1.get("mixture_pi_break"))
                mix_dmu_b = _float(seb_p1.get("mixture_dmu_break_c"))
                mix_pi_a = _float(seb_p1.get("mixture_pi_adv")) or 0.0
                mix_dmu_a = _float(seb_p1.get("mixture_dmu_adv_c")) or 0.0
                if mix_pi_b is not None and mix_dmu_b is not None:
                    sig_eff_b = _float(seb_p1.get("sigma_fut_eff_c")) or float(sigma_fut_c)
                    mu_lk_b = _float(seb_p1.get("mu_fut_eff_c")) or float(mu_fut_c)
                    peak_bias_c = 0.0
                    sig_sub_c = (
                        math.hypot(float(sig_eff_b), math.sqrt((1.0 / 12.0) * (1.0 - tau_c)))
                        if is_int_m
                        else float(sig_eff_b)
                    )
                    a2f_w_b = _float(seb_p1.get("a2floor_w_tail")) or 0.0
                    a2f_loc_b = _float(seb_p1.get("a2floor_loc_c"))
                    a2f_sig_b = _float(seb_p1.get("a2floor_sigma_c"))
                    a2f_nu_b = _float(seb_p1.get("a2floor_nu"))
                    boxcar_mode_b = str(seb_p1.get("boxcar_mode") or "LEGACY")
                    comp_axis = compute_canonical_mixture_seb_bucket_probabilities(
                        geometry=geom_axis,
                        mu_lock_c=float(mu_lk_b),
                        dmu_break_c=float(mix_dmu_b),
                        pi_break=float(mix_pi_b),
                        dmu_adv_c=float(mix_dmu_a),
                        pi_adv=float(mix_pi_a),
                        sigma_fut_eff_c=float(sig_eff_b),
                        nu=float(nu_seb),
                        tau=tau_c,
                        excluded_indices=ex_idx_axis,
                        hard_excluded_buckets=excluded_names,
                        is_integer_metar=is_int_m,
                        w_tail=a2f_w_b,
                        loc_tail_c=a2f_loc_b,
                        sigma_tail_c=a2f_sig_b if a2f_sig_b is not None else 1.25,
                        nu_tail=a2f_nu_b if a2f_nu_b is not None else 5.0,
                        boxcar_mode=boxcar_mode_b,
                    )
                    if comp_axis is not None:
                        seb_probs_by_b = {b_nm: float(pv) for b_nm, pv in comp_axis[1].items()}
                        seb_prob_kind = (
                            "seb_canonical_mixture_v12"
                            if (_seb_ver_num_axis(str(seb_p1.get("posterior_version") or "")) >= 12 or a2f_w_b > 0.0)
                            else "seb_canonical_mixture_v11"
                        )
                else:
                    tot_f = (
                        float(sky_forcing_c or 0.0)
                        + float(wind_forcing_c or 0.0)
                        + float(upper_air_forcing_c or 0.0)
                        - float(shallow_inv_forcing_c)
                    )
                    peak_bias_c = (
                        0.14 * (1.0 - min(1.0, tau_c / 0.85))
                        if (is_int_m and cool_v < 0.05 and tau_c < 0.80 and tot_f > -0.10)
                        else 0.0
                    )
                    sig_sub_c = (
                        math.hypot(float(sigma_fut_c), math.sqrt((1.0 / 12.0) * (1.0 - tau_c)))
                        if is_int_m
                        else float(sigma_fut_c)
                    )
                    comp_axis = compute_subint_seb_bucket_probabilities(
                        geometry=geom_axis,
                        mu_fut_c=float(mu_fut_c),
                        sigma_fut_c=float(sigma_fut_c),
                        nu=float(nu_seb),
                        tau=tau_c,
                        cooling_from_peak_c=cool_v,
                        rad_forcing_c=float(sky_forcing_c or 0.0),
                        wind_forcing_c=float(wind_forcing_c or 0.0),
                        upper_air_forcing_c=float(upper_air_forcing_c or 0.0),
                        shallow_inv_forcing_c=float(shallow_inv_forcing_c),
                        excluded_indices=ex_idx_axis,
                        hard_excluded_buckets=excluded_names,
                        is_integer_metar=is_int_m,
                        scale_by_remaining_heating=True,
                    )
                    if comp_axis is not None:
                        seb_probs_by_b = {b_nm: float(pv) for b_nm, pv in comp_axis[1].items()}
                        seb_prob_kind = "seb_subint_b1"
            except Exception:  # noqa: BLE001
                seb_probs_by_b = {}
                seb_prob_kind = None
        if not seb_probs_by_b:
            # Fallback to per-bucket seb or P1 probability if continuous SEB params absent
            p1_probs_raw = (p1_mos or {}).get("probs") if isinstance((p1_mos or {}).get("probs"), Mapping) else {}
            cand_seb = {str(r["bucket"]): _float(r.get("seb")) for r in axis if r.get("bucket") and _float(r.get("seb")) is not None}
            if cand_seb:
                seb_probs_by_b = {k: float(v) for k, v in cand_seb.items() if v is not None}
                seb_prob_kind = "axis_seb"
            elif p1_probs_raw:
                seb_probs_by_b = {str(k): float(v) for k, v in p1_probs_raw.items() if _float(v) is not None}
                seb_prob_kind = "p1_fallback"

        resolved_th_a, sigma_tilde, threshold_mode_a_eff = resolve_sigma_adaptive_thresholds_a(
            sigma_fut_c=sigma_fut_c,
            bucket_width_c=bw,
            fallback_thresholds_a={
                "heavy_neg": heavy_neg_a,
                "mod_neg": mod_neg_a,
                "mod_pos": mod_pos_a,
                "heavy_pos": heavy_pos_a,
            },
            threshold_mode_a=threshold_mode_a_cfg,
            sigma_buffer_mod_a=sigma_buffer_mod_a,
            sigma_buffer_heavy_neg_a=sigma_buffer_heavy_neg_a,
            sigma_tilde_clip_a=sigma_tilde_clip_a,
        )

        signal_s_a = (implied_tmax_c - float(p0_base_center_c)) / bw
        zone_a, zone_label_a = classify_shift_zone(
            signal_s_a,
            heavy_neg=float(resolved_th_a["heavy_neg"]),
            mod_neg=float(resolved_th_a["mod_neg"]),
            mod_pos=float(resolved_th_a["mod_pos"]),
            heavy_pos=float(resolved_th_a["heavy_pos"]),
        )
        signal_s_bc = (implied_tmax_c - float(mkt_mode_center_c)) / bw
        zone_bc, zone_label_bc = classify_shift_zone(
            signal_s_bc,
            heavy_neg=heavy_neg,
            mod_neg=mod_neg,
            mod_pos=mod_pos,
            heavy_pos=heavy_pos,
        )

        k_max = len(ordered) - 1
        use_cal_seb_a = (
            bool(settings["use_calibrated_seb_shift_a"])
            and seb_prob_kind in {"seb_subint_b1", "seb_canonical_mixture_v11", "seb_canonical_mixture_v12", "seb_canonical_pseb_vec"}
            and bool(seb_probs_by_b)
        )
        seb_mode_idx: int | None = None
        seb_mode_bucket: str | None = None
        seb_target_prob: float | None = None
        seb_p0_base_prob: float | None = None
        seb_shift_lead: float | None = None
        if seb_probs_by_b and ordered:
            excluded_set_a = {str(b) for b in ((p1_mos or {}).get("excluded") or [])}
            live_ks = [i for i in range(min_live_idx, len(ordered)) if ordered[i] not in excluded_set_a]
            if live_ks:
                seb_mode_idx = max(live_ks, key=lambda i: float(seb_probs_by_b.get(ordered[i], 0.0)))
                seb_mode_bucket = ordered[seb_mode_idx]
                seb_target_prob = float(seb_probs_by_b.get(seb_mode_bucket, 0.0))
                if p0_base_bucket:
                    seb_p0_base_prob = float(seb_probs_by_b.get(str(p0_base_bucket), 0.0))
                    seb_shift_lead = seb_target_prob - seb_p0_base_prob

        if use_cal_seb_a and seb_mode_idx is not None and p0_base_idx is not None:
            zone_a = 0 if seb_mode_idx == p0_base_idx else max(-2, min(2, seb_mode_idx - p0_base_idx))
            zone_label_a = str(ZONE_LABELS.get(zone_a, ""))

        signal_s = signal_s_a
        zone = zone_a
        zone_label = zone_label_a

        target_a_bucket = None
        target_a_ask = None
        target_a_limit_price = None
        target_a_bid = None
        target_a_spread = None
        target_a_net_edge = None
        target_a_req_edge = (
            float(settings["min_seb_edge_10h_a"])
            if (evidence_hour is not None and int(evidence_hour) <= 10)
            else float(settings["min_seb_edge_a"])
        )
        target_a_outside_mkt_mode = None
        if use_cal_seb_a and seb_mode_bucket is not None:
            target_a_bucket = seb_mode_bucket
            a_row = book_by.get(target_a_bucket) or {}
            target_a_ask = _float(a_row.get("best_ask"))
            target_a_bid = _float(a_row.get("best_bid"))
            if target_a_ask is not None and target_a_bid is not None:
                target_a_spread = max(0.0, float(target_a_ask) - float(target_a_bid))
            if target_a_ask is not None and 0.0 < float(target_a_ask) < 1.0:
                tk = _float(a_row.get("price_tick_size") or a_row.get("tick_size")) or 0.01
                min_sh_a = _float(a_row.get("min_order_size") or a_row.get("min_size")) or 5.0
                row_for_take = (
                    a_row
                    if a_row.get("ask_levels")
                    else {**a_row, "ask_levels": [{"price": float(target_a_ask), "shares": 1000.0}]}
                )
                sized_a = small_stake_taker_take(
                    row_for_take,
                    float(settings["stake_usdc"]),
                    tick_size=tk,
                    min_shares=float(min_sh_a),
                    walk_ticks=int(settings["walk_ticks"]),
                    min_ask_depth_usdc=float(settings["min_ask_depth_usdc_a"]),
                    max_leg_notional_usdc=float(settings["max_leg_notional_usdc_a"]),
                    max_price_cap=float(settings["max_ask_a"]),
                )
                target_a_limit_price = (
                    float(sized_a["limit_price"])
                    if sized_a.get("limit_price") is not None
                    else float(target_a_ask)
                )
            if target_a_limit_price is not None and seb_target_prob is not None:
                sp_eff = target_a_spread if target_a_spread is not None else 0.04
                sp_pen = float(settings["spread_penalty_frac_a"]) * max(0.0, sp_eff - float(settings["spread_penalty_free_a"]))
                target_a_net_edge = float(seb_target_prob) - float(target_a_limit_price) - sp_pen
                kf_a = _float(settings.get("min_kelly_f_a"))
                if kf_a is not None and kf_a > 0.0 and 0.0 < float(target_a_limit_price) < 1.0:
                    target_a_req_edge = max(
                        float(settings.get("min_seb_edge_a") or 0.0),
                        round(float(kf_a) * (1.0 - float(target_a_limit_price)), 6),
                    )
        elif p0_base_idx is not None:
            a_idx = max(min_live_idx, min(k_max, p0_base_idx + zone_a))
            target_a_bucket = ordered[a_idx]
            a_row = book_by.get(target_a_bucket) or {}
            target_a_ask = _float(a_row.get("best_ask"))
            target_a_bid = _float(a_row.get("best_bid"))
            if mkt_mode_idx is not None and zone_a != 0:
                target_a_outside_mkt_mode = (
                    (zone_a < 0 and a_idx < mkt_mode_idx)
                    or (zone_a > 0 and a_idx > mkt_mode_idx)
                )

        target_b_buckets: list[str] = []
        target_b_asks: list[float | None] = []
        target_b_cost_sum: float | None = None
        target_b_p_sum: float | None = None
        if mkt_mode_idx is not None:
            b_k1, b_k2 = afternoon_pair_indices(
                mkt_mode_idx=mkt_mode_idx,
                zone=zone_bc,
                signal_s=signal_s_bc,
                min_live_idx=min_live_idx,
                num_buckets=len(ordered),
                heavy_neg=heavy_neg,
                mod_neg=mod_neg,
                mod_pos=mod_pos,
                heavy_pos=heavy_pos,
            )
            indices = [b_k1] + ([b_k2] if b_k2 is not None else [])
            target_b_buckets = [ordered[i] for i in indices]
            target_b_asks = [_float((book_by.get(b) or {}).get("best_ask")) for b in target_b_buckets]
            if len(target_b_asks) == 2 and target_b_asks[0] is not None and target_b_asks[1] is not None:
                target_b_cost_sum = round(float(target_b_asks[0]) + float(target_b_asks[1]), 4)
            if seb_probs_by_b and target_b_buckets:
                target_b_p_sum = round(sum(float(seb_probs_by_b.get(b, 0.0)) for b in target_b_buckets), 4)

        target_c_bucket = mkt_mode if mkt_mode_idx is not None else None
        c_row = (book_by.get(target_c_bucket) or {}) if target_c_bucket else {}
        target_c_bid = _float(c_row.get("best_bid"))
        target_c_ask = _float(c_row.get("best_ask"))
        target_c_lower_locked = bool(mkt_mode_idx is not None and min_live_idx == mkt_mode_idx)

        zone_buckets: list[dict[str, Any]] = []
        lower_open = bool(axis and axis[0].get("lo_c") is None)
        upper_open = bool(axis and axis[k_max].get("hi_c") is None)
        if p0_base_idx is not None:
            z_lo, z_hi = -2, 2
            active_idxs: list[int] = []
            for idx_cand in (seb_mode_idx, mkt_mode_idx, min_live_idx):
                if idx_cand is not None and 0 <= idx_cand <= k_max:
                    active_idxs.append(int(idx_cand))
            for tb_name in target_b_buckets:
                if tb_name in ordered:
                    active_idxs.append(ordered.index(tb_name))
            for idx_cand, b_name in enumerate(ordered):
                if idx_cand >= min_live_idx and float(seb_probs_by_b.get(b_name) or 0.0) >= 0.01:
                    active_idxs.append(idx_cand)
            if active_idxs:
                z_lo = min(z_lo, min(active_idxs) - p0_base_idx)
                z_hi = max(z_hi, max(active_idxs) - p0_base_idx)
            seen_eff: set[int] = set()
            for z_off in range(z_lo, z_hi + 1):
                r_idx = p0_base_idx + z_off
                open_tail = False
                eff_idx: int | None = None
                if 0 <= r_idx <= k_max:
                    eff_idx = r_idx
                elif r_idx > k_max and upper_open and z_off <= 2:
                    eff_idx = k_max
                    open_tail = True
                elif r_idx < 0 and lower_open and z_off >= -2:
                    eff_idx = 0
                    open_tail = True
                if eff_idx is not None:
                    if (z_off < -2 or z_off > 2) and eff_idx in seen_eff:
                        continue
                    seen_eff.add(eff_idx)
                    zb = ordered[eff_idx]
                    zb_row = book_by.get(zb) or {}
                    zb_ask = _float(zb_row.get("best_ask"))
                    zb_bid = _float(zb_row.get("best_bid"))
                    zb_pseb = float(seb_probs_by_b[zb]) if zb in seb_probs_by_b else None
                    zb_edge = (zb_pseb - zb_ask) if (zb_pseb is not None and zb_ask is not None) else None
                    zone_buckets.append({
                        "z": z_off,
                        "bucket": zb,
                        "ask": round(zb_ask, 4) if zb_ask is not None else None,
                        "bid": round(zb_bid, 4) if zb_bid is not None else None,
                        "p_seb": round(zb_pseb, 4) if zb_pseb is not None else None,
                        "p_seb_edge": round(zb_edge, 4) if zb_edge is not None else None,
                        "dead": bool(eff_idx < min_live_idx),
                        "open_tail": open_tail,
                        "is_p0_base": bool(z_off == 0),
                        "is_p0_mode": bool(p0_mode_idx is not None and eff_idx == p0_mode_idx),
                        "is_seb_mode": bool(seb_mode_idx is not None and eff_idx == seb_mode_idx),
                        "is_mkt_mode": bool(mkt_mode_idx is not None and eff_idx == mkt_mode_idx),
                        "is_initial_mkt_mode": bool(
                            initial_mkt_mode_idx is not None and eff_idx == initial_mkt_mode_idx
                        ),
                    })
                elif -2 <= z_off <= 2:
                    zone_buckets.append({
                        "z": z_off, "bucket": None, "ask": None, "bid": None,
                        "p_seb": None, "p_seb_edge": None,
                        "dead": True, "open_tail": False,
                        "is_p0_base": False, "is_p0_mode": False, "is_seb_mode": False,
                        "is_mkt_mode": False, "is_initial_mkt_mode": False,
                    })

        reading = {
            "available": True,
            "delta_source": delta_source,
            "evidence_hour": evidence_hour,
            "baseline_a": baseline_a,
            "use_calibrated_seb_mode_a": use_cal_seb_a,
            "seb_prob_kind": seb_prob_kind,
            "seb_mode_bucket": seb_mode_bucket,
            "seb_target_prob": round(seb_target_prob, 4) if seb_target_prob is not None else None,
            "seb_p0_base_prob": round(seb_p0_base_prob, 4) if seb_p0_base_prob is not None else None,
            "seb_shift_lead": round(seb_shift_lead, 4) if seb_shift_lead is not None else None,
            "mu_fut_c": round(float(mu_fut_c), 3) if mu_fut_c is not None else None,
            "sigma_fut_c": round(float(sigma_fut_c), 4) if sigma_fut_c is not None else None,
            "sigma_sub_c": round(float(sig_sub_c), 4) if sig_sub_c is not None else None,
            "peak_bias_c": round(float(peak_bias_c), 4) if peak_bias_c is not None else None,
            "tau": round(float(tau_seb), 3) if tau_seb is not None else None,
            "sky_forcing_c": round(float(sky_forcing_c), 3) if sky_forcing_c is not None else None,
            "wind_forcing_c": round(float(wind_forcing_c), 3) if wind_forcing_c is not None else None,
            "upper_air_forcing_c": round(float(upper_air_forcing_c), 3) if upper_air_forcing_c is not None else None,
            "threshold_mode_a": threshold_mode_a_eff,
            "sigma_tilde": sigma_tilde,
            "thresholds_a_effective": resolved_th_a,
            "signal_frame": "calibrated_seb_mode" if use_cal_seb_a else ("static_p0_mu_bucket" if use_mu_bucket_a else "static_p0_mode"),
            "bucket_width_c": round(bw, 4),
            "p0_mu_c": round(float(p0_mu_c), 3),
            "p0_mode_bucket": p0_mode,
            "p0_mode_center_c": round(float(p0_mode_center_c), 3),
            "p0_mu_bucket": p0_mu_bucket,
            "p0_mu_bucket_center_c": round(float(p0_mu_bucket_center_c), 3),
            "p0_base_bucket": p0_base_bucket,
            "p0_base_center_c": round(float(p0_base_center_c), 3),
            "delta_v10_c": round(float(delta_v10_c), 3),
            "obs_vs_p0_b": round(float(delta_v10_c) / bw, 4),
            "implied_tmax_c": round(float(implied_tmax_c), 3),
            "mkt_mu_c": round(float(mkt_mu_c), 3),
            "mkt_mode_bucket": mkt_mode,
            "mkt_mode_center_c": round(float(mkt_mode_center_c), 3),
            "initial_mkt_mode_bucket": initial_mkt_mode,
            "initial_mkt_mode_at_utc": initial_mkt_mode_at_utc,
            "running_high_c": round(float(running_high_c), 2) if running_high_c is not None else None,
            "cooling_from_peak_c": round(float(cooling_from_peak_c), 2) if cooling_from_peak_c is not None else None,
            "min_live_bucket": ordered[min_live_idx],
            "signal_s_a": round(float(signal_s_a), 3),
            "zone_a": int(zone_a),
            "zone_label_a": str(zone_label_a),
            "signal_s_bc": round(float(signal_s_bc), 3),
            "zone_bc": int(zone_bc),
            "zone_label_bc": str(zone_label_bc),
            "signal_s": round(float(signal_s), 3),
            "zone": int(zone),
            "zone_label": str(zone_label),
            "zone_buckets": zone_buckets,
            "target_a_bucket": target_a_bucket,
            "target_a_bid": round(target_a_bid, 4) if target_a_bid is not None else None,
            "target_a_ask": round(target_a_ask, 4) if target_a_ask is not None else None,
            "target_a_limit_price": round(target_a_limit_price, 4) if target_a_limit_price is not None else None,
            "target_a_spread": round(target_a_spread, 4) if target_a_spread is not None else None,
            "target_a_net_edge": round(target_a_net_edge, 4) if target_a_net_edge is not None else None,
            "target_a_req_edge": round(target_a_req_edge, 4),
            "target_a_outside_mkt_mode": target_a_outside_mkt_mode,
            "target_b_buckets": target_b_buckets,
            "target_b_asks": [round(a, 4) if a is not None else None for a in target_b_asks],
            "target_b_cost_sum": target_b_cost_sum,
            "target_b_p_sum": target_b_p_sum,
            "target_c_bucket": target_c_bucket,
            "target_c_bid": round(target_c_bid, 4) if target_c_bid is not None else None,
            "target_c_ask": round(target_c_ask, 4) if target_c_ask is not None else None,
            "target_c_lower_locked": target_c_lower_locked,
        }

    latest_eval: dict[str, Any] | None = None
    order_snapshots: list[dict[str, Any]] = []
    seb_edge_stop_records: list[dict[str, Any]] = []
    event_date = str(day_obj.get("event_date") or "")
    if conn is not None and station and event_date:
        try:
            row = conn.execute(
                f"SELECT sub_lane, evidence_hour, signal_s, zone, zone_label, bucket, pair_other_bucket,"
                f" yes_ask, pair_cost_sum, shadow_control, filled_shares, refusal, evaluated_at_utc, features_json"
                f" FROM {EVALUATION_TABLE}"
                f" WHERE lane=? AND station_id=? AND event_date=?"
                f" ORDER BY evaluated_at_utc DESC LIMIT 1",
                (LANE_OBS_VS_FC_SHIFT, station, event_date),
            ).fetchone()
            if row is not None:
                ef = _json(row[13], {})
                latest_eval = {
                    "sub_lane": row[0],
                    "evidence_hour": row[1],
                    "signal_s": _float(row[2]),
                    "zone": int(row[3]) if row[3] is not None else None,
                    "zone_label": row[4],
                    "bucket": row[5],
                    "pair_other_bucket": row[6],
                    "yes_ask": _float(row[7]),
                    "pair_cost_sum": _float(row[8]),
                    "shadow_control": bool(row[9]),
                    "filled_shares": _float(row[10]) or 0.0,
                    "refusal": row[11],
                    "evaluated_at_utc": row[12],
                    "seb_target_prob": _float(ef.get("seb_target_prob")),
                    "seb_p0_base_prob": _float(ef.get("seb_p0_base_prob")),
                    "seb_mode_bucket": ef.get("seb_mode_bucket"),
                }
            snap_rows = conn.execute(
                f"SELECT sub_lane, local_time, evidence_hour, evaluated_at_utc, bucket, pair_other_bucket,"
                f" pair_leg_index, pair_cost_sum, baseline_kind, evidence_mode, satellite_source_mode,"
                f" p0_mode_bucket, mkt_mode_bucket, min_live_bucket, p0_mu_c, delta_v10_c, implied_tmax_c,"
                f" mkt_mu_c, bucket_width_c, sky_forcing_c, cooling_from_peak_c, obs_vs_p0_b, hard_bound_c,"
                f" signal_s, zone, zone_label, yes_bid, yes_ask, price, shares, cost_usdc, filled_shares,"
                f" sent, order_intent_id, book_observed_at, book_age_seconds, features_json"
                f" FROM {EVALUATION_TABLE}"
                f" WHERE lane=? AND station_id=? AND event_date=?"
                f"   AND (sent=1 OR filled_shares>0 OR order_intent_id IS NOT NULL)"
                f" ORDER BY evaluated_at_utc ASC, COALESCE(pair_leg_index, 0) ASC",
                (LANE_OBS_VS_FC_SHIFT, station, event_date),
            ).fetchall()
            for r in snap_rows:
                sf = _json(r[36], {})
                order_snapshots.append({
                    "sub_lane": r[0],
                    "local_time": r[1],
                    "evidence_hour": r[2],
                    "evaluated_at_utc": r[3],
                    "bucket": r[4],
                    "pair_other_bucket": r[5],
                    "pair_leg_index": r[6],
                    "pair_cost_sum": _float(r[7]),
                    "baseline_kind": r[8],
                    "evidence_mode": r[9],
                    "satellite_source_mode": r[10],
                    "p0_mode_bucket": r[11],
                    "mkt_mode_bucket": r[12],
                    "min_live_bucket": r[13],
                    "p0_mu_c": _float(r[14]),
                    "delta_v10_c": _float(r[15]),
                    "implied_tmax_c": _float(r[16]),
                    "mkt_mu_c": _float(r[17]),
                    "bucket_width_c": _float(r[18]),
                    "sky_forcing_c": _float(r[19]),
                    "cooling_from_peak_c": _float(r[20]),
                    "obs_vs_p0_b": _float(r[21]),
                    "hard_bound_c": _float(r[22]),
                    "signal_s": _float(r[23]),
                    "zone": int(r[24]) if r[24] is not None else None,
                    "zone_label": r[25],
                    "yes_bid": _float(r[26]),
                    "yes_ask": _float(r[27]),
                    "price": _float(r[28]),
                    "shares": _float(r[29]),
                    "cost_usdc": _float(r[30]),
                    "filled_shares": _float(r[31]) or 0.0,
                    "sent": bool(r[32]),
                    "order_intent_id": r[33],
                    "book_observed_at": r[34],
                    "book_age_seconds": _float(r[35]),
                    "seb_target_prob": _float(sf.get("seb_target_prob")),
                    "seb_p0_base_prob": _float(sf.get("seb_p0_base_prob")),
                    "seb_mode_bucket": sf.get("seb_mode_bucket"),
                })
        except sqlite3.Error:
            latest_eval = None
            order_snapshots = []
        try:
            seb_rows = conn.execute(
                "SELECT evaluated_at_utc, action, execution_mode, seb_regime,"
                " pair_group_id, pair_leg_index, pair_other_bucket, pair_cost_sum,"
                " station_id, event_date, local_hour, evidence_hour, bucket, side,"
                " evidence_mode, p1_prob, p_seb, p_exec, yes_bid, yes_ask, yes_mid,"
                " spread, edge, adj_edge, price, shares, cost_usdc, refusal, sent,"
                " filled_shares, order_intent_id"
                " FROM seb_edge_stop_lane_evaluation"
                " WHERE lane='seb_edge_stop' AND station_id=? AND event_date=?"
                " ORDER BY evaluated_at_utc DESC, COALESCE(pair_leg_index, 0) ASC LIMIT 25",
                (station, event_date),
            ).fetchall()
            for r in seb_rows:
                act = str(r[1] or "BUY").upper()
                yes_bid = _float(r[18])
                yes_ask = _float(r[19])
                px = _float(r[24])
                if px is None:
                    px = yes_ask if act == "BUY" else yes_bid
                seb_edge_stop_records.append({
                    "evaluated_at_utc": r[0],
                    "action": act,
                    "execution_mode": str(r[2] or ("TAKER_1B" if act == "BUY" else act)),
                    "seb_regime": str(r[3] or "UNKNOWN"),
                    "pair_group_id": r[4],
                    "pair_leg_index": r[5],
                    "pair_other_bucket": r[6],
                    "pair_cost_sum": _float(r[7]),
                    "station_id": str(r[8] or station),
                    "event_date": str(r[9] or event_date),
                    "local_hour": r[10],
                    "evidence_hour": r[11],
                    "bucket": str(r[12] or ""),
                    "side": r[13] or "YES",
                    "evidence_mode": r[14] or "UNKNOWN",
                    "p1_prob": _float(r[15]),
                    "p_seb": _float(r[16]),
                    "p_exec": _float(r[17]),
                    "yes_bid": yes_bid,
                    "yes_ask": yes_ask,
                    "yes_mid": _float(r[20]),
                    "spread": _float(r[21]),
                    "edge": _float(r[22]),
                    "adj_edge": _float(r[23]),
                    "price": px,
                    "shares": _float(r[25]),
                    "cost_usdc": _float(r[26]),
                    "refusal": r[27],
                    "sent": int(r[28] or 0),
                    "filled_shares": _float(r[29]) or 0.0,
                    "order_intent_id": r[30],
                })
        except sqlite3.Error:
            seb_edge_stop_records = []

    return {
        "settings": settings,
        "reading": reading,
        "latest_eval": latest_eval,
        "order_snapshots": order_snapshots,
        "seb_edge_stop_records": seb_edge_stop_records,
    }


def _rung_holding(axis: Sequence[Mapping[str, Any]], value: float) -> str:
    """The rung holding ``value``: lower bound inclusive, the open ends catching
    the rest (``listing_forecast_f._rung_of``, as the estimate-hit reading reads MOS)."""

    for row in axis:
        lo, hi = row.get("lo_c"), row.get("hi_c")
        if (lo is None or value >= lo) and (hi is None or value < hi):
            return str(row["bucket"])
    first_hi = axis[0].get("hi_c")
    return str(axis[0]["bucket"] if first_hi is not None and value < first_hi else axis[-1]["bucket"])


def composite_mode_side(cx: Mapping[str, Any], axis: Sequence[Mapping[str, Any]], market_mode: str | None) -> dict[str, Any]:
    """MOS against the market's modal rung (user 2026-10-25 「MOS增加判断真值在市场众数
    哪侧和方向的变化（突出）」): the rung its newest estimate is in and that rung's
    side of the mode (+1 warmer, 0 on it, -1 colder), and its newest change of rung
    (hour, from, to, direction, whether it moved off the mode).  Readings behind the
    card: docs/research/direction_mos_truth_20261025 (from local 10 h a change says
    the truth's side of the mode 64%, off the mode 80%; before 10 h nothing)."""

    order = {str(row["bucket"]): i for i, row in enumerate(axis)}
    base = float(cx["forecast_tmax_d1_c"])
    rungs = [(int(p["hour"]), _rung_holding(axis, base + float(p["total_c"])))
             for p in cx.get("series") or [] if p.get("total_c") is not None]
    now = _rung_holding(axis, base + float(cx["total_c"]))
    change = None
    for (h0, r0), (h1, r1) in zip(rungs, rungs[1:]):
        if r0 != r1:
            change = {"hour": h1, "from": r0, "to": r1, "dir": 1 if order[r1] > order[r0] else -1,
                      "from_mode": r0 == market_mode}
    side = None if market_mode not in order else (order[now] > order[market_mode]) - (order[now] < order[market_mode])
    return {"bucket": now, "market_mode": market_mode, "side": side, "change": change,
            "changes": sum(1 for a, b in zip(rungs, rungs[1:]) if a[1] != b[1])}


def _registry_axis(conn, station: str, day: str) -> list[dict[str, Any]] | None:
    """The day's ladder without an envelope: the market registry's newest
    snapshot of the scope (``market_registry.scope_ladder_rows``, the reader
    listing F shares), parsed by production's
    ``bucket_intervals_from_registry_rows``.  None when there is none or it
    does not parse (fail closed)."""

    from .market_registry import scope_ladder_rows  # noqa: PLC0415
    from .p0_producer import bucket_intervals_from_registry_rows  # noqa: PLC0415

    try:
        rows = scope_ladder_rows(conn, station_id=station, event_date=day)
        intervals = bucket_intervals_from_registry_rows(rows) if rows else None
    except Exception:  # noqa: BLE001 -- no table, no rows or an invalid contract: no ladder
        return None
    if not intervals:
        return None
    order = sorted(intervals, key=lambda b: float("-inf") if intervals[b][0] is None else intervals[b][0])
    return ladder_axis({b: i for i, b in enumerate(order)}, {b: list(intervals[b]) for b in order})


def _day_observed(conn, station: str, day: str, role: str, zone: ZoneInfo,
                  metar: list[dict[str, Any]] | None = None, taf_inbox: Mapping[str, Any] | None = None,
                  *, p0_head: Any = _P0_HEAD_UNSET) -> dict[str, Any]:
    """The parts of a day that need no envelope: reports, TAF, rain, sky,
    the read-only models and the tropical card."""

    metar = _metar(station, day, zone) if metar is None else metar
    sky = _hourly_vs_forecast(conn, station, day, zone, metar, p0_head=p0_head)
    return {
        "metar": metar,
        "tropical": _tropical_rules(conn, station, day, zone, metar),
        "running_high_c": _settled_high(metar),
        "taf": _taf(conn, station, day, taf_inbox),
        "precip": _precip(conn, station, day),
        "precip_sat": _precip_sat(station, day, zone),
        "precip_5min": _precip_5min(station, day, zone),
        "hourly_sky": sky,
        "deterministic": _deterministic(conn, station, day),
        "member_bayes": _member_bayes(station, day) if role in ("today", "ahead") else None,
        "wrf": _wrf(station, day),
        "best_match_track": _best_match_track(station, day, zone, sky),
        "climatology": _same_day_climatology(conn, station, day),
    }


# History's same calendar day (user 2026-11-06 「温度卡片"旁证"增加历史同日平均和最高、最低温卡片」):
# each earlier year's daily high on this month-day from calibration_station_same_day_climatology
# (ERA5 reanalysis through Open-Meteo's archive, reference_only -- a grid cell, not the station's
# report).  One index seek per year; enters no layer.
CLIMATOLOGY_FIRST_YEAR = 2000
# The airport's own reports first (user 2026-11-06 「改用机场实测」: ERA5's cell read ZUUU 2021-11-07 as
# 8.0 C, the METARs 10.0 C); built by scripts/build_same_day_climatology_metar.py.  ERA5 only for a
# station the file does not carry.
CLIMATOLOGY_METAR_PATH = ROOT / "data" / "runtime" / "same_day_climatology_metar_v1.json"
_CLIMATOLOGY_METAR: dict[str, Any] = {"mtime": None, "stations": {}}


def _summarise_years(years: list[dict[str, Any]], month_day: str, source_id: str) -> dict[str, Any] | None:
    if not years:
        return None
    highs = [y["high_c"] for y in years]
    top = max(years, key=lambda y: y["high_c"])
    low = min(years, key=lambda y: y["high_c"])
    return {"month_day": month_day, "n": len(years), "mean_c": sum(highs) / len(highs),
            "max_c": top["high_c"], "max_year": top["year"], "min_c": low["high_c"], "min_year": low["year"],
            "years": years, "source_id": source_id}


def _same_day_climatology(conn, station: str, day: str) -> dict[str, Any] | None:
    year, month_day = int(day[:4]), day[5:]
    try:
        mtime = CLIMATOLOGY_METAR_PATH.stat().st_mtime_ns
        if _CLIMATOLOGY_METAR["mtime"] != mtime:
            _CLIMATOLOGY_METAR.update(mtime=mtime, stations=json.loads(
                CLIMATOLOGY_METAR_PATH.read_text(encoding="utf-8")).get("stations") or {})
    except (OSError, ValueError):
        pass
    own = (_CLIMATOLOGY_METAR["stations"].get(station) or {}).get(month_day)
    if own is not None:
        years = [{"year": int(y), "high_c": float(v)} for y, v in own if int(y) < year]
        got = _summarise_years(years, month_day, "IEM_METAR_AIRPORT")
        if got:
            return got
    dates = [f"{y}-{month_day}" for y in range(CLIMATOLOGY_FIRST_YEAR, year)]
    try:
        rows = conn.execute(
            "SELECT local_date, daily_high_c, source_id FROM calibration_station_same_day_climatology"
            f" WHERE station_id=? AND local_date IN ({','.join('?' * len(dates))}) ORDER BY local_date",
            (station, *dates),
        ).fetchall()
    except sqlite3.Error:
        return None
    years = [{"year": int(r[0][:4]), "high_c": float(r[1])} for r in rows if r[1] is not None]
    return _summarise_years(years, month_day, rows[0][2]) if rows else None


def _wrf(station: str, day: str) -> dict[str, Any] | None:
    """WRF's maximum for the station-day (ZUUU only), read from the stored reading."""
    from . import wrf_readings  # noqa: PLC0415

    return wrf_readings.stored(station, day)


def _member_bayes(station: str, day: str) -> dict[str, Any] | None:
    from . import member_bayes_readings  # noqa: PLC0415

    return member_bayes_readings.stored(station, day)


def day_word(stages: Mapping[str, Any]) -> str | None:
    """The day's word: the most informed stage present (charter 260's
    precedence, ``stage_authority.BELIEF_STAGE_PRECEDENCE``: P1 > P0).

    It was the newest stage decided, but P0-M (and P0) keep committing after
    P1 exists, so the word flipped back to a superseded stage -- over
    2026-09-01..10-10 the day's last P0-M came after its first P1 on 1,582 of
    1,687 station-days, and those late P0-M vectors kept a dead upside (on
    their right-skewed days the truth sat on the mode 85 % of the time
    against 48 % claimed).
    """

    from .stage_authority import BELIEF_STAGE_PRECEDENCE  # noqa: PLC0415

    return next((stage for stage in BELIEF_STAGE_PRECEDENCE if stage in stages), None)


#: The source charter 222's radiation sum is read from
#: (scripts/capture_station_forecast_physics.py).
RADIATION_SOURCE_ID = "OPEN_METEO_MODEL_FORECAST"


_BEST_MATCH_HISTORY_CACHE: dict[str, Any] = {"ino": None, "size": 0, "mtime_ns": None, "by_key": {}}
_BEST_MATCH_HISTORY_LOCK = threading.Lock()


def _pre_noon_tmax_forecast(
    station: str, day: str, zone: ZoneInfo, *, history_path: Path | None = None,
) -> tuple[float, str] | None:
    """Latest pre-noon (captured strictly before local 12:00 of ``day``)
    ``tmax_latest_c`` from ``best_match_hourly/history.jsonl``, with the
    timestamp when that value first appeared."""

    path = history_path or (BEST_MATCH_DIR / "history.jsonl")
    try:
        st_info = path.stat()
    except OSError:
        return None
    if history_path is not None:
        by_key: dict[tuple[str, str], list[tuple[str, float]]] = {}
        try:
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if not line.strip():
                    continue
                d = json.loads(line)
                st, ev, at, tm = d.get("station_id"), d.get("event_date"), d.get("fetched_at_utc"), d.get("tmax_latest_c")
                if st and ev and at and tm is not None:
                    by_key.setdefault((str(st), str(ev)), []).append((str(at), float(tm)))
        except (OSError, ValueError):
            return None
    else:
        with _BEST_MATCH_HISTORY_LOCK:
            same_file = (
                _BEST_MATCH_HISTORY_CACHE.get("ino") == st_info.st_ino
                and st_info.st_size >= int(_BEST_MATCH_HISTORY_CACHE.get("size") or 0)
            )
            if _BEST_MATCH_HISTORY_CACHE.get("mtime_ns") != st_info.st_mtime_ns or not same_file:
                offset = int(_BEST_MATCH_HISTORY_CACHE.get("size") or 0) if same_file else 0
                loaded: dict[tuple[str, str], list[tuple[str, float]]] = (
                    _BEST_MATCH_HISTORY_CACHE["by_key"] if same_file else {}
                )
                try:
                    with path.open("rb") as fh:
                        if offset:
                            fh.seek(offset)
                        chunk = fh.read()
                        new_size = fh.tell()
                except OSError:
                    return None
                for raw_line in chunk.decode("utf-8", errors="ignore").splitlines():
                    if not raw_line.strip():
                        continue
                    try:
                        d = json.loads(raw_line)
                    except ValueError:
                        continue
                    st, ev, at, tm = d.get("station_id"), d.get("event_date"), d.get("fetched_at_utc"), d.get("tmax_latest_c")
                    if st and ev and at and tm is not None:
                        loaded.setdefault((str(st), str(ev)), []).append((str(at), float(tm)))
                _BEST_MATCH_HISTORY_CACHE.update(
                    ino=st_info.st_ino, size=new_size, mtime_ns=st_info.st_mtime_ns, by_key=loaded,
                )
            by_key = _BEST_MATCH_HISTORY_CACHE["by_key"]

    entries = by_key.get((station, day))
    if not entries:
        return None
    cutoff = datetime.combine(date.fromisoformat(day), dtime(12), zone).astimezone(timezone.utc)
    pre = sorted((at, tm) for at, tm in entries if (_utc(at) or cutoff) < cutoff)
    if not pre:
        return None
    latest_at, latest_tm = pre[-1]
    first_at = latest_at
    for at, tm in reversed(pre[:-1]):
        if abs(tm - latest_tm) < 0.05:
            first_at = at
        else:
            break
    return round(latest_tm, 1), first_at


def _pre_noon_radiation_forecast(
    conn, station: str, day: str, zone: ZoneInfo,
) -> tuple[float, str] | None:
    """Latest pre-noon (captured strictly before local 12:00 of ``day``) forward
    radiation sum from SSOT, with the timestamp when that value first appeared.
    Returns ``None`` if ``conn`` is absent or no pre-noon forward capture exists."""

    if conn is None:
        return None
    try:
        cutoff = datetime.combine(date.fromisoformat(day), dtime(12), zone).astimezone(timezone.utc)
        rows = [
            (str(at), float(v))
            for at, v in conn.execute(
                "SELECT captured_at_utc, shortwave_radiation_sum"
                " FROM calibration_station_forecast_physics_version"
                " WHERE station_id=? AND local_date=? AND source_id=?"
                " AND capture_mode='forward' AND shortwave_radiation_sum IS NOT NULL"
                " ORDER BY captured_at_utc",
                (station, day, RADIATION_SOURCE_ID),
            )
        ]
    except Exception:  # noqa: BLE001 -- read-only helper falls back cleanly
        return None
    pre = [(at, v) for at, v in rows if (_utc(at) or cutoff) < cutoff]
    if not pre:
        return None
    latest_at, latest_v = pre[-1]
    first_at = latest_at
    for at, v in reversed(pre[:-1]):
        if abs(v - latest_v) < 0.05:
            first_at = at
        else:
            break
    return round(latest_v, 2), first_at


def _radiation_capture(
    conn, station: str, day: str, decided_at: str, used_mj: float | None, *, include_history: bool = False,
) -> dict[str, Any]:
    """When the radiation sum P0 read was captured, and the newest capture
    since (user 2026-10-13 「把两处的辐射总量…突出，并显示数据的陈旧度」;
    2026-12-03 「增加每次的数据和趋势，即能看到辐射总量的变化」).

    P0 reads the station-day's current physics row at compile time, so the
    capture it used is the newest version at or before its decision;
    ``first_seen_utc`` is when that value first arrived (a re-capture that
    returns the same number does not make the forecast newer).  A value that
    matches no version is reported, never guessed."""

    rows = [(str(at), float(v)) for at, v in conn.execute(
        "SELECT captured_at_utc, shortwave_radiation_sum FROM calibration_station_forecast_physics_version"
        " WHERE station_id=? AND local_date=? AND source_id=? AND shortwave_radiation_sum IS NOT NULL"
        " ORDER BY captured_at_utc",
        (station, day, RADIATION_SOURCE_ID),
    )]
    decided = _utc(decided_at)
    before = [r for r in rows if decided is not None and (_utc(r[0]) or decided) <= decided]
    out: dict[str, Any] = {"capture_state": "no_capture_record"}
    if before and used_mj is not None and abs(before[-1][1] - float(used_mj)) < 0.005:
        first = len(before) - 1
        while first > 0 and abs(before[first - 1][1] - before[-1][1]) < 0.005:
            first -= 1
        out = {"capture_state": "matched", "captured_at_utc": before[-1][0], "first_seen_utc": before[first][0]}
    elif before:
        out = {"capture_state": "value_not_in_record"}
    if rows and (not before or rows[-1][0] != before[-1][0]):
        out.update(latest_mj=round(rows[-1][1], 2), latest_captured_at_utc=rows[-1][0])
    if include_history:
        out["history"] = [[at, round(v, 2)] for at, v in rows]
    return out


_INV_FOG_BASELINES_PATH = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "basin_inversion_fog_2yr_v1.json"
_INV_FOG_BASELINES_CACHE: dict[str, Any] = {}
_INV_FOG_LIVE_CACHE: dict[tuple[str, str], tuple[float, str, dict[str, dict[str, float | None]]]] = {}
_INV_FOG_LIVE_TTL_SECONDS = 900.0
_PREMARKET_PROGRESS_CACHE: dict[str, Any] = {}
_PREMARKET_PROGRESS_TTL_SECONDS = 300.0
_PREMARKET_PILOT_TARGET_DAYS = 30
_PREMARKET_FULL_TARGET_DAYS = 60
_PREMARKET_TOTAL_STATIONS = 49


def _premarket_capture_progress(conn: sqlite3.Connection | None) -> dict[str, Any] | None:
    """Cached read-only SSOT collection progress and readiness status for the
    three pre-market physical prior streams (upper_air, lowcloud, physics).
    Strictly counts forward captures with local_date <= today_utc so future
    ahead forecasts never inflate collected days."""

    if conn is None:
        return None
    today_dt = datetime.now(timezone.utc).date()
    today_utc = today_dt.isoformat()
    db_file = ""
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            if len(row) >= 3 and row[1] == "main":
                db_file = str(row[2] or "")
                break
    except sqlite3.Error:
        db_file = ""

    now_mono = time.monotonic()
    if (
        db_file
        and _PREMARKET_PROGRESS_CACHE.get("db") == db_file
        and _PREMARKET_PROGRESS_CACHE.get("today") == today_utc
        and now_mono - float(_PREMARKET_PROGRESS_CACHE.get("ts") or 0.0) < _PREMARKET_PROGRESS_TTL_SECONDS
    ):
        return _PREMARKET_PROGRESS_CACHE.get("data")

    streams = (
        ("upper_air", "calibration_station_forecast_upper_air_hourly_version"),
        ("lowcloud", "calibration_station_forecast_lowcloud_hourly_version"),
        ("physics", "calibration_station_forecast_physics"),
    )
    out: dict[str, Any] = {
        "as_of_utc_date": today_utc,
        "pilot_target_days": _PREMARKET_PILOT_TARGET_DAYS,
        "full_target_days": _PREMARKET_FULL_TARGET_DAYS,
        "total_stations": _PREMARKET_TOTAL_STATIONS,
    }
    any_table = False
    for key, tbl in streams:
        try:
            row = conn.execute(
                f"SELECT COUNT(DISTINCT local_date), MIN(local_date), MAX(local_date),"
                f" COUNT(DISTINCT CASE WHEN local_date=? THEN station_id END)"
                f" FROM {tbl} WHERE capture_mode='forward' AND local_date <= ?",
                (today_utc, today_utc),
            ).fetchone()
            any_table = True
        except sqlite3.Error:
            row = None
        if row is None:
            out[key] = {
                "days_collected": 0,
                "first_date": None,
                "latest_date": None,
                "today_stations": 0,
                "pilot_target_days": _PREMARKET_PILOT_TARGET_DAYS,
                "full_target_days": _PREMARKET_FULL_TARGET_DAYS,
                "pct_full": 0.0,
                "status": "not_started",
                "days_to_pilot": _PREMARKET_PILOT_TARGET_DAYS,
                "days_to_full": _PREMARKET_FULL_TARGET_DAYS,
                "eta_pilot_date": None,
                "eta_full_date": None,
            }
            continue
        days = int(row[0] or 0)
        first_date = str(row[1]) if row[1] else None
        latest_date = str(row[2]) if row[2] else None
        today_st = int(row[3] or 0)
        d_pilot = max(0, _PREMARKET_PILOT_TARGET_DAYS - days)
        d_full = max(0, _PREMARKET_FULL_TARGET_DAYS - days)
        pct_full = round(min(100.0, (days / float(_PREMARKET_FULL_TARGET_DAYS)) * 100.0), 1)
        if days >= _PREMARKET_FULL_TARGET_DAYS:
            status = "ready"
        elif days >= _PREMARKET_PILOT_TARGET_DAYS:
            status = "pilot_ready"
        elif days > 0:
            status = "collecting"
        else:
            status = "not_started"
        out[key] = {
            "days_collected": days,
            "first_date": first_date,
            "latest_date": latest_date,
            "today_stations": today_st,
            "pilot_target_days": _PREMARKET_PILOT_TARGET_DAYS,
            "full_target_days": _PREMARKET_FULL_TARGET_DAYS,
            "pct_full": pct_full,
            "status": status,
            "days_to_pilot": d_pilot,
            "days_to_full": d_full,
            "eta_pilot_date": (today_dt + timedelta(days=d_pilot)).isoformat() if (days > 0 and d_pilot > 0) else None,
            "eta_full_date": (today_dt + timedelta(days=d_full)).isoformat() if (days > 0 and d_full > 0) else None,
        }

    if not any_table:
        return None
    if db_file:
        _PREMARKET_PROGRESS_CACHE.update(db=db_file, today=today_utc, ts=now_mono, data=out)
    return out


def _inv_fog_baselines() -> dict[str, dict[str, float]]:
    """Cached 2-year P65 850hPa inversion and median wind baselines per station."""
    try:
        stamp = _INV_FOG_BASELINES_PATH.stat().st_mtime_ns
    except OSError:
        return {}
    if _INV_FOG_BASELINES_CACHE.get("stamp") == stamp:
        return _INV_FOG_BASELINES_CACHE.get("data") or {}
    try:
        doc = json.loads(_INV_FOG_BASELINES_PATH.read_text(encoding="utf-8"))
        out: dict[str, dict[str, float]] = {}
        for st, day_map in (doc.get("stations") or {}).items():
            if not isinstance(day_map, Mapping):
                continue
            invs = sorted(
                float(v["inversion_850_2m_08h_c"])
                for v in day_map.values()
                if isinstance(v, Mapping) and v.get("inversion_850_2m_08h_c") is not None
            )
            wds = sorted(
                float(v["windspeed_10m_max"])
                for v in day_map.values()
                if isinstance(v, Mapping) and v.get("windspeed_10m_max") is not None
            )
            entry: dict[str, float] = {}
            if invs:
                pos = 0.65 * (len(invs) - 1)
                lo_i = int(pos)
                hi_i = min(lo_i + 1, len(invs) - 1)
                entry["inv_p65_c"] = round(invs[lo_i] + (pos - lo_i) * (invs[hi_i] - invs[lo_i]), 2)
            if wds:
                entry["wind_med_kmh"] = round(wds[len(wds) // 2], 1)
            if entry:
                out[str(st).upper()] = entry
        _INV_FOG_BASELINES_CACHE.update(stamp=stamp, data=out)
        return out
    except Exception:  # noqa: BLE001
        return {}


def _inversion_fog_brief(
    conn: sqlite3.Connection | None,
    station: str,
    day: str,
    *,
    role: str = "",
    tz_name: str = "UTC",
) -> dict[str, Any] | None:
    """Read-only pre-event morning fog/RH, 850hPa inversion, and daytime 10-15h
    wind/RH brief for the station-day board.  Prefers SSOT forward capture;
    falls back to a 15-min cached read-only Open-Meteo fetch for today/ahead."""

    st_u = str(station).upper()
    base = _inv_fog_baselines().get(st_u) or {}
    row = None
    if conn is not None:
        try:
            row = conn.execute(
                "SELECT captured_at_utc, morning_rh_mean_pct, morning_dewpoint_dep_c,"
                " morning_temp_2m_08h_c, temp_850hpa_08h_c, inversion_850_2m_08h_c,"
                " windspeed_10m_max, precipitation_sum,"
                " daytime_rh_10_15h_pct, daytime_wind_10_15h_kmh"
                " FROM calibration_station_forecast_inversion_fog_version"
                " WHERE station_id=? AND local_date=? AND capture_mode='forward'"
                " ORDER BY captured_at_utc DESC LIMIT 1",
                (st_u, str(day)),
            ).fetchone()
        except sqlite3.Error:
            row = None
    if row is not None:
        return {
            "source": "ssot_forward",
            "captured_at_utc": str(row[0]),
            "morning_rh_mean_pct": _float(row[1]),
            "morning_dewpoint_dep_c": _float(row[2]),
            "morning_temp_2m_08h_c": _float(row[3]),
            "temp_850hpa_08h_c": _float(row[4]),
            "inversion_850_2m_08h_c": _float(row[5]),
            "windspeed_10m_max": _float(row[6]),
            "precipitation_sum": _float(row[7]),
            "daytime_rh_10_15h_pct": _float(row[8]),
            "daytime_wind_10_15h_kmh": _float(row[9]),
            **base,
        }
    if role not in ("today", "ahead", "ahead2"):
        return None
    cache_key = (st_u, str(tz_name))
    now_mono = time.monotonic()
    hit = _INV_FOG_LIVE_CACHE.get(cache_key)
    if hit and now_mono - hit[0] < _INV_FOG_LIVE_TTL_SECONDS:
        cap_at, days_map = hit[1], hit[2]
    else:
        try:
            import sys as _sys  # noqa: PLC0415
            scripts_dir = str(ROOT / "scripts")
            if scripts_dir not in _sys.path:
                _sys.path.insert(0, scripts_dir)
            import capture_station_forecast_physics as CAP  # noqa: PLC0415

            fetched = CAP.fetch_station(
                station_id=st_u,
                start_date=str(day),
                end_date=str(day),
                settlement_timezone=str(tz_name),
                mode="forward",
                timeout_seconds=8,
            )
            days_map = CAP.hourly_inversion_fog_days(fetched["payload"])
            cap_at = str(fetched["captured_at"])
            _INV_FOG_LIVE_CACHE[cache_key] = (now_mono, cap_at, days_map)
        except Exception:  # noqa: BLE001
            return None
    metrics = days_map.get(str(day))
    if not metrics:
        return None
    return {
        "source": "live_readonly",
        "captured_at_utc": cap_at,
        **metrics,
        **base,
    }


def _premarket_priors_brief(
    conn: sqlite3.Connection | None,
    station: str,
    day: str,
    *,
    inv_fog: Mapping[str, Any] | None = None,
    hourly_sky: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Read-only pre-market physical prior signals for the station-day board's
    '预测（盘前预报）' section:
      1. Low-level lapse rate: T925(14h) - T850(14h) (center)
      2. Afternoon peak boundary layer height: blh_pk (11-16h max, center)
      3. Layered low cloud cover: fc_low 09-15h mean + mid/high clouds (center)
      4. Forecast diurnal temp range (t2m_dtr_c) & peak-hour off-noon shift (center/spread)
      5. 850hPa daytime thermal advection: T850(15h) - T850(06h) (spread)
      6. Daily max 10m wind speed vs station median (spread)
    Strictly read-only: at most 2 indexed 1-row SQLite lookups + in-memory reuse.
    Zero DB writes and zero blocking network fetches."""

    st_u = str(station).upper()
    day_s = str(day)

    # 1) Upper-air hourly forward capture (T925, T850, BLH)
    t925_14h_c: float | None = None
    t850_14h_c: float | None = None
    lapse_925_850_14h_c: float | None = None
    blh_pk_m: float | None = None
    blh_vent: float | None = None
    t850_06h_c: float | None = None
    t850_15h_c: float | None = None
    t850_adv_day_c: float | None = None
    upper_air_captured_at_utc: str | None = None

    if conn is not None:
        try:
            urow = conn.execute(
                "SELECT captured_at_utc, hourly_upper_air_json"
                " FROM calibration_station_forecast_upper_air_hourly_version"
                " WHERE station_id=? AND local_date=? AND capture_mode='forward'"
                " ORDER BY captured_at_utc DESC LIMIT 1",
                (st_u, day_s),
            ).fetchone()
        except sqlite3.Error:
            urow = None
        if urow is not None and urow[1]:
            upper_air_captured_at_utc = str(urow[0]) if urow[0] else None
            try:
                udoc = json.loads(urow[1]) if isinstance(urow[1], str) else {}
            except (TypeError, ValueError):
                udoc = {}
            if isinstance(udoc, dict):
                t925 = udoc.get("t925_c") or []
                t850 = udoc.get("t850_c") or []
                blh = udoc.get("blh_m") or []
                if len(t925) > 14 and len(t850) > 14:
                    v925 = _float(t925[14])
                    v850 = _float(t850[14])
                    if v925 is not None and v850 is not None:
                        t925_14h_c = round(v925, 1)
                        t850_14h_c = round(v850, 1)
                        lapse_925_850_14h_c = round(v925 - v850, 2)
                if len(t850) > 15:
                    v06 = _float(t850[6])
                    v15 = _float(t850[15])
                    if v06 is not None and v15 is not None:
                        t850_06h_c = round(v06, 1)
                        t850_15h_c = round(v15, 1)
                        t850_adv_day_c = round(v15 - v06, 2)
                if len(blh) >= 17:
                    blh_vals = [_float(v) for v in blh[11:17]]
                    blh_clean = [v for v in blh_vals if v is not None]
                    if blh_clean:
                        blh_pk_m = round(max(blh_clean), 0)
                        blh_vent = round(max(-1.2, min(1.8, (blh_pk_m - 950.0) / 750.0)), 2)

    # 2) Phase-1 low-cloud & DTR forward capture (SSOT preferred, hourly_sky fallback)
    fc_low_09_15h_pct: float | None = None
    fc_mid_09_15h_pct: float | None = None
    fc_high_09_15h_pct: float | None = None
    t2m_dtr_c: float | None = None
    lowcloud_captured_at_utc: str | None = None
    lowcloud_source: str | None = None

    if conn is not None:
        try:
            lrow = conn.execute(
                "SELECT captured_at_utc, fc_low_09_15h_pct, fc_mid_09_15h_pct,"
                " fc_high_09_15h_pct, t2m_dtr_c"
                " FROM calibration_station_forecast_lowcloud_hourly_version"
                " WHERE station_id=? AND local_date=? AND capture_mode='forward'"
                " ORDER BY captured_at_utc DESC LIMIT 1",
                (st_u, day_s),
            ).fetchone()
        except sqlite3.Error:
            lrow = None
        if lrow is not None:
            lowcloud_captured_at_utc = str(lrow[0]) if lrow[0] else None
            fc_low_09_15h_pct = round(v, 1) if (v := _float(lrow[1])) is not None else None
            fc_mid_09_15h_pct = round(v, 1) if (v := _float(lrow[2])) is not None else None
            fc_high_09_15h_pct = round(v, 1) if (v := _float(lrow[3])) is not None else None
            t2m_dtr_c = round(v, 1) if (v := _float(lrow[4])) is not None else None
            lowcloud_source = "ssot_forward"

    # 3) Derive peak_local_hour (+ fallback fc_low / t2m_dtr_c / wind) from in-memory hourly_sky
    peak_local_hour: int | None = None
    peak_off_noon_h: float | None = None
    sky_max_wind_kmh: float | None = None

    sky_rows = (hourly_sky or {}).get("rows") if isinstance(hourly_sky, Mapping) else None
    if isinstance(sky_rows, list) and sky_rows:
        temps_by_hr: list[tuple[int, float]] = []
        low_clouds_09_15: list[float] = []
        winds_kmh: list[float] = []
        for item in sky_rows:
            if not isinstance(item, Mapping):
                continue
            hr = item.get("hour")
            fc = item.get("forecast")
            if not isinstance(fc, Mapping) or hr is None:
                continue
            try:
                hr_i = int(hr)
            except (TypeError, ValueError):
                continue
            tc = _float(fc.get("temp_c"))
            if tc is not None:
                temps_by_hr.append((hr_i, tc))
            if 9 <= hr_i <= 15:
                cl = _float(fc.get("cloud_low"))
                if cl is not None:
                    low_clouds_09_15.append(cl)
            wm = _float(fc.get("wind_mps"))
            if wm is not None:
                winds_kmh.append(wm * 3.6)
        if temps_by_hr:
            max_t = max(t for _, t in temps_by_hr)
            min_t = min(t for _, t in temps_by_hr)
            # Peak hour: first hour reaching daily forecast max temp
            peak_local_hour = next(h for h, t in temps_by_hr if t == max_t)
            peak_off_noon_h = round(max(0.0, abs(peak_local_hour - 14.5) - 1.0), 2)
            if t2m_dtr_c is None:
                t2m_dtr_c = round(max_t - min_t, 1)
        if fc_low_09_15h_pct is None and low_clouds_09_15:
            fc_low_09_15h_pct = round(sum(low_clouds_09_15) / len(low_clouds_09_15), 1)
            lowcloud_source = "hourly_sky_fallback"
        if winds_kmh:
            sky_max_wind_kmh = round(max(winds_kmh), 1)

    # 4) Daily max 10m wind speed (reuse inversion_fog; fallback to forecast_physics / hourly_sky)
    windspeed_10m_max_kmh: float | None = None
    wind_med_kmh: float | None = None
    if isinstance(inv_fog, Mapping):
        windspeed_10m_max_kmh = _float(inv_fog.get("windspeed_10m_max"))
        wind_med_kmh = _float(inv_fog.get("wind_med_kmh"))
    if wind_med_kmh is None:
        wind_med_kmh = _float((_inv_fog_baselines().get(st_u) or {}).get("wind_med_kmh"))
    if windspeed_10m_max_kmh is None and conn is not None:
        try:
            prow = conn.execute(
                "SELECT windspeed_10m_max FROM calibration_station_forecast_physics"
                " WHERE station_id=? AND local_date=?"
                " ORDER BY CASE WHEN capture_mode='forward' THEN 0 ELSE 1 END, captured_at_utc DESC LIMIT 1",
                (st_u, day_s),
            ).fetchone()
            if prow is not None:
                windspeed_10m_max_kmh = _float(prow[0])
        except sqlite3.Error:
            pass
    if windspeed_10m_max_kmh is None:
        windspeed_10m_max_kmh = sky_max_wind_kmh
    if windspeed_10m_max_kmh is not None:
        windspeed_10m_max_kmh = round(windspeed_10m_max_kmh, 1)

    has_any = any(
        v is not None
        for v in (
            lapse_925_850_14h_c,
            blh_pk_m,
            fc_low_09_15h_pct,
            t2m_dtr_c,
            peak_local_hour,
            t850_adv_day_c,
            windspeed_10m_max_kmh,
        )
    )
    if not has_any:
        return None

    return {
        "lapse_925_850_14h_c": lapse_925_850_14h_c,
        "t925_14h_c": t925_14h_c,
        "t850_14h_c": t850_14h_c,
        "blh_pk_m": blh_pk_m,
        "blh_vent": blh_vent,
        "fc_low_09_15h_pct": fc_low_09_15h_pct,
        "fc_mid_09_15h_pct": fc_mid_09_15h_pct,
        "fc_high_09_15h_pct": fc_high_09_15h_pct,
        "t2m_dtr_c": t2m_dtr_c,
        "peak_local_hour": peak_local_hour,
        "peak_off_noon_h": peak_off_noon_h,
        "t850_06h_c": t850_06h_c,
        "t850_15h_c": t850_15h_c,
        "t850_adv_day_c": t850_adv_day_c,
        "windspeed_10m_max_kmh": windspeed_10m_max_kmh,
        "wind_med_kmh": wind_med_kmh,
        "upper_air_captured_at_utc": upper_air_captured_at_utc,
        "lowcloud_captured_at_utc": lowcloud_captured_at_utc,
        "lowcloud_source": lowcloud_source,
        "capture_progress": _premarket_capture_progress(conn),
    }


def _listing_f() -> dict[str, Any] | None:
    """The listing-time F file, re-read only when it changed."""

    try:
        stamp = LISTING_F_PATH.stat().st_mtime_ns
    except OSError:
        return None
    if _LISTING_F_CACHE.get("stamp") != stamp:
        try:
            doc = json.loads(LISTING_F_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        _LISTING_F_CACHE.update(stamp=stamp, doc=doc)
    return _LISTING_F_CACHE.get("doc")


def _deterministic(conn, station: str, day: str) -> dict[str, Any]:
    """Every connected deterministic model's newest run for the station-day
    and the run before it (first capture of each run, as charter 201's
    readers take it), plus the listing-time F built from six of them.  The
    runs are the stored ``calibration_regional_point_run`` rows; F is the
    resident's file.  Display only."""

    from .deterministic_forecast_family import F_SYSTEM_IDS, FAMILY, SYSTEM_IDS  # noqa: PLC0415

    product_of = {SYSTEM_IDS[product]: product for product in FAMILY}
    runs: dict[str, list[tuple[str, str, float]]] = {}
    marks = ",".join("?" * len(product_of))
    for system, init, knowable, value in conn.execute(
        "SELECT ensemble_system_id, run_init_utc, MIN(knowable_at_utc), forecast_tmax_c"
        " FROM calibration_regional_point_run"
        f" WHERE station_id=? AND target_local_date=? AND ensemble_system_id IN ({marks})"
        " AND knowable_at_utc IS NOT NULL AND forecast_tmax_c IS NOT NULL"
        " GROUP BY ensemble_system_id, run_init_utc",
        (station, day, *product_of),
    ):
        runs.setdefault(str(system), []).append((str(init), str(knowable), float(value)))
    order = {product: index for index, product in enumerate(FAMILY)}
    systems = []
    for system, held in runs.items():
        held.sort()
        newest, before = held[-1], (held[-2] if len(held) > 1 else None)
        product = product_of[system]
        systems.append({
            "product": product, "system_id": system, "in_f": system in F_SYSTEM_IDS,
            "relay": bool(FAMILY[product].get("relay")),
            "run_init_utc": newest[0], "knowable_at_utc": newest[1], "tmax_c": round(newest[2], 2),
            "prev_run_init_utc": before[0] if before else None,
            "prev_tmax_c": round(before[2], 2) if before else None,
            # Every run, on the clock it became known (user 2026-10-18
            # 「确定性预报：增加曲线，也是加横纵坐标」).
            # The run's init third (user 2026-11-02 「确定性预报卡片也加上最近10次的变化」).
            "runs": [[knowable, round(value, 2), init] for init, knowable, value in held],
        })
    systems.sort(key=lambda row: (not row["in_f"], order[row["product"]]))
    doc = _listing_f() or {}
    entry = ((doc.get("station_days") or {}).get(f"{station}|{day}")) or {}
    f = None
    if entry:
        f = {"f_c": entry.get("f_c"), "raw_median_c": entry.get("raw_median_c"), "n_systems": entry.get("n_systems"),
             "state": entry.get("state"), "computed_at_utc": doc.get("computed_at_utc"),
             "rule": doc.get("rule"),
             "f_v3_c": (entry.get("v3") or {}).get("f_c"),
             # Charter 267 补记七: the keep-F pick, written unverified (display only).
             "pick": entry.get("pick")}
        if entry.get("dedicated"):
            f["dedicated"] = entry["dedicated"]
    return {"systems": systems, "f": f}


def _precip_5min(station: str, day: str, zone: ZoneInfo) -> dict[str, Any] | None:
    """MADIS five-minute rain for US ASOS stations (board only); None elsewhere."""

    if not station.upper().startswith("K"):
        return None
    from . import madis_precip_board  # noqa: PLC0415

    try:
        return madis_precip_board.station_day(station, day, zone)
    except Exception as exc:  # noqa: BLE001 -- the card says why
        return {"available": False, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}


DAY_ROLES = (("yesterday", -1), ("today", 0), ("ahead", 1), ("ahead2", 2))


def _event_days(conn, station: str, now: datetime) -> tuple[str, list[tuple[str, str]]] | None:
    tz_name = station_timezone(conn, station)
    if not tz_name:
        return None
    zone = ZoneInfo(tz_name)
    today = now.astimezone(zone).date()
    # User 2026-10-16「同时展示过去一天、今天、d+1、d+2的日期」: four local days
    # side by side; today stays after its peak (the peak reading rides on it).
    days = [(role, (today + timedelta(days=offset)).isoformat()) for role, offset in DAY_ROLES]
    return tz_name, days


def _model_peak(conn, station: str, day: str, zone: ZoneInfo) -> dict[str, Any] | None:
    """When the models put the day's warmest hour: the top of the day's earliest
    P0 temperature curve (the earliest still spans the whole local day; later
    ones carry only the hours after their decision)."""

    from bayes_basket_target.materialization import rehydrate_lineage_documents  # noqa: PLC0415

    row = conn.execute(
        "SELECT json_extract(lineage_json,'$.conditional_future_temperature_curve_json')"
        " FROM basket_probability_envelope WHERE station_id=? AND event_date=?"
        " AND +stage='P0' AND state='COMMITTED' ORDER BY decision_at_utc LIMIT 1",
        (station, day),
    ).fetchone()
    if row is None or not row[0]:
        return None
    try:
        body = rehydrate_lineage_documents(conn, {"curve": row[0]})["curve"]
    except Exception:  # noqa: BLE001 -- a missing body means no peak, not a crash
        return None
    lo, hi = _local_window(day, zone)
    points = [
        (when, float(p["temperature_c"]))
        for p in (_json(body, {}).get("points") or [])
        if (when := _utc(p.get("valid_time_utc"))) is not None
        and lo <= _iso(when) < hi and _float(p.get("temperature_c")) is not None
    ]
    if not points:
        return None
    when, temp = max(points, key=lambda x: x[1])
    return {"peak_at_utc": _iso(when), "peak_local": when.astimezone(zone).strftime("%H:%M"),
            "curve_peak_c": round(temp, 2), "curve_step_hours": 3}


def _latest_h2p_peak(
    conn, station: str, day: str, zone: ZoneInfo, now: datetime
) -> dict[str, Any] | None:
    """Canonical peak time derived from the latest COMMITTED P1 envelope's
    ``hours_to_peak_true`` (falling back to ``hours_to_peak``), anchored to
    ``evidence_hour`` on the station's local calendar day so ``now >= peak_at``
    matches ``hours_to_peak <= 0`` on the 24h native hourly curve."""

    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT decision_at_utc, json_extract(lineage_json,'$.mos_bayes_update_json')"
            " FROM basket_probability_envelope WHERE station_id=? AND event_date=?"
            " AND +stage='P1' AND state='COMMITTED' ORDER BY decision_at_utc DESC LIMIT 1",
            (station, day),
        ).fetchone()
    except Exception:  # noqa: BLE001 -- absent table/column falls back to _model_peak
        return None
    if row is None or not row[1]:
        return None
    mos = _json(row[1], {})
    seb_src = mos.get("seb_bayes_p1") if isinstance(mos.get("seb_bayes_p1"), Mapping) else {}
    math_rec = mos.get("math_receipt") if isinstance(mos.get("math_receipt"), Mapping) else {}
    h2p_true = _float(seb_src.get("hours_to_peak_true"))
    h2p_leg = _float(
        seb_src.get("hours_to_peak")
        if seb_src.get("hours_to_peak") is not None
        else math_rec.get("hours_to_peak")
    )
    if h2p_true is not None:
        h2p_val, source = h2p_true, "hours_to_peak_true"
    elif h2p_leg is not None:
        h2p_val, source = h2p_leg, "hours_to_peak"
    else:
        return None
    dec_at = _utc(row[0])
    ev_h = _float(mos.get("evidence_hour"))
    if ev_h is not None:
        try:
            y, m, d = (int(x) for x in day.split("-"))
            peak_local_dt = datetime(y, m, d, 0, 0, tzinfo=zone) + timedelta(hours=ev_h + h2p_val)
        except (TypeError, ValueError):
            peak_local_dt = None
    else:
        peak_local_dt = None
    if peak_local_dt is None:
        if dec_at is None:
            return None
        peak_local_dt = (dec_at + timedelta(hours=h2p_val)).astimezone(zone)
    peak_at = peak_local_dt.astimezone(timezone.utc)
    h2p_now = round((peak_at - now).total_seconds() / 3600.0, 2)
    c_fut_max = _float(seb_src.get("c_fut_max_c"))
    return {
        "peak_at_utc": _iso(peak_at),
        "peak_local": peak_local_dt.strftime("%H:%M"),
        "curve_peak_c": None,
        "curve_step_hours": 1,
        "source": source,
        "hours_to_peak": h2p_now,
        "hours_to_peak_at_decision": round(h2p_val, 2),
        "c_fut_max_c": c_fut_max,
        "peak_regime": seb_src.get("peak_regime"),
        "decision_at_utc": _iso(dec_at) if dec_at is not None else None,
    }


def past_peak(conn, station: str, day: str, zone: ZoneInfo, now: datetime) -> dict[str, Any]:
    """Past-peak verdict aligned to the latest P1 ``hours_to_peak_true`` (or
    ``hours_to_peak``), falling back to ``_model_peak`` (3h P0 curve) only when
    no P1 ``hours_to_peak`` is available yet.  Requires both the newest report
    since peak to be strictly below the running day high AND no remaining
    forecast peak above the running day high (``c_fut_max_c <= running_high_c``,
    guarding against evening warm fronts / double-peak days)."""

    peak = _latest_h2p_peak(conn, station, day, zone, now) or _model_peak(conn, station, day, zone)
    metar = _metar(station, day, zone)
    high = _settled_high(metar)
    latest = next((m for m in reversed(metar) if m["temp_c"] is not None), None)
    result = {"past": False, "peak": peak, "running_high_c": high,
              "latest_temp_c": None if latest is None else latest["temp_c"],
              "latest_local": None if latest is None else latest["local"]}
    if peak is None or latest is None or high is None:
        return result
    c_fut_max = _float(peak.get("c_fut_max_c"))
    future_exceeds_high = bool(c_fut_max is not None and c_fut_max > high)
    result["future_exceeds_high"] = future_exceeds_high
    peak_at = _utc(peak["peak_at_utc"])
    latest_at = _utc(latest["valid_at_utc"])
    result["past"] = bool(
        not future_exceeds_high
        and peak_at is not None and now >= peak_at
        and latest_at is not None and latest_at >= peak_at
        and latest["temp_c"] < high
    )
    return result


def _token(conn, station: str, days: Sequence[tuple[str, str]], zone: ZoneInfo) -> str:
    """What the panel redraws on: the newest committed envelope of each day,
    and the newest report.

    User 2026-10-05 「改为概率有更新才刷新」: the board polls this (one index
    seek a day) and rebuilds only when a new P0/P0-M/P1 has been committed;
    the book is re-read with it, not on its own.  User 2026-10-10
    「METAR/SPECI……没有显示最新的metar」: a report lands between envelopes (the
    13:00 METAR sat unseen behind an unchanged token), so the day's newest
    METAR/SPECI (one index seek a day on the archive) and the TAF inbox's
    mtime are in it too.
    """

    parts = []
    for _role, day in days:
        row = conn.execute(
            "SELECT MAX(decision_at_utc), COUNT(*) FROM basket_probability_envelope"
            " WHERE station_id=? AND event_date=? AND state='COMMITTED'",
            (station, day),
        ).fetchone()
        parts.append(f"{day}:{row[0]}:{row[1]}")
    try:
        archive = sqlite3.connect(f"file:{ARCHIVE_DB}?mode=ro", uri=True, timeout=5)
        try:
            for _role, day in days:
                lo, hi = _local_window(day, zone)
                row = archive.execute(
                    "SELECT MAX(valid_at), COUNT(*) FROM reported_trajectory_observations"
                    " WHERE station_id=? AND valid_at>=? AND valid_at<?"
                    " AND raw_text IS NOT NULL AND raw_text<>''",
                    (station, lo[:19], hi[:19]),
                ).fetchone()
                parts.append(f"obs{day}:{row[0]}:{row[1]}")
        finally:
            archive.close()
    except sqlite3.Error:
        parts.append("obs:unreadable")
    try:
        parts.append(f"taf:{TAF_INBOX_PATH.stat().st_mtime_ns}")
    except OSError:
        parts.append("taf:absent")
    for _role, day in days:
        if _role != "today":
            continue
        try:
            s_row = conn.execute(
                "SELECT MAX(evaluated_at_utc), COUNT(*) FROM seb_edge_stop_lane_evaluation"
                " WHERE lane='seb_edge_stop' AND station_id=? AND event_date=?",
                (station, day),
            ).fetchone()
            parts.append(f"seb{day}:{s_row[0]}:{s_row[1]}")
        except sqlite3.Error:
            pass
        try:
            o_row = conn.execute(
                "SELECT MAX(evaluated_at_utc), COUNT(*) FROM obs_vs_fc_shift_lane_evaluation"
                " WHERE lane='obs_vs_fc_shift' AND station_id=? AND event_date=?"
                " AND (sent=1 OR filled_shares>0 OR order_intent_id IS NOT NULL)",
                (station, day),
            ).fetchone()
            parts.append(f"obso{day}:{o_row[0]}:{o_row[1]}")
        except sqlite3.Error:
            pass
    return "|".join(parts)


def probability_token(station: str = "ZUUU", *, db: Path = DEFAULT_DB,
                      now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    conn = _open_target_read_only(db)
    try:
        resolved = _event_days(conn, station, now)
        token = None if resolved is None else _token(conn, station, resolved[1], ZoneInfo(resolved[0]))
    finally:
        conn.close()
    return {"schema": SCHEMA, "station_id": station, "token": token,
            "checked_at_utc": _iso(datetime.now(timezone.utc))}


def seed_closed_day_cache_from_snapshot(payload: Mapping[str, Any], *, db: Path = DEFAULT_DB) -> int:
    """Pre-populate ``_CLOSED_DAY_CACHE`` for immutable closed ``yesterday`` entries
    from a persisted SSD station-day snapshot so cold builds after a server reload
    skip re-reading settled yesterday data when its per-day token still matches."""

    import copy  # noqa: PLC0415

    station = str(payload.get("station_id") or "").strip().upper()
    token = str(payload.get("token") or "")
    days = payload.get("days")
    if not station or not token or not isinstance(days, list):
        return 0
    try:
        db_id = str(Path(db).resolve())
    except OSError:
        db_id = str(db)
    token_parts = token.split("|")
    seeded = 0
    now_m = time.monotonic()
    for idx, day_obj in enumerate(days):
        if not isinstance(day_obj, dict) or day_obj.get("role") not in ("yesterday", "ahead", "ahead2"):
            continue
        role = str(day_obj.get("role"))
        ev = str(day_obj.get("event_date") or "")
        if not ev or idx >= len(token_parts):
            continue
        if not token_parts[idx].startswith(ev + ":"):
            continue
        ck = (db_id, station, ev, f"{role}:{token_parts[idx]}")
        if ck not in _CLOSED_DAY_CACHE:
            _CLOSED_DAY_CACHE[ck] = (now_m, dict(day_obj))
            if len(_CLOSED_DAY_CACHE) > 512:
                _CLOSED_DAY_CACHE.pop(next(iter(_CLOSED_DAY_CACHE)))
            seeded += 1
    return seeded


def _mos_runtime_wait(station: str) -> dict[str, Any] | None:
    path = ROOT / "data" / "mos_bayes_production" / "status.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    errors = doc.get("errors") if isinstance(doc.get("errors"), dict) else {}
    pending = doc.get("pending") if isinstance(doc.get("pending"), list) else []
    ready = doc.get("ready") if isinstance(doc.get("ready"), list) else []
    err = errors.get(station)
    is_pending = station in pending
    is_ready = station in ready
    if not err and not is_pending and not is_ready:
        return None
    return {
        "error": str(err) if err else None,
        "pending": is_pending,
        "ready": is_ready,
        "at_utc": doc.get("at_utc"),
    }


def build(station: str = "ZUUU", *, db: Path = DEFAULT_DB, now: datetime | None = None) -> dict[str, Any]:
    started = datetime.now(timezone.utc)
    now = now or started
    conn = _open_target_read_only(db)
    try:
        conn.execute("PRAGMA query_only=1")
        resolved = _event_days(conn, station, now)
        if resolved is None:
            return {"schema": SCHEMA, "station_id": station, "available": False,
                    "reason": "no_timezone_binding", "built_at_utc": _iso(started)}
        tz_name, event_days = resolved
        zone = ZoneInfo(tz_name)
        token = _token(conn, station, event_days, zone)
        stations = fleet(conn, now)
        taf_inbox = _taf_inbox()
        ws_root: Any = _board_ws_manifest_root()
        db_id = _db_identity(conn)
        token_parts = token.split("|")
        days = []
        for idx, (role, day) in enumerate(event_days):
            day_ttl = (
                _CLOSED_DAY_TTL_SECONDS if role == "yesterday"
                else _FUTURE_DAY_TTL_SECONDS if role in ("ahead", "ahead2")
                else 0.0
            )
            if day_ttl > 0.0 and idx < len(token_parts):
                ck = (db_id, station, day, f"{role}:{token_parts[idx]}")
                hit = _CLOSED_DAY_CACHE.get(ck)
                if hit and time.monotonic() - hit[0] < day_ttl:
                    days.append(dict(hit[1]))
                    continue
                built_day = _day(conn, station, day, role, zone, taf_inbox=taf_inbox, ws_root=ws_root)
                _CLOSED_DAY_CACHE[ck] = (time.monotonic(), dict(built_day))
                if len(_CLOSED_DAY_CACHE) > 512:
                    _CLOSED_DAY_CACHE.pop(next(iter(_CLOSED_DAY_CACHE)))
                days.append(built_day)
            else:
                days.append(_day(conn, station, day, role, zone, taf_inbox=taf_inbox, ws_root=ws_root))
        today = now.astimezone(zone).date().isoformat()
        peak_today = past_peak(conn, station, today, zone, now)
        for day in days:
            if day["event_date"] == today:
                day["peak"] = peak_today
                day["convergence"] = convergence_now(conn, station, day, zone, now)
        p0_history_30d, det_history_30d, ens_history_30d = _upstream_history_30d(conn, station, now.astimezone(zone).date())
    finally:
        conn.close()
    finished = datetime.now(timezone.utc)
    return {
        "schema": SCHEMA, "station_id": station, "available": True, "timezone": tz_name,
        "token": token,
        "local_now": now.astimezone(zone).strftime("%Y-%m-%d %H:%M"),
        "built_at_utc": _iso(finished),
        "build_sec": round((finished - started).total_seconds(), 2),
        "taf_raw": _taf_raw(station, taf_inbox),
        "taker_fee_rate": DEFAULT_TAKER_FEE_RATE,
        "fleet": stations,
        "days": days,
        "estimate_hit": estimate_hit_view(station),
        "first_forecast": first_forecast_view(station),
        "p0_history_30d": p0_history_30d,
        "det_history_30d": det_history_30d,
        "ens_history_30d": ens_history_30d,
        "mos_runtime_wait": _mos_runtime_wait(station),
    }


def convergence_now(conn: sqlite3.Connection, station: str, day: Mapping[str, Any], zone: ZoneInfo,
                    now: datetime) -> dict[str, Any] | None:
    """Today's confidence score (user 2026-10-23 「大概什么时候温度开始靠近并收敛，趋于真值，
    给我一个信心指标，用100分表示，并前端显示！」): each voter's bucket now, with the
    readers of ``estimate_hit_readings`` (MOS from this payload's own series), looked up
    in the stored convergence table of the settled days.  Read only."""

    from . import estimate_hit_readings as E  # noqa: PLC0415
    from .board_readings import load_reading  # noqa: PLC0415

    v = (load_reading("estimate_hit") or {}).get("value") or {}
    table = (v.get("convergence") or {}).get("confidence")
    event = str(day["event_date"])
    ladder = E._rungs(conn, station, event)
    if not table or ladder is None:
        return None
    cx = (day.get("hourly_sky") or {}).get("composite_tmax_shift") or {}
    mos = ([(int(p["hour"]), float(cx["forecast_tmax_d1_c"]) + float(p["total_c"])) for p in cx.get("series") or []]
           if cx.get("state") == "ok" and cx.get("forecast_tmax_d1_c") is not None else None)
    when = now.astimezone(zone)
    bm_pulls = _best_match_pulls(station, event)
    bm_map = {
        (station, event): sorted(
            (str(r["fetched_at_utc"]), float(r["tmax_latest_c"]))
            for r in bm_pulls
            if r.get("tmax_latest_c") is not None and r.get("fetched_at_utc")
        )
    }
    picks = E.picks_at(conn, station, event, when, ladder, f=E._f_ledger().get((station, event)), wrf=E._wrf_records(),
                       d0={}, mb=E._history("member_bayes", event), mos=mos,
                       bm=bm_map)
    score = E.confidence_score(table, when.hour, picks)
    if score is None:
        return None
    return {**score, "picks": {m: picks.get(m) for m in E.LINE_METHODS},
            "curve": {h: c["hit"] for h, c in table.items()}, "days": len(v.get("days") or [])}


def estimate_hit_view(station: str) -> dict[str, Any] | None:
    """Every estimate's truth hit rate, all stations and this one (user 2026-10-22
    「统计以上各个方式的真值命中率，前端显式出来！」) -- the stored reading of
    ``estimate_hit_readings``, read, never computed here."""

    from .board_readings import load_reading  # noqa: PLC0415

    stored = load_reading("estimate_hit")
    v = (stored or {}).get("value")
    if not isinstance(v, dict) or v.get("state") != "ok":
        return None
    return {"as_of_utc": v.get("as_of_utc"), "since": v.get("since"), "days": len(v.get("days") or []),
            "hours": v.get("snapshot_hours_local"), "methods": v.get("methods"), "mos_from": v.get("mos_from"),
            "fleet": v.get("fleet"), "station": (v.get("stations") or {}).get(station), "convergence": v.get("convergence"),
            # TAF TX's first and updated TAF (user 2026-11-02 「改为taf的tx真值命中率（首次和更新（如有）」)
            "taf": {"fleet": (v.get("taf") or {}).get("fleet"),
                    "stations": {station: ((v.get("taf") or {}).get("stations") or {}).get(station)}} if v.get("taf") else None}


_UPSTREAM_HIST30_CACHE: dict[tuple[str, str], tuple[float, tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]] = {}
_UPSTREAM_HIST30_TTL_SECONDS = 300.0


def _bucket_on_axis(axis: list[dict[str, Any]] | None, val_c: float | None) -> str | None:
    if val_c is None or not axis:
        return None
    for rung in axis:
        lo, hi = rung.get("lo_c"), rung.get("hi_c")
        if (lo is None or val_c >= lo - 1e-9) and (hi is None or val_c < hi - 1e-9):
            return str(rung["bucket"])
    return None


def _upstream_history_30d(
    conn: sqlite3.Connection, station: str, today: date
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Per-day P0, deterministic-F, and global-ensemble (mu_E) prediction vs formal settled truth hit stats for the past 30 days.

    Prefers SSOT's newest committed P0 envelope (mode bucket for P0, ``p0_ngr_json.f_c``
    for deterministic F, and ``p0_ngr_json.centre_terms.ensemble_c`` for global ensemble mu_E,
    mapped onto the day's canonical bucket ladder) for days still in hot storage, and falls
    back to ``first_forecast_view`` for P0/F on earlier days already offloaded from hot
    envelopes. Single pass, read-only, display-only.
    """
    ck = (station, today.isoformat())
    now_m = time.monotonic()
    cached = _UPSTREAM_HIST30_CACHE.get(ck)
    if cached is not None and (now_m - cached[0]) < _UPSTREAM_HIST30_TTL_SECONDS:
        return cached[1]

    from .canonical_contract import FORMAL_TRUTH_LANES_SQL  # noqa: PLC0415
    from .listing_forecast_f import _rung_edges, _rung_of, station_day_rungs  # noqa: PLC0415

    since = (today - timedelta(days=30)).isoformat()
    until = today.isoformat()
    truths: dict[str, float] = {}
    for d_str, val in conn.execute(
        "SELECT local_date, official_tmax_c FROM calibration_station_daily_high_truth"
        f" WHERE station_id=? AND local_date>=? AND local_date<? AND source_lane IN {FORMAL_TRUTH_LANES_SQL}"
        " AND qc_status='ACCEPTED' ORDER BY revision_no",
        (station, since, until),
    ):
        truths[str(d_str)] = float(val)

    ff_days = ((first_forecast_view(station) or {}).get("days") or {})
    p0_out: list[dict[str, Any]] = []
    det_out: list[dict[str, Any]] = []
    ens_out: list[dict[str, Any]] = []
    for off in range(30, 0, -1):
        day_dt = today - timedelta(days=off)
        d_str = day_dt.isoformat()
        tr = truths.get(d_str)
        h = _envelope_head(conn, station, d_str, "P0")
        p0_bucket: str | None = None
        p0_mean: float | None = None
        p0_mode_p: float | None = None
        p0_src: str | None = None
        det_bucket: str | None = None
        det_c: float | None = None
        det_src: str | None = None
        ens_bucket: str | None = None
        ens_c: float | None = None
        ens_src: str | None = None
        truth_bucket: str | None = None
        axis: list[dict[str, Any]] | None = None
        rungs = None
        edges = None

        if h:
            lin = h.get("lineage") or {}
            axis = ladder_axis(h["ordinals"], _json(lin.get("bucket_intervals_c_json"), {}))
            st_stats = vector_stats(h["vector"], axis)
            p0_bucket = st_stats.get("mode")
            p0_mean = _float(st_stats.get("mean_c"))
            p0_mode_p = _float(st_stats.get("mode_p"))
            p0_src = "envelope"
            truth_bucket = _bucket_on_axis(axis, tr)
            ngr = _json(lin.get("p0_ngr_json"), {})
            if isinstance(ngr, dict):
                if ngr.get("f_c") is not None:
                    det_c = _float(ngr.get("f_c"))
                    det_bucket = _bucket_on_axis(axis, det_c)
                    if det_c is not None:
                        det_src = "envelope"
                ct = ngr.get("centre_terms")
                if isinstance(ct, dict) and ct.get("ensemble_c") is not None:
                    ens_c = _float(ct.get("ensemble_c"))
                elif isinstance(ngr.get("family_moments"), dict) and isinstance(ngr.get("ens_weights"), dict):
                    fms = ngr["family_moments"]
                    ews = ngr["ens_weights"]
                    w_sum = 0.0
                    mu_sum = 0.0
                    for fam, w_raw in ews.items():
                        wf = _float(w_raw)
                        fm = fms.get(fam)
                        if wf is None or wf <= 0.0 or fm is None:
                            continue
                        mu_v = _float(fm[0] if isinstance(fm, (list, tuple)) and fm else (fm.get("mu") if isinstance(fm, dict) else None))
                        if mu_v is not None:
                            w_sum += wf
                            mu_sum += wf * mu_v
                    if w_sum > 0.0:
                        ens_c = mu_sum / w_sum
                if ens_c is not None:
                    ens_bucket = _bucket_on_axis(axis, ens_c)
                    ens_src = "envelope"
        else:
            ff_methods = (ff_days.get(d_str) or {}).get("methods") or {}
            p0_arr = ff_methods.get("P0")
            if isinstance(p0_arr, list) and len(p0_arr) >= 3:
                p0_mean = _float(p0_arr[1])
                p0_bucket = str(p0_arr[2]) if p0_arr[2] is not None else None
                p0_src = "first_forecast"
            if tr is not None:
                rungs = station_day_rungs(conn, station_id=station, event_date=day_dt, prefer_registry=False)
                edges = _rung_edges(rungs) if rungs else None
                if edges:
                    truth_bucket = str(rungs[_rung_of(edges[0], tr)][0])

        if det_c is None:
            ff_methods = (ff_days.get(d_str) or {}).get("methods") or {}
            f_arr = ff_methods.get("F")
            if isinstance(f_arr, list) and len(f_arr) >= 3:
                det_c = _float(f_arr[1])
                det_bucket = str(f_arr[2]) if f_arr[2] is not None else None
                if det_bucket is None and det_c is not None:
                    if axis:
                        det_bucket = _bucket_on_axis(axis, det_c)
                    else:
                        if rungs is None:
                            rungs = station_day_rungs(conn, station_id=station, event_date=day_dt, prefer_registry=False)
                            edges = _rung_edges(rungs) if rungs else None
                        if edges:
                            det_bucket = str(rungs[_rung_of(edges[0], det_c)][0])
                if det_c is not None or det_bucket is not None:
                    det_src = "first_forecast"

        p0_hit = (p0_bucket == truth_bucket) if (p0_bucket and truth_bucket) else None
        p0_out.append({
            "date": d_str,
            "p0_bucket": p0_bucket,
            "p0_mean_c": None if p0_mean is None else round(p0_mean, 2),
            "p0_mode_p": None if p0_mode_p is None else round(p0_mode_p, 4),
            "truth_c": None if tr is None else round(tr, 2),
            "truth_bucket": truth_bucket,
            "hit": p0_hit,
            "source": p0_src,
        })

        det_hit = (det_bucket == truth_bucket) if (det_bucket and truth_bucket) else None
        det_out.append({
            "date": d_str,
            "det_bucket": det_bucket,
            "det_c": None if det_c is None else round(det_c, 2),
            "truth_c": None if tr is None else round(tr, 2),
            "truth_bucket": truth_bucket,
            "hit": det_hit,
            "source": det_src,
        })

        ens_hit = (ens_bucket == truth_bucket) if (ens_bucket and truth_bucket) else None
        ens_out.append({
            "date": d_str,
            "ens_bucket": ens_bucket,
            "ens_c": None if ens_c is None else round(ens_c, 2),
            "truth_c": None if tr is None else round(tr, 2),
            "truth_bucket": truth_bucket,
            "hit": ens_hit,
            "source": ens_src,
        })

    def _summarize(rows: list[dict[str, Any]], val_key: str) -> dict[str, Any]:
        scored = [r for r in rows if r["hit"] is not None]
        hits = [r for r in scored if r["hit"] is True]
        err_rows = [r for r in rows if r["truth_c"] is not None and r[val_key] is not None]
        return {
            "window_days": 30,
            "scored": len(scored),
            "hits": len(hits),
            "misses": len(scored) - len(hits),
            "hit_rate": round(len(hits) / len(scored), 4) if scored else None,
            "mae_c": round(sum(abs(r["truth_c"] - r[val_key]) for r in err_rows) / len(err_rows), 2) if err_rows else None,
            "bias_c": round(sum(r["truth_c"] - r[val_key] for r in err_rows) / len(err_rows), 2) if err_rows else None,
            "days": rows,
        }

    triple = (_summarize(p0_out, "p0_mean_c"), _summarize(det_out, "det_c"), _summarize(ens_out, "ens_c"))
    _UPSTREAM_HIST30_CACHE[ck] = (now_m, triple)
    if len(_UPSTREAM_HIST30_CACHE) > 128:
        _UPSTREAM_HIST30_CACHE.pop(next(iter(_UPSTREAM_HIST30_CACHE)))
    return triple


def _p0_history_30d(conn: sqlite3.Connection, station: str, today: date) -> dict[str, Any]:
    return _upstream_history_30d(conn, station, today)[0]


def _det_history_30d(conn: sqlite3.Connection, station: str, today: date) -> dict[str, Any]:
    return _upstream_history_30d(conn, station, today)[1]


def _ens_history_30d(conn: sqlite3.Connection, station: str, today: date) -> dict[str, Any]:
    return _upstream_history_30d(conn, station, today)[2]


def first_forecast_view(station: str) -> dict[str, Any] | None:
    """Each estimate's first forecast of this station's days against the truth, the
    last 30 days (user 2026-10-22 「增加首次预报和真值的曲线对比（近30天）」) -- the
    stored reading of ``first_forecast_readings``, read, never computed here."""

    from .first_forecast_readings import view  # noqa: PLC0415

    return view(station)


_BOARD_READING_MEM_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_BOARD_READING_MEM_TTL_SECONDS = 30.0


def skew_history() -> dict[str, Any] | None:
    """The settled skew reading the board-readings job keeps
    (``board_readings.skew_truth_side``: which side the truth lands on skewed
    station-days, and the mode / centre-bucket hit rates, model against the
    market) -- read, never computed here.  None until the job has written it."""

    now_m = time.monotonic()
    hit = _BOARD_READING_MEM_CACHE.get("skew_truth_side")
    if hit is not None and (now_m - hit[0]) < _BOARD_READING_MEM_TTL_SECONDS:
        return hit[1]
    from .board_readings import load_reading  # noqa: PLC0415

    stored = load_reading("skew_truth_side")
    if not stored or not isinstance(stored.get("value"), dict):
        _BOARD_READING_MEM_CACHE["skew_truth_side"] = (now_m, None)
        return None
    val = dict(stored["value"])
    if isinstance(val.get("stages"), list):
        val["stages"] = [
            st for st in val["stages"]
            if isinstance(st, Mapping) and str(st.get("stage") or "").upper() not in {"P0-M", "P0M"}
        ]
    out = {**val, "computed_at_utc": stored.get("computed_at_utc")}
    _BOARD_READING_MEM_CACHE["skew_truth_side"] = (now_m, out)
    return out


def mode_agreement_history() -> dict[str, Any] | None:
    """The settled reading of where our mode and the market's agree
    (``board_readings.mode_agreement``: the truth's hit rate in the bucket of
    the first, second and last agreement, by stage, lead and day) -- read,
    never computed here; the per-station-day records stay in the file."""

    now_m = time.monotonic()
    hit = _BOARD_READING_MEM_CACHE.get("mode_agreement_current")
    if hit is not None and (now_m - hit[0]) < _BOARD_READING_MEM_TTL_SECONDS:
        return hit[1]
    from .board_readings import load_reading  # noqa: PLC0415

    from .current_model_scope import scope_matches  # noqa: PLC0415

    stored = load_reading("mode_agreement_current")
    if not stored or not scope_matches(stored.get("value")):
        _BOARD_READING_MEM_CACHE["mode_agreement_current"] = (now_m, None)
        return None
    value = {k: v for k, v in stored["value"].items() if k != "days"}
    out = {**value, "computed_at_utc": stored.get("computed_at_utc")}
    _BOARD_READING_MEM_CACHE["mode_agreement_current"] = (now_m, out)
    return out


FLEET_SHAPE_SCHEMA = "station_day_fleet_shape_v1"


def shape_word(sign: Any) -> str:
    """Production's skew sign as a word: symmetric / left / right."""

    if sign is None:
        return "none"
    return "symmetric" if sign == 0 else "left" if sign < 0 else "right"


def _committed_market_stats(conn, station: str, day: str, axis) -> dict[str, Any] | None:
    """The newest committed book (the resident's once-a-cycle copy) as a
    ladder vector's statistics; None without a complete one."""

    from bayes_basket_target.basket_kernel.valuation_v1 import market_reference_v1  # noqa: PLC0415

    row = conn.execute(
        "SELECT buckets_json FROM basket_official_ws_snapshot"
        " WHERE station_id=? AND event_date=? AND state='COMMITTED' ORDER BY observed_at DESC LIMIT 1",
        (station, day),
    ).fetchone()
    if row is None:
        return None
    ref = market_reference_v1(_json(row[0], []))
    if ref.get("state") != "complete":
        return None
    return vector_stats({str(k): float(v) for k, v in ref["vector"].items()}, axis)


def fleet_shape(*, db: Path = DEFAULT_DB, now: datetime | None = None) -> dict[str, Any]:
    """Every listed station's local today and tomorrow, counted by
    production's skew reading (user 2026-10-10 「48站点每日的均值桶和众数桶的
    位置的统计：对称、左偏、右偏分别有多少」; by probability since 2026-10-11).

    Per event date: the day's word (the head stage, as the panel's card reads
    it), each stage, and the market's newest committed book.  Read-only; the
    newest committed envelope of each stage, one index seek apiece.
    """

    started = datetime.now(timezone.utc)
    now = now or started
    conn = _open_target_read_only(db)
    by_day: dict[str, dict[str, Any]] = {}
    try:
        conn.execute("PRAGMA query_only=1")
        stations = fleet(conn, now)
        for entry in stations:
            station = entry["station_id"]
            tz_name = station_timezone(conn, station)
            if not tz_name:
                continue
            today = now.astimezone(ZoneInfo(tz_name)).date()
            for offset in (0, 1):
                day = (today + timedelta(days=offset)).isoformat()
                heads = {stage: _envelope_head(conn, station, day, stage) for stage in STAGES}
                seen = {s: h for s, h in heads.items() if h}
                if not seen:
                    continue
                newest = max(seen.values(), key=lambda h: str(h["decided_at_utc"]))
                axis = ladder_axis(newest["ordinals"],
                                   _json(newest["lineage"].get("bucket_intervals_c_json"), {}))
                signs, gaps, floors = {}, {}, {}
                # The observation stage's running high (MOS P1, or legacy P1 hard-fact sidecar).
                high = _lineage_running_high(seen["P1"]["lineage"], "P1") if "P1" in seen else None
                if high is None:
                    legacy_sidecar = _legacy_p1_head(conn, station, day)
                    if legacy_sidecar is not None:
                        high = _lineage_running_high(legacy_sidecar["lineage"], "P1")
                for stage, head in seen.items():
                    stats = vector_stats(head["vector"], axis) or {}
                    signs[stage], gaps[stage] = stats.get("skew_sign"), stats.get("skew_gap_buckets")
                    floors[stage] = skew_floor(stats.get("mode"), axis, high)
                market = _committed_market_stats(conn, station, day, axis)
                if market is not None:
                    signs["MKT"], gaps["MKT"] = market.get("skew_sign"), market.get("skew_gap_buckets")
                    floors["MKT"] = skew_floor(market.get("mode"), axis, high)
                head_stage = day_word(seen)
                book = by_day.setdefault(day, {"event_date": day, "rows": []})
                book["rows"].append({"station_id": station, "name": entry.get("name"),
                                     "head_stage": head_stage, "signs": signs, "gaps": gaps, "floors": floors})
    finally:
        conn.close()
    days = []
    for day in sorted(by_day):
        rows = by_day[day]["rows"]
        counts: dict[str, dict[str, int]] = {}
        for key in ("HEAD", *STAGES, "MKT"):
            tally = {"symmetric": 0, "left": 0, "right": 0, "floor": 0, "none": 0}
            for r in rows:
                k = r["head_stage"] if key == "HEAD" else key
                if key != "HEAD" and key not in r["signs"]:
                    continue
                # A floor day is counted apart, not as a lean (user 2026-10-16).
                tally["floor" if (r.get("floors") or {}).get(k) else shape_word(r["signs"].get(k))] += 1
            counts[key] = tally
        days.append({"event_date": day, "station_days": len(rows), "counts": counts, "rows": rows})
    finished = datetime.now(timezone.utc)
    return {"schema": FLEET_SHAPE_SCHEMA, "built_at_utc": _iso(finished),
            "build_sec": round((finished - started).total_seconds(), 2),
            "stations": len(stations), "days": days}


def build_sky_fast(
    station_id: str,
    db_path: Path = DEFAULT_DB,
    event_date: str | None = None,
) -> dict[str, Any]:
    """Read-only fast path for 「逐小时天气实况与预报」 table (today or any historical date).

    Bypasses 4-day P0/P1/WRF/market/deterministic/member_bayes builds so the
    hourly observed-vs-forecast table loads and refreshes in ~100-200ms.
    """
    started = datetime.now(timezone.utc)
    station = str(station_id or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{4}", station):
        raise ValueError(f"station must be four letters: {station!r}")
    req_day = str(event_date or "").strip()
    if req_day:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", req_day):
            raise ValueError(f"event_date must be YYYY-MM-DD: {req_day!r}")
        datetime.fromisoformat(req_day)
    conn = _open_target_read_only(Path(db_path))
    try:
        conn.execute("PRAGMA query_only=1")
        tz_name = station_timezone(conn, station)
        if not tz_name:
            return {
                "schema": "station_day_sky_fast_v1",
                "station_id": station,
                "available": False,
                "reason": "unknown_station_timezone",
            }
        zone = ZoneInfo(tz_name)
        today_local = started.astimezone(zone).date().isoformat()
        day = req_day or today_local
        role = "today" if day == today_local else ("history" if day < today_local else "future")
        metar = _metar(station, day, zone)
        sky = _hourly_vs_forecast(conn, station, day, zone, metar, extras=False, fast_sky_only=True)
        precip_sat = _precip_sat(station, day, zone)
    finally:
        conn.close()
    finished = datetime.now(timezone.utc)
    last_metar = metar[-1]["valid_at_utc"] if metar else ""
    sat = (sky or {}).get("satellite") or {}
    lat_scan = ((sat.get("latest") or {}).get("scan_utc")) or ""
    sky_token = "|".join([
        station,
        day,
        str(len(metar)),
        str(last_metar),
        str((sky or {}).get("fetched_at_utc") or ""),
        str(sat.get("fetched_at_utc") or ""),
        str(lat_scan),
        str((sky or {}).get("temp_ref_mode") or ""),
        str((sky or {}).get("temp_ref_p0_checkpoint_id") or ""),
        str((sky or {}).get("temp_ref_p0_mu_c") or ""),
    ])
    return {
        "schema": "station_day_sky_fast_v1",
        "station_id": station,
        "timezone": tz_name,
        "event_date": day,
        "today_date": today_local,
        "role": role,
        "available": True,
        "built_at_utc": _iso(finished),
        "build_sec": round((finished - started).total_seconds(), 3),
        "sky_token": sky_token,
        "metar": metar,
        "running_high_c": _settled_high(metar),
        "precip_sat": precip_sat,
        "hourly_sky": sky,
    }


if __name__ == "__main__":  # pragma: no cover - manual probe
    print(json.dumps(build(sys.argv[1] if len(sys.argv) > 1 else "ZUUU"), ensure_ascii=False)[:4000])
