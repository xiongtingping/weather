"""实况偏移线 -- Complementary two-sub-lane strategy on v10 obs-vs-fc vs market.

User rulings 2026-12-01:
  1. 「子策略 A，小额实盘（每笔 $1），保留 0 桶（一般）作对照记录。」
  2. 「上线 子车道 A（10:00–13:00 单桶四档，P0_mode 基准，S5 信号）＋ 子车道 B
     （14:00–15:00 午后双桶锁定，MKT_mode 基准，总成本 ≤ 0.86），前向记录每一笔
     实况特征、盘口买价与结算盈亏；计为两档互补子车道（共用同一套『逐小时实况对
     预报 v10』引擎，完全独立于 Proper / P1 概率线），每站日合计最多入场 1 笔、
     持有到结算」

Architecture & Independence from P1 Posterior:
  * Never reads the P1 posterior vector (``env.probabilities``).
  * Reads ONLY the committed ``p0_mos_bayes_v10`` physical obs-vs-fc update
    (``forecast_tmax_c``, ``delta_total_c``, ``sky_forcing_c``,
    ``evidence_hour``, ``geometry``, ``hard_excluded_buckets``,
    ``cooling_from_peak_c``, ``hours_since_peak``, ``hard_bound_c``) plus its
    unmasked ``P0`` root envelope (``P0_mode``) and the fresh official CLOB WS
    orderbook (``MKT_mu``, ``MKT_mode``).
  * Signal (in station-native buckets, width from ``finite_geometry`` per
    Charter 53 -- never hardcoded):

        S = (P0_mu + delta_v10_c - MKT_mu) / bucket_width_c

  * Asymmetric five-zone cutoffs (validated walk-forward H1 -> H2 on 19,133
    real CLOB hourly books, ``docs/research/afternoon_obs_vs_fc_strategy_20261201``):
      - ``S < -1.60``           -> zone ``-2`` (重度不如)
      - ``-1.60 <= S < -0.55``  -> zone ``-1`` (中度不如)
      - ``-0.55 <= S <= +0.85`` -> zone `` 0`` (符合预期)
      - ``+0.85 < S <= +1.50``  -> zone ``+1`` (中度多于)
      - ``S > +1.50``           -> zone ``+2`` (重度多于)

Complementary Sub-Lanes (at most 1 entry per station-day across A + B):
  * **Sub-lane A (``A_morning_1b``, local 10:00-13:00)**:
      - Baseline: ``P0_mode`` (clamped ``>= min_live_bucket``).
      - Live zones ``{-2, -1, +1, +2}``: single-bucket FOK BUY YES,
        ``yes_ask in [0.05, 0.75]``, ask depth ``>= $10``.
      - Zone ``0`` (一般): logged once per ``(station_id, event_date, evidence_hour)``
        as a ``shadow_control=1`` control row (no order sent; does NOT block
        later hours in A or afternoon B from entering live).
  * **Sub-lane B (``B_afternoon_2b``, local 14:00-15:00)**:
      - Runs ONLY if the station-day has NOT entered in Sub-lane A.
      - Baseline: ``MKT_mode``, all five zones ``{-2, -1, 0, +1, +2}`` ->
        primary bucket ``k1 = clamp(mkt_mode + zone, min_live, K-1)`` paired
        with adjacent directional bucket ``k2`` as an equal-payout Dutch-book
        dual-bucket FOK BUY YES ``{k1, k2}``.
      - Hard cost gate: ``ask(k1) + ask(k2) <= 0.86`` (guaranteed payout >= 1.16x
        if either bucket settles), each leg depth ``>= $5`` and checked for
        budget/cash before sending either leg (thinner-depth leg sent first).
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import lane_orders
from .basket_kernel.valuation_v1 import market_reference_v1
from .certain_win_recycle import _registry_rows
from .contracts import ContractError, P0_MOS_POSTERIOR_VERSION, ProbabilityEnvelope, content_sha256
from .exit_orders import Transport
from .lane_common import (
    DEFAULT_MIN_ORDER_SHARES,
    DEPTH_HEADROOM_FRACTION,
    MIN_MARKETABLE_NOTIONAL_USDC,
    PAUSE_FLAG_PATH,
    _book,
    _cash_refusal,
    _levels,
    _mode_index,
    _sendable_shares,
    _ws_manifest_root,
    book_features,
    canonical_observation_freshness_refusal,
    is_overnight_frontal_peak_locked,
    madis_soft_bucket_exceeded_refusal,
    morning_solar_tau_refusal,
    observation_transit_or_stale_floor_refusal,
    open_buy_orders_on_station_day,
    own_no_held_buckets,
    rests_on_another_bucket,
    settle_stuck_lane_cycles,
    taker_fee_usdc,
    yes_quote,
)
from .lane_orders import send_lane_buy
from .live_station_scope import admission as live_station_admission
from .materialization import rehydrate_lineage_documents
from .seb_bayes_p1 import (
    censored_bucket_logprobs,
    compute_canonical_mixture_seb_bucket_probabilities,
    compute_subint_seb_bucket_probabilities,
    schema_version_num as seb_schema_version_num,
)
from .settlement_time import hours_to_settlement, settlement_day_state
from .stage_authority import assert_mos_current_root
from .station_registry import station_coordinates
from .strategy_lanes import (
    LANE_OBS_VS_FC_SHIFT,
    LANE_SEB_EDGE_STOP,
    OBS_VS_FC_SHIFT_DEFAULT_SETTINGS,
    lane_settings,
    p0_intraday_variance_precision_ratio,
    resolve_kelly_leg_sizing,
    shrink_prob_logit_market_prior,
)

LANE = LANE_OBS_VS_FC_SHIFT
STRATEGY_ID = "bayes_basket_target_v1"
SCHEMA = "obs_vs_fc_shift_lane_plan_v1"
RULE = "obs_vs_fc_v10_ab_complementary_yes_taker_v1"
RULE_VERSION = "obs_vs_fc_shift_ab_v14"
SUB_LANE_A = "A_morning_1b"
SUB_LANE_B = "B_afternoon_2b"
SUB_LANE_C = "C_postpeak_0_1b"
_SUB_LANE_ALIASES: dict[str, str] = {
    "A": SUB_LANE_A,
    SUB_LANE_A.upper(): SUB_LANE_A,
    "B": SUB_LANE_B,
    SUB_LANE_B.upper(): SUB_LANE_B,
    "C": SUB_LANE_C,
    SUB_LANE_C.upper(): SUB_LANE_C,
}


def _normalize_sub_lanes(sub_lanes: Sequence[str] | None) -> set[str] | None:
    """Resolve caller sub-lane selectors (e.g. ``('A',)``, ``('B',)``, or full names)
    into canonical ``SUB_LANE_*`` constants; fail closed on unknown labels."""
    if sub_lanes is None:
        return None
    resolved: set[str] = set()
    for raw in sub_lanes:
        token = str(raw or "").strip()
        if not token:
            continue
        mapped = _SUB_LANE_ALIASES.get(token.upper())
        if mapped is None:
            raise ValueError(f"obs_vs_fc_shift_sub_lane_unknown:{raw!r}")
        resolved.add(mapped)
    return resolved
_CALIBRATED_SEB_PROB_KINDS = frozenset({
    "seb_subint_student_t",
    "seb_canonical_mixture_v11",
    "seb_canonical_mixture_v12",
    "seb_canonical_pseb_vec",
})
EXECUTION_CANDIDATE = "TAKER_FOK"
MAKER_EXECUTION_CANDIDATE = "MAKER"
GTD_MIN_HORIZON_SECONDS = 300
EVALUATION_TABLE = "obs_vs_fc_shift_lane_evaluation"
INTENT_PREFIX = "obsshift"
TITLE = "实况偏移线"

ZONE_LABELS: dict[int, str] = {
    -2: "重度偏冷",
    -1: "中度偏冷",
    0: "符合预报",
    1: "中度偏暖",
    2: "重度偏暖",
}

Admission = Callable[[str, sqlite3.Connection], Mapping[str, Any]]

EVALUATION_DDL = (
    f"CREATE TABLE IF NOT EXISTS {EVALUATION_TABLE} ("
    " evaluation_id TEXT PRIMARY KEY,"
    " lane TEXT NOT NULL,"
    " sub_lane TEXT NOT NULL,"
    " pair_group_id TEXT,"
    " pair_leg_index INTEGER,"
    " pair_other_bucket TEXT,"
    " pair_cost_sum REAL,"
    " baseline_kind TEXT,"
    " station_id TEXT NOT NULL,"
    " event_date TEXT NOT NULL,"
    " bucket TEXT NOT NULL,"
    " side TEXT NOT NULL,"
    " evaluated_at_utc TEXT NOT NULL,"
    " local_time TEXT,"
    " local_hour INTEGER,"
    " evidence_hour INTEGER,"
    " rule_version TEXT NOT NULL,"
    " posterior_version TEXT,"
    " settlement_timezone TEXT,"
    " hours_to_settlement REAL,"
    " evidence_mode TEXT,"
    " satellite_source_mode TEXT,"
    " p0_root_checkpoint_id TEXT,"
    " model_envelope_id TEXT,"
    " model_decision_at_utc TEXT,"
    " bucket_width_c REAL,"
    " p0_mode_bucket TEXT,"
    " mkt_mode_bucket TEXT,"
    " min_live_bucket TEXT,"
    " mkt_target_bucket TEXT,"
    " mkt_target_yes_ask REAL,"
    " p0_mu_c REAL,"
    " delta_v10_c REAL,"
    " implied_tmax_c REAL,"
    " sky_forcing_c REAL,"
    " cooling_from_peak_c REAL,"
    " hours_since_peak REAL,"
    " hard_bound_c REAL,"
    " mkt_mu_c REAL,"
    " obs_vs_p0_b REAL,"
    " signal_s REAL,"
    " zone INTEGER,"
    " zone_label TEXT,"
    " shadow_control INTEGER NOT NULL DEFAULT 0,"
    " features_json TEXT,"
    " snapshot_id TEXT,"
    " book_source TEXT,"
    " book_observed_at TEXT,"
    " book_age_seconds REAL,"
    " yes_bid REAL,"
    " yes_ask REAL,"
    " ask_depth_shares REAL,"
    " ask_depth_usdc REAL,"
    " price REAL,"
    " shares REAL,"
    " cost_usdc REAL,"
    " fee_usdc_est REAL,"
    " refusal TEXT,"
    " order_intent_id TEXT,"
    " sent INTEGER NOT NULL DEFAULT 0,"
    " filled_shares REAL NOT NULL DEFAULT 0,"
    " send_json TEXT"
    ")"
)
EVALUATION_INDEX_DDL = (
    f"CREATE INDEX IF NOT EXISTS {EVALUATION_TABLE}_scope_idx"
    f" ON {EVALUATION_TABLE}(lane, station_id, event_date, sub_lane, evidence_hour, zone)"
)
EVALUATION_DAY_INDEX_DDL = (
    f"CREATE INDEX IF NOT EXISTS {EVALUATION_TABLE}_day_idx"
    f" ON {EVALUATION_TABLE}(event_date, evaluated_at_utc)"
)
EVALUATION_SENT_INDEX_DDL = (
    f"CREATE INDEX IF NOT EXISTS {EVALUATION_TABLE}_sent_idx"
    f" ON {EVALUATION_TABLE}(lane, event_date, order_intent_id)"
    f" WHERE sent = 1"
)
EVALUATION_INTENT_INDEX_DDL = (
    f"CREATE INDEX IF NOT EXISTS {EVALUATION_TABLE}_intent_idx"
    f" ON {EVALUATION_TABLE}(order_intent_id)"
    f" WHERE order_intent_id IS NOT NULL"
)


def ensure_lane_schema(conn: sqlite3.Connection) -> None:
    conn.execute(EVALUATION_DDL)
    conn.execute(EVALUATION_INDEX_DDL)
    conn.execute(EVALUATION_DAY_INDEX_DDL)
    existing = {
        str(r[1]) for r in conn.execute(f"PRAGMA table_info({EVALUATION_TABLE})").fetchall()
    }
    if "order_intent_id" in existing:
        conn.execute(EVALUATION_SENT_INDEX_DDL)
        conn.execute(EVALUATION_INTENT_INDEX_DDL)


def _utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _finite_float(value: Any) -> float | None:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def solar_noon_altitude_deg(latitude_deg: float, event_date: str) -> float:
    """Astronomical solar noon elevation angle (degrees) for ``(latitude_deg, event_date)``."""
    doy = date.fromisoformat(str(event_date)[:10]).timetuple().tm_yday
    decl_deg = 23.44 * math.sin(math.radians(360.0 / 365.0 * (doy - 81)))
    return 90.0 - abs(float(latitude_deg) - decl_deg)


def _station_solar_noon_altitude_deg(station_id: str, event_date: str) -> float | None:
    """Resolve canonical station solar noon altitude (degrees); fail-closed on missing metadata."""
    try:
        coords = station_coordinates(station_id)
        return round(solar_noon_altitude_deg(float(coords["latitude"]), event_date), 3)
    except (ContractError, ValueError, TypeError, KeyError):
        return None


# ---------------------------------------------------------------------------
# Pure signal, zone classification, dual-bucket pairing, and sizing.


def classify_shift_zone(
    signal_s: float,
    *,
    heavy_neg: float = -1.60,
    mod_neg: float = -0.55,
    mod_pos: float = 0.85,
    heavy_pos: float = 1.50,
) -> tuple[int, str]:
    """Map ``signal_s`` (in station-native buckets) to ``{-2, -1, 0, +1, +2}``."""
    val = float(signal_s)
    if val < float(heavy_neg):
        return -2, ZONE_LABELS[-2]
    if val < float(mod_neg):
        return -1, ZONE_LABELS[-1]
    if val <= float(mod_pos):
        return 0, ZONE_LABELS[0]
    if val <= float(heavy_pos):
        return 1, ZONE_LABELS[1]
    return 2, ZONE_LABELS[2]


def afternoon_pair_indices(
    *,
    mkt_mode_idx: int,
    zone: int,
    signal_s: float,
    min_live_idx: int,
    num_buckets: int,
    heavy_neg: float = -1.60,
    mod_neg: float = -0.55,
    mod_pos: float = 0.85,
    heavy_pos: float = 1.50,
) -> tuple[int, int | None]:
    """Select Sub-lane B equal-payout dual-bucket indices ``(k1, k2)`` on ``MKT_mode``.

    Matches ``backtest_5zone_strategy._second_bucket`` verbatim, clamped to
    ``[min_live_idx, num_buckets - 1]``.  Returns ``(k1, None)`` only when the
    ladder has a single live bucket remaining.
    """
    k_max = int(num_buckets) - 1
    raw_k1 = int(mkt_mode_idx) + int(zone)
    if zone == -2:
        raw_k2 = raw_k1 + 1
    elif zone == 2:
        raw_k2 = raw_k1 - 1
    elif zone == -1:
        mid_neg = 0.5 * (float(heavy_neg) + float(mod_neg))
        raw_k2 = (raw_k1 - 1) if float(signal_s) < mid_neg else (raw_k1 + 1)
    elif zone == 1:
        mid_pos = 0.5 * (float(heavy_pos) + float(mod_pos))
        raw_k2 = (raw_k1 + 1) if float(signal_s) > mid_pos else (raw_k1 - 1)
    else:
        raw_k2 = (raw_k1 + 1) if float(signal_s) >= 0.0 else (raw_k1 - 1)

    k1 = max(int(min_live_idx), min(k_max, raw_k1))
    k2 = max(int(min_live_idx), min(k_max, raw_k2))
    if k2 == k1:
        if k1 + 1 <= k_max:
            k2 = k1 + 1
        elif k1 - 1 >= int(min_live_idx):
            k2 = k1 - 1
        else:
            return k1, None
    return k1, k2


def _geometry_width_and_centers(
    geometry: Mapping[str, Any],
) -> tuple[list[str], list[float], float] | None:
    ordered = geometry.get("ordered_buckets")
    slo = geometry.get("slo")
    shi = geometry.get("shi")
    if (
        not isinstance(ordered, Sequence)
        or not isinstance(slo, Sequence)
        or not isinstance(shi, Sequence)
        or not ordered
        or len(ordered) != len(slo)
        or len(ordered) != len(shi)
    ):
        return None
    names = [str(b) for b in ordered]
    centers: list[float] = []
    widths: list[float] = []
    for lo_raw, hi_raw in zip(slo, shi):
        lo = _finite_float(lo_raw)
        hi = _finite_float(hi_raw)
        if lo is None or hi is None or hi <= lo:
            return None
        centers.append(0.5 * (lo + hi))
        widths.append(hi - lo)
    width = _finite_float(geometry.get("open_tail_width_c"))
    if width is None or width <= 0.0:
        widths.sort()
        width = widths[len(widths) // 2]
    if width <= 0.0 or not math.isfinite(width):
        return None
    return names, centers, float(width)


def _open_ends(
    geometry: Mapping[str, Any],
    ordered: Sequence[str],
) -> tuple[bool, bool]:
    """Return ``(lower_open, upper_open)`` for the ladder's bottom/top buckets.

    Prefer explicit ``bucket_intervals_c`` (``lo is None`` / ``hi is None``);
    fall back to bucket label markers when unit tests pass compact geometry.
    """
    if not ordered:
        return False, False
    intervals = geometry.get("bucket_intervals_c")
    lo_b, hi_b = str(ordered[0]), str(ordered[-1])
    if isinstance(intervals, Mapping) and lo_b in intervals and hi_b in intervals:
        lo_pair = intervals[lo_b]
        hi_pair = intervals[hi_b]
        lower_open = isinstance(lo_pair, Sequence) and len(lo_pair) >= 2 and lo_pair[0] is None
        upper_open = isinstance(hi_pair, Sequence) and len(hi_pair) >= 2 and hi_pair[1] is None
        return bool(lower_open), bool(upper_open)
    lo_s, hi_s = lo_b.lower(), hi_b.lower()
    lower_open = any(tok in lo_s for tok in ("or below", "or lower", "<=", "≤"))
    upper_open = any(tok in hi_s for tok in ("or higher", "or above", ">=", "≥"))
    return lower_open, upper_open


def _is_clamped_out(
    raw_idx: int,
    *,
    zone: int,
    min_live_idx: int,
    k_max: int,
    lower_open: bool,
    upper_open: bool,
) -> bool:
    """True when ``raw_idx`` falls onto a hard-excluded dead bucket or outside
    a closed ladder end.  Falling past an open-ended tail (``or higher`` /
    ``or below`` when still live) is absorbed by that open bucket, not clamped."""
    if zone < 0 and raw_idx < min_live_idx:
        if min_live_idx == 0 and lower_open:
            return False
        return True
    if zone > 0 and raw_idx > k_max:
        if upper_open:
            return False
        return True
    return False


def _temperature_bucket_index(
    temp_c: float,
    geometry: Mapping[str, Any],
    centers_c: Sequence[float],
) -> int:
    """Map continuous ``temp_c`` (°C) onto its physical ladder bucket index using ``geometry['shi']``."""
    k_max = len(centers_c) - 1
    if k_max <= 0:
        return 0
    shi = geometry.get("shi")
    if isinstance(shi, Sequence) and len(shi) == len(centers_c):
        for idx in range(k_max):
            hi = _finite_float(shi[idx])
            if hi is not None and float(temp_c) < hi:
                return idx
        return k_max
    return min(range(len(centers_c)), key=lambda idx: abs(float(temp_c) - float(centers_c[idx])))


def resolve_sigma_adaptive_thresholds_a(
    *,
    sigma_fut_c: float | None,
    bucket_width_c: float,
    fallback_thresholds_a: Mapping[str, float],
    threshold_mode_a: str = "static",
    sigma_buffer_mod_a: float = 0.15,
    sigma_buffer_heavy_neg_a: float = 0.55,
    sigma_tilde_clip_a: Sequence[float] = (0.55, 1.60),
) -> tuple[dict[str, float], float | None, str]:
    """Resolve Sub-lane A 4-zone thresholds from physical bucket boundaries + ``sigma_fut_c``.

    In ``sigma_fut_v1`` mode (v12 Sigma-2p), geometric bucket boundaries ``±0.50 / ±1.50``
    are buffered by dimensionless remaining uncertainty ``sigma_tilde = clip(sigma_fut_c / width, lo, hi)``:
      - ``mod_neg   = -0.50 - gamma_1 * sigma_tilde``
      - ``mod_pos   = +0.50 + gamma_1 * sigma_tilde``
      - ``heavy_pos = max(mod_pos + 0.30, +1.50 + gamma_1 * sigma_tilde)``
      - ``heavy_neg = min(mod_neg - 0.30, -1.50 - gamma_n2 * sigma_tilde)``
    Falls back cleanly to static ``fallback_thresholds_a`` when mode is ``static`` or ``sigma_fut_c`` is absent.
    """
    static_th = {
        "heavy_neg": float(fallback_thresholds_a.get("heavy_neg", -2.05)),
        "mod_neg": float(fallback_thresholds_a.get("mod_neg", -0.60)),
        "mod_pos": float(fallback_thresholds_a.get("mod_pos", 0.85)),
        "heavy_pos": float(fallback_thresholds_a.get("heavy_pos", 1.85)),
    }
    mode = str(threshold_mode_a or "static").strip().lower()
    sf = _finite_float(sigma_fut_c)
    bw = _finite_float(bucket_width_c)
    if mode != "sigma_fut_v1":
        raw_st = round(sf / bw, 4) if (sf is not None and sf > 0.0 and bw is not None and bw > 0.0) else None
        return static_th, raw_st, "static"
    if sf is None or sf <= 0.0 or bw is None or bw <= 0.0:
        return static_th, None, "static_fallback_no_sigma"
    clip_lo = float(sigma_tilde_clip_a[0]) if len(sigma_tilde_clip_a) >= 2 else 0.55
    clip_hi = float(sigma_tilde_clip_a[1]) if len(sigma_tilde_clip_a) >= 2 else 1.60
    if clip_hi < clip_lo:
        clip_lo, clip_hi = clip_hi, clip_lo
    stilde = max(clip_lo, min(clip_hi, sf / bw))
    g1 = max(0.0, float(sigma_buffer_mod_a))
    gn2 = max(0.0, float(sigma_buffer_heavy_neg_a))
    mod_neg = -0.50 - g1 * stilde
    heavy_neg = min(mod_neg - 0.30, -1.50 - gn2 * stilde)
    mod_pos = 0.50 + g1 * stilde
    heavy_pos = max(mod_pos + 0.30, 1.50 + g1 * stilde)
    return (
        {
            "heavy_neg": round(heavy_neg, 4),
            "mod_neg": round(mod_neg, 4),
            "mod_pos": round(mod_pos, 4),
            "heavy_pos": round(heavy_pos, 4),
        },
        round(stilde, 4),
        "sigma_fut_v1",
    )


def obs_vs_fc_shift_reading(
    *,
    p0_probabilities: Mapping[str, float],
    geometry: Mapping[str, Any],
    p0_mu_c: float,
    delta_v10_c: float,
    sky_forcing_c: float,
    book_buckets: Sequence[Mapping[str, Any]],
    hard_excluded_buckets: Sequence[str] = (),
    thresholds: Mapping[str, float] | None = None,
    thresholds_a: Mapping[str, float] | None = None,
    baseline_a: str = "p0_mode",
    sigma_fut_c: float | None = None,
    threshold_mode_a: str = "static",
    sigma_buffer_mod_a: float = 0.15,
    sigma_buffer_heavy_neg_a: float = 0.55,
    sigma_tilde_clip_a: Sequence[float] = (0.55, 1.60),
) -> dict[str, Any]:
    """Pure physical reading for both Sub-lane A (1B) and Sub-lane B/C (MKT_mode)."""
    parsed_geom = _geometry_width_and_centers(geometry)
    if parsed_geom is None:
        return {"state": "geometry_invalid", "reason": "geometry_invalid"}
    ordered, centers_c, bucket_width_c = parsed_geom

    market = market_reference_v1(book_buckets)
    if market.get("state") != "complete":
        return {"state": "market_incomplete", "reason": str(market.get("reason") or "market_incomplete")}
    q_by = {str(k): float(v) for k, v in market["vector"].items()}
    if set(ordered) != set(q_by) or set(ordered) != {str(k) for k in p0_probabilities}:
        return {"state": "ladder_mismatch", "reason": "ladder_mismatch"}

    p0_vec = [float(p0_probabilities[b]) for b in ordered]
    p0_sum = sum(p0_vec)
    if not (p0_sum > 0.0 and math.isfinite(p0_sum)):
        return {"state": "ladder_mismatch", "reason": "p0_vector_empty"}
    p0_vec = [v / p0_sum for v in p0_vec]

    q_vec = [float(q_by[b]) for b in ordered]
    q_sum = sum(q_vec)
    if not (q_sum > 0.0 and math.isfinite(q_sum)):
        return {"state": "market_incomplete", "reason": "market_vector_empty"}
    q_vec = [v / q_sum for v in q_vec]

    excluded = {str(b) for b in hard_excluded_buckets}
    live_indices = [i for i, b in enumerate(ordered) if b not in excluded]
    if not live_indices:
        return {"state": "all_buckets_excluded", "reason": "all_buckets_excluded"}
    min_live_idx = live_indices[0]

    p0_mode_idx = _mode_index(p0_vec)
    p0_mu_idx = _temperature_bucket_index(float(p0_mu_c), geometry, centers_c)
    use_mu_bucket = str(baseline_a or "").strip().lower() == "p0_mu_bucket"
    p0_base_idx = p0_mu_idx if use_mu_bucket else p0_mode_idx
    mkt_mode_idx = _mode_index(q_vec)
    p0_mode_center_c = float(centers_c[p0_mode_idx])
    p0_mu_bucket_center_c = float(centers_c[p0_mu_idx])
    p0_base_center_c = float(centers_c[p0_base_idx])
    p0_dist_mu_c = sum(p * float(c) for p, c in zip(p0_vec, centers_c))
    p0_var_c2 = sum(p * ((float(c) - p0_dist_mu_c) ** 2) for p, c in zip(p0_vec, centers_c))
    sf_clean = _finite_float(sigma_fut_c)
    p0_prec_ratio = p0_intraday_variance_precision_ratio(p0_var_c2, sf_clean)
    p0_prec_ratio_i1b = p0_intraday_variance_precision_ratio(
        p0_var_c2,
        sf_clean,
        bucket_width_c=bucket_width_c,
        cap_at_bucket_width=True,
    )
    mkt_mode_center_c = float(centers_c[mkt_mode_idx])
    mkt_mu_c = sum(q * c for q, c in zip(q_vec, centers_c))
    implied_tmax_c = float(p0_mu_c) + float(delta_v10_c)
    obs_vs_p0_b = float(delta_v10_c) / bucket_width_c

    # Dual aligned reference frames (v11 Isomorphic B):
    # - Sub-lane A (10-12h): static P0 base bucket center (bucket(P0_mu) in v11) -> S_A = (T_imp - center(k0)) / width
    # - Sub-lanes B & C (13-17h): dynamic MKT_mode center baseline -> S_BC = (T_imp - center(MKT_mode)) / width
    signal_s_a = (implied_tmax_c - p0_base_center_c) / bucket_width_c
    signal_s_bc = (implied_tmax_c - mkt_mode_center_c) / bucket_width_c
    signal_s_mkt_mu = (implied_tmax_c - mkt_mu_c) / bucket_width_c

    th_bc = thresholds or {}
    hneg_bc = float(th_bc.get("heavy_neg", -1.60))
    mneg_bc = float(th_bc.get("mod_neg", -0.55))
    mpos_bc = float(th_bc.get("mod_pos", 0.85))
    hpos_bc = float(th_bc.get("heavy_pos", 1.50))

    th_a_fallback = thresholds_a if thresholds_a is not None else th_bc
    resolved_th_a, sigma_tilde, threshold_mode_a_eff = resolve_sigma_adaptive_thresholds_a(
        sigma_fut_c=sigma_fut_c,
        bucket_width_c=bucket_width_c,
        fallback_thresholds_a={
            "heavy_neg": float(th_a_fallback.get("heavy_neg", hneg_bc)),
            "mod_neg": float(th_a_fallback.get("mod_neg", mneg_bc)),
            "mod_pos": float(th_a_fallback.get("mod_pos", mpos_bc)),
            "heavy_pos": float(th_a_fallback.get("heavy_pos", hpos_bc)),
        },
        threshold_mode_a=threshold_mode_a,
        sigma_buffer_mod_a=sigma_buffer_mod_a,
        sigma_buffer_heavy_neg_a=sigma_buffer_heavy_neg_a,
        sigma_tilde_clip_a=sigma_tilde_clip_a,
    )
    hneg_a = float(resolved_th_a["heavy_neg"])
    mneg_a = float(resolved_th_a["mod_neg"])
    mpos_a = float(resolved_th_a["mod_pos"])
    hpos_a = float(resolved_th_a["heavy_pos"])

    zone_a, zone_label_a = classify_shift_zone(
        signal_s_a, heavy_neg=hneg_a, mod_neg=mneg_a, mod_pos=mpos_a, heavy_pos=hpos_a
    )
    zone_bc, zone_label_bc = classify_shift_zone(
        signal_s_bc, heavy_neg=hneg_bc, mod_neg=mneg_bc, mod_pos=mpos_bc, heavy_pos=hpos_bc
    )

    k_max = len(ordered) - 1
    lower_open, upper_open = _open_ends(geometry, ordered)
    raw_target_idx = p0_base_idx + zone_a
    target_clamped = _is_clamped_out(
        raw_target_idx,
        zone=zone_a,
        min_live_idx=min_live_idx,
        k_max=k_max,
        lower_open=lower_open,
        upper_open=upper_open,
    )
    target_idx = max(min_live_idx, min(k_max, raw_target_idx))
    target_past_mkt_mode = (zone_a < 0 and target_idx > mkt_mode_idx) or (zone_a > 0 and target_idx < mkt_mode_idx)

    mkt_target_idx = max(min_live_idx, min(k_max, mkt_mode_idx + zone_bc))
    raw_b_k1 = mkt_mode_idx + zone_bc
    afternoon_primary_clamped = _is_clamped_out(
        raw_b_k1,
        zone=zone_bc,
        min_live_idx=min_live_idx,
        k_max=k_max,
        lower_open=lower_open,
        upper_open=upper_open,
    )
    b_k1, b_k2 = afternoon_pair_indices(
        mkt_mode_idx=mkt_mode_idx,
        zone=zone_bc,
        signal_s=signal_s_bc,
        min_live_idx=min_live_idx,
        num_buckets=len(ordered),
        heavy_neg=hneg_bc,
        mod_neg=mneg_bc,
        mod_pos=mpos_bc,
        heavy_pos=hpos_bc,
    )

    return {
        "state": "complete",
        "ordered": ordered,
        "bucket_width_c": round(bucket_width_c, 6),
        "baseline_a": "p0_mu_bucket" if use_mu_bucket else "p0_mode",
        "threshold_mode_a": threshold_mode_a_eff,
        "sigma_fut_c": round(float(sigma_fut_c), 4) if _finite_float(sigma_fut_c) is not None else None,
        "sigma_tilde": sigma_tilde,
        "p0_var_c2": round(p0_var_c2, 6),
        "p0_variance_precision_ratio": p0_prec_ratio,
        "p0_variance_precision_ratio_i1b": p0_prec_ratio_i1b,
        "thresholds_a_effective": resolved_th_a,
        "p0_mode_idx": p0_mode_idx,
        "p0_mode_bucket": ordered[p0_mode_idx],
        "p0_mode_center_c": round(p0_mode_center_c, 4),
        "p0_mu_bucket_idx": p0_mu_idx,
        "p0_mu_bucket": ordered[p0_mu_idx],
        "p0_mu_bucket_center_c": round(p0_mu_bucket_center_c, 4),
        "p0_base_idx": p0_base_idx,
        "p0_base_bucket": ordered[p0_base_idx],
        "p0_base_center_c": round(p0_base_center_c, 4),
        "mkt_mode_idx": mkt_mode_idx,
        "mkt_mode_bucket": ordered[mkt_mode_idx],
        "mkt_mode_center_c": round(mkt_mode_center_c, 4),
        "min_live_idx": min_live_idx,
        "min_live_bucket": ordered[min_live_idx],
        "p0_mu_c": round(float(p0_mu_c), 4),
        "delta_v10_c": round(float(delta_v10_c), 4),
        "implied_tmax_c": round(implied_tmax_c, 4),
        "sky_forcing_c": round(float(sky_forcing_c), 4),
        "mkt_mu_c": round(mkt_mu_c, 4),
        "obs_vs_p0_b": round(obs_vs_p0_b, 4),
        "signal_s_a": round(signal_s_a, 4),
        "zone_a": zone_a,
        "zone_label_a": zone_label_a,
        "signal_s_bc": round(signal_s_bc, 4),
        "zone_bc": zone_bc,
        "zone_label_bc": zone_label_bc,
        "signal_s_mkt_mu": round(signal_s_mkt_mu, 4),
        "signal_s": round(signal_s_a, 4),
        "zone": zone_a,
        "zone_label": zone_label_a,
        "target_idx": target_idx,
        "target_bucket": ordered[target_idx],
        "target_clamped": target_clamped,
        "target_past_mkt_mode": target_past_mkt_mode,
        "mkt_target_idx": mkt_target_idx,
        "mkt_target_bucket": ordered[mkt_target_idx],
        "afternoon_k1_idx": b_k1,
        "afternoon_k1_bucket": ordered[b_k1],
        "afternoon_k2_idx": b_k2,
        "afternoon_k2_bucket": ordered[b_k2] if b_k2 is not None else None,
        "afternoon_primary_clamped": afternoon_primary_clamped,
    }


def ask_top_depth(book_row: Mapping[str, Any] | None) -> tuple[float | None, float | None]:
    """Return ``(ask_depth_shares, ask_depth_usdc)`` at best ask (or None)."""
    row = book_row or {}
    if row.get("ask_available", True) is False:
        return None, None
    asks = sorted(_levels(row.get("ask_levels")))
    if asks and asks[0][0] > 0.0 and asks[0][1] > 0.0:
        px, sz = float(asks[0][0]), float(asks[0][1])
        return round(sz, 4), round(px * sz, 4)
    feat = book_features(row)
    ba = feat.get("best_ask")
    sz = feat.get("ask_depth_shares")
    if ba is not None and sz is not None and float(ba) > 0.0 and float(sz) > 0.0:
        return round(float(sz), 4), round(float(ba) * float(sz), 4)
    return None, None


def _walked_ask_depth(
    book_row: Mapping[str, Any] | None, *, best_ask: float, limit_price: float
) -> tuple[float | None, float | None]:
    top_shares, top_usdc = ask_top_depth(book_row)
    if limit_price > best_ask + 1e-9:
        levels = [
            (float(lv[0]), float(lv[1]))
            for lv in sorted(_levels((book_row or {}).get("ask_levels")))
            if float(lv[0]) <= limit_price + 1e-9 and float(lv[1]) > 0.0
        ]
        if levels:
            return round(sum(sz for _, sz in levels), 4), round(sum(px * sz for px, sz in levels), 4)
    if top_usdc is None and top_shares is not None:
        top_usdc = round(float(top_shares) * limit_price, 4)
    return top_shares, top_usdc


_MIN_ASK_DEPTH_SHARES_FOR_VENUE_FLOOR = 5.5
_ZOMBIE_UNLOCK_P1_MAX = 0.005
_ZOMBIE_UNLOCK_MIN_BID = 0.02


def _usable_ask_depth_shares(d_shares: float | None, min_shares: float) -> float:
    """Apply top-of-book headroom cushion while unblocking 5.5~6.24 share asks for 5.0-share floors."""
    if d_shares is None:
        return float("inf")
    d = float(d_shares)
    base = max(min(d * DEPTH_HEADROOM_FRACTION, d - 1.0), 0.0)
    floor_req = max(float(min_shares) + 0.5, _MIN_ASK_DEPTH_SHARES_FOR_VENUE_FLOOR)
    if d >= floor_req - 1e-9:
        return max(base, float(min_shares))
    return base


def _is_bucket_economically_dead(
    bucket: str,
    *,
    rows_by_bucket: Mapping[str, Mapping[str, Any]],
    p1_probs: Mapping[str, Any] | None,
    stop_min_bid: float = _ZOMBIE_UNLOCK_MIN_BID,
    max_p1: float = _ZOMBIE_UNLOCK_P1_MAX,
) -> bool:
    """Whether an un-excluded upper-tail bucket is economically dead (bid < 0.02 and P1 < 0.5%)."""
    if not isinstance(p1_probs, Mapping) or bucket not in p1_probs:
        return False
    p1_v = _finite_float(p1_probs.get(bucket))
    if p1_v is None or p1_v >= float(max_p1) - 1e-12:
        return False
    q = yes_quote(rows_by_bucket.get(bucket))
    bb = _finite_float(q.get("bid"))
    return bb is None or bb < float(stop_min_bid) - 1e-9


def small_stake_taker_take(
    book_row: Mapping[str, Any] | None,
    stake_usdc: float,
    *,
    tick_size: Any,
    min_shares: float = DEFAULT_MIN_ORDER_SHARES,
    walk_ticks: int = 0,
    min_ask_depth_usdc: float = 2.0,
    max_leg_notional_usdc: float = 3.8,
    max_price_cap: float | None = None,
    walk_only_when_needed: bool = True,
) -> dict[str, Any]:
    """Size a single-bucket FOK YES take honoring ``stake_usdc``, venue floors, and hard notional cap.

    When ``walk_only_when_needed=True`` (default), stays at ``best_ask`` whenever top-of-book
    already satisfies ``min_ask_depth_usdc``, venue share floor, and cent-legal share grid, and
    walks up to ``walk_ticks`` (capped by ``max_price_cap``) only when needed.
    """
    out: dict[str, Any] = {
        "limit_price": None,
        "shares": None,
        "cost_usdc": None,
        "best_ask": None,
        "best_bid": None,
        "ask_depth_shares": None,
        "ask_depth_usdc": None,
        "refusal": None,
    }
    feat = book_features(book_row)
    best = feat.get("best_ask")
    out["best_ask"] = best
    out["best_bid"] = feat.get("best_bid")
    if best is None or not (0.0 < float(best) < 1.0):
        out["refusal"] = "no_ask"
        return out
    best_f = float(best)
    hard_cap = float(max_leg_notional_usdc)
    target_notional = min(float(stake_usdc), hard_cap)
    tick = _finite_float(tick_size)

    def _try_price(cand_price: float) -> tuple[float | None, float | None, float | None, str | None]:
        d_shares, d_usdc = _walked_ask_depth(book_row, best_ask=best_f, limit_price=cand_price)
        if d_usdc is None or float(d_usdc) < float(min_ask_depth_usdc) - 1e-9:
            return (
                None,
                d_shares,
                d_usdc,
                f"thin_ask_depth:{0.0 if d_usdc is None else float(d_usdc):.2f}<{float(min_ask_depth_usdc):.2f}",
            )
        min_notional_sh = float(math.ceil(MIN_MARKETABLE_NOTIONAL_USDC / cand_price - 1e-12))
        min_venue_sh = max(float(min_shares), min_notional_sh)
        if round(min_venue_sh * cand_price, 6) > hard_cap + 1e-9:
            return (
                None,
                d_shares,
                d_usdc,
                f"above_leg_notional_cap:{min_venue_sh * cand_price:.2f}>{hard_cap:.2f}",
            )
        desired_sh = min(max(min_venue_sh, target_notional / cand_price), hard_cap / cand_price)
        afford_sh = desired_sh
        if d_shares is not None:
            usable = _usable_ask_depth_shares(d_shares, min_shares)
            afford_sh = min(desired_sh, usable)
        sh = _sendable_shares(cand_price, afford_sh)
        if sh is None or sh < float(min_shares):
            return (
                None,
                d_shares,
                d_usdc,
                f"thin_ask:{0.0 if d_shares is None else float(d_shares):.2f}",
            )
        c_usdc = round(cand_price * float(sh), 6)
        if c_usdc < MIN_MARKETABLE_NOTIONAL_USDC - 1e-9:
            return None, d_shares, d_usdc, f"below_min_notional:{c_usdc:.2f}<{MIN_MARKETABLE_NOTIONAL_USDC:.2f}"
        if c_usdc > hard_cap + 1e-9:
            return None, d_shares, d_usdc, f"above_leg_notional_cap:{c_usdc:.2f}>{hard_cap:.2f}"
        return float(sh), d_shares, d_usdc, None

    def _walked_candidate(step: int) -> float:
        if tick is None or tick <= 0.0:
            return best_f
        if tick < 0.01:
            base_cent = math.floor(best_f * 100.0 + 1e-9) / 100.0
            walked = round(base_cent + step * 0.01, 6)
        else:
            walked = round(best_f + step * tick, 6)
        if max_price_cap is not None:
            cap_f = round(float(max_price_cap), 6)
            if walked > cap_f + 1e-9:
                if tick < 0.01:
                    cap_cent = math.floor(cap_f * 100.0 + 1e-9) / 100.0
                    if cap_cent >= best_f - 1e-9:
                        walked = cap_cent
                    else:
                        cap_tick = round(math.floor((cap_f + 1e-9) / tick) * tick, 6)
                        walked = cap_tick if cap_tick >= best_f - 1e-9 else best_f
                else:
                    cap_tick = round(math.floor((cap_f + 1e-9) / tick) * tick, 6)
                    walked = cap_tick if cap_tick >= best_f - 1e-9 else best_f
        return walked

    if not walk_only_when_needed and int(walk_ticks) > 0 and tick is not None and tick > 0.0:
        cand = _walked_candidate(int(walk_ticks))
        price = cand if (cand >= best_f - 1e-9 and cand < 1.0) else best_f
        shares, depth_shares, depth_usdc, refusal = _try_price(price)
    else:
        price = best_f
        shares, depth_shares, depth_usdc, refusal = _try_price(best_f)
        if refusal is not None and int(walk_ticks) > 0 and tick is not None and tick > 0.0:
            for step in range(1, int(walk_ticks) + 1):
                walked = _walked_candidate(step)
                if walked <= price + 1e-9 or walked >= 1.0:
                    continue
                w_sh, w_d_sh, w_d_usd, w_ref = _try_price(walked)
                price, shares, depth_shares, depth_usdc, refusal = walked, w_sh, w_d_sh, w_d_usd, w_ref
                if refusal is None:
                    break

    out["ask_depth_shares"] = depth_shares
    out["ask_depth_usdc"] = depth_usdc
    if refusal is not None or shares is None:
        out["refusal"] = refusal or "thin_ask:0.00"
        return out

    out["limit_price"] = price
    out["shares"] = float(shares)
    out["cost_usdc"] = round(price * float(shares), 6)
    return out


def postpeak_maker_quote(
    book_row: Mapping[str, Any] | None,
    stake_usdc: float,
    *,
    tick_size: Any,
    min_shares: float = DEFAULT_MIN_ORDER_SHARES,
    min_maker_bid: float = 0.45,
    max_maker_bid: float = 0.72,
    min_maker_spread: float = 0.03,
    max_leg_notional_usdc: float = 4.0,
) -> dict[str, Any]:
    """Size a passive post-only GTD YES Maker quote for Sub-lane C post-peak Zone 0."""
    out: dict[str, Any] = {
        "limit_price": None,
        "shares": None,
        "cost_usdc": None,
        "best_ask": None,
        "best_bid": None,
        "refusal": None,
    }
    feat = book_features(book_row)
    best_bid = feat.get("best_bid")
    best_ask = feat.get("best_ask")
    out["best_bid"] = best_bid
    out["best_ask"] = best_ask
    if best_bid is None or not (0.0 < float(best_bid) < 1.0):
        out["refusal"] = "maker_no_bid"
        return out
    if best_ask is None or not (0.0 < float(best_ask) < 1.0):
        out["refusal"] = "maker_no_ask"
        return out
    bid_f = float(best_bid)
    ask_f = float(best_ask)
    tick = _finite_float(tick_size)
    if tick is None or tick <= 0.0:
        tick = 0.01
    if ask_f - bid_f < float(min_maker_spread) - 1e-9:
        out["refusal"] = f"maker_spread_narrow:{ask_f - bid_f:.3f}<{float(min_maker_spread):.3f}"
        return out
    if bid_f > float(max_maker_bid) + 2.0 * tick + 1e-9:
        out["refusal"] = f"maker_bid_already_above_cap:{bid_f:.3f}>{float(max_maker_bid) + 2.0 * tick:.3f}"
        return out
    raw_p = min(bid_f + tick, float(max_maker_bid), round(ask_f - tick, 6))

    price = round(math.floor((raw_p + 1e-9) / tick) * tick, 6)
    if price < float(min_maker_bid) - 1e-9:
        out["refusal"] = f"maker_bid_below_floor:{price:.3f}<{float(min_maker_bid):.3f}"
        return out
    if price > float(max_maker_bid) + 1e-9:
        out["refusal"] = f"maker_bid_above_cap:{price:.3f}>{float(max_maker_bid):.3f}"
        return out
    if best_ask is not None and 0.0 < float(best_ask) < 1.0 and price >= float(best_ask) - 1e-9:
        out["refusal"] = "maker_would_cross_ask"
        return out

    hard_cap = float(max_leg_notional_usdc)
    min_notional_sh = float(math.ceil(MIN_MARKETABLE_NOTIONAL_USDC / price - 1e-12))
    min_venue_sh = max(float(min_shares), min_notional_sh)
    if round(min_venue_sh * price, 6) > hard_cap + 1e-9:
        out["refusal"] = f"above_leg_notional_cap:{min_venue_sh * price:.2f}>{hard_cap:.2f}"
        return out
    desired = min(max(min_venue_sh, min(float(stake_usdc), hard_cap) / price), hard_cap / price)
    shares = _sendable_shares(price, desired)
    if shares is None or shares < float(min_shares):
        out["refusal"] = "maker_grid_illegal"
        return out
    cost = round(price * float(shares), 6)
    if cost < MIN_MARKETABLE_NOTIONAL_USDC - 1e-9:
        out["refusal"] = f"below_min_notional:{cost:.2f}<{MIN_MARKETABLE_NOTIONAL_USDC:.2f}"
        return out
    if cost > hard_cap + 1e-9:
        out["refusal"] = f"above_leg_notional_cap:{cost:.2f}>{hard_cap:.2f}"
        return out

    out["limit_price"] = price
    out["shares"] = float(shares)
    out["cost_usdc"] = cost
    return out


def dual_bucket_equal_payout_take(
    book_row_1: Mapping[str, Any] | None,
    book_row_2: Mapping[str, Any] | None,
    stake_usdc: float,
    *,
    tick_size_1: Any,
    tick_size_2: Any,
    min_shares_1: float = DEFAULT_MIN_ORDER_SHARES,
    min_shares_2: float = DEFAULT_MIN_ORDER_SHARES,
    walk_ticks: int = 1,
    max_pair_cost: float = 0.86,
    min_leg_ask: float = 0.03,
    min_leg_depth_usdc: float = 2.0,
    max_leg_notional_usdc: float = 4.5,
    max_pair_notional_usdc: float = 5.5,
) -> dict[str, Any]:
    """Size a dual-bucket FOK YES pair ``{k1, k2}`` with independent leg share counts.

    Per user ruling 2026-12-02 (「不按照等股腿买」), each leg is sized
    independently from its own venue floor (``>= min_shares`` and ``>= $1.00``
    notional) up to ``max_leg_notional_usdc`` and combined ``max_pair_notional_usdc``,
    instead of forcing equal shares across asymmetric leg prices. Enforces
    ``ask1 + ask2 <= max_pair_cost``, per-leg depth, strict leg/pair caps, and
    positive gross payout on BOTH outcomes (``min(q1, q2) > total_cost``).
    When ``walk_ticks > 0``, each leg stays at ``best_ask`` if top-of-book already
    satisfies ``min_leg_depth_usdc`` and venue share floor, and only walks up to
    ``walk_ticks`` when walking adds ask-level depth needed to clear the floor.
    """
    out: dict[str, Any] = {
        "refusal": None,
        "pair_cost_sum": None,
        "shares": None,
        "total_cost_usdc": None,
        "legs": [],
    }
    f1, f2 = book_features(book_row_1), book_features(book_row_2)
    b1, b2 = f1.get("best_ask"), f2.get("best_ask")
    if b1 is None or b2 is None or not (0.0 < float(b1) < 1.0) or not (0.0 < float(b2) < 1.0):
        out["refusal"] = "pair_no_ask"
        return out

    leg_cap = float(max_leg_notional_usdc)
    pair_cap = min(float(max_pair_notional_usdc), 2.0 * leg_cap)

    def _leg_floor_ok(price: float, min_shares: float, d_sh: float | None, d_usd: float | None) -> bool:
        if d_usd is None or float(d_usd) < float(min_leg_depth_usdc) - 1e-9:
            return False
        min_q = max(float(min_shares), float(math.ceil(MIN_MARKETABLE_NOTIONAL_USDC / price - 1e-12)))
        usable_limit = _usable_ask_depth_shares(d_sh, min_shares)
        cap_q = min(usable_limit, leg_cap / price)
        q = _sendable_shares(price, cap_q)
        if (q is None or q < min_q - 1e-9) and min_q + 1.0 <= cap_q + 1e-9:
            q_up = _sendable_shares(price, min_q + 1.0)
            if q_up is not None and q_up >= min_q - 1e-9:
                q = q_up
        return q is not None and q >= min_q - 1e-9

    def _resolve_leg(
        book_row: Mapping[str, Any] | None, best: float, tick_raw: Any, min_shares: float
    ) -> tuple[float, float | None, float | None]:
        d0_sh, d0_usd = _walked_ask_depth(book_row, best_ask=best, limit_price=best)
        if _leg_floor_ok(best, min_shares, d0_sh, d0_usd):
            return best, d0_sh, d0_usd
        tk = _finite_float(tick_raw)
        max_steps = max(0, int(walk_ticks))
        if max_steps <= 0 or tk is None or tk <= 0.0:
            return best, d0_sh, d0_usd
        walk_step = 0.01 if tk < 0.01 else tk
        chosen_p, chosen_sh, chosen_usd = best, d0_sh, d0_usd
        for step in range(1, max_steps + 1):
            cand_p = round(best + step * walk_step, 6)
            if cand_p >= 1.0:
                break
            dw_sh, dw_usd = _walked_ask_depth(book_row, best_ask=best, limit_price=cand_p)
            gained = (
                (dw_sh is not None and (chosen_sh is None or float(dw_sh) > float(chosen_sh) + 1e-9))
                or (dw_usd is not None and (chosen_usd is None or float(dw_usd) > float(chosen_usd) + 1e-9))
            )
            if gained:
                chosen_p, chosen_sh, chosen_usd = cand_p, dw_sh, dw_usd
                if _leg_floor_ok(cand_p, min_shares, dw_sh, dw_usd):
                    break
        return chosen_p, chosen_sh, chosen_usd

    p1, d1_sh, d1_usd = _resolve_leg(book_row_1, float(b1), tick_size_1, float(min_shares_1))
    p2, d2_sh, d2_usd = _resolve_leg(book_row_2, float(b2), tick_size_2, float(min_shares_2))
    pair_sum = round(p1 + p2, 6)
    out["pair_cost_sum"] = pair_sum

    if p1 < float(min_leg_ask) - 1e-12 or p2 < float(min_leg_ask) - 1e-12:
        out["refusal"] = f"pair_leg_ask_low:{min(p1, p2):.3f}<{float(min_leg_ask):.3f}"
        return out
    if pair_sum > float(max_pair_cost) + 1e-12:
        out["refusal"] = f"pair_cost_above_cap:{pair_sum:.3f}>{float(max_pair_cost):.3f}"
        return out

    if d1_usd is None or float(d1_usd) < float(min_leg_depth_usdc) - 1e-9:
        out["refusal"] = f"pair_thin_ask_1:{0.0 if d1_usd is None else float(d1_usd):.2f}<{float(min_leg_depth_usdc):.2f}"
        return out
    if d2_usd is None or float(d2_usd) < float(min_leg_depth_usdc) - 1e-9:
        out["refusal"] = f"pair_thin_ask_2:{0.0 if d2_usd is None else float(d2_usd):.2f}<{float(min_leg_depth_usdc):.2f}"
        return out

    min_q1 = max(float(min_shares_1), float(math.ceil(MIN_MARKETABLE_NOTIONAL_USDC / p1 - 1e-12)))
    min_q2 = max(float(min_shares_2), float(math.ceil(MIN_MARKETABLE_NOTIONAL_USDC / p2 - 1e-12)))
    min_c1 = round(min_q1 * p1, 6)
    min_c2 = round(min_q2 * p2, 6)
    if max(min_c1, min_c2) > leg_cap + 1e-9:
        out["refusal"] = f"pair_leg_above_notional_cap:{max(min_c1, min_c2):.2f}>{leg_cap:.2f}"
        return out
    if round(min_c1 + min_c2, 6) > pair_cap + 1e-9:
        out["refusal"] = f"pair_above_notional_cap:{min_c1 + min_c2:.2f}>{pair_cap:.2f}"
        return out

    # Independent-leg venue floors + 0-param Water-Filling equal-payout sizing:
    # each leg first clears its own Polymarket floor (>= min_shares and >= $1.00),
    # then 100% of remaining budget (`extra_pair`) lifts the LOWER-share (higher-priced
    # primary) leg toward `q1 == q2` equal payout before lifting both legs equally.
    u1 = _usable_ask_depth_shares(d1_sh, float(min_shares_1))
    u2 = _usable_ask_depth_shares(d2_sh, float(min_shares_2))
    target_pair = min(max(min_c1 + min_c2, float(stake_usdc)), pair_cap)
    extra_pair = max(0.0, target_pair - (min_c1 + min_c2))
    des_q1, des_q2 = min_q1, min_q2
    if des_q1 < des_q2 - 1e-9:
        max_lift_q1 = min(des_q2, u1, leg_cap / p1)
        need_c1 = max(0.0, (max_lift_q1 - des_q1) * p1)
        use_c1 = min(extra_pair, need_c1)
        des_q1 += use_c1 / p1
        extra_pair = max(0.0, extra_pair - use_c1)
    elif des_q2 < des_q1 - 1e-9:
        max_lift_q2 = min(des_q1, u2, leg_cap / p2)
        need_c2 = max(0.0, (max_lift_q2 - des_q2) * p2)
        use_c2 = min(extra_pair, need_c2)
        des_q2 += use_c2 / p2
        extra_pair = max(0.0, extra_pair - use_c2)
    if extra_pair > 1e-9:
        dq = extra_pair / pair_sum
        des_q1 = min(leg_cap / p1, des_q1 + dq)
        des_q2 = min(leg_cap / p2, des_q2 + dq)

    def _size_leg(
        price: float, desired: float, min_q: float, d_sh: float | None, min_sh: float,
    ) -> tuple[float | None, str | None]:
        usable_limit = _usable_ask_depth_shares(d_sh, min_sh)
        cap_q = min(desired, usable_limit, leg_cap / price)
        q = _sendable_shares(price, cap_q)
        if (q is None or q < min_q - 1e-9) and min_q + 1.0 <= min(usable_limit, leg_cap / price) + 1e-9:
            q_up = _sendable_shares(price, min_q + 1.0)
            if q_up is not None and q_up >= min_q - 1e-9:
                q = q_up
        if q is None or q < min_q - 1e-9:
            return None, f"pair_thin_depth_for_min_q:{0.0 if q is None else q:.0f}<{min_q:.0f}"
        return float(q), None

    q1, err1 = _size_leg(p1, des_q1, min_q1, d1_sh, float(min_shares_1))
    if err1 or q1 is None:
        out["refusal"] = err1 or "pair_grid_illegal"
        return out
    q2, err2 = _size_leg(p2, des_q2, min_q2, d2_sh, float(min_shares_2))
    if err2 or q2 is None:
        out["refusal"] = err2 or "pair_grid_illegal"
        return out

    c1, c2 = round(p1 * q1, 6), round(p2 * q2, 6)
    total_cost = round(c1 + c2, 6)
    if total_cost > pair_cap + 1e-9:
        # Trim the higher-share leg first so guaranteed min(q1, q2) payout is preserved.
        if q1 >= q2:
            q1_trim = _sendable_shares(p1, max(min_q1, (pair_cap - c2) / p1))
            if q1_trim is not None and q1_trim >= min_q1 - 1e-9 and round(p1 * q1_trim + c2, 6) <= pair_cap + 1e-9:
                q1, c1 = float(q1_trim), round(p1 * float(q1_trim), 6)
            else:
                q2_trim = _sendable_shares(p2, max(min_q2, (pair_cap - c1) / p2))
                if q2_trim is not None and q2_trim >= min_q2 - 1e-9 and round(c1 + p2 * q2_trim, 6) <= pair_cap + 1e-9:
                    q2, c2 = float(q2_trim), round(p2 * float(q2_trim), 6)
        else:
            q2_trim = _sendable_shares(p2, max(min_q2, (pair_cap - c1) / p2))
            if q2_trim is not None and q2_trim >= min_q2 - 1e-9 and round(c1 + p2 * q2_trim, 6) <= pair_cap + 1e-9:
                q2, c2 = float(q2_trim), round(p2 * float(q2_trim), 6)
            else:
                q1_trim = _sendable_shares(p1, max(min_q1, (pair_cap - c2) / p1))
                if q1_trim is not None and q1_trim >= min_q1 - 1e-9 and round(p1 * q1_trim + c2, 6) <= pair_cap + 1e-9:
                    q1, c1 = float(q1_trim), round(p1 * float(q1_trim), 6)
        total_cost = round(c1 + c2, 6)

    if c1 < MIN_MARKETABLE_NOTIONAL_USDC - 1e-9 or c2 < MIN_MARKETABLE_NOTIONAL_USDC - 1e-9:
        out["refusal"] = f"pair_below_min_notional:{min(c1, c2):.2f}<{MIN_MARKETABLE_NOTIONAL_USDC:.2f}"
        return out
    if max(c1, c2) > leg_cap + 1e-9:
        out["refusal"] = f"pair_leg_above_notional_cap:{max(c1, c2):.2f}>{leg_cap:.2f}"
        return out
    if total_cost > pair_cap + 1e-9:
        out["refusal"] = f"pair_above_notional_cap:{total_cost:.2f}>{pair_cap:.2f}"
        return out
    if min(q1, q2) <= total_cost + 1e-9:
        out["refusal"] = f"pair_non_positive_min_payout:{min(q1, q2):.2f}<={total_cost:.2f}"
        return out

    out["shares"] = min(q1, q2)
    out["total_cost_usdc"] = total_cost
    out["legs"] = [
        {
            "limit_price": p1,
            "shares": q1,
            "cost_usdc": c1,
            "best_ask": float(b1),
            "best_bid": f1.get("best_bid"),
            "ask_depth_shares": d1_sh,
            "ask_depth_usdc": d1_usd,
        },
        {
            "limit_price": p2,
            "shares": q2,
            "cost_usdc": c2,
            "best_ask": float(b2),
            "best_bid": f2.get("best_bid"),
            "ask_depth_shares": d2_sh,
            "ask_depth_usdc": d2_usd,
        },
    ]
    return out


# ---------------------------------------------------------------------------
# Reading the store.


_STATION_UNIT_MEMO: dict[tuple[str, str], str] = {}


def _station_settlement_unit(
    target_conn: sqlite3.Connection,
    canonical_conn: sqlite3.Connection | None,
    *,
    station_id: str,
    event_date: str,
) -> str | None:
    """Resolve canonical ``settlement_unit`` ('C' or 'F') via covering index, fail-closed."""
    st_key = str(station_id or "").strip()
    if not st_key:
        return None
    db_file = ""
    try:
        for row in target_conn.execute("PRAGMA database_list"):
            if str(row[1]) == "main":
                db_file = str(row[2] or "")
                break
    except sqlite3.Error:
        db_file = ""
    if db_file:
        cached = _STATION_UNIT_MEMO.get((db_file, st_key))
        if cached in {"C", "F"}:
            return cached

    for conn, table in (
        (target_conn, "basket_target_market_registry"),
        (canonical_conn, "reported_trajectory_market_registry"),
    ):
        if conn is None:
            continue
        try:
            units = {
                str(r[0]).strip().upper()
                for r in conn.execute(
                    f"SELECT DISTINCT settlement_unit FROM {table}"
                    " WHERE station_id=? AND settlement_unit IS NOT NULL"
                    "   AND settlement_unit<>'' LIMIT 4",
                    (st_key,),
                ).fetchall()
                if str(r[0] or "").strip()
            }
            if len(units) == 1:
                unit = next(iter(units))
                if unit in {"C", "F"}:
                    if db_file:
                        if len(_STATION_UNIT_MEMO) >= 512:
                            _STATION_UNIT_MEMO.clear()
                        _STATION_UNIT_MEMO[(db_file, st_key)] = unit
                    return unit
            if len(units) > 1:
                day_units = {
                    str(r[0]).strip().upper()
                    for r in conn.execute(
                        f"SELECT DISTINCT settlement_unit FROM {table}"
                        " WHERE station_id=? AND event_date=?"
                        "   AND settlement_unit IS NOT NULL AND settlement_unit<>'' LIMIT 4",
                        (st_key, str(event_date)),
                    ).fetchall()
                    if str(r[0] or "").strip()
                }
                if len(day_units) == 1:
                    unit = next(iter(day_units))
                    return unit if unit in {"C", "F"} else None
                return None
        except sqlite3.Error:
            continue
    return None


def _active_v10_scopes(
    conn: sqlite3.Connection,
    *,
    now_utc: str,
    lookback_days: int,
    only_scopes: Collection[tuple[str, str]] | None = None,
) -> list[tuple[str, str, str]]:
    center = _utc(now_utc).date()
    days = [
        (center + timedelta(days=offset)).isoformat()
        for offset in range(-int(lookback_days), 2)
    ]
    if only_scopes is not None:
        day_set = set(days)
        wanted = [
            (str(st), str(ev))
            for st, ev in {
                (str(s), str(d))
                for s, d in only_scopes
                if s and d and str(d) in day_set
            }
        ]
        # Match ORDER BY event_date DESC, station_id ASC.
        wanted.sort(key=lambda item: item[0])
        wanted.sort(key=lambda item: item[1], reverse=True)
        out: list[tuple[str, str, str]] = []
        for station_id, event_date in wanted:
            tz_rows = conn.execute(
                "SELECT DISTINCT settlement_timezone"
                " FROM basket_probability_envelope"
                " WHERE state='COMMITTED' AND event_date=? AND station_id=? AND stage='P1'",
                (event_date, station_id),
            ).fetchall()
            for (tz,) in tz_rows:
                if tz:
                    out.append((station_id, event_date, str(tz)))
        return out
    placeholders = ",".join("?" for _ in days)
    rows = conn.execute(
        f"SELECT DISTINCT station_id, event_date, settlement_timezone"
        f" FROM basket_probability_envelope"
        f" WHERE state='COMMITTED' AND event_date IN ({placeholders}) AND stage='P1'"
        f" ORDER BY event_date DESC, station_id ASC",
        tuple(days),
    ).fetchall()
    return [(str(r[0]), str(r[1]), str(r[2])) for r in rows if r[0] and r[1] and r[2]]


def _latest_v10_physical_inputs(
    conn: sqlite3.Connection, station_id: str, event_date: str, at_utc: str
) -> tuple[dict[str, Any] | None, str | None]:
    """Read v10 obs-vs-fc physical update + its unmasked P0 root probabilities.

    Never returns or reads the P1 posterior vector; fails closed on missing,
    expired, re-rooted, or hash-mismatched envelopes.
    """
    row = conn.execute(
        "SELECT checkpoint_id,stage,station_id,event_date,settlement_timezone,decision_at_utc,"
        "fresh_until_utc,bucket_ordinals_json,probabilities_json,posterior_version,"
        "posterior_sha256,bridge_sha256,lineage_json,content_sha256"
        " FROM basket_probability_envelope"
        " WHERE station_id=? AND event_date=? AND +stage='P1' AND state='COMMITTED'"
        " AND posterior_version=? AND decision_at_utc<=?"
        " ORDER BY decision_at_utc DESC LIMIT 1",
        (station_id, event_date, P0_MOS_POSTERIOR_VERSION, at_utc),
    ).fetchone()
    if row is None:
        return None, "v10_evidence_missing"
    lineage = rehydrate_lineage_documents(conn, json.loads(row[12]))
    env = ProbabilityEnvelope.from_mapping({
        "checkpoint_id": row[0],
        "stage": row[1],
        "station_id": row[2],
        "event_date": row[3],
        "settlement_timezone": row[4],
        "decision_at_utc": row[5],
        "fresh_until_utc": row[6],
        "bucket_ordinals": json.loads(row[7]),
        "probabilities": json.loads(row[8]),
        "posterior_version": row[9],
        "posterior_sha256": row[10],
        "bridge_sha256": row[11],
        "lineage": lineage,
    })
    if env.content_sha256 != row[13]:
        return None, "v10_evidence_hash_mismatch"
    try:
        assert_mos_current_root(conn, env, at_utc=at_utc)
    except ContractError as exc:
        return None, f"v10_evidence_invalid:{exc}"

    raw_upd = env.lineage.get("mos_bayes_update_json")
    try:
        upd = json.loads(raw_upd) if isinstance(raw_upd, str) else dict(raw_upd or {})
    except (ValueError, TypeError):
        return None, "v10_update_json_invalid"
    if not isinstance(upd, Mapping):
        return None, "v10_update_json_invalid"

    p0_mu_c = _finite_float(upd.get("forecast_tmax_c"))
    delta_v10_c = _finite_float(upd.get("delta_total_c"))
    sky_forcing_c = _finite_float(upd.get("sky_forcing_c"))
    if sky_forcing_c is None:
        sky_forcing_c = _finite_float(env.lineage.get("mos_bayes_sky_forcing_c")) or 0.0
    ev_hour_raw = upd.get("evidence_hour")
    geometry = upd.get("geometry")
    if p0_mu_c is None or delta_v10_c is None or ev_hour_raw is None or not isinstance(geometry, Mapping):
        return None, "v10_physical_fields_incomplete"
    try:
        evidence_hour = int(ev_hour_raw)
    except (TypeError, ValueError):
        return None, "v10_evidence_hour_invalid"

    math_rec = upd.get("math_receipt") if isinstance(upd.get("math_receipt"), Mapping) else {}
    seb_rec = upd.get("seb_bayes_p1") if isinstance(upd.get("seb_bayes_p1"), Mapping) else {}
    hb_proof = upd.get("hard_bound_proof") if isinstance(upd.get("hard_bound_proof"), Mapping) else {}
    wind_forcing_c = _finite_float(math_rec.get("wind_forcing_c"))
    if wind_forcing_c is None:
        wind_forcing_c = _finite_float(seb_rec.get("wind_forcing_c"))
    upper_air_forcing_c = _finite_float(math_rec.get("upper_air_forcing_c"))
    if upper_air_forcing_c is None:
        upper_air_forcing_c = _finite_float(seb_rec.get("upper_air_forcing_c"))
    shallow_inv_forcing_c = _finite_float(seb_rec.get("shallow_inv_forcing_c")) or 0.0
    sigma_fut_c = _finite_float(seb_rec.get("sigma_fut_c"))
    if sigma_fut_c is None:
        sigma_fut_c = _finite_float(math_rec.get("sigma_fut_c"))
    mu_fut_eff_c = _finite_float(seb_rec.get("mu_fut_eff_c"))
    if mu_fut_eff_c is None:
        mu_fut_eff_c = _finite_float(math_rec.get("mu_fut_eff_c"))
    sigma_fut_eff_c = _finite_float(seb_rec.get("sigma_fut_eff_c"))
    if sigma_fut_eff_c is None:
        sigma_fut_eff_c = _finite_float(math_rec.get("sigma_fut_eff_c"))
    cool_c = _finite_float(math_rec.get("cooling_from_peak_c"))
    hrs_since = _finite_float(math_rec.get("hours_since_peak"))
    hard_bound_c = _finite_float(hb_proof.get("hard_bound_c"))
    if hard_bound_c is None:
        hard_bound_c = _finite_float(math_rec.get("hard_bound_c"))

    hard_ex_raw = str(env.lineage.get("hard_excluded_buckets") or "NONE")
    hard_excluded = [] if hard_ex_raw == "NONE" else [x.strip() for x in hard_ex_raw.split(",") if x.strip()]

    seb_probabilities: dict[str, float] | None = None
    seb_prob_kind: str | None = None
    seb_pvec = seb_rec.get("probabilities_vec")
    ord_b = geometry.get("ordered_buckets")
    intervals_map = geometry.get("bucket_intervals_c")
    mu_fut_seb = _finite_float(seb_rec.get("mu_fut_c"))
    nu_seb = _finite_float(seb_rec.get("nu"))
    tau_seb = _finite_float(seb_rec.get("tau"))
    mix_pi_bk = _finite_float(seb_rec.get("mixture_pi_break"))
    if mix_pi_bk is None:
        mix_pi_bk = _finite_float(math_rec.get("mixture_pi_break"))
    mix_dmu_bk = _finite_float(seb_rec.get("mixture_dmu_break_c"))
    if mix_dmu_bk is None:
        mix_dmu_bk = _finite_float(math_rec.get("mixture_dmu_break_c"))
    mix_pi_adv = _finite_float(seb_rec.get("mixture_pi_adv"))
    if mix_pi_adv is None:
        mix_pi_adv = _finite_float(math_rec.get("mixture_pi_adv"))
    mix_dmu_adv = _finite_float(seb_rec.get("mixture_dmu_adv_c"))
    if mix_dmu_adv is None:
        mix_dmu_adv = _finite_float(math_rec.get("mixture_dmu_adv_c"))
    canon_pseb = seb_rec.get("canonical_pseb_vec") if isinstance(seb_rec.get("canonical_pseb_vec"), Sequence) else None
    if isinstance(ord_b, Sequence) and canon_pseb is not None and len(canon_pseb) == len(ord_b):
        try:
            _ord_list = [str(b) for b in ord_b]
            _hard_ex_set = set(hard_excluded)
            _cvals = [0.0 if _ord_list[i] in _hard_ex_set else max(0.0, float(canon_pseb[i])) for i in range(len(_ord_list))]
            _csum = sum(_cvals)
            if _csum > 0.0 and all(math.isfinite(v) for v in _cvals):
                if abs(_csum - 1.0) > 1e-12:
                    _cvals = [v / _csum for v in _cvals]
                seb_probabilities = {_ord_list[i]: float(_cvals[i]) for i in range(len(_ord_list))}
                seb_prob_kind = "seb_canonical_pseb_vec"
        except (TypeError, ValueError):
            seb_probabilities = None
    if (
        seb_probabilities is None
        and mix_pi_bk is not None
        and mix_dmu_bk is not None
        and (mu_fut_eff_c is not None or mu_fut_seb is not None)
        and (sigma_fut_eff_c is not None or sigma_fut_c is not None)
        and nu_seb is not None
        and nu_seb > 1.0
        and _geometry_width_and_centers(geometry) is not None
    ):
        w_tail_seb = _finite_float(seb_rec.get("a2floor_w_tail")) or 0.0
        loc_tail_seb = _finite_float(seb_rec.get("a2floor_loc_c"))
        sig_tail_seb = _finite_float(seb_rec.get("a2floor_sigma_c"))
        nu_tail_seb = _finite_float(seb_rec.get("a2floor_nu"))
        boxcar_mode_seb = str(seb_rec.get("boxcar_mode") or math_rec.get("boxcar_mode") or "LEGACY")
        computed_mix = compute_canonical_mixture_seb_bucket_probabilities(
            geometry=geometry,
            mu_lock_c=float(mu_fut_eff_c if mu_fut_eff_c is not None else mu_fut_seb),
            dmu_break_c=float(mix_dmu_bk),
            pi_break=float(mix_pi_bk),
            dmu_adv_c=float(mix_dmu_adv or 0.0),
            pi_adv=float(mix_pi_adv or 0.0),
            sigma_fut_eff_c=float(sigma_fut_eff_c if sigma_fut_eff_c is not None else sigma_fut_c),
            nu=float(nu_seb),
            tau=tau_seb,
            excluded_indices=seb_rec.get("excluded_indices") or (),
            hard_excluded_buckets=hard_excluded,
            w_tail=w_tail_seb,
            loc_tail_c=loc_tail_seb,
            sigma_tail_c=sig_tail_seb if sig_tail_seb is not None else 1.25,
            nu_tail=nu_tail_seb if nu_tail_seb is not None else 5.0,
            boxcar_mode=boxcar_mode_seb,
        )
        if computed_mix is not None:
            seb_probabilities = computed_mix[1]
            seb_prob_kind = (
                "seb_canonical_mixture_v12"
                if (seb_schema_version_num(str(seb_rec.get("posterior_version") or "")) >= 12 or w_tail_seb > 0.0)
                else "seb_canonical_mixture_v11"
            )

    if (
        seb_probabilities is None
        and mu_fut_seb is not None
        and sigma_fut_c is not None
        and sigma_fut_c > 0.0
        and nu_seb is not None
        and nu_seb > 1.0
        and _geometry_width_and_centers(geometry) is not None
    ):
        computed_subint = compute_subint_seb_bucket_probabilities(
            geometry=geometry,
            mu_fut_c=float(mu_fut_seb),
            sigma_fut_c=float(sigma_fut_c),
            nu=float(nu_seb),
            tau=tau_seb,
            cooling_from_peak_c=cool_c,
            rad_forcing_c=sky_forcing_c,
            wind_forcing_c=wind_forcing_c,
            upper_air_forcing_c=upper_air_forcing_c,
            shallow_inv_forcing_c=shallow_inv_forcing_c,
            excluded_indices=seb_rec.get("excluded_indices") or (),
            hard_excluded_buckets=hard_excluded,
            scale_by_remaining_heating=True,
        )
        if computed_subint is not None:
            seb_probabilities = computed_subint[1]
            seb_prob_kind = "seb_subint_student_t"

    if (
        seb_probabilities is None
        and isinstance(seb_pvec, Sequence)
        and not isinstance(seb_pvec, (str, bytes))
        and isinstance(ord_b, Sequence)
        and not isinstance(ord_b, (str, bytes))
        and len(seb_pvec) == len(ord_b)
        and len(ord_b) > 0
    ):
        parsed_seb: dict[str, float] = {}
        for b_name, p_val in zip(ord_b, seb_pvec):
            pf = _finite_float(p_val)
            if pf is None:
                parsed_seb = {}
                break
            parsed_seb[str(b_name)] = float(pf)
        if parsed_seb:
            seb_probabilities = parsed_seb
            seb_prob_kind = "seb_probabilities_vec"

    root_id = str(env.lineage.get("p0_root_checkpoint_id") or upd.get("root_checkpoint_id") or "")
    root_sha = str(env.lineage.get("p0_root_content_sha256") or upd.get("root_content_sha256") or "")
    if not root_id:
        return None, "p0_root_id_missing"
    p0_row = conn.execute(
        "SELECT probabilities_json, content_sha256 FROM basket_probability_envelope"
        " WHERE checkpoint_id=? AND stage='P0' AND state='COMMITTED' LIMIT 1",
        (root_id,),
    ).fetchone()
    if p0_row is None:
        return None, "p0_root_missing"
    if root_sha and str(p0_row[1] or "") != root_sha:
        return None, "p0_root_hash_mismatch"
    try:
        p0_probabilities = json.loads(p0_row[0])
    except (ValueError, TypeError):
        return None, "p0_root_probabilities_invalid"
    if not isinstance(p0_probabilities, Mapping) or not p0_probabilities:
        return None, "p0_root_probabilities_invalid"

    hard_ex_raw = str(env.lineage.get("hard_excluded_buckets") or "NONE")
    hard_excluded = [] if hard_ex_raw == "NONE" else [x.strip() for x in hard_ex_raw.split(",") if x.strip()]
    ev_mode = str(env.lineage.get("mos_bayes_evidence_mode") or "UNKNOWN")
    sat_degraded_today = False
    if ev_mode == "METAR_ONLY_NO_SAT" and 8 <= evidence_hour <= 16:
        sat_degraded_today = (
            conn.execute(
                "SELECT 1 FROM basket_probability_envelope"
                " WHERE station_id=? AND event_date=? AND +stage='P1' AND state='COMMITTED'"
                " AND posterior_version LIKE 'p0_seb_bayes_%' AND decision_at_utc<=?"
                " AND json_extract(lineage_json, '$.mos_bayes_evidence_mode')='FULL_SAT_MOS'"
                " AND COALESCE(json_extract(lineage_json, '$.mos_satellite_source_mode'), '') != 'PRE_DAWN_NO_SATELLITE'"
                " LIMIT 1",
                (station_id, event_date, at_utc),
            ).fetchone()
            is not None
        )

    rmax_seb = _finite_float(seb_rec.get("rmax_c"))
    if rmax_seb is None:
        rmax_seb = hard_bound_c
    snow_pin_seb = _finite_float(seb_rec.get("snow_melt_pin")) or 0.0
    if tau_seb is None:
        tau_seb = _finite_float(math_rec.get("tau"))
    # A2_PLUS_H2P (0 DOF): prefer permanently decoupled true post-day-peak risk-control labels
    # relative to c_pk_day; gracefully fall back to legacy fields on older committed envelopes.
    hours_to_peak_seb = _finite_float(seb_rec.get("hours_to_peak_true"))
    if hours_to_peak_seb is None:
        hours_to_peak_seb = _finite_float(seb_rec.get("hours_to_peak"))
    if hours_to_peak_seb is None:
        hours_to_peak_seb = _finite_float(math_rec.get("hours_to_peak"))
    p_peak_locked_seb = _finite_float(seb_rec.get("p_peak_locked"))
    if p_peak_locked_seb is None:
        p_peak_locked_seb = _finite_float(math_rec.get("p_peak_locked"))
    peak_regime_raw = seb_rec.get("peak_regime_true") or seb_rec.get("peak_regime")
    peak_regime_seb = str(peak_regime_raw).strip().upper() if peak_regime_raw else None
    post_pk_adv_seb = _finite_float(seb_rec.get("post_pk_adv_true"))
    if post_pk_adv_seb is None:
        post_pk_adv_seb = _finite_float(seb_rec.get("post_pk_adv"))
    if post_pk_adv_seb is None:
        post_pk_adv_seb = 0.0

    return {
        "model_envelope_id": env.checkpoint_id,
        "posterior_version": env.posterior_version,
        "model_decision_at_utc": env.decision_at_utc,
        "model_envelope_sha256": env.content_sha256,
        "p0_root_checkpoint_id": root_id,
        "p0_root_content_sha256": str(p0_row[1] or ""),
        "p0_probabilities": {str(k): float(v) for k, v in p0_probabilities.items()},
        "p1_probabilities": {str(k): float(v) for k, v in env.probabilities.items()},
        "seb_probabilities": seb_probabilities,
        "seb_prob_kind": seb_prob_kind,
        "has_seb_block": bool(seb_rec),
        "canonical_observation_event_id": str(env.lineage.get("canonical_observation_event_id") or ""),
        "geometry": geometry,
        "p0_mu_c": float(p0_mu_c),
        "tau": tau_seb,
        "hours_to_peak": round(float(hours_to_peak_seb), 3) if hours_to_peak_seb is not None else None,
        "p_peak_locked": p_peak_locked_seb,
        "peak_regime": peak_regime_seb,
        "post_pk_adv": float(post_pk_adv_seb),
        "rmax_c": rmax_seb,
        "snow_melt_pin": float(snow_pin_seb),
        "delta_v10_c": float(delta_v10_c),
        "sky_forcing_c": float(sky_forcing_c),
        "wind_forcing_c": wind_forcing_c,
        "upper_air_forcing_c": upper_air_forcing_c,
        "sigma_fut_c": sigma_fut_c,
        "mu_fut_c": mu_fut_seb if mu_fut_seb is not None else mu_fut_eff_c,
        "mu_fut_eff_c": mu_fut_eff_c,
        "sigma_fut_eff_c": sigma_fut_eff_c,
        "cooling_from_peak_c": cool_c,
        "hours_since_peak": hrs_since,
        "hard_bound_c": hard_bound_c,
        "evidence_age_seconds": _finite_float(upd.get("evidence_age_seconds")),
        "shape_spread_c": _finite_float(math_rec.get("shape_spread_c")),
        "station_resid_sd_c": _finite_float(math_rec.get("station_resid_sd_c")),
        "native_shape_systems": str(env.lineage.get("mos_bayes_native_shape_systems") or ""),
        "evidence_hour": evidence_hour,
        "hard_excluded_buckets": hard_excluded,
        "evidence_mode": ev_mode,
        "satellite_source_mode": str(env.lineage.get("mos_satellite_source_mode") or "UNKNOWN"),
        "satellite_degraded_today": sat_degraded_today,
    }, None


def _reconstruct_prior_hour_signal_s(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    target_ev_hour: int,
    at_utc: str,
    geometry: Mapping[str, Any],
    p0_mode_center_c: float,
    require_sat_consistent: bool = True,
) -> float | None:
    """Reconstruct static ``S_A(target_ev_hour) = (T_imp(h) - center(P0_mode)) / width`` from committed v10 envelopes."""
    parsed_geom = _geometry_width_and_centers(geometry)
    if parsed_geom is None:
        return None
    _ordered, _centers_c, bucket_width_c = parsed_geom

    env_rows = conn.execute(
        "SELECT decision_at_utc, lineage_json FROM basket_probability_envelope"
        " WHERE station_id=? AND event_date=? AND +stage='P1' AND state='COMMITTED'"
        " AND posterior_version LIKE 'p0_seb_bayes_%' AND decision_at_utc<=?"
        " ORDER BY decision_at_utc ASC",
        (station_id, event_date, at_utc),
    ).fetchall()
    if not env_rows:
        return None

    has_daytime_full_sat = False
    for _dec_u, lin_r in env_rows:
        try:
            ld = json.loads(lin_r)
            if (
                str(ld.get("mos_bayes_evidence_mode") or "") == "FULL_SAT_MOS"
                and str(ld.get("mos_satellite_source_mode") or "") != "PRE_DAWN_NO_SATELLITE"
            ):
                has_daytime_full_sat = True
                break
        except (ValueError, TypeError):
            continue
    chosen_implied_c: float | None = None
    for _dec_utc, lin_raw in env_rows:
        try:
            lin = rehydrate_lineage_documents(conn, json.loads(lin_raw))
            ev_mode = str(lin.get("mos_bayes_evidence_mode") or "")
            if require_sat_consistent and has_daytime_full_sat and 8 <= int(target_ev_hour) <= 16 and ev_mode == "METAR_ONLY_NO_SAT":
                continue
            raw_upd = lin.get("mos_bayes_update_json")
            upd = json.loads(raw_upd) if isinstance(raw_upd, str) else dict(raw_upd or {})
            if int(upd.get("evidence_hour")) != int(target_ev_hour):
                continue
            p0_mu = _finite_float(upd.get("forecast_tmax_c"))
            d_tot = _finite_float(upd.get("delta_total_c"))
            if p0_mu is None or d_tot is None:
                continue
            chosen_implied_c = float(p0_mu) + float(d_tot)
            break
        except (ValueError, TypeError, KeyError):
            continue

    if chosen_implied_c is None:
        return None

    return round((chosen_implied_c - float(p0_mode_center_c)) / bucket_width_c, 4)


def _resolve_sublane_a_dynamic_schedule_as_of(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    at_utc: str,
    hours_a: set[int],
    hours_b: set[int],
    hours_c: set[int],
    past: Mapping[str, Any],
    current_ev_hour: int | None = None,
    current_is_eligible: bool | None = None,
) -> tuple[int | None, set[int]]:
    """Dynamically resolve ``(h_start, effective_hours_a)`` strictly-as-of ``at_utc`` under OBS_3b.

    Rules (frozen parameter budget):
    - Under ``H >= min(hours_a)`` (10h), a slot is eligible iff ``tau >= 0.12`` (or overnight
      frontal peak lock exemption ``cool >= 0.80 & p0_mu - rmax <= 0.80``; legacy fixtures
      without ``tau`` pass through as unshifted baseline).
    - ``h_start`` is the FIRST eligible integer hour in ``[min(hours_a) .. max(hours_a)]`` (``10..12``).
      - If no earlier hour ``< h_start`` was explicitly solar-tau gated (e.g. normal day where 10h
        is eligible, or synthetic single-hour fixture without a gated 10h envelope), ``h_start``
        stays ``min(hours_a)`` (10) and ``effective_hours_a == hours_a`` (``{10, 11, 12}``).
      - If ``10h`` (or ``10h, 11h`` on high-latitude solstice stations such as EFHK / UUWW) was
        solar-tau gated, ``h_start`` shifts to the first eligible hour ``<= 12`` (``11`` or ``12``):
        * ``h_start`` receives the first-slot ``0.11`` net-edge requirement;
        * subsequent slots ``> h_start`` receive ``0.09``;
        * ``effective_hours_a`` shifts up to ``min(h_start + len(hours_a) - 1, hard_cap_h)``
          capped at ``13h`` (never colliding with Sub-lane B ``[14, 15, 16]``).
      - If ALL hours in ``10..12`` were solar-tau gated (no ``h_start <= 12``), returns
        ``(None, set())`` so ``13h`` does NOT open without a valid morning start ``<= 12h``.
    """
    if not hours_a:
        return None, set()
    base_min_h = min(hours_a)
    base_max_h = max(hours_a)
    span = max(1, len(hours_a))
    # Sub-lane A morning drift hard-caps at base_max_h + 1 (13h) independent of
    # Sub-lane B's dynamic solar-tau outer window (12-18h).
    hard_cap_h = base_max_h + 1

    eligible_hours: set[int] = set()
    gated_hours: set[int] = set()
    z0_hrs = past.get("zone0_hours", set())
    lk_hrs = past.get("locked_hours_a", set())
    for h in range(base_min_h, base_max_h + 1):
        if h in z0_hrs or h in lk_hrs:
            eligible_hours.add(h)
    if (
        current_ev_hour is not None
        and current_is_eligible is True
        and int(current_ev_hour) == base_min_h
    ):
        eligible_hours.add(base_min_h)
    if base_min_h in eligible_hours:
        return base_min_h, set(hours_a)

    try:
        env_rows = conn.execute(
            "SELECT lineage_json FROM basket_probability_envelope"
            " WHERE station_id=? AND event_date=? AND +stage='P1' AND state='COMMITTED'"
            " AND posterior_version LIKE 'p0_seb_bayes_%' AND decision_at_utc<=?"
            " ORDER BY decision_at_utc ASC",
            (station_id, event_date, at_utc),
        ).fetchall()
    except sqlite3.Error:
        env_rows = []

    by_hour_elig: dict[int, list[bool]] = {}
    for (lin_raw,) in env_rows:
        try:
            lin = rehydrate_lineage_documents(conn, json.loads(lin_raw))
            raw_upd = lin.get("mos_bayes_update_json")
            upd = json.loads(raw_upd) if isinstance(raw_upd, str) else dict(raw_upd or {})
            ev_h = int(upd.get("evidence_hour"))
            if ev_h < base_min_h or ev_h > base_max_h:
                continue
            seb_rec = upd.get("seb_bayes_p1") if isinstance(upd.get("seb_bayes_p1"), Mapping) else {}
            math_rec = upd.get("math_receipt") if isinstance(upd.get("math_receipt"), Mapping) else {}
            hb_proof = upd.get("hard_bound_proof") if isinstance(upd.get("hard_bound_proof"), Mapping) else {}
            tau_v = _finite_float(seb_rec.get("tau"))
            if tau_v is None:
                tau_v = _finite_float(math_rec.get("tau"))
            rmax_v = _finite_float(seb_rec.get("rmax_c"))
            if rmax_v is None:
                rmax_v = _finite_float(hb_proof.get("hard_bound_c"))
            if rmax_v is None:
                rmax_v = _finite_float(math_rec.get("hard_bound_c"))
            ref = morning_solar_tau_refusal(
                lane_kind="obs_vs_fc_shift_a",
                local_hour=ev_h,
                tau=tau_v,
                rmax_c=rmax_v,
                cooling_from_peak_c=_finite_float(math_rec.get("cooling_from_peak_c")),
                p0_mu_c=_finite_float(upd.get("forecast_tmax_c")),
                snow_melt_pin=_finite_float(seb_rec.get("snow_melt_pin")) or 0.0,
                max_morning_hour=hard_cap_h,
            )
            if ev_h == base_min_h and ref is None:
                return base_min_h, set(hours_a)
            by_hour_elig.setdefault(ev_h, []).append(ref is None)
        except Exception:  # noqa: BLE001
            continue

    if current_ev_hour is not None and current_is_eligible is not None and base_min_h <= int(current_ev_hour) <= base_max_h:
        by_hour_elig.setdefault(int(current_ev_hour), []).append(bool(current_is_eligible))

    for ev_h, flags in by_hour_elig.items():
        if any(flags):
            eligible_hours.add(ev_h)
        elif flags:
            gated_hours.add(ev_h)

    if base_min_h in eligible_hours:
        return base_min_h, set(hours_a)
    if not gated_hours:
        first_elig = min(eligible_hours) if eligible_hours else base_min_h
        return first_elig, set(hours_a)

    h_start: int | None = None
    for h in range(base_min_h, base_max_h + 1):
        if h in eligible_hours:
            h_start = h
            break
    if h_start is None:
        return None, set()
    if not any(h < h_start for h in gated_hours):
        return base_min_h, set(hours_a)

    end_h = min(h_start + span - 1, hard_cap_h)
    return h_start, set(range(h_start, end_h + 1))


def lane_cost_today(
    conn: sqlite3.Connection,
    *,
    now_utc: str,
    event_date: str | None = None,
) -> float:
    day = str(event_date).strip() if event_date else _utc(now_utc).date().isoformat()
    row = conn.execute(
        f"SELECT COALESCE(SUM(CASE"
        f"  WHEN filled_shares > 0 THEN"
        f"    (CASE"
        f"       WHEN COALESCE(json_extract(send_json, '$.matched_notional_usdc'), 0.0) > 0.0 THEN"
        f"         CASE WHEN COALESCE(cost_usdc, 0.0) > 0.0"
        f"              THEN MIN(CAST(json_extract(send_json, '$.matched_notional_usdc') AS REAL), cost_usdc)"
        f"              ELSE CAST(json_extract(send_json, '$.matched_notional_usdc') AS REAL) END"
        f"       WHEN COALESCE(cost_usdc, 0.0) > 0.0 THEN MIN(filled_shares * price, cost_usdc)"
        f"       ELSE filled_shares * price"
        f"     END) + COALESCE(fee_usdc_est, 0)"
        f"  WHEN json_extract(send_json, '$.event_type') IN ("
        f"    'EXPIRED','CANCELLED','CANCEL_ACK','NEVER_REACHED_EXCHANGE','SUBMIT_REFUSED','REJECTED','FAILED'"
        f"  ) THEN 0"
        f"  WHEN COALESCE(json_extract(send_json, '$.state'), '') IN ('cancelled','failed') THEN 0"
        f"  WHEN refusal IN ('maker_expired_or_cancelled','maker_failed','reconciled:cancelled','reconciled:failed') THEN 0"
        f"  ELSE COALESCE(cost_usdc, 0) + COALESCE(fee_usdc_est, 0) END), 0)"
        f" FROM {EVALUATION_TABLE} WHERE lane=? AND sent=1 AND event_date=?",
        (LANE, day),
    ).fetchone()
    return float(row[0] or 0.0)


# Only static physical/model-level refusals lock the evidence_hour;
# orderbook/price refusals (ask_outside, target_is_mkt_mode, target_past_mkt_mode,
# above_leg_notional_cap, thin_ask_depth, no_ask) NEVER lock the hour so Sub-lane A
# continuously re-evaluates live WS quotes every cycle (~35s) until price enters range!
_STRATEGY_LOCK_REFUSAL_PREFIXES: tuple[str, ...] = (
    "sky_forcing_opposes",
    "wind_forcing_opposes",
    "obs_vs_p0_mismatch",
    "hour_zone_blocked",
    "target_clamped_dead_bucket",
    "persistence_unconfirmed",
    "prev_hour_evidence_missing",
    "seb_mode_unshifted",
    "seb_shift_lead_weak",
    "cold_upper_cushion_thin",
    "cold_upper_cushion_inputs_missing",
    "target_is_open_tail_bucket",
)


def _is_fok_unfilled_refusal(refusal: Any) -> bool:
    text = str(refusal or "").lower()
    return (
        "couldn't be fully filled" in text
        or "fok_killed" in text
        or "fok orders are fully filled or killed" in text
        or text.endswith(":expired")
        or ":expired:" in text
        or text == "send:killed"
        or text.startswith("send:killed:")
    )


def _history(conn: sqlite3.Connection, station_id: str, event_date: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "filled_live": 0.0,
        "filled_by_sub": {},
        "filled_buckets_a": set(),
        "ledger_filled": False,
        "non_a_ledger_filled": False,
        "completed_pair_b": False,
        "incomplete_pair_b": None,
        "sends_by_sub_bucket": {},
        "orders_by_sub_bucket": {},
        "unsent_at_by_sub_bucket": {},
        "fok_unfilled_at_by_sub_bucket": {},
        "refusals_by_key": set(),
        "zone0_hours": set(),
        "zone0_envelopes": set(),
        "locked_hours_a": set(),
        "locked_envelopes_a": set(),
        "signal_by_hour": {},
        "mode_by_hour": {},
    }
    pair_groups_b: dict[str, dict[str, Any]] = {}
    eval_intents_filled: set[str] = set()
    for (
        sub_lane, bucket, ev_h, zone, shadow_ctrl, filled, sent, refusal, intent, at,
        feat_raw, ev_mode, env_id, pair_gid, pair_other, price_raw, cost_raw, send_raw,
    ) in conn.execute(
        f"SELECT sub_lane, bucket, evidence_hour, zone, shadow_control, filled_shares, sent,"
        f" refusal, order_intent_id, evaluated_at_utc, features_json, evidence_mode, model_envelope_id,"
        f" pair_group_id, pair_other_bucket, price, cost_usdc, send_json"
        f" FROM {EVALUATION_TABLE} WHERE lane=? AND station_id=? AND event_date=? ORDER BY evaluated_at_utc",
        (LANE, station_id, event_date),
    ):
        sl = str(sub_lane or SUB_LANE_A)
        b = str(bucket or "")
        sb = (sl, b)
        env_key = str(env_id or "")
        sig_a_val = None
        if feat_raw:
            try:
                sig_a_val = _finite_float(json.loads(feat_raw).get("signal_s_a"))
            except (ValueError, TypeError, AttributeError):
                sig_a_val = None
        if ev_h is not None and sig_a_val is not None:
            eh_int = int(ev_h)
            cur_mode = str(ev_mode or "")
            prev_mode = out["mode_by_hour"].get(eh_int, "")
            if eh_int not in out["signal_by_hour"] or (prev_mode != "FULL_SAT_MOS" and cur_mode == "FULL_SAT_MOS"):
                out["signal_by_hour"][eh_int] = float(sig_a_val)
                out["mode_by_hour"][eh_int] = cur_mode
        if int(shadow_ctrl or 0) == 1 and zone == 0 and ev_h is not None:
            out["zone0_hours"].add(int(ev_h))
            out["zone0_envelopes"].add((int(ev_h), env_key))
            out["locked_hours_a"].add(int(ev_h))
            out["locked_envelopes_a"].add((int(ev_h), env_key))
        if int(shadow_ctrl or 0) == 0:
            f_sh = float(filled or 0.0)
            is_resting = str(refusal or "").startswith("resting:")
            out["filled_live"] += f_sh
            if sl == SUB_LANE_B and pair_gid:
                pg = pair_groups_b.setdefault(str(pair_gid), {"filled_legs": {}, "partner_by_bucket": {}})
                if b and pair_other:
                    pg["partner_by_bucket"][b] = str(pair_other)
                if f_sh > 0.0 and b:
                    matched_not = None
                    if send_raw:
                        try:
                            matched_not = _finite_float(json.loads(send_raw).get("matched_notional_usdc"))
                        except (ValueError, TypeError, AttributeError):
                            matched_not = None
                    px_v = _finite_float(price_raw) or 0.0
                    c_v = (
                        float(matched_not)
                        if (matched_not is not None and matched_not > 0.0)
                        else (_finite_float(cost_raw) or round(f_sh * px_v, 6))
                    )
                    fl = pg["filled_legs"].setdefault(b, {"shares": 0.0, "cost_usdc": 0.0})
                    fl["shares"] += f_sh
                    fl["cost_usdc"] += float(c_v)
            if f_sh > 0.0:
                if intent:
                    eval_intents_filled.add(str(intent))
                out["filled_by_sub"][sl] = out["filled_by_sub"].get(sl, 0.0) + f_sh
                if sl == SUB_LANE_A and b:
                    out["filled_buckets_a"].add(b)
            out["sends_by_sub_bucket"][sb] = out["sends_by_sub_bucket"].get(sb, 0) + int(sent or 0)
            if sl == SUB_LANE_A and ev_h is not None and (f_sh > 0.0 or is_resting):
                out["locked_hours_a"].add(int(ev_h))
                out["locked_envelopes_a"].add((int(ev_h), env_key))
            if intent:
                out["orders_by_sub_bucket"][sb] = out["orders_by_sub_bucket"].get(sb, 0) + 1
                if not f_sh > 0.0 and not is_resting:
                    if _is_fok_unfilled_refusal(refusal):
                        prev_f = out["fok_unfilled_at_by_sub_bucket"].get(sb) or ""
                        if str(at) > prev_f:
                            out["fok_unfilled_at_by_sub_bucket"][sb] = str(at)
                    elif str(refusal or "") != "pair_aborted_first_leg_unfilled":
                        prev = out["unsent_at_by_sub_bucket"].get(sb) or ""
                        if str(at) > prev:
                            out["unsent_at_by_sub_bucket"][sb] = str(at)
        if refusal:
            ref_prefix = str(refusal).split(":", 1)[0]
            out["refusals_by_key"].add((sl, ev_h, b, ref_prefix))
            out["refusals_by_key"].add((sl, ev_h, b, ref_prefix, env_key))
            if sl == SUB_LANE_A and ev_h is not None and ref_prefix in _STRATEGY_LOCK_REFUSAL_PREFIXES:
                out["locked_hours_a"].add(int(ev_h))
                out["locked_envelopes_a"].add((int(ev_h), env_key))
    has_rec = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='basket_target_order_reconciliations'"
    ).fetchone() is not None
    rec_join = (
        " LEFT JOIN basket_target_order_reconciliations AS r ON r.order_intent_id = e.order_intent_id"
        if has_rec else ""
    )
    rec_cond = " OR COALESCE(r.filled_size, 0.0) > 0.0" if has_rec else ""
    rec_sz_expr = "COALESCE(r.filled_size, i.requested_size, 0.0)" if has_rec else "COALESCE(i.requested_size, 0.0)"
    rec_not_expr = "COALESCE(r.filled_notional_usdc, 0.0)" if has_rec else "0.0"
    for sl_led, b_led, p_gid_led, p_oth_led, i_id_led, px_led, c_led, sz_led, not_led in conn.execute(
        f"SELECT COALESCE(e.sub_lane, ''), COALESCE(e.bucket, ''), COALESCE(e.pair_group_id, ''),"
        f" COALESCE(e.pair_other_bucket, ''), COALESCE(e.order_intent_id, ''),"
        f" COALESCE(e.price, i.limit_price, 0.0), COALESCE(e.cost_usdc, 0.0), {rec_sz_expr}, {rec_not_expr}"
        f" FROM {EVALUATION_TABLE} AS e"
        f" JOIN basket_target_order_intents AS i ON i.order_intent_id = e.order_intent_id{rec_join}"
        f" WHERE e.lane=? AND e.station_id=? AND e.event_date=? AND (i.state='filled'{rec_cond})",
        (LANE, station_id, event_date),
    ).fetchall():
        out["ledger_filled"] = True
        if str(sl_led or SUB_LANE_A) == SUB_LANE_A:
            if b_led:
                out["filled_buckets_a"].add(str(b_led))
        else:
            out["non_a_ledger_filled"] = True
            if str(sl_led) == SUB_LANE_B and p_gid_led and str(i_id_led) not in eval_intents_filled and b_led:
                pg = pair_groups_b.setdefault(str(p_gid_led), {"filled_legs": {}, "partner_by_bucket": {}})
                if p_oth_led:
                    pg["partner_by_bucket"][str(b_led)] = str(p_oth_led)
                sh_v = float(sz_led or 0.0)
                if sh_v > 0.0:
                    c_v = float(not_led) if float(not_led or 0.0) > 0.0 else (float(c_led) if float(c_led or 0.0) > 0.0 else round(sh_v * float(px_led or 0.0), 6))
                    fl = pg["filled_legs"].setdefault(str(b_led), {"shares": 0.0, "cost_usdc": 0.0})
                    fl["shares"] += sh_v
                    fl["cost_usdc"] += c_v
    out["completed_pair_b"] = any(len(pg["filled_legs"]) >= 2 for pg in pair_groups_b.values())
    stopped_orphan_bkts: set[str] = set()
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='seb_edge_stop_lane_evaluation'"
    ).fetchone() is not None:
        for (sbkt,) in conn.execute(
            "SELECT DISTINCT bucket FROM seb_edge_stop_lane_evaluation"
            " WHERE lane=? AND action IN ('SELL_STOP','SELL_TP') AND station_id=? AND event_date=?"
            "   AND COALESCE(filled_shares, 0.0) > 0.0",
            (LANE_SEB_EDGE_STOP, station_id, event_date),
        ).fetchall():
            if sbkt:
                stopped_orphan_bkts.add(str(sbkt))
    if not out["completed_pair_b"] and out["filled_by_sub"].get(SUB_LANE_C, 0.0) <= 0.0:
        for p_gid_k, pg in pair_groups_b.items():
            if len(pg["filled_legs"]) == 1:
                b_f, info_f = next(iter(pg["filled_legs"].items()))
                b_m = pg["partner_by_bucket"].get(b_f)
                if b_m and b_m != b_f and b_m not in pg["filled_legs"] and str(b_f) not in stopped_orphan_bkts:
                    sh_f = float(info_f["shares"])
                    cost_f = float(info_f["cost_usdc"])
                    out["incomplete_pair_b"] = {
                        "pair_group_id": str(p_gid_k),
                        "filled_bucket": str(b_f),
                        "missing_bucket": str(b_m),
                        "filled_shares": sh_f,
                        "filled_cost_usdc": round(cost_f, 6),
                        "filled_price": round(cost_f / max(sh_f, 1e-9), 6),
                    }
    return out


def _cross_lane_seb_overlap(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    dedup_mode: str,
    station_open_orders: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Inspect active or filled positions in ``seb_edge_stop`` to prevent cross-lane conflicts."""
    mode = str(dedup_mode or "residual_station_day").strip().lower()
    if mode == "none":
        return {"blocked_station_day": False, "active_buckets": set()}
    active_buckets: set[str] = set()
    had_any_buy = False
    for o in station_open_orders:
        if str(o.get("lane") or "") == LANE_SEB_EDGE_STOP:
            had_any_buy = True
            bkt = str(o.get("bucket") or "").strip()
            if bkt:
                active_buckets.add(bkt)
    has_seb_eval = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='seb_edge_stop_lane_evaluation'"
        ).fetchone()
        is not None
    )
    if has_seb_eval:
        bought: dict[str, float] = {}
        sold: dict[str, float] = {}
        for act, bkt, f_sh, refusal in conn.execute(
            "SELECT action, bucket, COALESCE(filled_shares, 0.0), COALESCE(refusal, '')"
            " FROM seb_edge_stop_lane_evaluation"
            " WHERE lane=? AND station_id=? AND event_date=?",
            (LANE_SEB_EDGE_STOP, station_id, event_date),
        ).fetchall():
            b_s = str(bkt or "").strip()
            act_s = str(act or "BUY").strip().upper()
            sh = float(f_sh or 0.0)
            if act_s == "BUY":
                if sh > 0.0:
                    had_any_buy = True
                    if b_s:
                        bought[b_s] = bought.get(b_s, 0.0) + sh
                elif str(refusal or "").startswith("resting:") and b_s:
                    had_any_buy = True
                    active_buckets.add(b_s)
            elif act_s in {"SELL_STOP", "SELL_TP"} and sh > 0.0 and b_s:
                sold[b_s] = sold.get(b_s, 0.0) + sh
        for b_s, b_sh in bought.items():
            s_sh = sold.get(b_s, 0.0)
            net_sh = b_sh - s_sh
            # Unsold short-filled buys (e.g. 4.99 shares) remain active; post-exit dust (<5) is closed.
            min_active = 0.01 - 1e-9 if s_sh <= 1e-9 else (DEFAULT_MIN_ORDER_SHARES - 1e-6)
            if net_sh >= min_active:
                active_buckets.add(b_s)
    if mode == "strict_station_day" and had_any_buy:
        return {"blocked_station_day": True, "active_buckets": active_buckets}
    if mode == "residual_station_day" and active_buckets:
        return {"blocked_station_day": True, "active_buckets": active_buckets}
    if mode in {"same_bucket_resonance", "decouple_a_resonance_b", "decouple_a_yield_b"}:
        return {"blocked_station_day": False, "active_buckets": active_buckets}
    return {"blocked_station_day": False, "active_buckets": active_buckets}


def _record(conn: sqlite3.Connection, row: Mapping[str, Any]) -> dict[str, Any]:
    body = dict(row)
    body["lane"] = LANE
    body.setdefault("side", "YES")
    body.setdefault("shadow_control", 0)
    body.setdefault("sent", 0)
    body.setdefault("filled_shares", 0.0)
    body["evaluation_id"] = f"{INTENT_PREFIX}_eval_" + content_sha256({
        k: body.get(k)
        for k in (
            "lane", "sub_lane", "pair_group_id", "pair_leg_index", "station_id",
            "event_date", "evidence_hour", "bucket", "zone", "shadow_control",
            "evaluated_at_utc", "refusal", "order_intent_id",
        )
    })[:32]
    cols = ",".join(body)
    conn.execute(
        f"INSERT OR IGNORE INTO {EVALUATION_TABLE}({cols}) VALUES({','.join('?' for _ in body)})",
        tuple(body.values()),
    )
    return body


def _sync_resting_evaluations(conn: sqlite3.Connection, *, now_utc: str) -> int:
    """Sync resting Sub-lane C Maker evaluation rows with reconciled intent states."""
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='basket_target_order_intents'"
    ).fetchone() is None:
        return 0
    has_rec = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='basket_target_order_reconciliations'"
    ).fetchone() is not None
    rec_join = (
        " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id = e.order_intent_id"
        if has_rec else ""
    )
    rec_sel = "COALESCE(r.filled_size, 0.0), COALESCE(r.state, '')" if has_rec else "0.0, ''"
    rows = conn.execute(
        f"SELECT e.order_intent_id, e.shares, e.filled_shares, e.refusal, i.state, {rec_sel}"
        f" FROM {EVALUATION_TABLE} e"
        f" JOIN basket_target_order_intents i ON i.order_intent_id = e.order_intent_id"
        f"{rec_join}"
        f" WHERE e.lane=? AND e.sent=1 AND e.order_intent_id IS NOT NULL",
        (LANE,),
    ).fetchall()
    updated = 0
    for intent_id, req_shares, prev_filled_raw, cur_refusal, i_state, rec_filled, rec_state in rows:
        prev_filled = float(prev_filled_raw or 0.0)
        f_sz = float(rec_filled or 0.0)
        st = str(i_state or "")
        r_st = str(rec_state or "")
        target_filled = f_sz if f_sz > 0.0 else (float(req_shares or 0.0) if st == "filled" else 0.0)
        if target_filled > 0.0:
            is_terminal = st in {"filled", "cancelled", "failed"}
            desired_ref = None if is_terminal else "resting:PARTIAL_FILL"
            if abs(prev_filled - target_filled) > 1e-6 or cur_refusal != desired_ref:
                send = {
                    "state": "filled" if st == "filled" else ("partial_filled" if is_terminal else "resting_partial"),
                    "event_type": "FILL" if is_terminal else "PARTIAL_FILL",
                    "reason": None,
                    "matched_size": target_filled,
                    "exchange_post_started": True,
                    "at": now_utc,
                }
                conn.execute(
                    f"UPDATE {EVALUATION_TABLE} SET filled_shares=?, refusal=?, send_json=?"
                    " WHERE order_intent_id=?",
                    (target_filled, desired_ref, json.dumps(send, ensure_ascii=False, sort_keys=True), str(intent_id)),
                )
                updated += 1
        elif st in {"cancelled", "failed"} and str(cur_refusal or "").startswith("resting:"):
            ev_type = "EXPIRED" if st == "cancelled" else "FAILED"
            new_ref = "maker_expired_or_cancelled" if st == "cancelled" else "maker_failed"
            send = {
                "state": st,
                "event_type": ev_type,
                "reason": new_ref,
                "matched_size": 0.0,
                "exchange_post_started": True,
                "at": now_utc,
            }
            conn.execute(
                f"UPDATE {EVALUATION_TABLE} SET refusal=?, send_json=? WHERE order_intent_id=?",
                (new_ref, json.dumps(send, ensure_ascii=False, sort_keys=True), str(intent_id)),
            )
            updated += 1
        elif st in {"cancelled", "failed"} and (
            "UNKNOWN_POST" in str(cur_refusal or "") or cur_refusal is None
        ):
            never_placed = r_st == "resolved_not_placed"
            ev_type = "NEVER_REACHED_EXCHANGE" if never_placed else ("CANCEL_ACK" if st == "cancelled" else "FAILED")
            new_ref = f"reconciled:{st}"
            new_sent = 0 if never_placed else 1
            send = {
                "state": st,
                "event_type": ev_type,
                "reason": new_ref,
                "matched_size": 0.0,
                "exchange_post_started": not never_placed,
                "at": now_utc,
            }
            conn.execute(
                f"UPDATE {EVALUATION_TABLE} SET sent=?, refusal=?, send_json=? WHERE order_intent_id=?",
                (new_sent, new_ref, json.dumps(send, ensure_ascii=False, sort_keys=True), str(intent_id)),
            )
            updated += 1
    return updated


def _cancel_invalidated_maker_orders(
    conn: sqlite3.Connection,
    *,
    now_utc: str,
    cfg: Mapping[str, Any],
    read_inputs: Callable[[sqlite3.Connection, str, str, str], tuple[dict[str, Any] | None, str | None]] | None = None,
    cancel_client: Any = None,
) -> list[dict[str, Any]]:
    """Cancel resting Sub-lane C Maker GTD orders if temperature rebounds or excludes bucket."""
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='basket_target_order_reconciliations'"
    ).fetchone() is None:
        return []
    open_rows = conn.execute(
        "SELECT i.order_intent_id, d.station_id, d.event_date, i.bucket, i.requested_size,"
        "       i.limit_price, r.exchange_order_id, r.filled_size, r.filled_notional_usdc, i.token_id"
        " FROM basket_target_order_intents i"
        " JOIN auto_trade_decisions d ON d.decision_id = i.decision_id"
        " JOIN basket_target_order_reconciliations r ON r.order_intent_id = i.order_intent_id"
        " WHERE i.state IN ('submitted','reconcile_required')"
        "   AND r.state IN ('pending','unknown')"
        "   AND i.order_action = 'BUY'"
        "   AND json_extract(i.intent_json, '$.lane') = ?"
        "   AND json_extract(i.intent_json, '$.post_only') IN (1, 'true', true)"
        "   AND r.exchange_order_id IS NOT NULL AND r.exchange_order_id <> ''",
        (LANE,),
    ).fetchall()
    if not open_rows:
        return []

    reader = read_inputs or _latest_v10_physical_inputs
    min_keep_cool = float(cfg.get("postpeak_cancel_cooling_below_c", 0.2))
    cancelled: list[dict[str, Any]] = []
    attributed: dict[str, float] = {}
    client = cancel_client
    for intent_id, st, dt, bkt, req_sz, lpx, ex_oid, f_sz, f_not, tok_id in open_rows:
        inputs, err = reader(conn, str(st), str(dt), now_utc)
        cancel_reason = None
        if inputs is None:
            if "mos_canonical_hard_fact_superseded" in str(err or ""):
                cancel_reason = "hard_fact_superseded"
            else:
                continue
        elif str(bkt) in {str(x) for x in (inputs.get("hard_excluded_buckets") or ())}:
            cancel_reason = "dead_bucket"
        elif (
            inputs.get("cooling_from_peak_c") is not None
            and float(inputs["cooling_from_peak_c"]) < min_keep_cool - 1e-9
        ):
            cancel_reason = "rebound_warming"
        if not cancel_reason:
            continue
        try:
            from contextlib import nullcontext  # noqa: PLC0415
            from .resting_ladder_lifecycle import (  # noqa: PLC0415
                _exchange_view,
                reconcile_departed_intent,
                sync_resting_intent,
            )

            if client is None:
                import sys as _sys  # noqa: PLC0415

                _root = str(Path(__file__).resolve().parents[1])
                if _root not in _sys.path:
                    _sys.path.insert(0, _root)
                from clob_order_service_client import ClobOrderServiceClient  # noqa: PLC0415

                client = ClobOrderServiceClient(timeout_seconds=15.0)
            resp = client.cancel_order({
                "order_id": str(ex_oid),
                "idempotency_key": f"{intent_id}:cancel:{cancel_reason}",
            })
            if resp.get("ok") is not True:
                continue
            view = _exchange_view(client.lookup_exchange_order({"order_id": str(ex_oid)}))
            if view.get("status_inferred_from_not_found") or (
                not view["ok"] and view.get("error") == "clob_order_lookup_empty_response"
            ):
                if (
                    tok_id
                    and hasattr(client, "lookup_open_orders")
                    and hasattr(client, "lookup_position")
                ):
                    dep = reconcile_departed_intent(
                        conn,
                        intent={
                            "order_intent_id": str(intent_id),
                            "token_id": str(tok_id),
                            "order_action": "BUY",
                            "requested_size": float(req_sz),
                            "limit_price": float(lpx),
                            "exchange_order_id": str(ex_oid),
                            "filled_size": float(f_sz or 0.0),
                            "filled_notional_usdc": float(f_not or 0.0),
                        },
                        client=client,
                        as_of_utc=now_utc,
                        write=nullcontext,
                        attributed=attributed,
                    )
                    if dep.get("state") in {"departed_unfilled", "departed_partial", "departed_filled"}:
                        cancelled.append({
                            "order_intent_id": str(intent_id),
                            "station_id": str(st),
                            "event_date": str(dt),
                            "bucket": str(bkt),
                            "reason": cancel_reason,
                            "state": dep.get("state"),
                        })
                continue
            synced = sync_resting_intent(
                conn,
                intent={
                    "order_intent_id": str(intent_id),
                    "requested_size": float(req_sz),
                    "limit_price": float(lpx),
                    "exchange_order_id": str(ex_oid),
                    "filled_size": float(f_sz or 0.0),
                    "filled_notional_usdc": float(f_not or 0.0),
                },
                view=view,
                as_of_utc=now_utc,
                write=nullcontext,
            )
            cancelled.append({
                "order_intent_id": str(intent_id),
                "station_id": str(st),
                "event_date": str(dt),
                "bucket": str(bkt),
                "reason": cancel_reason,
                "state": synced.get("state"),
            })
        except Exception:  # noqa: BLE001
            continue
    if cancelled:
        _sync_resting_evaluations(conn, now_utc=now_utc)
    return cancelled


# ---------------------------------------------------------------------------
# Planning and execution (Sub-lane A + complementary Sub-lane B).


def sublane_a_solar_tau_upper_refusal(
    *,
    local_hour: int,
    tau: float | None,
    max_tau_a: float | None = 0.50,
    fallback_hours_a: Sequence[int] = (10, 11, 12),
) -> str | None:
    """Dimensionless solar-noon upper gate for Sub-lane A (8-15h outer window).

    - Keeps Sub-lane A strictly in the morning-to-noon solar window (``tau < 0.50``),
      seamlessly handing off afternoon hours (``tau >= 0.60``) to Sub-lane B with a
      natural solar-noon buffer ``[0.50, 0.60)``.
    - If ``tau`` is unavailable (legacy envelope/fixture), safely falls back to civil ``10-12h``.
    """
    max_t = _finite_float(max_tau_a)
    if max_t is None or max_t <= 0.0:
        return None
    tv = _finite_float(tau)
    if tv is None:
        if int(local_hour) not in {int(h) for h in fallback_hours_a}:
            return f"sublane_a_tau_missing_outside_fallback_h{int(local_hour)}"
        return None
    if tv >= max_t - 1e-9:
        return f"sublane_a_tau_too_late:{tv:.3f}>={max_t:.2f}"
    return None


def sublane_a_cold_shift_solar_tau_refusal(
    *,
    zone: int,
    local_hour: int,
    tau: float | None,
    min_tau_neg_a: float | None = 0.25,
    fallback_min_hour_neg_a: int = 11,
    overnight_locked: bool = False,
) -> str | None:
    """Asymmetric early-morning solar-progress guard for Sub-lane A cold shifts (``z < 0``, A1a)."""
    if int(zone) >= 0 or overnight_locked:
        return None
    min_t = _finite_float(min_tau_neg_a)
    if min_t is None or min_t <= 0.0:
        return None
    tv = _finite_float(tau)
    if tv is None:
        if int(local_hour) < int(fallback_min_hour_neg_a):
            return f"cold_shift_tau_missing_before_h{int(fallback_min_hour_neg_a)}"
        return None
    if tv < min_t - 1e-9:
        return f"cold_shift_tau_too_early:{tv:.3f}<{min_t:.2f}"
    return None


def bucket_upper_settlement_boundary_c(
    geometry: Mapping[str, Any] | None,
    bucket: str,
) -> float | None:
    """Resolve finite upper settlement boundary (degC) of ``bucket`` from canonical geometry.

    Returns ``None`` when ``bucket`` is an open-upper-tail bucket (e.g. ``>= X``) or geometry
    cannot resolve ``bucket``. Never hardcodes 1 degC / 2 degF bucket widths.
    """
    if not isinstance(geometry, Mapping) or not bucket:
        return None
    ordered_raw = geometry.get("ordered_buckets")
    if isinstance(ordered_raw, Sequence) and not isinstance(ordered_raw, (str, bytes)):
        ordered = [str(x) for x in ordered_raw]
        if bucket in ordered:
            idx = ordered.index(bucket)
            _, upper_open = _open_ends(geometry, ordered)
            if idx == len(ordered) - 1 and upper_open:
                return None
            shi = geometry.get("shi")
            if isinstance(shi, Sequence) and idx < len(shi):
                hi_v = _finite_float(shi[idx])
                if hi_v is not None:
                    return float(hi_v)
    ivs = geometry.get("bucket_intervals_c")
    if isinstance(ivs, Mapping) and bucket in ivs:
        pair = ivs.get(bucket)
        if isinstance(pair, Sequence) and len(pair) >= 2 and pair[1] is not None:
            hi_iv = _finite_float(pair[1])
            if hi_iv is not None:
                return float(hi_iv)
    return None


def sublane_a_cold_upper_cushion_refusal(
    *,
    zone: int,
    bucket: str,
    geometry: Mapping[str, Any] | None,
    mu_fut_c: float | None,
    sigma_fut_c: float | None,
    cushion_sigma_k: float | None,
    overnight_locked: bool = False,
) -> str | None:
    """Volatility-adaptive upper +0.5 settlement-boundary safety cushion for Sub-lane A cold shifts (``z < 0``).

    Enforces ``(hi_c - mu_fut_c) >= cushion_sigma_k * max(0.15, sigma_fut_c)`` using the untruncated
    Stage-A physical center ``mu_fut_c`` (pure ``P_seb`` physics, zero ``P1`` double-counting, immune
    to lower dead-bucket truncation pileup). Exempts warm shifts (``z > 0``) and overnight frontal
    peak-locked trajectories.
    """
    if int(zone) >= 0 or overnight_locked:
        return None
    k_val = _finite_float(cushion_sigma_k)
    if k_val is None or k_val <= 0.0:
        return None
    hi_c = bucket_upper_settlement_boundary_c(geometry, str(bucket))
    if hi_c is None:
        return None
    mu_val = _finite_float(mu_fut_c)
    sf_val = _finite_float(sigma_fut_c)
    if mu_val is None or sf_val is None or sf_val <= 0.0:
        return "cold_upper_cushion_inputs_missing"
    eff_sig = max(0.15, float(sf_val))
    cush_sig = (float(hi_c) - float(mu_val)) / eff_sig
    if cush_sig < float(k_val) - 1e-9:
        return f"cold_upper_cushion_thin:{cush_sig:+.2f}sig<{float(k_val):.2f}sig"
    return None


def sublane_a_wind_forcing_refusal(
    *,
    zone: int,
    bucket: str,
    ordered_buckets: Sequence[str],
    mkt_mode_bucket: str | None = None,
    mkt_mode_idx: int | None = None,
    wind_forcing_c: float | None = None,
    wind_oppose_tolerance_c: float = 0.0,
) -> str | None:
    """Canonical Pack-B S1-8 wind-forcing direction guard shared by live runtime & L2 replay judge.

    Aligns wind direction to the bet direction relative to market mode (`mkt_mode_bucket`),
    falling back to `sign(zone)` when `bucket == mkt_mode_bucket` or market mode is unresolved.
    """
    wf = _finite_float(wind_forcing_c)
    if wf is None:
        return None
    tol = float(_finite_float(wind_oppose_tolerance_c) or 0.0)
    ord_w = [str(x) for x in ordered_buckets]
    mkt_b = str(mkt_mode_bucket or "")
    if not mkt_b and mkt_mode_idx is not None and 0 <= int(mkt_mode_idx) < len(ord_w):
        mkt_b = ord_w[int(mkt_mode_idx)]
    b_str = str(bucket or "")
    if b_str in ord_w and mkt_b in ord_w and b_str != mkt_b:
        wind_dir = 1 if ord_w.index(b_str) > ord_w.index(mkt_b) else -1
    else:
        wind_dir = 1 if int(zone) > 0 else (-1 if int(zone) < 0 else 0)
    if (wind_dir > 0 and float(wf) < -tol - 1e-12) or (wind_dir < 0 and float(wf) > tol + 1e-12):
        return f"wind_forcing_opposes:{float(wf):+.2f}_vs_dir{wind_dir:+d}"
    return None


def sublane_a_recycle_friction_per_share(*, tick_size: Any) -> float:
    """Per-share `0.999` certain-win recycle friction (`1 - RECYCLE_PRICE` on `0.001`-tick books, `0.0` on `0.01`-tick)."""
    from .certain_win_recycle import RECYCLE_PRICE  # noqa: PLC0415

    tk = _finite_float(tick_size)
    if tk is not None and 0.0 < float(tk) <= 0.001 + 1e-9:
        return round(1.0 - float(RECYCLE_PRICE), 6)
    return 0.0


def is_bounded_finite_bucket(
    geometry: Mapping[str, Any] | None,
    bucket: str,
) -> bool:
    """Return True iff ``bucket`` has finite lower AND finite upper settlement bounds (not ``<=X`` or ``>=Y``)."""
    if not isinstance(geometry, Mapping) or not bucket:
        return False
    ordered_raw = geometry.get("ordered_buckets")
    if isinstance(ordered_raw, Sequence) and not isinstance(ordered_raw, (str, bytes)):
        ordered = [str(x) for x in ordered_raw]
        if bucket in ordered:
            idx = ordered.index(bucket)
            lo_open, hi_open = _open_ends(geometry, ordered)
            if (idx == 0 and lo_open) or (idx == len(ordered) - 1 and hi_open):
                return False
    ivs = geometry.get("bucket_intervals_c")
    if isinstance(ivs, Mapping) and bucket in ivs:
        pair = ivs.get(bucket)
        if isinstance(pair, Sequence) and len(pair) >= 2:
            return _finite_float(pair[0]) is not None and _finite_float(pair[1]) is not None
    return False


def sublane_a_open_tail_bucket_refusal(
    *,
    geometry: Mapping[str, Any] | None,
    bucket: str,
    forbid_open_tail_bucket_a: bool = False,
) -> str | None:
    """0-DOF open-tail exclusion for Sub-lane A: requires finite lower and upper settlement bounds."""
    if not forbid_open_tail_bucket_a:
        return None
    if not is_bounded_finite_bucket(geometry, str(bucket)):
        return f"target_is_open_tail_bucket:{bucket}"
    return None


def resolve_sublane_a_variance_precision_ratio(
    *,
    reading: Mapping[str, Any],
    sigma_fut_c: float | None,
    enable_ratio: bool,
    cap_at_bucket_width: bool = False,
    geometry: Mapping[str, Any] | None = None,
) -> float:
    """Resolve active Sub-lane A ``g_prec`` (``I-1b`` when ``cap_at_bucket_width=True``, else ``I-1a``)."""
    if not enable_ratio:
        return 1.0
    if cap_at_bucket_width:
        pre_i1b = _finite_float(reading.get("p0_variance_precision_ratio_i1b"))
        if pre_i1b is not None:
            return float(pre_i1b)
        bw = _finite_float(reading.get("bucket_width_c"))
        if bw is None and isinstance(geometry, Mapping):
            parsed = _geometry_width_and_centers(geometry)
            if parsed is not None:
                bw = float(parsed[2])
        v0 = _finite_float(reading.get("p0_var_c2"))
        if v0 is not None and bw is not None:
            return p0_intraday_variance_precision_ratio(
                v0,
                _finite_float(sigma_fut_c),
                bucket_width_c=bw,
                cap_at_bucket_width=True,
            )
    pre_i1a = _finite_float(reading.get("p0_variance_precision_ratio"))
    return float(pre_i1a) if pre_i1a is not None else 1.0


def sublane_a_shift_horizon_refusal(
    *,
    zone: int,
    hours_to_peak: float | None,
    max_h2p_pos_a: float | None = None,
    max_h2p_neg_a: float | None = None,
    local_hour: int | None = None,
    overnight_locked: bool = False,
    fallback_hours_a: Sequence[int] = (10, 11, 12),
) -> str | None:
    """Asymmetric causal ``hours_to_peak`` readiness guard for Sub-lane A (zero hardcoded clock)."""
    if int(zone) == 0 or overnight_locked:
        return None
    cap_active = (
        (_finite_float(max_h2p_pos_a) or 0.0) > 0.0
        if int(zone) > 0
        else (_finite_float(max_h2p_neg_a) or 0.0) > 0.0
    )
    if not cap_active:
        return None
    h2p = _finite_float(hours_to_peak)
    if h2p is None:
        if local_hour is not None and int(local_hour) not in {int(h) for h in fallback_hours_a}:
            return f"shift_h2p_missing_outside_fallback_h{int(local_hour)}"
        return None
    if int(zone) > 0:
        cap_pos = float(_finite_float(max_h2p_pos_a))
        if h2p > cap_pos + 1e-9:
            return f"warm_shift_h2p_too_early:{h2p:.2f}>{cap_pos:.2f}"
        return None
    cap_neg = float(_finite_float(max_h2p_neg_a))
    if h2p > cap_neg + 1e-9:
        return f"cold_shift_h2p_too_early:{h2p:.2f}>{cap_neg:.2f}"
    return None


def sublane_a_required_edge(
    *,
    tau: float | None,
    ev_hour: int,
    first_h_for_edge: int,
    cfg: Mapping[str, Any],
    price: float | None = None,
) -> float:
    """Required net edge for Sub-lane A: 1-DOF Kelly floor ``min_kelly_f_a * (1 - price)``
    (FINAL_ALL3) when configured, floored against any explicit ``min_seb_edge_a`` / legacy ramp."""
    base_e = float(cfg.get("min_seb_edge_a", 0.0) or 0.0)
    k_tau = _finite_float(cfg.get("tau_edge_k_a"))
    tv = _finite_float(tau)
    if k_tau is not None and k_tau > 0.0 and tv is not None:
        mat_tau = float(_finite_float(cfg.get("tau_mature_a")) or 0.25)
        legacy_req = round(base_e + float(k_tau) * max(0.0, mat_tau - tv), 6)
    elif cfg.get("min_seb_edge_10h_a") is not None and int(ev_hour) <= int(first_h_for_edge):
        legacy_req = float(cfg.get("min_seb_edge_10h_a") or 0.0)
    else:
        legacy_req = base_e
    kelly_f = _finite_float(cfg.get("min_kelly_f_a"))
    px = _finite_float(price)
    if kelly_f is not None and kelly_f > 0.0 and px is not None and 0.0 < px < 1.0:
        kelly_req = round(float(kelly_f) * (1.0 - float(px)), 6)
        return round(max(legacy_req, kelly_req), 6)
    return round(legacy_req, 6)


def sublane_b_solar_tau_refusal(
    *,
    local_hour: int,
    tau: float | None,
    min_tau_b: float | None = 0.60,
    hours_to_peak: float | None = None,
    near_peak_tau_b: float | None = 0.45,
    near_peak_h2p_b: float | None = None,
    fallback_hours_b: Sequence[int] = (14, 15, 16),
) -> str | None:
    """Dimensionless afternoon / near-peak physical phase gate for Sub-lane B (zero hardcoded clock).

    - Opens when ``tau >= min_tau_b`` (e.g. ``0.58``), OR in the near-peak entangled phase
      ``tau >= near_peak_tau_b`` (``0.45``) AND ``hours_to_peak <= near_peak_h2p_b`` (``1.5h``).
    - If ``tau`` is unavailable (legacy envelope/fixture), safely falls back to civil ``14-16h``.
    """
    min_t = _finite_float(min_tau_b)
    if min_t is None or min_t <= 0.0:
        return None
    tv = _finite_float(tau)
    if tv is None:
        if int(local_hour) not in {int(h) for h in fallback_hours_b}:
            return f"sublane_b_tau_missing_outside_fallback_h{int(local_hour)}"
        return None
    if tv >= min_t - 1e-9:
        return None
    np_h2p = _finite_float(near_peak_h2p_b)
    np_tau = _finite_float(near_peak_tau_b)
    h2p = _finite_float(hours_to_peak)
    if (
        np_h2p is not None
        and np_tau is not None
        and h2p is not None
        and tv >= np_tau - 1e-9
        and h2p <= np_h2p + 1e-9
    ):
        return None
    return f"sublane_b_tau_too_early:{tv:.3f}<{min_t:.2f}"


def select_entangled_pair_b(
    *,
    ordered: Sequence[str],
    rows_by_bucket: Mapping[str, Mapping[str, Any]],
    registry_rows: Mapping[str, Mapping[str, Any]],
    p1_probs: Mapping[str, float] | None,
    seb_probs: Mapping[str, float] | None,
    hard_excluded_buckets: Collection[str],
    min_live_idx: int,
    stake_b: float,
    cfg: Mapping[str, Any],
) -> dict[str, Any]:
    """Select the genuinely entangled adjacent live bucket pair ``(b1, b2)`` for Sub-lane B.

    Scans all adjacent live pairs ``(k, k+1)`` from ``min_live_idx`` upward:
    - Allows bypassing a dying lower-bound ``b0`` when cumulative bypassed lower alive mass
      ``<= max_bypassed_b0_mass_b`` (``0.22``);
    - Enforces live entanglement on BOTH legs: ``min(ask1, ask2) >= afternoon_min_leg_ask`` (``0.15``),
      ``min(ask1, ask2) / max(ask1, ask2) >= min_entangle_ratio_b`` (``0.20``), and dual-model leg
      conviction ``min(P1, P_seb) >= min_leg_prob_b`` (``0.12``);
    - Sizes via ``dual_bucket_equal_payout_take`` and verifies share-weighted dual-model expected ROI.
    """
    ord_list = [str(x) for x in ordered]
    hard_set = {str(x) for x in (hard_excluded_buckets or ())}
    K = len(ord_list)
    min_leg_ask = float(cfg.get("afternoon_min_leg_ask", 0.15))
    min_ratio = float(_finite_float(cfg.get("min_entangle_ratio_b")) or 0.0)
    min_leg_prob = float(_finite_float(cfg.get("min_leg_prob_b")) or 0.0)
    max_b0_bypass_raw = _finite_float(cfg.get("max_bypassed_b0_mass_b"))
    if max_b0_bypass_raw is not None:
        max_b0_bypass = float(max_b0_bypass_raw)
    elif bool(cfg.get("require_lower_bound_locked_b", True)):
        max_b0_bypass = 0.22
    else:
        max_b0_bypass = 1.0
    max_upper_prob = _finite_float(cfg.get("max_upper_tail_prob_b"))
    forbid_cold_underdog = bool(cfg.get("forbid_cold_underdog_b", False))
    min_edge_b = float(cfg.get("min_seb_pair_edge_b", 0.04) or 0.0)
    min_kelly_f_b = float(_finite_float(cfg.get("min_kelly_f_b")) or 0.0)
    max_pair_cost = float(cfg.get("afternoon_max_pair_cost", 0.86))
    eff_max_leg = max(float(cfg.get("afternoon_max_leg_notional_usdc", 4.5)), round(float(stake_b) * 1.25, 2))
    eff_max_pair = max(float(cfg.get("afternoon_max_pair_notional_usdc", 5.5)), round(float(stake_b) * 1.50, 2))

    pure_p1_b = bool(cfg.get("use_pure_p1_b", False))
    has_p1 = isinstance(p1_probs, Mapping) and bool(p1_probs)
    has_seb = (not pure_p1_b) and isinstance(seb_probs, Mapping) and bool(seb_probs)
    mass_src = p1_probs if has_p1 else (seb_probs if has_seb else None)

    best_ok: tuple[float, str, str, dict[str, Any]] | None = None
    best_ref: tuple[tuple[int, float, float], str, str | None, float | None, str] | None = None
    default_b1 = ord_list[min_live_idx] if 0 <= min_live_idx < K else (ord_list[0] if ord_list else "")
    default_b2: str | None = ord_list[min_live_idx + 1] if (min_live_idx + 1) < K else None

    def _record_refusal(stage: int, tie1: float, tie2: float, rb1: str, rb2: str | None, rcsum: float | None, reason: str) -> None:
        nonlocal best_ref
        key = (int(stage), float(tie1), float(tie2))
        if best_ref is None or key > best_ref[0]:
            best_ref = (key, rb1, rb2, rcsum, reason)

    for k in range(max(0, int(min_live_idx)), K - 1):
        b1, b2 = ord_list[k], ord_list[k + 1]
        if b1 in hard_set or b2 in hard_set:
            continue

        r1, r2 = rows_by_bucket.get(b1), rows_by_bucket.get(b2)
        q1, q2 = yes_quote(r1), yes_quote(r2)
        a1, a2 = _finite_float(q1.get("ask")), _finite_float(q2.get("ask"))
        bb1, bb2 = _finite_float(q1.get("bid")), _finite_float(q2.get("bid"))
        if a1 is None or a2 is None:
            _record_refusal(1, float(a1 or a2 or 0.0), -float(k), b1, b2, None, "pair_leg_no_ask")
            continue
        lo_a, hi_a = min(a1, a2), max(a1, a2)
        csum_raw = round(a1 + a2, 6)
        if lo_a < min_leg_ask - 1e-9:
            _record_refusal(2, lo_a, csum_raw, b1, b2, csum_raw, f"pair_leg_ask_low:{lo_a:.3f}<{min_leg_ask:.3f}")
            continue
        if hi_a > 0.0 and (lo_a / hi_a) < min_ratio - 1e-9:
            _record_refusal(3, lo_a / hi_a, csum_raw, b1, b2, csum_raw, f"pair_entangle_ratio_low:{lo_a/hi_a:.3f}<{min_ratio:.2f}")
            continue
        if bb1 is None or bb2 is None:
            _record_refusal(4, csum_raw, -float(k), b1, b2, csum_raw, "pair_no_bid")
            continue
        max_sp_sum_b = _finite_float(cfg.get("max_pair_spread_sum_b"))
        sp1_b, sp2_b = round(a1 - bb1, 6), round(a2 - bb2, 6)
        sp_sum_b = round(sp1_b + sp2_b, 6)
        if max_sp_sum_b is not None and max_sp_sum_b > 0.0 and sp_sum_b > float(max_sp_sum_b) + 1e-9:
            _record_refusal(4, -sp_sum_b, csum_raw, b1, b2, csum_raw, f"pair_spread_too_wide:{sp_sum_b:.3f}>{float(max_sp_sum_b):.3f}")
            continue
        max_leg_sp_b = _finite_float(cfg.get("max_leg_spread_b"))
        max_leg_sp_obs = max(sp1_b, sp2_b)
        if max_leg_sp_b is not None and max_leg_sp_b > 0.0 and max_leg_sp_obs > float(max_leg_sp_b) + 1e-9:
            _record_refusal(4, -max_leg_sp_obs, csum_raw, b1, b2, csum_raw, f"pair_leg_spread_too_wide:{max_leg_sp_obs:.3f}>{float(max_leg_sp_b):.3f}")
            continue

        if k > int(min_live_idx) and isinstance(mass_src, Mapping):
            bypassed_mass = sum(
                float(_finite_float(mass_src.get(ord_list[j])) or 0.0)
                for j in range(int(min_live_idx), k)
                if ord_list[j] not in hard_set
            )
            if bypassed_mass > max_b0_bypass + 1e-9:
                _record_refusal(
                    4,
                    csum_raw,
                    -bypassed_mass,
                    b1,
                    b2,
                    csum_raw,
                    f"pair_lower_bound_unlocked:{b1}_gt_{ord_list[min_live_idx]}",
                )
                continue

        if min_leg_prob > 0.0 and (has_p1 or has_seb):
            p1_1 = float(_finite_float(p1_probs.get(b1)) or 0.0) if has_p1 else 1.0
            p1_2 = float(_finite_float(p1_probs.get(b2)) or 0.0) if has_p1 else 1.0
            ps_1 = float(_finite_float(seb_probs.get(b1)) or 0.0) if has_seb else 1.0
            ps_2 = float(_finite_float(seb_probs.get(b2)) or 0.0) if has_seb else 1.0
            min_p = min(p1_1, p1_2, ps_1, ps_2)
            if min_p < min_leg_prob - 1e-9:
                _record_refusal(5, min_p, csum_raw, b1, b2, csum_raw, f"pair_leg_prob_low:{min_p:.3f}<{min_leg_prob:.2f}")
                continue

        # S4 symmetric upper warming-tail lock: never buy `[b0, b1]` while upper buckets `k > k+1`
        # still hold substantial warming probability (`> max_upper_tail_prob_b`) or price >= cold leg `a1`.
        if max_upper_prob is not None and max_upper_prob < 1.0 and (has_p1 or has_seb):
            up_p1 = (
                sum(float(_finite_float(p1_probs.get(ord_list[j])) or 0.0) for j in range(k + 2, K) if ord_list[j] not in hard_set)
                if has_p1
                else 0.0
            )
            up_ps = (
                sum(float(_finite_float(seb_probs.get(ord_list[j])) or 0.0) for j in range(k + 2, K) if ord_list[j] not in hard_set)
                if has_seb
                else 0.0
            )
            up_max = max(up_p1, up_ps)
            if up_max > max_upper_prob + 1e-9:
                _record_refusal(6, -up_max, csum_raw, b1, b2, csum_raw, f"pair_upper_tail_prob_high:{up_max:.3f}>{max_upper_prob:.2f}")
                continue

        if forbid_cold_underdog:
            up_asks = [
                a_up
                for j in range(k + 2, K)
                if ord_list[j] not in hard_set
                and (a_up := _finite_float(yes_quote(rows_by_bucket.get(ord_list[j])).get("ask"))) is not None
            ]
            max_up_ask = max(up_asks) if up_asks else 0.0
            if max_up_ask >= a1 - 1e-9:
                _record_refusal(6, -(max_up_ask - a1), csum_raw, b1, b2, csum_raw, f"pair_cold_underdog_upper_hot:{max_up_ask:.3f}>={a1:.3f}")
                continue

        m1, m2 = registry_rows.get(b1) or {}, registry_rows.get(b2) or {}
        pt = dual_bucket_equal_payout_take(
            r1,
            r2,
            stake_b,
            tick_size_1=m1.get("tick_size") or (r1 or {}).get("price_tick_size"),
            tick_size_2=m2.get("tick_size") or (r2 or {}).get("price_tick_size"),
            min_shares_1=float(_finite_float(m1.get("min_size")) or DEFAULT_MIN_ORDER_SHARES),
            min_shares_2=float(_finite_float(m2.get("min_size")) or DEFAULT_MIN_ORDER_SHARES),
            walk_ticks=int(cfg.get("walk_ticks_b", 1)),
            max_pair_cost=max_pair_cost,
            min_leg_ask=min_leg_ask,
            min_leg_depth_usdc=float(cfg.get("afternoon_min_leg_depth_usdc", 2.0)),
            max_leg_notional_usdc=eff_max_leg,
            max_pair_notional_usdc=eff_max_pair,
        )
        if pt.get("refusal"):
            pt_csum = _finite_float(pt.get("pair_cost_sum"))
            _record_refusal(7, -(pt_csum if pt_csum is not None else csum_raw), lo_a, b1, b2, pt_csum if pt_csum is not None else csum_raw, str(pt["refusal"]))
            continue

        pair_csum = float(pt["pair_cost_sum"])
        tot_c = float(pt["total_cost_usdc"])
        sh1, sh2 = float(pt["legs"][0]["shares"]), float(pt["legs"][1]["shares"])
        can_eval_ev = (has_p1 if pure_p1_b else has_seb) and (min_edge_b > 0.0 or min_kelly_f_b > 0.0)
        if can_eval_ev:
            if pure_p1_b:
                p1_1v = float(_finite_float(p1_probs.get(b1)) or 0.0)
                p1_2v = float(_finite_float(p1_probs.get(b2)) or 0.0)
                min_pair_p = p1_1v + p1_2v
                seb_pair_p = min_pair_p
                ev_min = sh1 * p1_1v + sh2 * p1_2v
            else:
                ps1_v = float(_finite_float(seb_probs.get(b1)) or 0.0)
                ps2_v = float(_finite_float(seb_probs.get(b2)) or 0.0)
                seb_pair_p = ps1_v + ps2_v
                ev_seb = sh1 * ps1_v + sh2 * ps2_v
                if has_p1:
                    p1_1v = float(_finite_float(p1_probs.get(b1)) or 0.0)
                    p1_2v = float(_finite_float(p1_probs.get(b2)) or 0.0)
                    ev_p1 = sh1 * p1_1v + sh2 * p1_2v
                    ev_min = min(ev_seb, ev_p1)
                    min_pair_p = min(seb_pair_p, p1_1v + p1_2v)
                else:
                    ev_min = ev_seb
                    min_pair_p = seb_pair_p
            if min_kelly_f_b > 0.0:
                need_kelly_edge = round(min_kelly_f_b * max(0.0, 1.0 - pair_csum), 6)
                if (min_pair_p - pair_csum) < need_kelly_edge - 1e-9:
                    _record_refusal(
                        8,
                        min_pair_p - pair_csum,
                        min_pair_p,
                        b1,
                        b2,
                        pair_csum,
                        f"pair_kelly_edge_low:{min_pair_p - pair_csum:.3f}<{need_kelly_edge:.3f}",
                    )
                    continue
            elif seb_pair_p < pair_csum + min_edge_b - 1e-12:
                _record_refusal(
                    8,
                    seb_pair_p - pair_csum,
                    seb_pair_p,
                    b1,
                    b2,
                    pair_csum,
                    f"seb_pair_edge_low:{seb_pair_p:.3f}<{pair_csum + min_edge_b:.3f}",
                )
                continue
            if min_edge_b > 0.0 and (tot_c <= 0.0 or ev_min < tot_c * (1.0 + min_edge_b) - 1e-9):
                exp_roi_f = (ev_min / tot_c - 1.0) if tot_c > 0.0 else -1.0
                _record_refusal(
                    8,
                    exp_roi_f,
                    min_pair_p,
                    b1,
                    b2,
                    pair_csum,
                    f"pair_share_ev_low:{exp_roi_f:+.3f}<{min_edge_b:+.3f}",
                )
                continue
            exp_roi = (ev_min / tot_c) - 1.0
            score = exp_roi + 0.05 * min_pair_p
        else:
            score = (1.0 / max(pair_csum, 0.05)) - 1.0

        if best_ok is None or score > best_ok[0]:
            best_ok = (score, b1, b2, pt)

    if best_ok is not None:
        return {
            "selected": True,
            "b1_name": best_ok[1],
            "b2_name": best_ok[2],
            "pair_take": best_ok[3],
            "refusal": None,
        }
    if best_ref is not None:
        _, ref_b1, ref_b2, ref_csum, ref_reason = best_ref
        return {
            "selected": False,
            "b1_name": ref_b1,
            "b2_name": ref_b2,
            "pair_take": None,
            "pair_cost_sum": ref_csum,
            "refusal": ref_reason,
        }
    return {
        "selected": False,
        "b1_name": default_b1,
        "b2_name": default_b2,
        "pair_take": None,
        "pair_cost_sum": None,
        "refusal": "entangled_pair_unavailable",
    }


def plan_obs_vs_fc_shift(
    target_conn: sqlite3.Connection,
    canonical_conn: sqlite3.Connection | None,
    *,
    now_utc: str,
    cfg: Mapping[str, Any],
    gate: Admission,
    manifest_root: Callable[[], Mapping[str, Any] | None],
    read_inputs: Callable[[sqlite3.Connection, str, str, str], tuple[dict[str, Any] | None, str | None]] | None = None,
    only_scopes: set[tuple[str, str]] | None = None,
    sub_lanes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Evaluate station-days across Sub-lane A (morning P_seb shift), Sub-lane B (afternoon Pure-P1 auxiliary 2B), & Sub-lane C."""
    now = _utc(now_utc)
    hours_a = {int(h) for h in (cfg.get("entry_local_hours_a") or (8, 9, 10, 11, 12, 13, 14, 15))}
    hours_b = {int(h) for h in (cfg.get("entry_local_hours_b") or (12, 13, 14, 15, 16, 17, 18))}
    hours_c = {int(h) for h in (cfg.get("entry_local_hours_c") or (14, 15, 16, 17))}
    allowed_units_a = {
        str(u).strip().upper()
        for u in (cfg.get("allowed_units_a") or ())
        if str(u).strip()
    }
    allowed_sub_lanes = _normalize_sub_lanes(sub_lanes)
    enable_a = bool(cfg.get("enable_sub_lane_a", True)) and (allowed_sub_lanes is None or SUB_LANE_A in allowed_sub_lanes)
    enable_b = bool(cfg.get("enable_sub_lane_b", True)) and (allowed_sub_lanes is None or SUB_LANE_B in allowed_sub_lanes)
    enable_c = bool(cfg.get("enable_sub_lane_c", False)) and (allowed_sub_lanes is None or SUB_LANE_C in allowed_sub_lanes)
    dedup_mode = str(cfg.get("dedup_mode") or "residual_station_day").strip().lower()
    live_zones_a = {int(z) for z in (cfg.get("live_zones_a") or (-2, -1, 1, 2))}
    raw_zones_b = cfg.get("live_zones_b")
    live_zones_b = {int(z) for z in ((0,) if raw_zones_b is None else raw_zones_b)}
    record_zone_zero = bool(cfg.get("record_zone_zero_control", True))
    stake = float(cfg["stake_usdc"])
    stake_a = float(cfg["stake_usdc_a"]) if cfg.get("stake_usdc_a") is not None else stake
    stake_b = float(cfg["stake_usdc_b"]) if cfg.get("stake_usdc_b") is not None else stake
    fee_rate = float(cfg.get("taker_fee_rate", 0.0))
    daily_cap = float(cfg["max_daily_cost_usdc"])
    budget_left_by_day: dict[str, float] = {}
    cash_reserved_usdc = 0.0

    def _budget_left(ev_day: str) -> float:
        if ev_day not in budget_left_by_day:
            budget_left_by_day[ev_day] = daily_cap - lane_cost_today(
                target_conn, now_utc=now_utc, event_date=ev_day
            )
        return budget_left_by_day[ev_day]
    thresholds_bc = {
        "heavy_neg": float(cfg.get("heavy_neg_threshold", -1.60)),
        "mod_neg": float(cfg.get("mod_neg_threshold", -0.55)),
        "mod_pos": float(cfg.get("mod_pos_threshold", 0.85)),
        "heavy_pos": float(cfg.get("heavy_pos_threshold", 1.50)),
    }
    thresholds_a = {
        "heavy_neg": float(cfg.get("heavy_neg_threshold_a", thresholds_bc["heavy_neg"])),
        "mod_neg": float(cfg.get("mod_neg_threshold_a", thresholds_bc["mod_neg"])),
        "mod_pos": float(cfg.get("mod_pos_threshold_a", thresholds_bc["mod_pos"])),
        "heavy_pos": float(cfg.get("heavy_pos_threshold_a", thresholds_bc["heavy_pos"])),
    }
    baseline_a = str(cfg.get("baseline_a") or "p0_mu_bucket").strip().lower()
    threshold_mode_a = str(cfg.get("threshold_mode_a") or "sigma_fut_v1").strip().lower()
    sigma_buffer_mod_a = float(cfg.get("sigma_buffer_mod_a", 0.15))
    sigma_buffer_heavy_neg_a = float(cfg.get("sigma_buffer_heavy_neg_a", 0.55))
    raw_sigma_clip = cfg.get("sigma_tilde_clip_a")
    sigma_tilde_clip_a = (
        (float(raw_sigma_clip[0]), float(raw_sigma_clip[1]))
        if isinstance(raw_sigma_clip, Sequence) and not isinstance(raw_sigma_clip, (str, bytes)) and len(raw_sigma_clip) >= 2
        else (0.55, 1.60)
    )
    reader = read_inputs or _latest_v10_physical_inputs

    plans: list[dict[str, Any]] = []
    evaluations: list[dict[str, Any]] = []
    shadow_controls = 0
    skipped: dict[str, int] = {}

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    fok_retry_sec = float(cfg.get("fok_retry_seconds", 5.0))
    all_scopes = _active_v10_scopes(
        target_conn,
        now_utc=now_utc,
        lookback_days=int(cfg.get("lookback_days", 1)),
        only_scopes=only_scopes,
    )
    for station, day, tz in all_scopes:
        try:
            zone_info = ZoneInfo(tz)
            if settlement_day_state(day, as_of_utc=now_utc, settlement_timezone=tz).get("state") != "open":
                skip("settlement_day_closed")
                continue
            hours = float(hours_to_settlement(day, as_of_utc=now_utc, settlement_timezone=tz))
        except Exception:  # noqa: BLE001
            skip("settlement_day_unknown")
            continue

        local_now = now.astimezone(zone_info)
        if local_now.date().isoformat() != day:
            skip("outside_window")
            continue
        enable_tau_a = bool(cfg.get("enable_morning_solar_tau_gate_a", True))
        base_min_h_a = min(hours_a) if hours_a else 10
        base_max_h_a = max(hours_a) if hours_a else 12
        shifted_cap_h_a = base_max_h_a + 1
        h10_tau_shifted = False
        resolved_h_start_a: int | None = base_min_h_a
        past_preloaded: dict[str, Any] | None = None
        in_a = enable_a and local_now.hour in hours_a
        in_b = enable_b and local_now.hour in hours_b
        in_c = enable_c and local_now.hour in hours_c
        if (
            enable_a
            and enable_tau_a
            and not in_a
            and not in_c
            and int(local_now.hour) == shifted_cap_h_a
            and shifted_cap_h_a > base_max_h_a
        ):
            unit_ok = True
            if allowed_units_a:
                st_unit_pre = _station_settlement_unit(
                    target_conn, canonical_conn, station_id=station, event_date=day
                )
                if st_unit_pre is None:
                    skip("settlement_unit_unresolved")
                    continue
                if st_unit_pre not in allowed_units_a:
                    unit_ok = False
            if unit_ok:
                past_preloaded = _history(target_conn, station, day)
                if not (past_preloaded["filled_live"] > 0.0 or past_preloaded["ledger_filled"]):
                    h_st_13, eff_hrs_13 = _resolve_sublane_a_dynamic_schedule_as_of(
                        target_conn,
                        station_id=station,
                        event_date=day,
                        at_utc=now_utc,
                        hours_a=hours_a,
                        hours_b=hours_b,
                        hours_c=hours_c,
                        past=past_preloaded,
                    )
                    if h_st_13 is not None and shifted_cap_h_a in eff_hrs_13:
                        in_a = True
                        h10_tau_shifted = True
                        resolved_h_start_a = h_st_13
                        window_hours_shifted = eff_hrs_13
        if in_a and allowed_units_a and not h10_tau_shifted:
            st_unit = _station_settlement_unit(
                target_conn, canonical_conn, station_id=station, event_date=day
            )
            if st_unit is None:
                skip("settlement_unit_unresolved")
                continue
            if st_unit not in allowed_units_a:
                if in_b or in_c:
                    in_a = False
                else:
                    skip(f"unit_excluded_a:{st_unit}")
                    continue
        if in_a:
            sub_lane = SUB_LANE_A
            window_hours = window_hours_shifted if h10_tau_shifted else hours_a
        elif in_b or in_c:
            sub_lane = SUB_LANE_B if in_b else SUB_LANE_C
            window_hours = (hours_b if in_b else set()) | (hours_c if in_c else set())
        else:
            skip("outside_window")
            continue

        # Complementary station-day cap: at most 1 filled entry across A + B,
        # except when allow_b_after_dead_a=True and an earlier Sub-lane A bucket
        # has become physically dead (hard_excluded_buckets), unlocking afternoon B.
        past = past_preloaded if past_preloaded is not None else _history(target_conn, station, day)
        has_any_fill = bool(past["filled_live"] > 0.0 or past["ledger_filled"])
        pending_dead_a_check = False
        completing_pair_b: dict[str, Any] | None = None
        if has_any_fill:
            inc_b = past.get("incomplete_pair_b")
            non_a_filled = bool(
                past["filled_by_sub"].get(SUB_LANE_B, 0.0) > 0.0
                or past["filled_by_sub"].get(SUB_LANE_C, 0.0) > 0.0
                or past["non_a_ledger_filled"]
            )
            if (
                inc_b is not None
                and not past.get("completed_pair_b")
                and past["filled_by_sub"].get(SUB_LANE_C, 0.0) <= 0.0
                and in_b
            ):
                in_a = False
                in_c = False
                sub_lane = SUB_LANE_B
                window_hours = set(hours_b)
                completing_pair_b = dict(inc_b)
            elif (
                bool(cfg.get("allow_b_after_dead_a", False))
                and not non_a_filled
                and bool(past["filled_buckets_a"])
                and in_b
            ):
                in_a = False
                sub_lane = SUB_LANE_B
                window_hours = (hours_b if in_b else set()) | (hours_c if in_c else set())
                pending_dead_a_check = True
            else:
                skip("held")
                continue
        station_open_orders = open_buy_orders_on_station_day(target_conn, station, day)
        if any(o.get("lane") == LANE for o in station_open_orders):
            skip("own_order_inflight")
            continue
        cross_seb = _cross_lane_seb_overlap(
            target_conn,
            station_id=station,
            event_date=day,
            dedup_mode=dedup_mode,
            station_open_orders=station_open_orders,
        )
        if cross_seb["blocked_station_day"]:
            skip("cross_lane_seb_held")
            continue
        own_no_bkts = own_no_held_buckets(
            target_conn, station_id=station, event_date=day
        )

        inputs, err = reader(target_conn, station, day, now_utc)
        if inputs is None:
            skip(str(err or "v10_evidence_missing"))
            continue

        hard_ex_set_obs = {str(b) for b in (inputs.get("hard_excluded_buckets") or ())}
        p1_probs_obs = inputs.get("p1_probabilities")
        pending_zombie_a_bkts: set[str] = set()
        if completing_pair_b is not None and (
            str(completing_pair_b["filled_bucket"]) in hard_ex_set_obs
            or str(completing_pair_b["missing_bucket"]) in hard_ex_set_obs
            or (bool(past["filled_buckets_a"]) and not past["filled_buckets_a"].issubset(hard_ex_set_obs))
        ):
            skip("held")
            continue
        if pending_dead_a_check and not past["filled_buckets_a"].issubset(hard_ex_set_obs):
            rem_a = past["filled_buckets_a"] - hard_ex_set_obs
            if (
                isinstance(p1_probs_obs, Mapping)
                and rem_a
                and all(
                    (_finite_float(p1_probs_obs.get(b)) is not None and float(_finite_float(p1_probs_obs.get(b))) < _ZOMBIE_UNLOCK_P1_MAX - 1e-12)
                    for b in rem_a
                )
            ):
                pending_zombie_a_bkts = set(rem_a)
            else:
                skip("held")
                continue
        live_seb_active_buckets = {
            str(b) for b in cross_seb["active_buckets"] if str(b) not in hard_ex_set_obs
        }

        ev_hour = int(inputs["evidence_hour"])
        if bool(cfg.get("require_current_evidence_hour", True)):
            max_ev_lag = 0
        else:
            max_ev_lag = max(0, int(cfg.get("max_evidence_lag_hours", 0)))
        ev_lag = int(local_now.hour) - ev_hour
        if ev_lag < 0:
            skip("evidence_hour_outside_window")
            continue
        if ev_lag > max_ev_lag:
            skip("evidence_hour_stale")
            continue
        # P1-2: Enforce max_model_age_seconds unconditionally for ALL ev_lag >= 0 (never dead code when max_ev_lag=0)
        max_model_age = _finite_float(cfg.get("max_model_age_seconds"))
        if max_model_age is not None and float(max_model_age) > 0.0:
            dec_at = inputs.get("model_decision_at_utc")
            if dec_at:
                try:
                    m_age = (_utc(now_utc) - _utc(str(dec_at))).total_seconds()
                except Exception:
                    m_age = None
                if m_age is None or m_age > float(max_model_age):
                    skip("model_envelope_stale")
                    continue
        if ev_hour not in window_hours:
            skip("evidence_hour_outside_window")
            continue
        if sub_lane == SUB_LANE_A:
            tau_a_upper_err = sublane_a_solar_tau_upper_refusal(
                local_hour=ev_hour,
                tau=_finite_float(inputs.get("tau")),
                max_tau_a=_finite_float(cfg.get("max_tau_a", 0.50)),
            )
            if tau_a_upper_err is not None:
                if (in_b and ev_hour in hours_b) or (in_c and ev_hour in hours_c):
                    sub_lane = SUB_LANE_B if (in_b and ev_hour in hours_b) else SUB_LANE_C
                    window_hours = (hours_b if in_b else set()) | (hours_c if in_c else set())
                else:
                    skip(tau_a_upper_err)
                    continue
        obs_fresh_ref = canonical_observation_freshness_refusal(
            canonical_conn,
            station_id=station,
            event_date=day,
            envelope_observation_id=inputs.get("canonical_observation_event_id"),
            envelope_decision_at_utc=inputs.get("model_decision_at_utc"),
            now_utc=now_utc,
            max_observation_age_seconds=_finite_float(cfg.get("max_observation_age_seconds")),
        )
        if obs_fresh_ref is not None:
            skip(obs_fresh_ref)
            continue
        transit_ref = observation_transit_or_stale_floor_refusal(
            canonical_conn,
            station_id=station,
            now_utc=now_utc,
            is_active_floor_bucket=False,
        )
        if transit_ref is not None:
            skip(transit_ref)
            continue

        book, book_refusal = _book(
            target_conn,
            manifest_root(),
            station_id=station,
            event_date=day,
            now_utc=now_utc,
            fresh_seconds=float(cfg["send_book_fresh_seconds"]),
            live=cfg.get("live_ws_book", True) is True,
        )
        if book is None:
            skip(str(book_refusal or "book_unavailable"))
            continue

        reading = obs_vs_fc_shift_reading(
            p0_probabilities=inputs["p0_probabilities"],
            geometry=inputs["geometry"],
            p0_mu_c=inputs["p0_mu_c"],
            delta_v10_c=inputs["delta_v10_c"],
            sky_forcing_c=inputs["sky_forcing_c"],
            book_buckets=list(book["buckets"]),
            hard_excluded_buckets=inputs["hard_excluded_buckets"],
            thresholds=thresholds_bc,
            thresholds_a=thresholds_a,
            baseline_a=baseline_a,
            sigma_fut_c=inputs.get("sigma_fut_c"),
            threshold_mode_a=threshold_mode_a,
            sigma_buffer_mod_a=sigma_buffer_mod_a,
            sigma_buffer_heavy_neg_a=sigma_buffer_heavy_neg_a,
            sigma_tilde_clip_a=sigma_tilde_clip_a,
        )
        if reading["state"] != "complete":
            skip(f"{reading['state']}:{reading.get('reason')}")
            continue

        rows_by_bucket = {str(r.get("bucket")): r for r in book["buckets"]}
        if pending_zombie_a_bkts:
            if not all(
                _is_bucket_economically_dead(b, rows_by_bucket=rows_by_bucket, p1_probs=p1_probs_obs)
                for b in pending_zombie_a_bkts
            ):
                skip("held")
                continue
        if live_seb_active_buckets:
            live_seb_active_buckets = {
                b for b in live_seb_active_buckets
                if not _is_bucket_economically_dead(b, rows_by_bucket=rows_by_bucket, p1_probs=p1_probs_obs)
            }
        mkt_target_bucket = str(reading["mkt_target_bucket"])
        mkt_target_quote = yes_quote(rows_by_bucket.get(mkt_target_bucket))
        seb_probs = inputs.get("seb_probabilities")
        seb_target_prob = (
            _finite_float(seb_probs.get(str(reading["target_bucket"])))
            if isinstance(seb_probs, Mapping)
            else None
        )
        features_payload = {
            "evidence_hour": ev_hour,
            "evidence_age_seconds": inputs.get("evidence_age_seconds"),
            "seb_target_prob": round(seb_target_prob, 4) if seb_target_prob is not None else None,
            "p0_mu_c": reading["p0_mu_c"],
            "delta_v10_c": reading["delta_v10_c"],
            "implied_tmax_c": reading["implied_tmax_c"],
            "sky_forcing_c": reading["sky_forcing_c"],
            "wind_forcing_c": inputs.get("wind_forcing_c"),
            "upper_air_forcing_c": inputs.get("upper_air_forcing_c"),
            "cooling_from_peak_c": inputs.get("cooling_from_peak_c"),
            "hours_since_peak": inputs.get("hours_since_peak"),
            "tau": _finite_float(inputs.get("tau")),
            "hours_to_peak": _finite_float(inputs.get("hours_to_peak")),
            "hard_bound_c": inputs.get("hard_bound_c"),
            "shape_spread_c": inputs.get("shape_spread_c"),
            "station_resid_sd_c": inputs.get("station_resid_sd_c"),
            "native_shape_systems": inputs.get("native_shape_systems"),
            "mkt_mu_c": reading["mkt_mu_c"],
            "obs_vs_p0_b": reading["obs_vs_p0_b"],
            "p0_mode_center_c": reading["p0_mode_center_c"],
            "p0_base_bucket": reading["p0_base_bucket"],
            "p0_base_center_c": reading["p0_base_center_c"],
            "baseline_a": reading["baseline_a"],
            "threshold_mode_a": reading["threshold_mode_a"],
            "sigma_fut_c": reading["sigma_fut_c"],
            "sigma_tilde": reading["sigma_tilde"],
            "thresholds_a_effective": reading["thresholds_a_effective"],
            "mkt_mode_center_c": reading["mkt_mode_center_c"],
            "signal_s_a": reading["signal_s_a"],
            "zone_a": int(reading["zone_a"]),
            "signal_s_bc": reading["signal_s_bc"],
            "zone_bc": int(reading["zone_bc"]),
            "signal_s_mkt_mu": reading["signal_s_mkt_mu"],
            "signal_s": (reading["signal_s_a"] if sub_lane == SUB_LANE_A else reading["signal_s_bc"]),
            "zone": int(reading["zone_a"] if sub_lane == SUB_LANE_A else reading["zone_bc"]),
            "zone_label": str(reading["zone_label_a"] if sub_lane == SUB_LANE_A else reading["zone_label_bc"]),
            "p0_mode_bucket": reading["p0_mode_bucket"],
            "mkt_mode_bucket": reading["mkt_mode_bucket"],
            "min_live_bucket": reading["min_live_bucket"],
            "solar_noon_alt_deg": _station_solar_noon_altitude_deg(station, day),
        }
        a_base_kind = "static_p0_mu_bucket" if reading["baseline_a"] == "p0_mu_bucket" else "static_p0_mode"
        common: dict[str, Any] = {
            "sub_lane": sub_lane,
            "baseline_kind": a_base_kind if sub_lane == SUB_LANE_A else "dynamic_mkt_mode",
            "station_id": station,
            "event_date": day,
            "side": "YES",
            "evaluated_at_utc": now_utc,
            "local_time": local_now.strftime("%H:%M"),
            "local_hour": int(local_now.hour),
            "evidence_hour": ev_hour,
            "rule_version": RULE_VERSION,
            "posterior_version": inputs.get("posterior_version"),
            "settlement_timezone": tz,
            "hours_to_settlement": round(hours, 3),
            "evidence_mode": inputs.get("evidence_mode"),
            "satellite_source_mode": inputs.get("satellite_source_mode"),
            "p0_root_checkpoint_id": inputs.get("p0_root_checkpoint_id"),
            "model_envelope_id": inputs.get("model_envelope_id"),
            "model_decision_at_utc": inputs.get("model_decision_at_utc"),
            "bucket_width_c": reading["bucket_width_c"],
            "p0_mode_bucket": reading["p0_mode_bucket"],
            "mkt_mode_bucket": reading["mkt_mode_bucket"],
            "min_live_bucket": reading["min_live_bucket"],
            "mkt_target_bucket": mkt_target_bucket,
            "mkt_target_yes_ask": mkt_target_quote["ask"],
            "p0_mu_c": reading["p0_mu_c"],
            "delta_v10_c": reading["delta_v10_c"],
            "implied_tmax_c": reading["implied_tmax_c"],
            "sky_forcing_c": reading["sky_forcing_c"],
            "cooling_from_peak_c": inputs.get("cooling_from_peak_c"),
            "hours_since_peak": inputs.get("hours_since_peak"),
            "hard_bound_c": inputs.get("hard_bound_c"),
            "mkt_mu_c": reading["mkt_mu_c"],
            "obs_vs_p0_b": reading["obs_vs_p0_b"],
            "signal_s": (reading["signal_s_a"] if sub_lane == SUB_LANE_A else reading["signal_s_bc"]),
            "zone": int(reading["zone_a"] if sub_lane == SUB_LANE_A else reading["zone_bc"]),
            "zone_label": str(reading["zone_label_a"] if sub_lane == SUB_LANE_A else reading["zone_label_bc"]),
            "features_json": json.dumps(features_payload, ensure_ascii=False, sort_keys=True),
            "snapshot_id": book.get("snapshot_id"),
            "book_source": book.get("book_source"),
            "book_observed_at": book.get("observed_at"),
            "book_age_seconds": book.get("age_seconds"),
        }

        z = int(reading["zone_a"] if sub_lane == SUB_LANE_A else reading["zone_bc"])
        tau_in = _finite_float(inputs.get("tau"))
        h2p_in = _finite_float(inputs.get("hours_to_peak"))
        overnight_locked_obs = is_overnight_frontal_peak_locked(
            rmax_c=_finite_float(inputs.get("rmax_c")),
            cooling_from_peak_c=_finite_float(inputs.get("cooling_from_peak_c")),
            p0_mu_c=_finite_float(inputs.get("p0_mu_c")),
        )
        can_fallthrough_b = bool(
            in_b
            and ev_hour in hours_b
            and sublane_b_solar_tau_refusal(
                local_hour=ev_hour,
                tau=tau_in,
                min_tau_b=_finite_float(cfg.get("min_tau_b", 0.45)),
                hours_to_peak=h2p_in,
                near_peak_tau_b=_finite_float(cfg.get("near_peak_tau_b")),
                near_peak_h2p_b=_finite_float(cfg.get("near_peak_h2p_b")),
            )
            is None
        )

        # ------------------------------------------------------------------
        # SUB-LANE A: Solar-progress & thermal-horizon single-bucket shift + Zone 0 control.
        # When near-peak Sub-lane B is concurrently eligible (tau in [0.45, 0.50), h2p <= 1.5h),
        # any Sub-lane A non-entry cleanly falls through to Sub-lane B on the same cycle (L3).
        # ------------------------------------------------------------------
        if sub_lane == SUB_LANE_A:
            a_planned = False
            a_halt = False

            def skip_a(reason: str) -> None:
                if not can_fallthrough_b:
                    skip(reason)

            for _a_pass in (0,):
                if enable_tau_a:
                    tau_ref_a = morning_solar_tau_refusal(
                        lane_kind="obs_vs_fc_shift_a",
                        local_hour=ev_hour,
                        tau=tau_in,
                        rmax_c=_finite_float(inputs.get("rmax_c")),
                        cooling_from_peak_c=_finite_float(inputs.get("cooling_from_peak_c")),
                        p0_mu_c=_finite_float(inputs.get("p0_mu_c")),
                        snow_melt_pin=_finite_float(inputs.get("snow_melt_pin")),
                        max_morning_hour=23,
                    )
                    min_tau_pos_cfg = _finite_float(cfg.get("min_tau_pos_a"))
                    if (
                        tau_ref_a is None
                        and min_tau_pos_cfg is not None
                        and min_tau_pos_cfg > 0.0
                        and tau_in is not None
                        and not overnight_locked_obs
                        and tau_in < min_tau_pos_cfg - 1e-9
                    ):
                        tau_ref_a = "morning_solar_tau_below_breakup"
                    if tau_ref_a is not None:
                        skip_a(tau_ref_a)
                        break
                    if not h10_tau_shifted:
                        h_st_dyn, _ = _resolve_sublane_a_dynamic_schedule_as_of(
                            target_conn,
                            station_id=station,
                            event_date=day,
                            at_utc=now_utc,
                            hours_a=hours_a,
                            hours_b=hours_b,
                            hours_c=hours_c,
                            past=past,
                            current_ev_hour=ev_hour,
                            current_is_eligible=True,
                        )
                        resolved_h_start_a = h_st_dyn if h_st_dyn is not None else base_min_h_a
                if bool(cfg.get("require_consistent_sat_mode_a", True)) and bool(inputs.get("satellite_degraded_today")):
                    skip_a("v10_satellite_degraded_wait")
                    break
                want_cal_seb_a = bool(cfg.get("use_calibrated_seb_shift_a", True))
                cal_seb_a = (
                    want_cal_seb_a
                    and inputs.get("seb_prob_kind") in _CALIBRATED_SEB_PROB_KINDS
                    and isinstance(seb_probs, Mapping)
                    and bool(seb_probs)
                )
                cal_seb_fc_a = _calibrated_seb_fail_closed_reason(
                    inputs, seb_probs, required=want_cal_seb_a, live_mode=bool(cfg.get("live_ws_book", True)),
                )
                if cal_seb_fc_a is not None:
                    skip_a(cal_seb_fc_a)
                    break
                features_payload_a = dict(features_payload)
                features_payload_a["seb_prob_kind"] = inputs.get("seb_prob_kind")
                features_payload_a["cal_seb_a"] = bool(cal_seb_a)
                common_a = dict(common)
                common_a["features_json"] = json.dumps(features_payload_a, ensure_ascii=False, sort_keys=True)
                bucket = str(reading["target_bucket"])
                seb_p0_prob: float | None = None
                target_clamped_a = bool(reading.get("target_clamped"))
                if cal_seb_a:
                    ord_list = [str(x) for x in reading["ordered"]]
                    ml_i = int(reading["min_live_idx"])
                    hard_set_a = set(inputs.get("hard_excluded_buckets") or ())
                    p0_base_b = str(reading["p0_base_bucket"])
                    p0_base_i = ord_list.index(p0_base_b) if p0_base_b in ord_list else ml_i
                    lam_mkt_a = max(0.0, float(_finite_float(cfg.get("logit_market_prior_lambda_a")) or 0.0))
                    cap_bkt_w_a = bool(cfg.get("p0_variance_cap_at_bucket_width_a", False))
                    g_prec_a = resolve_sublane_a_variance_precision_ratio(
                        reading=reading,
                        sigma_fut_c=_finite_float(inputs.get("sigma_fut_c")),
                        enable_ratio=bool(cfg.get("enable_p0_variance_precision_ratio_a", False)),
                        cap_at_bucket_width=cap_bkt_w_a,
                        geometry=inputs.get("geometry"),
                    )
                    eff_seb_by_bkt: dict[str, float] = {}
                    seb_mode_i = ml_i
                    best_seb_p = -1.0
                    for idx_b, b_nm in enumerate(ord_list):
                        if idx_b < ml_i or b_nm in hard_set_a:
                            continue
                        pv_raw = float(seb_probs.get(b_nm, 0.0))
                        if lam_mkt_a > 0.0:
                            r_b = rows_by_bucket.get(b_nm)
                            q_b = yes_quote(r_b)
                            tk_b = _finite_float((r_b or {}).get("price_tick_size")) if isinstance(r_b, Mapping) else None
                            pv = shrink_prob_logit_market_prior(
                                pv_raw,
                                ask=q_b["ask"],
                                bid=q_b["bid"],
                                tick_size=tk_b,
                                mkt_lambda=lam_mkt_a,
                            )
                        else:
                            pv = pv_raw
                        pv = round(pv * g_prec_a, 6)
                        eff_seb_by_bkt[b_nm] = pv
                        if pv > best_seb_p:
                            best_seb_p = pv
                            seb_mode_i = idx_b
                    bucket = ord_list[seb_mode_i]
                    seb_target_prob_raw = float(seb_probs.get(bucket, 0.0))
                    seb_target_prob = eff_seb_by_bkt.get(bucket, seb_target_prob_raw)
                    seb_p0_prob = eff_seb_by_bkt.get(p0_base_b, float(seb_probs.get(p0_base_b, 0.0)))
                    target_clamped_a = False
                    if seb_mode_i == p0_base_i:
                        z = 0
                    else:
                        z = max(-2, min(2, seb_mode_i - p0_base_i))
                    features_payload_a["seb_mode_bucket"] = bucket
                    features_payload_a["seb_target_prob"] = round(seb_target_prob, 4)
                    features_payload_a["seb_target_prob_raw"] = round(seb_target_prob_raw, 4)
                    features_payload_a["seb_p0_base_prob"] = round(seb_p0_prob, 4)
                    features_payload_a["logit_market_prior_lambda_a"] = round(lam_mkt_a, 4)
                    features_payload_a["p0_variance_precision_ratio_a"] = round(g_prec_a, 4)
                    features_payload_a["zone"] = int(z)
                    features_payload_a["zone_label"] = ZONE_LABELS[int(z)]
                    common_a["zone"] = int(z)
                    common_a["zone_label"] = ZONE_LABELS[int(z)]

                mu_fut_a = _finite_float(inputs.get("mu_fut_c"))
                if mu_fut_a is None:
                    mu_fut_a = _finite_float(inputs.get("mu_fut_eff_c"))
                if mu_fut_a is None:
                    mu_fut_a = _finite_float(reading.get("implied_tmax_c"))
                sig_fut_a = _finite_float(inputs.get("sigma_fut_c"))
                if sig_fut_a is None:
                    sig_fut_a = _finite_float(reading.get("sigma_fut_c"))
                hi_bound_a = bucket_upper_settlement_boundary_c(inputs.get("geometry"), bucket)
                features_payload_a["mu_fut_c"] = round(float(mu_fut_a), 4) if mu_fut_a is not None else None
                features_payload_a["bucket_upper_c"] = round(float(hi_bound_a), 4) if hi_bound_a is not None else None
                if hi_bound_a is not None and mu_fut_a is not None:
                    cush_c_a = float(hi_bound_a) - float(mu_fut_a)
                    features_payload_a["cold_upper_cushion_c"] = round(cush_c_a, 4)
                    if sig_fut_a is not None and sig_fut_a > 0.0:
                        features_payload_a["cold_upper_cushion_sig"] = round(cush_c_a / max(0.15, float(sig_fut_a)), 4)
                common_a["features_json"] = json.dumps(features_payload_a, ensure_ascii=False, sort_keys=True)

                quote = yes_quote(rows_by_bucket.get(bucket))
                top_shares, top_usdc = ask_top_depth(rows_by_bucket.get(bucket))
                base = {
                    **common_a,
                    "bucket": bucket,
                    "yes_bid": quote["bid"],
                    "yes_ask": quote["ask"],
                    "ask_depth_shares": top_shares,
                    "ask_depth_usdc": top_usdc,
                }
                cur_env_id = str(inputs.get("model_envelope_id") or "")
                ev_env_key = (ev_hour, cur_env_id)
                if z not in live_zones_a:
                    if z == 0 and record_zone_zero:
                        already_z0 = (
                            ev_env_key in past["zone0_envelopes"]
                            if cur_env_id
                            else (ev_hour in past["zone0_hours"])
                        )
                        if already_z0:
                            skip_a("zone_0_control_logged")
                        else:
                            past["zone0_hours"].add(ev_hour)
                            past["zone0_envelopes"].add(ev_env_key)
                            evaluations.append(_record(target_conn, {
                                **base,
                                "shadow_control": 1,
                                "price": quote["ask"],
                                "refusal": "shadow_control:zone_0",
                            }))
                            shadow_controls += 1
                    else:
                        skip_a(f"zone_disabled:{z}")
                    break

                if (
                    bucket == str(reading.get("min_live_bucket") or "")
                    and float(inputs.get("cooling_from_peak_c") or 0.0) < 0.15
                ):
                    floor_ref_a = observation_transit_or_stale_floor_refusal(
                        canonical_conn,
                        station_id=station,
                        now_utc=now_utc,
                        is_active_floor_bucket=True,
                    )
                    if floor_ref_a is not None:
                        skip_a(floor_ref_a)
                        break
                _geom_ivs_a = (inputs.get("geometry") or {}).get("bucket_intervals_c") if isinstance(inputs.get("geometry"), Mapping) else None
                if isinstance(_geom_ivs_a, Mapping):
                    _iv_a = _geom_ivs_a.get(str(bucket))
                    _uv_a = _finite_float(_iv_a[1]) if (isinstance(_iv_a, Sequence) and len(_iv_a) >= 2 and _iv_a[1] is not None) else None
                    if _uv_a is not None:
                        _madis_ref_a = madis_soft_bucket_exceeded_refusal(
                            canonical_conn,
                            station_id=station,
                            bucket_upper_c=_uv_a,
                            now_utc=now_utc,
                        )
                        if _madis_ref_a is not None:
                            skip_a(_madis_ref_a)
                            break

                def refuse_a(reason: str, **extra: Any) -> None:
                    ref_prefix = str(reason).split(":", 1)[0]
                    key = (SUB_LANE_A, ev_hour, bucket, ref_prefix, cur_env_id) if cur_env_id else (SUB_LANE_A, ev_hour, bucket, ref_prefix)
                    if key in past["refusals_by_key"]:
                        return
                    past["refusals_by_key"].add(key)
                    if ref_prefix in _STRATEGY_LOCK_REFUSAL_PREFIXES:
                        past["locked_hours_a"].add(ev_hour)
                        past["locked_envelopes_a"].add(ev_env_key)
                    evaluations.append(_record(target_conn, {**base, **extra, "shadow_control": 0, "refusal": reason}))

                # Plan B / v14 continuous-clock envelope lock:
                # Lock per (evidence_hour, model_envelope_id) so a newer :30/SPECI/async-sat v14 envelope
                # within the same integer hour can re-evaluate instead of being blocked by an early :00 zone_0 frame.
                if bool(cfg.get("once_per_evidence_hour_a", True)):
                    if (ev_env_key in past["zone0_envelopes"]) if cur_env_id else (ev_hour in past["zone0_hours"]):
                        refuse_a("zone_0_locked_for_hour")
                        break
                    if (ev_env_key in past["locked_envelopes_a"]) if cur_env_id else (ev_hour in past["locked_hours_a"]):
                        skip_a("hour_already_evaluated")
                        break
                is_resonance_a = False
                if dedup_mode in {"decouple_a_resonance_b", "decouple_a_yield_b"}:
                    is_resonance_a = bucket in live_seb_active_buckets
                elif dedup_mode == "same_bucket_resonance":
                    if live_seb_active_buckets and bucket not in live_seb_active_buckets:
                        refuse_a("cross_lane_seb_conflict_bucket")
                        break
                    is_resonance_a = bucket in live_seb_active_buckets
                elif bucket in cross_seb["active_buckets"]:
                    refuse_a("cross_lane_seb_bucket_held")
                    break
                if bucket in own_no_bkts:
                    refuse_a("own_no_held_same_bucket")
                    break
                if target_clamped_a:
                    refuse_a("target_clamped_dead_bucket")
                    break
                open_tail_ref_a = sublane_a_open_tail_bucket_refusal(
                    geometry=inputs.get("geometry"),
                    bucket=bucket,
                    forbid_open_tail_bucket_a=bool(cfg.get("forbid_open_tail_bucket_a", False)),
                )
                if open_tail_ref_a is not None:
                    refuse_a(open_tail_ref_a)
                    break
                blocked_pos_hours = {int(h) for h in (cfg.get("block_positive_zones_at_hours_a") or ())}
                if z > 0 and int(local_now.hour) in blocked_pos_hours:
                    refuse_a(f"hour_zone_blocked:h{int(local_now.hour)}_z{z:+d}")
                    break
                cold_tau_ref = sublane_a_cold_shift_solar_tau_refusal(
                    zone=int(z),
                    local_hour=int(ev_hour),
                    tau=tau_in,
                    min_tau_neg_a=_finite_float(cfg.get("min_tau_neg_a")),
                    overnight_locked=overnight_locked_obs,
                )
                if cold_tau_ref is not None:
                    refuse_a(cold_tau_ref)
                    break
                cold_cush_ref = sublane_a_cold_upper_cushion_refusal(
                    zone=int(z),
                    bucket=bucket,
                    geometry=inputs.get("geometry"),
                    mu_fut_c=mu_fut_a,
                    sigma_fut_c=sig_fut_a,
                    cushion_sigma_k=_finite_float(cfg.get("cold_upper_cushion_sigma_k_a")),
                    overnight_locked=overnight_locked_obs,
                )
                if cold_cush_ref is not None:
                    refuse_a(cold_cush_ref)
                    break
                h2p_a_ref = sublane_a_shift_horizon_refusal(
                    zone=int(z),
                    hours_to_peak=h2p_in,
                    max_h2p_pos_a=_finite_float(cfg.get("max_h2p_pos_a")),
                    max_h2p_neg_a=_finite_float(cfg.get("max_h2p_neg_a")),
                    local_hour=int(ev_hour),
                    overnight_locked=overnight_locked_obs,
                )
                if h2p_a_ref is not None:
                    refuse_a(h2p_a_ref)
                    break
                min_obs_p0_raw = cfg.get("min_abs_obs_vs_p0_b_a")
                if min_obs_p0_raw is not None:
                    min_obs_p0 = float(min_obs_p0_raw)
                    obs_p0 = float(reading["obs_vs_p0_b"])
                    if (z < 0 and obs_p0 > -min_obs_p0 + 1e-12) or (z > 0 and obs_p0 < min_obs_p0 - 1e-12):
                        refuse_a(f"obs_vs_p0_mismatch:{obs_p0:+.2f}_vs_z{z:+d}")
                        break
                if cal_seb_a and seb_target_prob is not None and seb_p0_prob is not None:
                    min_lead_a = float(cfg.get("min_seb_shift_lead_a", 0.0))
                    if float(seb_target_prob) < float(seb_p0_prob) + min_lead_a - 1e-12:
                        refuse_a(
                            f"seb_shift_lead_weak:{float(seb_target_prob):.3f}_vs_p0_{float(seb_p0_prob):.3f}"
                        )
                        break
                if bool(cfg.get("forbid_mkt_mode_a", False)):
                    mkt_b = str(reading["mkt_mode_bucket"])
                    if bucket == mkt_b:
                        refuse_a(f"target_is_mkt_mode:{bucket}")
                        break
                    ord_chk = [str(x) for x in reading["ordered"]]
                    if bucket in ord_chk and mkt_b in ord_chk:
                        b_i_chk, m_i_chk = ord_chk.index(bucket), ord_chk.index(mkt_b)
                        past_mkt = (z < 0 and b_i_chk > m_i_chk) or (z > 0 and b_i_chk < m_i_chk)
                    else:
                        past_mkt = bool(reading.get("target_past_mkt_mode"))
                    if past_mkt:
                        refuse_a(f"target_past_mkt_mode:{bucket}_vs_{mkt_b}")
                        break
                if bool(cfg.get("require_sky_agreement_a", False)):
                    sky_c = float(reading["sky_forcing_c"])
                    sky_tol = float(cfg.get("sky_oppose_tolerance_c", 0.02))
                    if (z > 0 and sky_c < -sky_tol - 1e-12) or (z < 0 and sky_c > sky_tol + 1e-12):
                        refuse_a(f"sky_forcing_opposes:{sky_c:+.2f}_vs_z{z:+d}")
                        break
                if bool(cfg.get("require_wind_agreement_a", True)):
                    wind_ref_a = sublane_a_wind_forcing_refusal(
                        zone=int(z),
                        bucket=bucket,
                        ordered_buckets=reading["ordered"],
                        mkt_mode_bucket=str(reading.get("mkt_mode_bucket") or ""),
                        wind_forcing_c=_finite_float(inputs.get("wind_forcing_c")),
                        wind_oppose_tolerance_c=float(cfg.get("wind_oppose_tolerance_c", 0.0)),
                    )
                    if wind_ref_a is not None:
                        refuse_a(wind_ref_a)
                        break
                if bool(cfg.get("enable_persistence_gate_a", False)):
                    first_h_for_pers = int(resolved_h_start_a) if (enable_tau_a and resolved_h_start_a is not None) else base_min_h_a
                    req_prev = (
                        float(cfg.get("min_prev_aligned_s_10h_a", 0.40))
                        if int(ev_hour) <= first_h_for_pers
                        else float(cfg.get("min_prev_aligned_s_a", 0.20))
                    )
                    prev_h = int(ev_hour) - 1
                    prev_s = past["signal_by_hour"].get(prev_h)
                    if prev_s is None:
                        prev_s = _reconstruct_prior_hour_signal_s(
                            target_conn,
                            station_id=station,
                            event_date=day,
                            target_ev_hour=prev_h,
                            at_utc=now_utc,
                            geometry=inputs["geometry"],
                            p0_mode_center_c=float(reading["p0_base_center_c"]),
                            require_sat_consistent=bool(cfg.get("require_consistent_sat_mode_a", True)),
                        )
                    if prev_s is None:
                        refuse_a(f"prev_hour_evidence_missing:h{prev_h}")
                        break
                    sign_z = 1.0 if z > 0 else -1.0
                    if sign_z * float(prev_s) < req_prev - 1e-9:
                        refuse_a(
                            f"persistence_unconfirmed:h{ev_hour}_prev{float(prev_s):+.2f}_need{sign_z * req_prev:+.2f}"
                        )
                        break

                sb = (SUB_LANE_A, bucket)
                if past["sends_by_sub_bucket"].get(sb, 0) >= int(cfg["max_attempts_per_bucket"]):
                    refuse_a("max_attempts_reached")
                    break
                if past["orders_by_sub_bucket"].get(sb, 0) >= int(cfg["max_orders_per_bucket"]):
                    refuse_a("max_orders_reached")
                    break
                last_unsent = past["unsent_at_by_sub_bucket"].get(sb)
                if last_unsent and (now - _utc(last_unsent)).total_seconds() < float(cfg["unsent_retry_seconds"]):
                    skip("unsent_retry_wait")
                    a_halt = True
                    break
                last_fok = past["fok_unfilled_at_by_sub_bucket"].get(sb)
                if last_fok and (now - _utc(last_fok)).total_seconds() < fok_retry_sec:
                    skip("fok_retry_wait")
                    a_halt = True
                    break
                if quote["ask"] is None:
                    refuse_a("no_ask")
                    break
                if quote["bid"] is None:
                    refuse_a("no_bid")
                    break
                if not float(cfg["min_ask_a"]) - 1e-12 <= float(quote["ask"]) <= float(cfg["max_ask_a"]) + 1e-12:
                    refuse_a(f"ask_outside:{float(quote['ask']):.3f}")
                    break
                sp_a = float(quote["ask"]) - float(quote["bid"])
                max_sp_a = _finite_float(cfg.get("max_spread_a"))
                if max_sp_a is not None and sp_a > float(max_sp_a) + 1e-12:
                    refuse_a(f"spread_too_wide:{sp_a:.3f}>{float(max_sp_a):.3f}")
                    break
                verdict = gate(station, target_conn)
                if verdict.get("admitted") is not True:
                    refuse_a(f"station_not_admitted:{verdict.get('reason') or 'refused'}")
                    break
                blocker = next(
                    (
                        o for o in station_open_orders
                        if not rests_on_another_bucket(o, bucket, own_lane=LANE)
                        and (str(o.get("lane")) == LANE or str(o.get("bucket")) == bucket)
                    ),
                    None,
                )
                if blocker is not None:
                    refuse_a(f"open_order:{blocker['lane'] or 'unknown'}:{blocker['state']}")
                    break
                market_row = _registry_rows(target_conn, canonical_conn, station_id=station, event_date=day, outcome=bucket).get(bucket) or {}
                token = str(market_row.get("yes_token") or "")
                if not token:
                    refuse_a("registry_token_missing")
                    break
                if not bool(market_row.get("accepting_orders")):
                    refuse_a("market_not_accepting_orders")
                    break

                sp_pen_frac_a = float(cfg.get("spread_penalty_frac_a", 0.50))
                sp_pen_free_a = float(cfg.get("spread_penalty_free_a", 0.0))
                sp_pen_a = sp_pen_frac_a * max(0.0, sp_a - sp_pen_free_a)
                fallback_max_leg_a = max(
                    float(cfg.get("max_leg_notional_usdc_a", 2.75)),
                    round(stake_a * 1.375, 2),
                )
                eff_tick_a = (
                    market_row.get("tick_size")
                    if market_row.get("tick_size") is not None
                    else (rows_by_bucket.get(bucket) or {}).get("price_tick_size")
                )
                fric_a = sublane_a_recycle_friction_per_share(tick_size=eff_tick_a)
                eff_seb_payout_p = (
                    float(seb_target_prob) * (1.0 - fric_a)
                    if seb_target_prob is not None
                    else None
                )
                est_edge_a = (
                    float(eff_seb_payout_p) - float(quote["ask"]) - sp_pen_a
                    if (cal_seb_a and eff_seb_payout_p is not None and quote["ask"] is not None)
                    else None
                )
                min_shares_a = (
                    float(market_row.get("min_size") or DEFAULT_MIN_ORDER_SHARES)
                    if bool(cfg.get("taker_require_min_order_shares_a", False))
                    else 0.0
                )
                target_stake_a, effective_max_leg_a = resolve_kelly_leg_sizing(
                    eff_edge=est_edge_a,
                    price=quote["ask"],
                    cfg=cfg,
                    fallback_stake=stake_a,
                    fallback_max_leg_notional=fallback_max_leg_a,
                    min_shares=min_shares_a,
                )
                if is_resonance_a or bool(cfg.get("kelly_sizing_enabled", False)):
                    features_payload_a["cross_lane_resonance"] = bool(is_resonance_a)
                    if bool(cfg.get("kelly_sizing_enabled", False)):
                        features_payload_a["kelly_sizing_enabled"] = True
                        features_payload_a["kelly_target_stake_usdc"] = target_stake_a
                        features_payload_a["kelly_max_leg_notional_usdc"] = effective_max_leg_a
                    base["features_json"] = json.dumps(features_payload_a, ensure_ascii=False, sort_keys=True)
                take = small_stake_taker_take(
                    rows_by_bucket.get(bucket),
                    target_stake_a,
                    tick_size=market_row.get("tick_size"),
                    min_shares=min_shares_a,
                    walk_ticks=int(cfg.get("walk_ticks", 1)),
                    min_ask_depth_usdc=float(cfg.get("min_ask_depth_usdc_a", 2.0)),
                    max_leg_notional_usdc=effective_max_leg_a,
                    max_price_cap=float(cfg["max_ask_a"]),
                )
                if take.get("refusal"):
                    refuse_a(str(take["refusal"]))
                    break
                price = float(take["limit_price"])
                shares = float(take["shares"])
                if price > float(cfg["max_ask_a"]) + 1e-12:
                    refuse_a(f"ask_outside:{price:.3f}")
                    break
                if cal_seb_a and eff_seb_payout_p is not None:
                    first_h_for_edge = int(resolved_h_start_a) if (enable_tau_a and resolved_h_start_a is not None) else base_min_h_a
                    req_edge_a = sublane_a_required_edge(
                        tau=tau_in,
                        ev_hour=ev_hour,
                        first_h_for_edge=first_h_for_edge,
                        cfg=cfg,
                        price=price,
                    )
                    net_edge_a = float(eff_seb_payout_p) - price - sp_pen_a
                    if net_edge_a < req_edge_a - 1e-12:
                        refuse_a(f"seb_net_edge_low:{net_edge_a:.3f}<{req_edge_a:.3f}")
                        break
                if bool(cfg.get("require_non_negative_seb_edge_a", True)) and eff_seb_payout_p is not None:
                    if float(eff_seb_payout_p) < price - 1e-12:
                        refuse_a(f"seb_posterior_below_price:{float(eff_seb_payout_p):.3f}<{price:.3f}")
                        break
                cost = round(price * shares, 6)
                fee = taker_fee_usdc(price, shares, fee_rate)
                day_budget_left = _budget_left(day)
                if cost + fee > day_budget_left + 1e-9:
                    refuse_a(f"daily_budget:{max(day_budget_left, 0.0):.2f}")
                    break
                cash_refusal = _cash_refusal(
                    target_conn, now_utc=now_utc, needed=cost + fee, reserved_usdc=cash_reserved_usdc,
                )
                if cash_refusal:
                    refuse_a(cash_refusal)
                    break

                plan = _build_leg_plan(
                    base=base,
                    inputs=inputs,
                    sub_lane=SUB_LANE_A,
                    bucket=bucket,
                    token=token,
                    price=price,
                    shares=shares,
                    cost=cost,
                    fee=fee,
                    fee_rate=fee_rate,
                    market_row=market_row,
                    stake=target_stake_a,
                    attempt=past["sends_by_sub_bucket"].get(sb, 0) + 1,
                    now_utc=now_utc,
                    pair_group_id=None,
                    pair_leg_index=None,
                    pair_other_bucket=None,
                    pair_cost_sum=None,
                )
                evaluations.append(_record(target_conn, {
                    **base,
                    "shadow_control": 0,
                    "price": price,
                    "shares": shares,
                    "cost_usdc": cost,
                    "fee_usdc_est": fee,
                    "refusal": None,
                    "order_intent_id": plan["order_intent_id"],
                }))
                budget_left_by_day[day] = day_budget_left - (cost + fee)
                cash_reserved_usdc += (cost + fee)
                plans.append(plan)
                a_planned = True

            if a_planned or a_halt or not can_fallthrough_b:
                continue
            sub_lane = SUB_LANE_B
            z = int(reading["zone_bc"])

        # ------------------------------------------------------------------
        # SUB-LANE B: 14:00-15:00 afternoon dual-bucket lock-in (MKT_mode, <= 0.86).
        # Runs first when in_b; if B cannot execute and in_c is active, falls
        # through cleanly to Sub-lane C (post-peak Zone 0 lock-in).
        # Both B and C reject transient METAR_ONLY_NO_SAT degradation when
        # daytime FULL_SAT_MOS has already been observed on this station-day.
        # ------------------------------------------------------------------
        if bool(cfg.get("require_consistent_sat_mode_bc", True)) and bool(inputs.get("satellite_degraded_today")):
            skip("v10_satellite_degraded_wait")
            continue

        b_planned = False
        if in_b and ev_hour in hours_b:
            tau_b_err = sublane_b_solar_tau_refusal(
                local_hour=ev_hour,
                tau=tau_in,
                min_tau_b=_finite_float(cfg.get("min_tau_b", 0.45)),
                hours_to_peak=h2p_in,
                near_peak_tau_b=_finite_float(cfg.get("near_peak_tau_b")),
                near_peak_h2p_b=_finite_float(cfg.get("near_peak_h2p_b")),
            )
            if tau_b_err is not None:
                skip(tau_b_err)
                continue
            z = int(reading["zone_bc"])
            common_b = {
                **common,
                "sub_lane": SUB_LANE_B,
                "baseline_kind": "mkt_mode",
                "signal_s": reading["signal_s_bc"],
                "zone": z,
                "zone_label": str(reading["zone_label_bc"]),
            }
            if completing_pair_b is not None:
                # L1: Complete the missing partner leg of a half-filled Sub-lane B pair under
                # the original pair_group_id whenever both buckets remain alive, combined pair
                # cost stays <= afternoon_max_pair_cost, both outcomes have positive payout,
                # and share-weighted dual-model (P1 & P_seb) expected ROI clears min_seb_pair_edge_b.
                b_f = str(completing_pair_b["filled_bucket"])
                b_m = str(completing_pair_b["missing_bucket"])
                px_f = float(completing_pair_b["filled_price"])
                sh_f = float(completing_pair_b["filled_shares"])
                cost_f = float(completing_pair_b["filled_cost_usdc"])
                pair_gid_comp = str(completing_pair_b["pair_group_id"])
                qm = yes_quote(rows_by_bucket.get(b_m))
                dm_sh, dm_usd = ask_top_depth(rows_by_bucket.get(b_m))
                pair_cost_comp_raw = (
                    round(px_f + float(qm["ask"]), 6) if qm["ask"] is not None else None
                )
                base_b_comp = {
                    **common_b,
                    "bucket": b_m,
                    "pair_group_id": pair_gid_comp,
                    "pair_leg_index": 2,
                    "pair_other_bucket": b_f,
                    "pair_cost_sum": pair_cost_comp_raw,
                    "yes_bid": qm["bid"],
                    "yes_ask": qm["ask"],
                    "ask_depth_shares": dm_sh,
                    "ask_depth_usdc": dm_usd,
                }

                def refuse_b_comp(reason: str, **extra: Any) -> None:
                    ref_prefix = str(reason).split(":", 1)[0]
                    key = (SUB_LANE_B, ev_hour, b_m, ref_prefix)
                    if key in past["refusals_by_key"]:
                        return
                    past["refusals_by_key"].add(key)
                    evaluations.append(_record(target_conn, {**base_b_comp, **extra, "shadow_control": 0, "refusal": reason}))

                is_res_dedup_b = dedup_mode in {"same_bucket_resonance", "decouple_a_resonance_b", "decouple_a_yield_b"}
                sb_m = (SUB_LANE_B, b_m)
                last_unsent_m = past["unsent_at_by_sub_bucket"].get(sb_m)
                last_fok_m = past["fok_unfilled_at_by_sub_bucket"].get(sb_m)
                if (
                    is_res_dedup_b
                    and bool(live_seb_active_buckets)
                    and not live_seb_active_buckets.issubset({b_f, b_m})
                ):
                    refuse_b_comp("cross_lane_seb_conflict_bucket")
                elif (not is_res_dedup_b) and b_m in cross_seb["active_buckets"]:
                    refuse_b_comp("cross_lane_seb_bucket_held")
                elif past["sends_by_sub_bucket"].get(sb_m, 0) >= int(cfg["max_attempts_per_bucket"]):
                    refuse_b_comp("max_attempts_reached")
                elif past["orders_by_sub_bucket"].get(sb_m, 0) >= int(cfg["max_orders_per_bucket"]):
                    refuse_b_comp("max_orders_reached")
                elif last_unsent_m and (now - _utc(last_unsent_m)).total_seconds() < float(cfg["unsent_retry_seconds"]):
                    skip("unsent_retry_wait")
                elif last_fok_m and (now - _utc(last_fok_m)).total_seconds() < fok_retry_sec:
                    skip("fok_retry_wait")
                else:
                    verdict_m = gate(station, target_conn)
                    blocker_m = next(
                        (
                            o for o in station_open_orders
                            if not rests_on_another_bucket(o, b_m, own_lane=LANE)
                            and (str(o.get("lane")) == LANE or str(o.get("bucket")) == b_m)
                        ),
                        None,
                    )
                    reg_m = _registry_rows(target_conn, canonical_conn, station_id=station, event_date=day, outcome=b_m).get(b_m) or {}
                    tok_m = str(reg_m.get("yes_token") or "")
                    max_pair_c_b = float(cfg.get("afternoon_max_pair_cost", 0.86))
                    min_leg_ask_b = float(cfg.get("afternoon_min_leg_ask", 0.03))
                    rem_px_cap_b = round(max_pair_c_b - px_f, 6)
                    if verdict_m.get("admitted") is not True:
                        refuse_b_comp(f"station_not_admitted:{verdict_m.get('reason') or 'refused'}")
                    elif blocker_m is not None:
                        refuse_b_comp(f"open_order:{blocker_m['lane'] or 'unknown'}:{blocker_m['state']}")
                    elif not tok_m:
                        refuse_b_comp("registry_token_missing")
                    elif not bool(reg_m.get("accepting_orders")):
                        refuse_b_comp("market_not_accepting_orders")
                    elif qm["ask"] is None:
                        refuse_b_comp("pair_no_ask")
                    elif float(qm["ask"]) < min_leg_ask_b - 1e-12:
                        refuse_b_comp(f"pair_leg_ask_low:{float(qm['ask']):.3f}<{min_leg_ask_b:.3f}")
                    elif rem_px_cap_b < min_leg_ask_b - 1e-12 or float(qm["ask"]) > rem_px_cap_b + 1e-12:
                        refuse_b_comp(
                            f"pair_cost_above_cap:{px_f + float(qm['ask']):.3f}>{max_pair_c_b:.3f}",
                            pair_cost_sum=round(px_f + float(qm["ask"]), 6),
                        )
                    else:
                        effective_max_leg_b = max(
                            float(cfg.get("afternoon_max_leg_notional_usdc", 4.5)),
                            round(stake_b * 1.25, 2),
                        )
                        effective_max_pair_b = max(
                            float(cfg.get("afternoon_max_pair_notional_usdc", 5.5)),
                            round(stake_b * 1.5, 2),
                        )
                        payout_cap_b = math.floor(max(0.0, sh_f - cost_f - 0.01) * 100.0) / 100.0
                        leg2_hard_cap_b = min(
                            effective_max_leg_b,
                            max(0.0, effective_max_pair_b - cost_f),
                            payout_cap_b,
                        )
                        if leg2_hard_cap_b < MIN_MARKETABLE_NOTIONAL_USDC - 1e-9:
                            refuse_b_comp("pair_above_notional_cap")
                        else:
                            target_leg2_b = min(
                                max(MIN_MARKETABLE_NOTIONAL_USDC, stake_b - cost_f, sh_f * float(qm["ask"])),
                                leg2_hard_cap_b,
                            )
                            take_m = small_stake_taker_take(
                                rows_by_bucket.get(b_m),
                                target_leg2_b,
                                tick_size=reg_m.get("tick_size"),
                                min_shares=float(reg_m.get("min_size") or DEFAULT_MIN_ORDER_SHARES),
                                walk_ticks=int(cfg.get("walk_ticks_b", 1)),
                                min_ask_depth_usdc=float(cfg.get("afternoon_min_leg_depth_usdc", 2.0)),
                                max_leg_notional_usdc=leg2_hard_cap_b,
                                max_price_cap=rem_px_cap_b,
                            )
                            if take_m.get("refusal"):
                                refuse_b_comp(str(take_m["refusal"]))
                            else:
                                px_m = float(take_m["limit_price"])
                                sh_m = float(take_m["shares"])
                                cost_m = round(px_m * sh_m, 6)
                                pair_sum_comp = round(px_f + px_m, 6)
                                tot_c_comp = round(cost_f + cost_m, 6)
                                if b_f in own_no_bkts or b_m in own_no_bkts:
                                    refuse_b_comp("own_no_held_same_bucket", pair_cost_sum=pair_sum_comp)
                                elif pair_sum_comp > max_pair_c_b + 1e-12:
                                    refuse_b_comp(
                                        f"pair_cost_above_cap:{pair_sum_comp:.3f}>{max_pair_c_b:.3f}",
                                        pair_cost_sum=pair_sum_comp,
                                    )
                                elif min(sh_f, sh_m) <= tot_c_comp + 1e-6:
                                    refuse_b_comp("pair_unprofitable_after_grid", pair_cost_sum=pair_sum_comp)
                                else:
                                    min_edge_b = float(cfg.get("min_seb_pair_edge_b", 0.0) or 0.0)
                                    min_kelly_f_b = float(_finite_float(cfg.get("min_kelly_f_b")) or 0.0)
                                    use_pure_p1_b = bool(cfg.get("use_pure_p1_b", False))
                                    p1_probs_b = inputs.get("p1_probabilities")
                                    need_cal_b_comp = min_edge_b > 0.0 or min_kelly_f_b > 0.0
                                    p1_ev_active_bc = bool(cfg.get("live_ws_book", True)) or (inputs.get("seb_prob_kind") is not None)
                                    has_p1_c = (
                                        isinstance(p1_probs_b, Mapping)
                                        and b_f in p1_probs_b
                                        and b_m in p1_probs_b
                                    )
                                    comp_ev_refusal: str | None = None
                                    if use_pure_p1_b:
                                        if need_cal_b_comp and p1_ev_active_bc and not has_p1_c:
                                            comp_ev_refusal = "p1_probabilities_missing"
                                        elif need_cal_b_comp and p1_ev_active_bc and has_p1_c:
                                            p1_pair_c = float(p1_probs_b[b_f]) + float(p1_probs_b[b_m])
                                            if min_kelly_f_b > 0.0 and (p1_pair_c - pair_sum_comp) < round(min_kelly_f_b * max(0.0, 1.0 - pair_sum_comp), 6) - 1e-9:
                                                need_k_c = round(min_kelly_f_b * max(0.0, 1.0 - pair_sum_comp), 6)
                                                comp_ev_refusal = f"pair_kelly_edge_low:{p1_pair_c - pair_sum_comp:.3f}<{need_k_c:.3f}"
                                            elif min_kelly_f_b <= 0.0 and p1_pair_c < pair_sum_comp + min_edge_b - 1e-12:
                                                need_pair_p = pair_sum_comp + min_edge_b
                                                comp_ev_refusal = f"seb_pair_edge_low:{p1_pair_c:.3f}<{need_pair_p:.3f}"
                                            else:
                                                ev_p1_c = sh_f * float(p1_probs_b[b_f]) + sh_m * float(p1_probs_b[b_m])
                                                if min_edge_b > 0.0 and tot_c_comp > 0.0 and ev_p1_c < tot_c_comp * (1.0 + min_edge_b) - 1e-9:
                                                    exp_roi_c = (ev_p1_c / tot_c_comp) - 1.0
                                                    comp_ev_refusal = f"pair_share_ev_low:{exp_roi_c:+.3f}<{min_edge_b:+.3f}"
                                    else:
                                        seb_ok_b = (
                                            inputs.get("seb_prob_kind") in _CALIBRATED_SEB_PROB_KINDS
                                            and isinstance(seb_probs, Mapping)
                                            and b_f in seb_probs
                                            and b_m in seb_probs
                                            and need_cal_b_comp
                                        )
                                        cal_seb_fc_bc = _calibrated_seb_fail_closed_reason(
                                            inputs, seb_probs, required=need_cal_b_comp, live_mode=bool(cfg.get("live_ws_book", True)), buckets=(b_f, b_m),
                                        )
                                        if cal_seb_fc_bc is not None:
                                            comp_ev_refusal = cal_seb_fc_bc
                                        elif seb_ok_b:
                                            seb_pair_p = float(seb_probs[b_f]) + float(seb_probs[b_m])
                                            min_pair_p_c = (
                                                min(seb_pair_p, float(p1_probs_b[b_f]) + float(p1_probs_b[b_m]))
                                                if has_p1_c
                                                else seb_pair_p
                                            )
                                            if min_kelly_f_b > 0.0 and (min_pair_p_c - pair_sum_comp) < round(min_kelly_f_b * max(0.0, 1.0 - pair_sum_comp), 6) - 1e-9:
                                                need_k_c = round(min_kelly_f_b * max(0.0, 1.0 - pair_sum_comp), 6)
                                                comp_ev_refusal = f"pair_kelly_edge_low:{min_pair_p_c - pair_sum_comp:.3f}<{need_k_c:.3f}"
                                            elif min_kelly_f_b <= 0.0 and seb_pair_p < pair_sum_comp + min_edge_b - 1e-12:
                                                need_pair_p = pair_sum_comp + min_edge_b
                                                comp_ev_refusal = f"seb_pair_edge_low:{seb_pair_p:.3f}<{need_pair_p:.3f}"
                                            else:
                                                ev_seb_c = sh_f * float(seb_probs[b_f]) + sh_m * float(seb_probs[b_m])
                                                if has_p1_c:
                                                    ev_p1_c = sh_f * float(p1_probs_b[b_f]) + sh_m * float(p1_probs_b[b_m])
                                                    ev_min_c = min(ev_seb_c, ev_p1_c)
                                                else:
                                                    ev_min_c = ev_seb_c
                                                if min_edge_b > 0.0 and tot_c_comp > 0.0 and ev_min_c < tot_c_comp * (1.0 + min_edge_b) - 1e-9:
                                                    exp_roi_c = (ev_min_c / tot_c_comp) - 1.0
                                                    comp_ev_refusal = f"pair_share_ev_low:{exp_roi_c:+.3f}<{min_edge_b:+.3f}"
                                    if comp_ev_refusal is not None:
                                        refuse_b_comp(comp_ev_refusal, pair_cost_sum=pair_sum_comp)
                                    elif qm["bid"] is None:
                                        refuse_b_comp("pair_no_bid")
                                    elif (
                                        (max_sp_sum_bc := _finite_float(cfg.get("max_pair_spread_sum_b"))) is not None
                                        and max_sp_sum_bc > 0.0
                                        and (float(qm["ask"]) - float(qm["bid"])) > float(max_sp_sum_bc) + 1e-9
                                    ):
                                        refuse_b_comp(f"pair_spread_too_wide:{float(qm['ask']) - float(qm['bid']):.3f}>{float(max_sp_sum_bc):.3f}")
                                    elif (
                                        (max_leg_sp_bc := _finite_float(cfg.get("max_leg_spread_b"))) is not None
                                        and max_leg_sp_bc > 0.0
                                        and (float(qm["ask"]) - float(qm["bid"])) > float(max_leg_sp_bc) + 1e-9
                                    ):
                                        refuse_b_comp(f"pair_leg_spread_too_wide:{float(qm['ask']) - float(qm['bid']):.3f}>{float(max_leg_sp_bc):.3f}")
                                    else:
                                        _b_comp_guard: str | None = None
                                        if (
                                            str(reading.get("min_live_bucket") or "") in {b_f, b_m}
                                            and float(inputs.get("cooling_from_peak_c") or 0.0) < 0.15
                                        ):
                                            _b_comp_guard = observation_transit_or_stale_floor_refusal(
                                                canonical_conn,
                                                station_id=station,
                                                now_utc=now_utc,
                                                is_active_floor_bucket=True,
                                            )
                                        if _b_comp_guard is None:
                                            _geom_ivs_bc = (inputs.get("geometry") or {}).get("bucket_intervals_c") if isinstance(inputs.get("geometry"), Mapping) else None
                                            if isinstance(_geom_ivs_bc, Mapping):
                                                _uvs_bc: list[float] = []
                                                _open_bc = False
                                                for _tb_bc in (b_f, b_m):
                                                    _iv_bc = _geom_ivs_bc.get(str(_tb_bc))
                                                    if not isinstance(_iv_bc, Sequence) or len(_iv_bc) < 2 or _iv_bc[1] is None:
                                                        _open_bc = True
                                                        break
                                                    _uv_bc = _finite_float(_iv_bc[1])
                                                    if _uv_bc is None:
                                                        _open_bc = True
                                                        break
                                                    _uvs_bc.append(_uv_bc)
                                                if (not _open_bc) and _uvs_bc:
                                                    _b_comp_guard = madis_soft_bucket_exceeded_refusal(
                                                        canonical_conn,
                                                        station_id=station,
                                                        bucket_upper_c=max(_uvs_bc),
                                                        now_utc=now_utc,
                                                    )
                                        if _b_comp_guard is not None:
                                            skip(_b_comp_guard)
                                            continue
                                        fee_m = taker_fee_usdc(px_m, sh_m, fee_rate)
                                        need_m = round(cost_m + fee_m, 6)
                                        cash_ref_m = _cash_refusal(
                                            target_conn, now_utc=now_utc, needed=need_m, reserved_usdc=cash_reserved_usdc,
                                        )
                                        day_budget_left = _budget_left(day)
                                        if need_m > day_budget_left + 1e-9:
                                            refuse_b_comp(f"daily_budget:{max(day_budget_left, 0.0):.2f}")
                                        elif cash_ref_m:
                                            refuse_b_comp(cash_ref_m)
                                        else:
                                            leg_base_m = {
                                                **base_b_comp,
                                                "pair_cost_sum": pair_sum_comp,
                                                "ask_depth_shares": take_m["ask_depth_shares"],
                                                "ask_depth_usdc": take_m["ask_depth_usdc"],
                                            }
                                            plan_m = _build_leg_plan(
                                                base=leg_base_m,
                                                inputs=inputs,
                                                sub_lane=SUB_LANE_B,
                                                bucket=b_m,
                                                token=tok_m,
                                                price=px_m,
                                                shares=sh_m,
                                                cost=cost_m,
                                                fee=fee_m,
                                                fee_rate=fee_rate,
                                                market_row=reg_m,
                                                stake=target_leg2_b,
                                                attempt=past["sends_by_sub_bucket"].get(sb_m, 0) + 1,
                                                now_utc=now_utc,
                                                pair_group_id=pair_gid_comp,
                                                pair_leg_index=2,
                                                pair_other_bucket=b_f,
                                                pair_cost_sum=pair_sum_comp,
                                            )
                                            evaluations.append(_record(target_conn, {
                                                **leg_base_m,
                                                "shadow_control": 0,
                                                "price": px_m,
                                                "shares": sh_m,
                                                "cost_usdc": cost_m,
                                                "fee_usdc_est": fee_m,
                                                "refusal": None,
                                                "order_intent_id": plan_m["order_intent_id"],
                                            }))
                                            plans.append(plan_m)
                                            budget_left_by_day[day] = day_budget_left - need_m
                                            cash_reserved_usdc += need_m
                                            b_planned = True
                continue
            elif bool(cfg.get("require_zone_zero_b", False)) and z not in live_zones_b:
                skip(f"zone_disabled:{z}")
            else:
                use_ent_b = bool(cfg.get("use_entangled_pair_b", False))
                use_pure_p1_b = bool(cfg.get("use_pure_p1_b", False))
                p1_ev_active_b = bool(cfg.get("live_ws_book", True)) or (inputs.get("seb_prob_kind") is not None)
                req_z0_b = bool(cfg.get("require_zone_zero_b", False))
                reg_b_all = (
                    _registry_rows(target_conn, canonical_conn, station_id=station, event_date=day)
                    if use_ent_b
                    else None
                )
                ent_sel: dict[str, Any] | None = None
                if use_ent_b and ((not req_z0_b) or (not reading.get("afternoon_primary_clamped"))):
                    ent_sel = select_entangled_pair_b(
                        ordered=reading["ordered"],
                        rows_by_bucket=rows_by_bucket,
                        registry_rows=reg_b_all or {},
                        p1_probs=(
                            inputs.get("p1_probabilities")
                            if (
                                (use_pure_p1_b and p1_ev_active_b)
                                or inputs.get("seb_prob_kind") in _CALIBRATED_SEB_PROB_KINDS
                            )
                            else None
                        ),
                        seb_probs=(
                            None
                            if use_pure_p1_b
                            else (seb_probs if inputs.get("seb_prob_kind") in _CALIBRATED_SEB_PROB_KINDS else None)
                        ),
                        hard_excluded_buckets=inputs.get("hard_excluded_buckets") or (),
                        min_live_idx=int(reading["min_live_idx"]),
                        stake_b=stake_b,
                        cfg=cfg,
                    )
                    b1_name = str(ent_sel["b1_name"])
                    b2_name = ent_sel["b2_name"]
                else:
                    b1_name = str(reading["afternoon_k1_bucket"])
                    b2_name = reading["afternoon_k2_bucket"]
                q1 = yes_quote(rows_by_bucket.get(b1_name))
                d1_sh, d1_usd = ask_top_depth(rows_by_bucket.get(b1_name))
                q2 = yes_quote(rows_by_bucket.get(b2_name)) if b2_name else {"bid": None, "ask": None}
                pair_cost_raw = (
                    round(float(q1["ask"]) + float(q2["ask"]), 6)
                    if (b2_name and q1["ask"] is not None and q2["ask"] is not None)
                    else q1["ask"]
                )
                base_b = {
                    **common_b,
                    "bucket": b1_name,
                    "pair_other_bucket": b2_name,
                    "pair_cost_sum": pair_cost_raw,
                    "yes_bid": q1["bid"],
                    "yes_ask": q1["ask"],
                    "ask_depth_shares": d1_sh,
                    "ask_depth_usdc": d1_usd,
                }

                def refuse_b(reason: str, **extra: Any) -> None:
                    ref_prefix = str(reason).split(":", 1)[0]
                    key = (SUB_LANE_B, ev_hour, b1_name, ref_prefix)
                    if key in past["refusals_by_key"]:
                        return
                    past["refusals_by_key"].add(key)
                    evaluations.append(_record(target_conn, {**base_b, **extra, "shadow_control": 0, "refusal": reason}))

                is_yield_dedup_b = dedup_mode == "decouple_a_yield_b"
                is_res_dedup_b = dedup_mode in {"same_bucket_resonance", "decouple_a_resonance_b"}
                if req_z0_b and reading.get("afternoon_primary_clamped"):
                    refuse_b("pair_primary_bucket_excluded")
                elif is_yield_dedup_b and bool(live_seb_active_buckets):
                    refuse_b("cross_lane_seb_active_yield")
                elif ent_sel is not None and not ent_sel.get("selected"):
                    refuse_b(str(ent_sel.get("refusal") or "entangled_pair_unavailable"), pair_cost_sum=ent_sel.get("pair_cost_sum", pair_cost_raw))
                elif b2_name is None:
                    refuse_b("pair_second_bucket_unavailable")
                elif b1_name in own_no_bkts or str(b2_name) in own_no_bkts:
                    refuse_b("own_no_held_same_bucket")
                elif (
                    is_res_dedup_b
                    and bool(live_seb_active_buckets)
                    and not live_seb_active_buckets.issubset({b1_name, b2_name})
                ):
                    refuse_b("cross_lane_seb_conflict_bucket")
                elif (
                    (not is_res_dedup_b)
                    and (not is_yield_dedup_b)
                    and (b1_name in cross_seb["active_buckets"] or b2_name in cross_seb["active_buckets"])
                ):
                    refuse_b("cross_lane_seb_bucket_held")
                elif (not use_ent_b) and bool(cfg.get("require_lower_bound_locked_b", True)) and (
                    min(int(reading["afternoon_k1_idx"]), int(reading["afternoon_k2_idx"]))
                    != int(reading["min_live_idx"])
                ):
                    low_idx = min(int(reading["afternoon_k1_idx"]), int(reading["afternoon_k2_idx"]))
                    low_bkt = str(reading["ordered"][low_idx])
                    refuse_b(f"pair_lower_bound_unlocked:{low_bkt}_gt_{reading['min_live_bucket']}")
                else:
                    sb1 = (SUB_LANE_B, b1_name)
                    sb2 = (SUB_LANE_B, b2_name)
                    unsent_wait_b = False
                    fok_wait_b = False
                    for sb_chk in (sb1, sb2):
                        last_unsent = past["unsent_at_by_sub_bucket"].get(sb_chk)
                        if last_unsent and (now - _utc(last_unsent)).total_seconds() < float(cfg["unsent_retry_seconds"]):
                            unsent_wait_b = True
                            break
                        last_fok = past["fok_unfilled_at_by_sub_bucket"].get(sb_chk)
                        if last_fok and (now - _utc(last_fok)).total_seconds() < fok_retry_sec:
                            fok_wait_b = True
                            break
                    if (
                        past["sends_by_sub_bucket"].get(sb1, 0) >= int(cfg["max_attempts_per_bucket"])
                        or past["sends_by_sub_bucket"].get(sb2, 0) >= int(cfg["max_attempts_per_bucket"])
                    ):
                        refuse_b("max_attempts_reached")
                    elif (
                        past["orders_by_sub_bucket"].get(sb1, 0) >= int(cfg["max_orders_per_bucket"])
                        or past["orders_by_sub_bucket"].get(sb2, 0) >= int(cfg["max_orders_per_bucket"])
                    ):
                        refuse_b("max_orders_reached")
                    elif unsent_wait_b:
                        skip("unsent_retry_wait")
                    elif fok_wait_b:
                        skip("fok_retry_wait")
                    else:
                        verdict = gate(station, target_conn)
                        blocker = next(
                            (
                                o for o in station_open_orders
                                if (
                                    (not rests_on_another_bucket(o, b1_name, own_lane=LANE))
                                    or (not rests_on_another_bucket(o, b2_name, own_lane=LANE))
                                )
                                and (str(o.get("lane")) == LANE or str(o.get("bucket")) in {b1_name, b2_name})
                            ),
                            None,
                        )
                        reg = reg_b_all if reg_b_all is not None else _registry_rows(target_conn, canonical_conn, station_id=station, event_date=day)
                        m1, m2 = reg.get(b1_name) or {}, reg.get(b2_name) or {}
                        tok1, tok2 = str(m1.get("yes_token") or ""), str(m2.get("yes_token") or "")
                        if verdict.get("admitted") is not True:
                            refuse_b(f"station_not_admitted:{verdict.get('reason') or 'refused'}")
                        elif blocker is not None:
                            refuse_b(f"open_order:{blocker['lane'] or 'unknown'}:{blocker['state']}")
                        elif not tok1 or not tok2:
                            refuse_b("registry_token_missing")
                        elif not bool(m1.get("accepting_orders")) or not bool(m2.get("accepting_orders")):
                            refuse_b("market_not_accepting_orders")
                        else:
                            if ent_sel is not None and ent_sel.get("pair_take") is not None:
                                pair_take = ent_sel["pair_take"]
                            else:
                                effective_max_leg_b = max(
                                    float(cfg.get("afternoon_max_leg_notional_usdc", 4.5)),
                                    round(stake_b * 1.25, 2),
                                )
                                effective_max_pair_b = max(
                                    float(cfg.get("afternoon_max_pair_notional_usdc", 5.5)),
                                    round(stake_b * 1.5, 2),
                                )
                                pair_take = dual_bucket_equal_payout_take(
                                    rows_by_bucket.get(b1_name),
                                    rows_by_bucket.get(b2_name),
                                    stake_b,
                                    tick_size_1=m1.get("tick_size"),
                                    tick_size_2=m2.get("tick_size"),
                                    min_shares_1=float(m1.get("min_size") or DEFAULT_MIN_ORDER_SHARES),
                                    min_shares_2=float(m2.get("min_size") or DEFAULT_MIN_ORDER_SHARES),
                                    walk_ticks=int(cfg.get("walk_ticks_b", 1)),
                                    max_pair_cost=float(cfg.get("afternoon_max_pair_cost", 0.86)),
                                    min_leg_ask=float(cfg.get("afternoon_min_leg_ask", 0.03)),
                                    min_leg_depth_usdc=float(cfg.get("afternoon_min_leg_depth_usdc", 2.0)),
                                    max_leg_notional_usdc=effective_max_leg_b,
                                    max_pair_notional_usdc=effective_max_pair_b,
                                )
                            if pair_take.get("refusal"):
                                refuse_b(str(pair_take["refusal"]), pair_cost_sum=pair_take.get("pair_cost_sum"))
                            else:
                                min_edge_b = float(cfg.get("min_seb_pair_edge_b", 0.0) or 0.0)
                                min_kelly_f_b = float(_finite_float(cfg.get("min_kelly_f_b")) or 0.0)
                                p1_probs_b = inputs.get("p1_probabilities")
                                need_cal_b = min_edge_b > 0.0 or min_kelly_f_b > 0.0
                                has_p1_b = (
                                    isinstance(p1_probs_b, Mapping)
                                    and b1_name in p1_probs_b
                                    and b2_name in p1_probs_b
                                )
                                pair_ev_refusal: str | None = None
                                if q1["bid"] is None or q2["bid"] is None:
                                    pair_ev_refusal = "pair_no_bid"
                                elif (
                                    (max_sp_sum_bf := _finite_float(cfg.get("max_pair_spread_sum_b"))) is not None
                                    and max_sp_sum_bf > 0.0
                                    and q1["ask"] is not None
                                    and q2["ask"] is not None
                                    and ((float(q1["ask"]) - float(q1["bid"])) + (float(q2["ask"]) - float(q2["bid"]))) > float(max_sp_sum_bf) + 1e-9
                                ):
                                    sp_sum_bf = (float(q1["ask"]) - float(q1["bid"])) + (float(q2["ask"]) - float(q2["bid"]))
                                    pair_ev_refusal = f"pair_spread_too_wide:{sp_sum_bf:.3f}>{float(max_sp_sum_bf):.3f}"
                                elif (
                                    (max_leg_sp_bf := _finite_float(cfg.get("max_leg_spread_b"))) is not None
                                    and max_leg_sp_bf > 0.0
                                    and q1["ask"] is not None
                                    and q2["ask"] is not None
                                    and max(float(q1["ask"]) - float(q1["bid"]), float(q2["ask"]) - float(q2["bid"])) > float(max_leg_sp_bf) + 1e-9
                                ):
                                    max_sp_bf = max(float(q1["ask"]) - float(q1["bid"]), float(q2["ask"]) - float(q2["bid"]))
                                    pair_ev_refusal = f"pair_leg_spread_too_wide:{max_sp_bf:.3f}>{float(max_leg_sp_bf):.3f}"
                                elif use_pure_p1_b:
                                    if need_cal_b and p1_ev_active_b and not has_p1_b:
                                        pair_ev_refusal = "p1_probabilities_missing"
                                    elif need_cal_b and p1_ev_active_b and has_p1_b:
                                        p1_pair_b = float(p1_probs_b[b1_name]) + float(p1_probs_b[b2_name])
                                        csum_b = float(pair_take["pair_cost_sum"])
                                        if min_kelly_f_b > 0.0 and (p1_pair_b - csum_b) < round(min_kelly_f_b * max(0.0, 1.0 - csum_b), 6) - 1e-9:
                                            need_k_b = round(min_kelly_f_b * max(0.0, 1.0 - csum_b), 6)
                                            pair_ev_refusal = f"pair_kelly_edge_low:{p1_pair_b - csum_b:.3f}<{need_k_b:.3f}"
                                        elif min_kelly_f_b <= 0.0 and p1_pair_b < csum_b + min_edge_b - 1e-12:
                                            need_pair_p = csum_b + min_edge_b
                                            pair_ev_refusal = f"seb_pair_edge_low:{p1_pair_b:.3f}<{need_pair_p:.3f}"
                                        else:
                                            l1_chk, l2_chk = pair_take["legs"][0], pair_take["legs"][1]
                                            q1_chk, q2_chk = float(l1_chk["shares"]), float(l2_chk["shares"])
                                            tot_c_chk = float(pair_take["total_cost_usdc"])
                                            ev_p1_b = q1_chk * float(p1_probs_b[b1_name]) + q2_chk * float(p1_probs_b[b2_name])
                                            if tot_c_chk > 0.0 and ev_p1_b < tot_c_chk * (1.0 + min_edge_b) - 1e-9:
                                                exp_roi_b = (ev_p1_b / tot_c_chk) - 1.0
                                                pair_ev_refusal = f"pair_share_ev_low:{exp_roi_b:+.3f}<{min_edge_b:+.3f}"
                                else:
                                    seb_ok_b = (
                                        inputs.get("seb_prob_kind") in _CALIBRATED_SEB_PROB_KINDS
                                        and isinstance(seb_probs, Mapping)
                                        and b1_name in seb_probs
                                        and b2_name in seb_probs
                                        and need_cal_b
                                    )
                                    cal_seb_fc_b = _calibrated_seb_fail_closed_reason(
                                        inputs, seb_probs, required=need_cal_b, live_mode=bool(cfg.get("live_ws_book", True)), buckets=(b1_name, b2_name),
                                    )
                                    if cal_seb_fc_b is not None:
                                        pair_ev_refusal = cal_seb_fc_b
                                    elif seb_ok_b:
                                        seb_pair_p = float(seb_probs[b1_name]) + float(seb_probs[b2_name])
                                        min_pair_p_b = (
                                            min(seb_pair_p, float(p1_probs_b[b1_name]) + float(p1_probs_b[b2_name]))
                                            if has_p1_b
                                            else seb_pair_p
                                        )
                                        csum_b = float(pair_take["pair_cost_sum"])
                                        if min_kelly_f_b > 0.0 and (min_pair_p_b - csum_b) < round(min_kelly_f_b * max(0.0, 1.0 - csum_b), 6) - 1e-9:
                                            need_k_b = round(min_kelly_f_b * max(0.0, 1.0 - csum_b), 6)
                                            pair_ev_refusal = f"pair_kelly_edge_low:{min_pair_p_b - csum_b:.3f}<{need_k_b:.3f}"
                                        elif min_kelly_f_b <= 0.0 and seb_pair_p < csum_b + min_edge_b - 1e-12:
                                            need_pair_p = csum_b + min_edge_b
                                            pair_ev_refusal = f"seb_pair_edge_low:{seb_pair_p:.3f}<{need_pair_p:.3f}"
                                        else:
                                            # P6: Exact share-weighted dual-model (P1 & P_seb) expected ROI check
                                            # for independent leg shares (q1 != q2), preventing $1 floor parasite legs.
                                            l1_chk, l2_chk = pair_take["legs"][0], pair_take["legs"][1]
                                            q1_chk, q2_chk = float(l1_chk["shares"]), float(l2_chk["shares"])
                                            tot_c_chk = float(pair_take["total_cost_usdc"])
                                            ev_seb_b = q1_chk * float(seb_probs[b1_name]) + q2_chk * float(seb_probs[b2_name])
                                            if has_p1_b:
                                                ev_p1_b = q1_chk * float(p1_probs_b[b1_name]) + q2_chk * float(p1_probs_b[b2_name])
                                                ev_min_b = min(ev_seb_b, ev_p1_b)
                                            else:
                                                ev_min_b = ev_seb_b
                                            if tot_c_chk > 0.0 and ev_min_b < tot_c_chk * (1.0 + min_edge_b) - 1e-9:
                                                exp_roi_b = (ev_min_b / tot_c_chk) - 1.0
                                                pair_ev_refusal = f"pair_share_ev_low:{exp_roi_b:+.3f}<{min_edge_b:+.3f}"
                                if pair_ev_refusal is not None:
                                    refuse_b(pair_ev_refusal, pair_cost_sum=pair_take.get("pair_cost_sum"))
                                else:
                                    _b_obs_guard: str | None = None
                                    if (
                                        str(reading.get("min_live_bucket") or "") in {b1_name, b2_name}
                                        and float(inputs.get("cooling_from_peak_c") or 0.0) < 0.15
                                    ):
                                        _b_obs_guard = observation_transit_or_stale_floor_refusal(
                                            canonical_conn,
                                            station_id=station,
                                            now_utc=now_utc,
                                            is_active_floor_bucket=True,
                                        )
                                    if _b_obs_guard is None:
                                        _geom_ivs_b = (inputs.get("geometry") or {}).get("bucket_intervals_c") if isinstance(inputs.get("geometry"), Mapping) else None
                                        if isinstance(_geom_ivs_b, Mapping):
                                            _uvs_b: list[float] = []
                                            _open_b = False
                                            for _tb_b in (b1_name, b2_name):
                                                _iv_b = _geom_ivs_b.get(str(_tb_b))
                                                if not isinstance(_iv_b, Sequence) or len(_iv_b) < 2 or _iv_b[1] is None:
                                                    _open_b = True
                                                    break
                                                _uv_b = _finite_float(_iv_b[1])
                                                if _uv_b is None:
                                                    _open_b = True
                                                    break
                                                _uvs_b.append(_uv_b)
                                            if (not _open_b) and _uvs_b:
                                                _b_obs_guard = madis_soft_bucket_exceeded_refusal(
                                                    canonical_conn,
                                                    station_id=station,
                                                    bucket_upper_c=max(_uvs_b),
                                                    now_utc=now_utc,
                                                )
                                    if _b_obs_guard is not None:
                                        skip(_b_obs_guard)
                                        continue
                                    leg1, leg2 = pair_take["legs"][0], pair_take["legs"][1]
                                    fee1 = taker_fee_usdc(float(leg1["limit_price"]), float(leg1["shares"]), fee_rate)
                                    fee2 = taker_fee_usdc(float(leg2["limit_price"]), float(leg2["shares"]), fee_rate)
                                    total_need = round(float(pair_take["total_cost_usdc"]) + fee1 + fee2, 6)
                                    cash_refusal = _cash_refusal(
                                        target_conn, now_utc=now_utc, needed=total_need, reserved_usdc=cash_reserved_usdc,
                                    )
                                    day_budget_left = _budget_left(day)
                                    if total_need > day_budget_left + 1e-9:
                                        refuse_b(f"daily_budget:{max(day_budget_left, 0.0):.2f}")
                                    elif cash_refusal:
                                        refuse_b(cash_refusal)
                                    else:
                                        pair_group_id = f"{INTENT_PREFIX}_pair_" + content_sha256({
                                            "station": station, "day": day, "b1": b1_name, "b2": b2_name, "at": now_utc
                                        })[:24]
                                        pair_specs = [
                                            (b1_name, b2_name, tok1, m1, leg1, fee1, sb1),
                                            (b2_name, b1_name, tok2, m2, leg2, fee2, sb2),
                                        ]
                                        pair_specs.sort(key=lambda item: float(item[4].get("ask_depth_usdc") or 0.0))
                                        for leg_idx, (b_cur, b_other, tok_cur, m_cur, l_cur, f_cur, sb_cur) in enumerate(pair_specs, start=1):
                                            leg_base = {
                                                **common_b,
                                                "bucket": b_cur,
                                                "pair_group_id": pair_group_id,
                                                "pair_leg_index": leg_idx,
                                                "pair_other_bucket": b_other,
                                                "pair_cost_sum": pair_take["pair_cost_sum"],
                                                "yes_bid": l_cur["best_bid"],
                                                "yes_ask": l_cur["best_ask"],
                                                "ask_depth_shares": l_cur["ask_depth_shares"],
                                                "ask_depth_usdc": l_cur["ask_depth_usdc"],
                                            }
                                            plan = _build_leg_plan(
                                                base=leg_base,
                                                inputs=inputs,
                                                sub_lane=SUB_LANE_B,
                                                bucket=b_cur,
                                                token=tok_cur,
                                                price=float(l_cur["limit_price"]),
                                                shares=float(l_cur["shares"]),
                                                cost=float(l_cur["cost_usdc"]),
                                                fee=f_cur,
                                                fee_rate=fee_rate,
                                                market_row=m_cur,
                                                stake=stake_b,
                                                attempt=past["sends_by_sub_bucket"].get(sb_cur, 0) + 1,
                                                now_utc=now_utc,
                                                pair_group_id=pair_group_id,
                                                pair_leg_index=leg_idx,
                                                pair_other_bucket=b_other,
                                                pair_cost_sum=pair_take["pair_cost_sum"],
                                            )
                                            evaluations.append(_record(target_conn, {
                                                **leg_base,
                                                "shadow_control": 0,
                                                "price": float(l_cur["limit_price"]),
                                                "shares": float(l_cur["shares"]),
                                                "cost_usdc": float(l_cur["cost_usdc"]),
                                                "fee_usdc_est": f_cur,
                                                "refusal": None,
                                                "order_intent_id": plan["order_intent_id"],
                                            }))
                                            plans.append(plan)
                                        budget_left_by_day[day] = day_budget_left - total_need
                                        cash_reserved_usdc += total_need
                                        b_planned = True

        if b_planned or not (in_c and ev_hour in hours_c):
            continue

        # ------------------------------------------------------------------
        # SUB-LANE C: 14:00-16:00 post-peak Zone 0 single-bucket lock-in
        #   - Requires z == 0 (符合预期) & signal_s <= postpeak_max_signal_s_c (+0.35)
        #   - Requires min_live_bucket == mkt_mode_bucket (downside physically 0%)
        #   - Requires cooling_from_peak_c >= postpeak_min_cooling_c (0.4°C)
        #   - Execution:
        #       1) If ask in [0.40, 0.75]: instant TAKER_FOK lock-in;
        #       2) Else if enable_maker_c & spread >= 0.03: 15-min GTD post_only MAKER
        #          at min(bid + 1 tick, 0.72), auto-cancelled if cooling < 0.2°C.
        # ------------------------------------------------------------------
        if z != 0:
            skip(f"c_not_zone_0:{z}")
            continue
        max_s_c = float(cfg.get("postpeak_max_signal_s_c", 0.35))
        if float(reading["signal_s_bc"]) > max_s_c + 1e-12:
            skip("c_signal_s_above_cap")
            continue
        if int(reading["min_live_idx"]) != int(reading["mkt_mode_idx"]):
            skip(
                "c_lower_bound_unlocked"
                if int(reading["min_live_idx"]) < int(reading["mkt_mode_idx"])
                else "c_mkt_mode_already_excluded"
            )
            continue
        cool_val = inputs.get("cooling_from_peak_c")
        if cool_val is None:
            skip("c_cooling_missing")
            continue
        if float(cool_val) < float(cfg.get("postpeak_min_cooling_c", 0.4)) - 1e-9:
            skip("c_not_cooled_from_peak")
            continue
        min_solar_alt_c = float(cfg.get("postpeak_min_solar_noon_alt_deg_c", 20.0))
        if min_solar_alt_c > 0.0:
            solar_alt_c = _station_solar_noon_altitude_deg(station, day)
            if solar_alt_c is None:
                skip("c_solar_altitude_unavailable")
                continue
            if solar_alt_c < min_solar_alt_c - 1e-9:
                skip("c_low_solar_altitude")
                continue

        c_bucket = str(reading["mkt_mode_bucket"])
        qc = yes_quote(rows_by_bucket.get(c_bucket))
        dc_sh, dc_usd = ask_top_depth(rows_by_bucket.get(c_bucket))
        base_c = {
            **common,
            "sub_lane": SUB_LANE_C,
            "baseline_kind": "postpeak_mkt_mode",
            "bucket": c_bucket,
            "yes_bid": qc["bid"],
            "yes_ask": qc["ask"],
            "ask_depth_shares": dc_sh,
            "ask_depth_usdc": dc_usd,
        }

        def refuse_c(reason: str, **extra: Any) -> None:
            ref_prefix = str(reason).split(":", 1)[0]
            key = (SUB_LANE_C, ev_hour, c_bucket, ref_prefix)
            if key in past["refusals_by_key"]:
                return
            past["refusals_by_key"].add(key)
            evaluations.append(_record(target_conn, {**base_c, **extra, "shadow_control": 0, "refusal": reason}))

        sbc = (SUB_LANE_C, c_bucket)
        max_att_c = int(cfg.get("postpeak_max_attempts_c", cfg["max_attempts_per_bucket"]))
        max_ord_c = int(cfg.get("postpeak_max_orders_c", cfg["max_orders_per_bucket"]))
        if past["sends_by_sub_bucket"].get(sbc, 0) >= max_att_c:
            refuse_c("max_attempts_reached")
            continue
        if past["orders_by_sub_bucket"].get(sbc, 0) >= max_ord_c:
            refuse_c("max_orders_reached")
            continue
        last_unsent_c = past["unsent_at_by_sub_bucket"].get(sbc)
        if last_unsent_c and (now - _utc(last_unsent_c)).total_seconds() < float(cfg["unsent_retry_seconds"]):
            skip("unsent_retry_wait")
            continue
        last_fok_c = past["fok_unfilled_at_by_sub_bucket"].get(sbc)
        if last_fok_c and (now - _utc(last_fok_c)).total_seconds() < fok_retry_sec:
            skip("fok_retry_wait")
            continue
        verdict_c = gate(station, target_conn)
        if verdict_c.get("admitted") is not True:
            refuse_c(f"station_not_admitted:{verdict_c.get('reason') or 'refused'}")
            continue
        blocker_c = next(
            (o for o in station_open_orders
             if not rests_on_another_bucket(o, c_bucket, own_lane=LANE)),
            None,
        )
        if blocker_c is not None:
            refuse_c(f"open_order:{blocker_c['lane'] or 'unknown'}:{blocker_c['state']}")
            continue
        m_c = _registry_rows(target_conn, canonical_conn, station_id=station, event_date=day, outcome=c_bucket).get(c_bucket) or {}
        tok_c = str(m_c.get("yes_token") or "")
        if not tok_c:
            refuse_c("registry_token_missing")
            continue
        if not bool(m_c.get("accepting_orders")):
            refuse_c("market_not_accepting_orders")
            continue

        min_ask_c = float(cfg.get("postpeak_min_ask_c", 0.40))
        max_taker_ask_c = float(cfg.get("postpeak_max_taker_ask_c", 0.75))
        max_leg_c = max(
            float(cfg.get("postpeak_max_leg_notional_usdc_c", 4.0)),
            round(stake * 1.375, 2),
        )
        exec_cand_c = EXECUTION_CANDIDATE
        order_type_c = "FOK"
        post_only_c = False
        exp_unix_c: int | None = None
        price_c: float | None = None
        shares_c: float | None = None
        cost_c: float | None = None
        fee_c: float = 0.0

        if qc["ask"] is not None and float(qc["ask"]) < min_ask_c - 1e-12:
            refuse_c(f"c_ask_suspiciously_low:{float(qc['ask']):.3f}<{min_ask_c:.3f}")
            continue

        if qc["ask"] is not None and min_ask_c - 1e-12 <= float(qc["ask"]) <= max_taker_ask_c + 1e-12:
            take_c = small_stake_taker_take(
                rows_by_bucket.get(c_bucket),
                stake,
                tick_size=m_c.get("tick_size"),
                min_shares=float(m_c.get("min_size") or DEFAULT_MIN_ORDER_SHARES),
                walk_ticks=int(cfg.get("walk_ticks_c", 0)),
                min_ask_depth_usdc=float(cfg.get("postpeak_min_ask_depth_usdc_c", 3.0)),
                max_leg_notional_usdc=max_leg_c,
            )
            if take_c.get("refusal"):
                refuse_c(str(take_c["refusal"]))
                continue
            price_c = float(take_c["limit_price"])
            shares_c = float(take_c["shares"])
            if price_c > max_taker_ask_c + 1e-12:
                refuse_c(f"ask_outside:{price_c:.3f}")
                continue
            cost_c = round(price_c * shares_c, 6)
            fee_c = taker_fee_usdc(price_c, shares_c, fee_rate)
        elif bool(cfg.get("postpeak_enable_maker_c", True)):
            now_unix = int(now.timestamp())
            gtd_cfg = int(cfg.get("postpeak_maker_gtd_seconds_c", 900))
            max_settle_sec = int(hours * 3600.0) - 120
            horizon_sec = min(gtd_cfg, max_settle_sec)
            if horizon_sec < GTD_MIN_HORIZON_SECONDS:
                refuse_c(f"maker_horizon_short:{horizon_sec}<{GTD_MIN_HORIZON_SECONDS}")
                continue
            mk = postpeak_maker_quote(
                rows_by_bucket.get(c_bucket),
                stake,
                tick_size=m_c.get("tick_size"),
                min_shares=float(m_c.get("min_size") or DEFAULT_MIN_ORDER_SHARES),
                min_maker_bid=float(cfg.get("postpeak_min_maker_bid_c", 0.45)),
                max_maker_bid=float(cfg.get("postpeak_max_maker_bid_c", 0.72)),
                min_maker_spread=float(cfg.get("postpeak_min_maker_spread_c", 0.03)),
                max_leg_notional_usdc=max_leg_c,
            )
            if mk.get("refusal"):
                refuse_c(str(mk["refusal"]))
                continue
            exec_cand_c = MAKER_EXECUTION_CANDIDATE
            order_type_c = "GTD"
            post_only_c = True
            exp_unix_c = now_unix + horizon_sec
            price_c = float(mk["limit_price"])
            shares_c = float(mk["shares"])
            cost_c = float(mk["cost_usdc"])
            fee_c = 0.0
        else:
            refuse_c(f"ask_outside:{0.0 if qc['ask'] is None else float(qc['ask']):.3f}")
            continue

        day_budget_left = _budget_left(day)
        if cost_c + fee_c > day_budget_left + 1e-9:
            refuse_c(f"daily_budget:{max(day_budget_left, 0.0):.2f}")
            continue
        cash_ref_c = _cash_refusal(
            target_conn, now_utc=now_utc, needed=cost_c + fee_c, reserved_usdc=cash_reserved_usdc,
        )
        if cash_ref_c:
            refuse_c(cash_ref_c)
            continue

        plan_c = _build_leg_plan(
            base=base_c,
            inputs=inputs,
            sub_lane=SUB_LANE_C,
            bucket=c_bucket,
            token=tok_c,
            price=price_c,
            shares=shares_c,
            cost=cost_c,
            fee=fee_c,
            fee_rate=(0.0 if post_only_c else fee_rate),
            market_row=m_c,
            stake=stake,
            attempt=past["sends_by_sub_bucket"].get(sbc, 0) + 1,
            now_utc=now_utc,
            pair_group_id=None,
            pair_leg_index=None,
            pair_other_bucket=None,
            pair_cost_sum=None,
            execution_candidate=exec_cand_c,
            order_type=order_type_c,
            post_only=post_only_c,
            expiration=exp_unix_c,
        )
        evaluations.append(_record(target_conn, {
            **base_c,
            "shadow_control": 0,
            "price": price_c,
            "shares": shares_c,
            "cost_usdc": cost_c,
            "fee_usdc_est": fee_c,
            "refusal": None,
            "order_intent_id": plan_c["order_intent_id"],
        }))
        budget_left_by_day[day] = day_budget_left - (cost_c + fee_c)
        cash_reserved_usdc += (cost_c + fee_c)
        plans.append(plan_c)

    return {
        "plans": plans,
        "evaluations": evaluations,
        "shadow_controls": shadow_controls,
        "skipped": skipped,
    }


def _calibrated_seb_fail_closed_reason(
    inputs: Mapping[str, Any],
    seb_probs: Any,
    *,
    required: bool,
    live_mode: bool = True,
    buckets: Sequence[str] = (),
) -> str | None:
    """Fail closed when calibrated SEB is required and either:
      (a) an unrecognized ``seb_prob_kind`` is present (e.g. a newly deployed upstream kind
          not yet in ``_CALIBRATED_SEB_PROB_KINDS``, or ``p1_fallback`` / ``seb_probabilities_vec``),
      (b) a non-empty ``seb_bayes_p1`` block failed to yield a calibrated distribution, OR
      (c) ``live_mode=True`` (production live WS trading) and no calibrated SEB distribution is present.

    Offline synthetic ``p0_mos_bayes_v10`` unit fixtures (``live_ws_book=False`` and no ``seb_bayes_p1``
    block at all) remain compatible with historical S5 unit tests.
    """
    if not required:
        return None
    kind = inputs.get("seb_prob_kind")
    has_map = isinstance(seb_probs, Mapping) and bool(seb_probs) and all(b in seb_probs for b in buckets)
    if kind in _CALIBRATED_SEB_PROB_KINDS and has_map:
        return None
    if live_mode:
        return f"calibrated_seb_unavailable:{kind or 'missing_live_seb'}"
    # Offline unit-test fixtures (`live_ws_book=False`) preserve historical v10/v12
    # tests that pass no SEB block (`kind is None`) or legacy raw `seb_probabilities_vec`,
    # while still failing closed on any unrecognized/future `seb_prob_kind`.
    if kind is not None and kind != "seb_probabilities_vec":
        return f"calibrated_seb_unavailable:{kind}"
    return None


def _build_leg_plan(
    *,
    base: Mapping[str, Any],
    inputs: Mapping[str, Any],
    sub_lane: str,
    bucket: str,
    token: str,
    price: float,
    shares: float,
    cost: float,
    fee: float,
    fee_rate: float,
    market_row: Mapping[str, Any],
    stake: float,
    attempt: int,
    now_utc: str,
    pair_group_id: str | None,
    pair_leg_index: int | None,
    pair_other_bucket: str | None,
    pair_cost_sum: float | None,
    execution_candidate: str = EXECUTION_CANDIDATE,
    order_type: str = "FOK",
    post_only: bool = False,
    expiration: int | None = None,
) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "schema": SCHEMA,
        "rule": RULE_VERSION,
        "rule_name": RULE,
        "lane": LANE,
        "sub_lane": sub_lane,
        "pair_group_id": pair_group_id,
        "pair_leg_index": pair_leg_index,
        "pair_other_bucket": pair_other_bucket,
        "pair_cost_sum": pair_cost_sum,
        "title": TITLE,
        "station_id": base["station_id"],
        "event_date": base["event_date"],
        "settlement_timezone": base["settlement_timezone"],
        "stage": "P0_OBS_SHIFT",
        "bucket": bucket,
        "side": "YES",
        "token_id": token,
        "execution_candidate": execution_candidate,
        "order_type": order_type,
        "post_only": bool(post_only),
        "limit_price": price,
        "fok_price_cap": (None if post_only else price),
        "expiration": expiration,
        "shares": shares,
        "cost_usdc": cost,
        "fee_usdc_est": fee,
        "taker_fee_rate": fee_rate,
        "tick_size": market_row.get("tick_size"),
        "min_size": market_row.get("min_size"),
        "stake_usdc": stake,
        "attempt": attempt,
        "model_envelope_sha256": inputs.get("model_envelope_sha256"),
        "p0_root_content_sha256": inputs.get("p0_root_content_sha256"),
        **{
            k: base.get(k)
            for k in (
                "baseline_kind", "hours_to_settlement", "local_time", "local_hour",
                "evidence_hour", "posterior_version", "evidence_mode", "satellite_source_mode",
                "p0_root_checkpoint_id", "model_envelope_id", "model_decision_at_utc",
                "bucket_width_c", "p0_mode_bucket", "mkt_mode_bucket", "min_live_bucket",
                "mkt_target_bucket", "mkt_target_yes_ask", "p0_mu_c", "delta_v10_c",
                "implied_tmax_c", "sky_forcing_c", "cooling_from_peak_c", "hours_since_peak",
                "hard_bound_c", "mkt_mu_c", "obs_vs_p0_b", "signal_s", "zone", "zone_label",
                "snapshot_id", "book_source", "book_observed_at", "book_age_seconds",
                "yes_bid", "yes_ask", "ask_depth_shares", "ask_depth_usdc",
            )
        },
    }
    plan["order_intent_id"] = f"{INTENT_PREFIX}_{content_sha256({'plan': plan, 'at': now_utc})[:32]}"
    return plan


def execute_obs_vs_fc_shift(
    target_conn: sqlite3.Connection,
    canonical_conn: sqlite3.Connection | None = None,
    *,
    transport: Transport,
    now_utc: str,
    live_submit_authorized: bool,
    settings: Mapping[str, Any] | None = None,
    admission: Admission | None = None,
    ws_manifest_path: Any = None,
    pause_flag_path: Path | None = PAUSE_FLAG_PATH,
    read_inputs: Callable[..., tuple[dict[str, Any] | None, str | None]] | None = None,
    cancel_client: Any = None,
    only_scopes: set[tuple[str, str]] | None = None,
    sub_lanes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Run one pass of 实况偏移线 (optionally scoped to ``sub_lanes`` e.g. ``('A',)`` or ``('B',)``)."""
    paused = pause_flag_path is not None and pause_flag_path.exists()
    stopped = (
        "live_paused" if paused
        else "live_intent_disarmed" if not lane_orders.live_intent_armed()
        else None
    )
    if stopped:
        return {
            "schema": "obs_vs_fc_shift_lane_receipt_v1",
            "lane": LANE,
            "title": TITLE,
            "state": stopped,
            "evaluated": 0,
            "shadow_controls": 0,
            "planned": 0,
            "submitted": 0,
            "filled": 0,
        }
    cfg = {**OBS_VS_FC_SHIFT_DEFAULT_SETTINGS, **dict(settings or lane_settings(LANE))}
    if cfg.get("enabled") is not True:
        return {
            "schema": "obs_vs_fc_shift_lane_receipt_v1",
            "lane": LANE,
            "title": TITLE,
            "state": "lane_paused",
            "evaluated": 0,
            "shadow_controls": 0,
            "planned": 0,
            "submitted": 0,
            "filled": 0,
        }
    if str(cfg.get("rule")) != RULE:
        raise ValueError(f"obs_vs_fc_shift_rule_unknown:{cfg.get('rule')}")

    ensure_lane_schema(target_conn)
    resting_synced = _sync_resting_evaluations(target_conn, now_utc=now_utc)
    maker_cancelled = _cancel_invalidated_maker_orders(
        target_conn, now_utc=now_utc, cfg=cfg, read_inputs=read_inputs, cancel_client=cancel_client
    )
    cycles_settled = settle_stuck_lane_cycles(target_conn)
    gate = admission or (lambda station, conn: live_station_admission(station, conn=conn))
    live = cfg.get("live_ws_book", True) is True
    manifest: dict[str, Any] = {}

    def manifest_root() -> Mapping[str, Any] | None:
        if "root" not in manifest:
            manifest["root"] = _ws_manifest_root(ws_manifest_path) if live else None
        return manifest["root"]

    planned = plan_obs_vs_fc_shift(
        target_conn,
        canonical_conn,
        now_utc=now_utc,
        cfg=cfg,
        gate=gate,
        manifest_root=manifest_root,
        read_inputs=read_inputs,
        only_scopes=only_scopes,
        sub_lanes=sub_lanes,
    )
    receipts: list[dict[str, Any]] = []
    submitted = filled = 0
    aborted_pairs: set[str] = set()

    for plan in planned["plans"]:
        pair_gid = plan.get("pair_group_id")
        if pair_gid and pair_gid in aborted_pairs:
            target_conn.execute(
                f"UPDATE {EVALUATION_TABLE} SET sent=0, filled_shares=0, refusal=?, send_json=?"
                " WHERE order_intent_id=?",
                (
                    "pair_aborted_first_leg_unfilled",
                    json.dumps({"state": "aborted", "reason": "pair_aborted_first_leg_unfilled", "at": now_utc},
                               ensure_ascii=False, sort_keys=True),
                    plan["order_intent_id"],
                ),
            )
            receipts.append({
                "station_id": plan["station_id"],
                "event_date": plan["event_date"],
                "sub_lane": plan["sub_lane"],
                "pair_group_id": pair_gid,
                "bucket": plan["bucket"],
                "state": "aborted",
                "reason": "pair_aborted_first_leg_unfilled",
                "order_intent_id": plan["order_intent_id"],
            })
            continue

        details = {
            "schema": "obs_vs_fc_shift_lane_decision_v1",
            "lane": LANE,
            "sub_lane": plan["sub_lane"],
            "title": TITLE,
            "rule": plan["rule"],
            "decision_signature": {"stage": "P0", "lane": LANE, "rule": plan["rule"]},
            "forward_evidence_binding": {
                "decision_at_utc": now_utc,
                "probability_stage": "P0",
                "probability_decision_at_utc": plan.get("model_decision_at_utc"),
                "probability_artifact_sha256": plan.get("p0_root_content_sha256"),
                "probability_envelope_id": plan.get("p0_root_checkpoint_id"),
                "v10_evidence_envelope_id": plan.get("model_envelope_id"),
                "ws_snapshot_id": plan["snapshot_id"],
            },
            "plan": plan,
        }
        is_maker = bool(plan.get("post_only"))
        entry = send_lane_buy(
            target_conn,
            lane=LANE,
            intent_id=plan["order_intent_id"],
            station_id=plan["station_id"],
            event_date=plan["event_date"],
            settlement_timezone=plan["settlement_timezone"],
            bucket=plan["bucket"],
            token_id=plan["token_id"],
            price=plan["limit_price"],
            shares=plan["shares"],
            side="YES",
            execution_candidate=str(plan.get("execution_candidate") or EXECUTION_CANDIDATE),
            fok_price_cap=(None if is_maker else float(plan["fok_price_cap"])),
            expiration=(int(plan["expiration"]) if plan.get("expiration") is not None else None),
            tick_size=(float(plan["tick_size"]) if plan.get("tick_size") not in (None, "") else None),
            intent_body={
                "schema": SCHEMA,
                "rule": plan["rule"],
                "strategy_id": STRATEGY_ID,
                "order_type": plan["order_type"],
                "post_only": is_maker,
                **({"own_horizon": True} if is_maker else {}),
                "plan": plan,
            },
            transport=transport,
            live_submit_authorized=live_submit_authorized,
            decision_details=details,
        )
        sent = bool(entry.get("exchange_post_started"))
        matched = float(entry.get("matched_size") or 0.0)
        matched_notional = _finite_float(entry.get("matched_notional_usdc"))
        submitted += int(sent)
        filled += int(matched > 0.0)
        if pair_gid and matched <= 0.0:
            aborted_pairs.add(str(pair_gid))
        if matched > 0.0:
            outcome = None
        elif not sent:
            outcome = f"send:{entry.get('reason') or entry.get('state')}"
        elif is_maker and str(entry.get("state") or "") == "submitted":
            outcome = f"resting:{entry.get('event_type') or 'POST_ACK'}"
        else:
            outcome = f"send:{entry.get('event_type') or 'killed'}:{entry.get('reason') or ''}".rstrip(":")
        send = {
            "state": entry.get("state"),
            "event_type": entry.get("event_type"),
            "reason": entry.get("reason"),
            "matched_size": matched,
            **(
                {"matched_notional_usdc": round(float(matched_notional), 6)}
                if matched_notional is not None and matched_notional > 0.0
                else {}
            ),
            "exchange_post_started": sent,
            "at": now_utc,
        }
        target_conn.execute(
            f"UPDATE {EVALUATION_TABLE} SET sent=?, filled_shares=?, refusal=?, send_json=?"
            " WHERE order_intent_id=?",
            (
                int(sent),
                matched,
                outcome,
                json.dumps(send, ensure_ascii=False, sort_keys=True),
                plan["order_intent_id"],
            ),
        )
        receipts.append({
            "station_id": plan["station_id"],
            "event_date": plan["event_date"],
            "sub_lane": plan["sub_lane"],
            "pair_group_id": pair_gid,
            "evidence_hour": plan["evidence_hour"],
            "zone": plan["zone"],
            "signal_s": plan["signal_s"],
            "bucket": plan["bucket"],
            "price": plan["limit_price"],
            "shares": plan["shares"],
            "order_intent_id": plan["order_intent_id"],
            **send,
        })

    return {
        "schema": "obs_vs_fc_shift_lane_receipt_v1",
        "lane": LANE,
        "title": TITLE,
        "rule": RULE_VERSION,
        "state": "ok",
        "settings": cfg,
        "evaluated": len(planned["evaluations"]),
        "shadow_controls": int(planned["shadow_controls"]),
        "planned": len(planned["plans"]),
        "submitted": submitted,
        "filled": filled,
        "skipped": planned["skipped"],
        "refusals": sorted({str(e["refusal"]) for e in planned["evaluations"] if e.get("refusal")}),
        "cycles_settled": cycles_settled,
        "resting_synced": resting_synced,
        "maker_cancelled": maker_cancelled,
        "receipts": receipts,
    }


__all__ = [
    "EVALUATION_TABLE",
    "EXECUTION_CANDIDATE",
    "INTENT_PREFIX",
    "LANE",
    "MAKER_EXECUTION_CANDIDATE",
    "RULE",
    "RULE_VERSION",
    "SUB_LANE_A",
    "SUB_LANE_B",
    "SUB_LANE_C",
    "TITLE",
    "ZONE_LABELS",
    "afternoon_pair_indices",
    "ask_top_depth",
    "classify_shift_zone",
    "dual_bucket_equal_payout_take",
    "ensure_lane_schema",
    "execute_obs_vs_fc_shift",
    "lane_cost_today",
    "obs_vs_fc_shift_reading",
    "plan_obs_vs_fc_shift",
    "postpeak_maker_quote",
    "select_entangled_pair_b",
    "small_stake_taker_take",
    "sublane_a_cold_shift_solar_tau_refusal",
    "sublane_a_required_edge",
    "sublane_a_shift_horizon_refusal",
    "sublane_a_solar_tau_upper_refusal",
    "sublane_b_solar_tau_refusal",
]
