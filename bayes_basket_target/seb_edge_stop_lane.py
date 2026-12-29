"""SEB-BSM x P1 Mode-Anchored Hybrid Execution Lane (``seb_edge_stop`` v2).

User ruling 2026-12-06 v2 (「生产车道的订单太少了，根据SEB-BSM和p1,开发设计新的交易执行策略！」):

Replaces the starved v1 pure-``P_seb`` narrow-gate taker rule with a unified
4-pillar ``SEB-BSM x P1`` multi-modal execution engine validated across 49 days
(19,133 real CLOB orderbooks) & strict 34-day OOS:

1. **Smart Evidence Clock Decoupling (``max_evidence_lag_hours = 1``)**:
   Admits freshly committed ``p0_seb_bayes_v2`` envelopes (``model_age <= 1800s``)
   with ``0 <= local_hour - ev_hour <= 1``, eliminating the 45-min/h satellite-lag
   deadlock across all 15+ Europe/UK/ME/Africa stations while preserving daytime
   anti-satellite-dropout protection.
2. **SEB-BSM x P1 Conservative Belief & 3-Regime State Machine**:
   Anchors directly on calibrated ``P1(B_k)`` without secondary ``tau`` re-blending,
   applying single-parameter symmetric inter-model ambiguity discount
   ``P_exec(B_k) = max(0, P1(B_k) - 0.25 * |P1(B_k) - P_seb(B_k)|)``, modulated by
   ``SEB-BSM`` regimes:
     - ``LOCK_CAP`` (``p0_seb_bayes_v12`` native ``p_peak_locked >= 0.72`` guarded
       against ``NOCTURNAL_WARM_ADV`` / ``post_pk_adv > 0.05``, or verified cooling
       lock / onshore sea-breeze / rain-cloud cap / shallow BLH inversion):
       lowers required edge hurdle on dual-model-confirmed Mode / Co-Mode buckets.
     - ``SURGE_SWING`` (cloud breakup / Foehn & warm advection /
       deep-BLH dry mixing): sets intermediate catalyst edge hurdle.
     - ``STEADY``: neutral boundary-layer evolution requiring higher conviction.
3. **Mode-Anchored Multi-Structure & Hybrid Execution (All 49 C+F Stations, 10–17h)**:
     - **Tier 1A ``TAKER_1B``**: Strict Mode / near-tied Co-Mode anchor
       (eliminating Rank 1+ shoulder/tail negative-EV bleed), independent dual-model
       confirmation (``P1`` & ``P_seb``), smooth spread-penalized edge hurdle
       (up to ``spread <= 0.18``), and small-order adaptive depth (``>= $1.50``).
     - **Tier 1B ``TAKER_2B``**: Floor-locked or ``LOCK_CAP`` adjacent 2-bucket
       independent-share cover (``dual_bucket_equal_payout_take`` per 2026-12-02
       ruling 「不按照等股腿买」) when ``P_exec(k)+P_exec(k+1) >= 0.72`` and
       ``ask1+ask2 in [0.35, 0.85]``; thinner leg sent first, atomic abort on miss.
     - **Tier 2 ``MAKER_1B``**: Dominant-Mode (``P_exec >= 0.65``) passive 15-min
       GTD ``post_only=True`` (``own_horizon=True``) BUY YES when wide spread
       (``>= 0.08``) blocks Taker, quoted at ``<= min(bid+1t, ask-1t, 0.62, P_exec-0.20)``
       with sub-second Fast-React auto-cancel on edge decay or dead-bucket exclusion.
4. **Dual-Model Invalidation Active Stop-Loss (``SELL_STOP``)**:
   Exits own losing 1B positions (``bid < entry_px``) via price-floored FOK SELL
   ONLY when BOTH ``P1(B_k) <= mid`` and ``P_seb(B_k) <= mid`` (or bucket excluded),
   avoiding integer-METAR single-model whip-saws while cutting physically broken legs.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import exit_orders, lane_orders
from .certain_win_recycle import _floor_cents, _registry_rows
from .contracts import ContractError, P0_MOS_POSTERIOR_VERSION, ProbabilityEnvelope, content_sha256
from .exit_orders import Transport, default_position_reader, lane_sold_and_open, send_exit_sell
from .lane_common import (
    DEFAULT_MIN_ORDER_SHARES,
    MIN_MARKETABLE_NOTIONAL_USDC,
    PAUSE_FLAG_PATH,
    _book,
    _cash_refusal,
    _sendable_sell_shares,
    _sendable_shares,
    _ws_manifest_root,
    book_features,
    canonical_observation_freshness_refusal,
    is_overnight_frontal_peak_locked,
    live_ws_snapshot,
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
from .obs_vs_fc_shift_lane import (
    GTD_MIN_HORIZON_SECONDS,
    _active_v10_scopes,
    _finite_float,
    _geometry_width_and_centers,
    _station_settlement_unit,
    dual_bucket_equal_payout_take,
    small_stake_taker_take,
)
from .seb_bayes_p1 import (
    censored_bucket_logprobs,
    compute_canonical_mixture_seb_bucket_probabilities,
    compute_pure_seb_bucket_probabilities,
    compute_subint_seb_bucket_probabilities,
)
from .settlement_time import hours_to_settlement, settlement_day_state
from .stage_authority import assert_mos_current_root
from .strategy_lanes import (
    LANE_OBS_VS_FC_SHIFT,
    LANE_SEB_EDGE_STOP,
    SEB_EDGE_STOP_DEFAULT_SETTINGS,
    lane_settings,
    resolve_kelly_leg_sizing,
    shrink_prob_logit_market_prior,
)

LANE = LANE_SEB_EDGE_STOP
STRATEGY_ID = "bayes_basket_target_v1"
SCHEMA = "seb_edge_stop_lane_plan_v2"
RULE = "seb_bsm_p1_mode_hybrid_v3"
LEGACY_RULE_V1 = "seb_v2_pure_edge_stop_loss_mid_v1"
ACCEPTED_RULES = frozenset({RULE, LEGACY_RULE_V1})
RULE_VERSION = "seb_bsm_p1_mode_hybrid_v3"

ACTION_BUY = "BUY"
ACTION_SELL_STOP = "SELL_STOP"
ACTION_SELL_TP = "SELL_TP"
EXECUTION_CANDIDATE = "TAKER_FOK"
MAKER_EXECUTION_CANDIDATE = "MAKER"

MODE_TAKER_1B = "TAKER_1B"
MODE_TAKER_2B = "TAKER_2B"
MODE_MAKER_1B = "MAKER_1B"

REGIME_LOCK_CAP = "LOCK_CAP"
REGIME_SURGE_SWING = "SURGE_SWING"
REGIME_STEADY = "STEADY"
BRAKE_MODE_P1_ENTROPY = "p1_entropy_brake"
BRAKE_MODE_LEGACY_DISAGREE_K = "legacy_disagree_k"
BRAKE_MODE_LCB_VAR = "lcb_var_brake"
STOP_POLICY_P1_BID_NET = "p1_bid_net"
STOP_POLICY_P1_MID = "p1_mid"
STOP_POLICY_DUAL_MODEL_MID = "dual_model_mid"
LOCK_CAP_MIN_PEAK_LOCKED: float = 0.72
LOCK_CAP_MAX_POST_PK_ADV: float = 0.05
CERTAIN_WIN_RECYCLE_FRICTION_PER_SHARE: float = 0.001


def is_pure_p1_mode(
    *,
    brake_mode: str | None = None,
    belief: Mapping[str, Any] | None = None,
    cfg: Mapping[str, Any] | None = None,
) -> bool:
    """True when ``seb_edge_stop`` runs in Stage-A-free pure-``P1`` entropy-brake mode."""
    if isinstance(belief, Mapping) and belief.get("pure_p1_mode") is not None:
        return bool(belief["pure_p1_mode"])
    bm = brake_mode
    if not bm and isinstance(belief, Mapping):
        bm = belief.get("brake_mode")
    if not bm and isinstance(cfg, Mapping):
        bm = cfg.get("brake_mode")
    return str(bm or "").strip().lower() == BRAKE_MODE_P1_ENTROPY

EVALUATION_TABLE = "seb_edge_stop_lane_evaluation"
INTENT_PREFIX = "sebedge"
TITLE = "SEB-BSM×P1众数混合线"

Admission = Callable[[str, sqlite3.Connection], Mapping[str, Any]]
PositionReader = Callable[[str], Mapping[str, Any]]

EVALUATION_DDL = (
    f"CREATE TABLE IF NOT EXISTS {EVALUATION_TABLE} ("
    " evaluation_id TEXT PRIMARY KEY,"
    " lane TEXT NOT NULL,"
    " action TEXT NOT NULL,"
    " execution_mode TEXT,"
    " seb_regime TEXT,"
    " pair_group_id TEXT,"
    " pair_leg_index INTEGER,"
    " pair_other_bucket TEXT,"
    " pair_cost_sum REAL,"
    " station_id TEXT NOT NULL,"
    " event_date TEXT NOT NULL,"
    " bucket TEXT NOT NULL,"
    " side TEXT NOT NULL,"
    " evaluated_at_utc TEXT NOT NULL,"
    " local_time TEXT,"
    " local_hour INTEGER,"
    " evidence_hour INTEGER,"
    " entry_evidence_hour INTEGER,"
    " rule_version TEXT NOT NULL,"
    " posterior_version TEXT,"
    " settlement_timezone TEXT,"
    " hours_to_settlement REAL,"
    " evidence_mode TEXT,"
    " satellite_source_mode TEXT,"
    " p0_root_checkpoint_id TEXT,"
    " model_envelope_id TEXT,"
    " model_decision_at_utc TEXT,"
    " mu_fut_c REAL,"
    " sigma_fut_c REAL,"
    " nu REAL,"
    " p1_prob REAL,"
    " p_seb REAL,"
    " p_exec REAL,"
    " entry_price REAL,"
    " yes_bid REAL,"
    " yes_ask REAL,"
    " yes_mid REAL,"
    " spread REAL,"
    " edge REAL,"
    " adj_edge REAL,"
    " ask_depth_shares REAL,"
    " ask_depth_usdc REAL,"
    " bid_depth_shares REAL,"
    " snapshot_id TEXT,"
    " book_source TEXT,"
    " book_observed_at TEXT,"
    " book_age_seconds REAL,"
    " price REAL,"
    " shares REAL,"
    " cost_usdc REAL,"
    " fee_usdc_est REAL,"
    " refusal TEXT,"
    " order_intent_id TEXT,"
    " sent INTEGER NOT NULL DEFAULT 0,"
    " filled_shares REAL NOT NULL DEFAULT 0,"
    " send_json TEXT,"
    " features_json TEXT"
    ")"
)
EVALUATION_SCOPE_INDEX_DDL = (
    f"CREATE INDEX IF NOT EXISTS {EVALUATION_TABLE}_scope_idx"
    f" ON {EVALUATION_TABLE}(lane, station_id, event_date, action, evidence_hour, bucket)"
)
EVALUATION_DAY_INDEX_DDL = (
    f"CREATE INDEX IF NOT EXISTS {EVALUATION_TABLE}_day_idx"
    f" ON {EVALUATION_TABLE}(event_date, evaluated_at_utc)"
)
EVALUATION_SENT_INDEX_DDL = (
    f"CREATE INDEX IF NOT EXISTS {EVALUATION_TABLE}_sent_idx"
    f" ON {EVALUATION_TABLE}(lane, action, event_date, order_intent_id)"
    f" WHERE sent = 1"
)
EVALUATION_INTENT_INDEX_DDL = (
    f"CREATE INDEX IF NOT EXISTS {EVALUATION_TABLE}_intent_idx"
    f" ON {EVALUATION_TABLE}(order_intent_id)"
    f" WHERE order_intent_id IS NOT NULL"
)

_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("execution_mode", "TEXT"),
    ("seb_regime", "TEXT"),
    ("pair_group_id", "TEXT"),
    ("pair_leg_index", "INTEGER"),
    ("pair_other_bucket", "TEXT"),
    ("pair_cost_sum", "REAL"),
    ("p1_prob", "REAL"),
    ("p_exec", "REAL"),
    ("adj_edge", "REAL"),
)


def ensure_lane_schema(conn: sqlite3.Connection) -> None:
    conn.execute(EVALUATION_DDL)
    existing = {
        str(r[1]) for r in conn.execute(f"PRAGMA table_info({EVALUATION_TABLE})").fetchall()
    }
    for col_name, col_type in _MIGRATION_COLUMNS:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {EVALUATION_TABLE} ADD COLUMN {col_name} {col_type}")
    conn.execute(EVALUATION_SCOPE_INDEX_DDL)
    conn.execute(EVALUATION_DAY_INDEX_DDL)
    if "order_intent_id" in existing:
        conn.execute(EVALUATION_SENT_INDEX_DDL)
        conn.execute(EVALUATION_INTENT_INDEX_DDL)


def _utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


# ---------------------------------------------------------------------------
# Pure-domain SEB-BSM x P1 belief fusion, regime state machine, and selectors.


def compute_pure_seb_probabilities(
    *,
    geometry: Mapping[str, Any],
    mu_fut_c: float,
    sigma_fut_c: float,
    nu: float,
    excluded_indices: Sequence[int] = (),
    hard_excluded_buckets: Sequence[str] = (),
) -> tuple[list[str], dict[str, float]] | None:
    """Closed-form pure physical ``P_seb(T_max in B_k)`` without stale ``P0`` pooling."""
    if _finite_float(mu_fut_c) is None or _finite_float(sigma_fut_c) is None or _finite_float(nu) is None:
        return None
    return compute_pure_seb_bucket_probabilities(
        geometry=geometry,
        mu_fut_c=float(mu_fut_c),
        sigma_fut_c=float(sigma_fut_c),
        nu=float(nu),
        excluded_indices=excluded_indices,
        hard_excluded_buckets=hard_excluded_buckets,
    )


def compute_subint_seb_probabilities(
    *,
    geometry: Mapping[str, Any],
    mu_fut_c: float,
    sigma_fut_c: float,
    nu: float,
    tau: float | None = None,
    cooling_from_peak_c: float | None = 0.0,
    rad_forcing_c: float | None = 0.0,
    wind_forcing_c: float | None = 0.0,
    upper_air_forcing_c: float | None = 0.0,
    shallow_inv_forcing_c: float | None = 0.0,
    excluded_indices: Sequence[int] = (),
    hard_excluded_buckets: Sequence[str] = (),
    is_integer_metar: bool | None = None,
    scale_by_remaining_heating: bool = False,
) -> tuple[list[str], dict[str, float]] | None:
    """Canonical sub-integer METAR quantized ``P_seb(B1)`` for ``seb_edge_stop``.

    Defaults to ``scale_by_remaining_heating=False`` (full ``1/12`` integer boundary
    variance buffer per 2026-12-09 ruling; ``obs_vs_fc_shift`` explicitly passes ``True``).
    """
    if _finite_float(mu_fut_c) is None or _finite_float(sigma_fut_c) is None or _finite_float(nu) is None:
        return None
    if _geometry_width_and_centers(geometry) is None:
        return None
    return compute_subint_seb_bucket_probabilities(
        geometry=geometry,
        mu_fut_c=float(mu_fut_c),
        sigma_fut_c=float(sigma_fut_c),
        nu=float(nu),
        tau=_finite_float(tau),
        cooling_from_peak_c=_finite_float(cooling_from_peak_c) or 0.0,
        rad_forcing_c=_finite_float(rad_forcing_c) or 0.0,
        wind_forcing_c=_finite_float(wind_forcing_c) or 0.0,
        upper_air_forcing_c=_finite_float(upper_air_forcing_c) or 0.0,
        shallow_inv_forcing_c=_finite_float(shallow_inv_forcing_c) or 0.0,
        excluded_indices=excluded_indices,
        hard_excluded_buckets=hard_excluded_buckets,
        is_integer_metar=is_integer_metar,
        scale_by_remaining_heating=scale_by_remaining_heating,
    )


def classify_seb_bsm_regime(
    *,
    tau: float | None,
    cooling_from_peak_c: float | None = 0.0,
    rad_forcing_c: float | None = 0.0,
    wind_forcing_c: float | None = 0.0,
    upper_air_forcing_c: float | None = 0.0,
    shallow_inv_forcing_c: float | None = 0.0,
    is_integer_metar: bool = False,
    snow_melt_pin: float | None = 0.0,
    rem_climb_c: float | None = None,
    p_peak_locked: float | None = None,
    peak_regime: str | None = None,
    post_pk_adv: float | None = 0.0,
    is_floor_bucket: bool | None = None,
    is_upward_vs_p0: bool | None = None,
    suspend_lock_cap: bool = False,
) -> str:
    """Classify the directionally-aligned 3-state SEB-BSM execution regime (v14 P5).

    2026-12-17 CAND-1 alignment (60d strict OOS +$57.86, Sharpe 6.31->7.91,
    winter flipped +$2.02, 94.8% retention, 0 extra DOF):
    - ``LOCK_CAP``: trusts native ``p_peak_locked >= 0.72`` (guarded against
      ``NOCTURNAL_WARM_ADV`` / ``post_pk_adv > 0.05``) and binds strictly to the
      left-censored floor bucket ``b0`` (``is_floor_bucket is not False``). Shallow
      locks ``[0.65, 0.72)`` and weak post-peak advection ``(0.05, 0.15]`` demote
      cleanly to ``STEADY``. Only falls back to daytime ``cool_lock`` when
      ``p_peak_locked`` is absent in legacy synthetic fixtures.
    - ``SURGE_SWING``: directionally aligned so warm forcing (``net_f >= +0.15``)
      only discounts upward/uncapped targets (``not is_floor_bucket`` and
      ``is_upward_vs_p0 is not False``), never un-cooled floor ``b0`` cap bets;
      symmetric cold-cap forcing (``net_f <= -0.15``, not nocturnal warm adv)
      discounts capped floor ``b0`` bets.
    - ``STEADY``: neutral or directionally-opposed regime requiring base conviction.
    """
    tau_raw_reg = _finite_float(tau)
    tv = max(0.0, min(1.0, float(tau_raw_reg) if tau_raw_reg is not None else 0.5))
    cool = max(0.0, float(_finite_float(cooling_from_peak_c) or 0.0))
    rad_f = float(_finite_float(rad_forcing_c) or 0.0)
    wind_f = float(_finite_float(wind_forcing_c) or 0.0)
    ua_f = float(_finite_float(upper_air_forcing_c) or 0.0)
    inv_overlap = float(_finite_float(shallow_inv_forcing_c) or 0.0)
    p_lk = _finite_float(p_peak_locked)
    pk_reg = str(peak_regime or "").strip().upper()
    padv = max(0.0, float(_finite_float(post_pk_adv) or 0.0))
    net_f = rad_f + wind_f + ua_f - inv_overlap

    is_noct_adv = (pk_reg == "NOCTURNAL_WARM_ADV") or (padv > LOCK_CAP_MAX_POST_PK_ADV)
    if p_lk is not None:
        lock_trigger = p_lk >= LOCK_CAP_MIN_PEAK_LOCKED
    else:
        if is_integer_metar:
            lock_trigger = (tv >= 0.72 and cool >= 0.40) or (tv >= 0.50 and cool >= 1.10)
        else:
            lock_trigger = (tv >= 0.72 and cool >= 0.40) or (tv >= 0.55 and cool >= 0.85)

    if (not suspend_lock_cap) and (not is_noct_adv) and lock_trigger and (is_floor_bucket is not False):
        return REGIME_LOCK_CAP

    warm_surge_raw = (rad_f >= 0.25 or wind_f >= 0.20 or ua_f >= 0.25 or net_f >= 0.30) and net_f >= 0.15
    cold_cap_raw = (
        (not is_noct_adv)
        and (rad_f <= -0.25 or wind_f <= -0.18 or ua_f <= -0.20 or net_f <= -0.30)
        and net_f <= -0.15
    )
    if is_floor_bucket is not None:
        if warm_surge_raw and (not is_floor_bucket) and (is_upward_vs_p0 is not False):
            return REGIME_SURGE_SWING
        if cold_cap_raw and is_floor_bucket:
            return REGIME_SURGE_SWING
        return REGIME_STEADY

    if warm_surge_raw:
        return REGIME_SURGE_SWING
    return REGIME_STEADY


def compute_seb_bsm_p1_joint_belief(
    *,
    ordered_buckets: Sequence[str],
    geometry: Mapping[str, Any],
    p1_probabilities: Mapping[str, float] | None,
    p_seb: Mapping[str, float],
    mu_fut_c: float,
    tau: float | None,
    cooling_from_peak_c: float | None = 0.0,
    rad_forcing_c: float | None = 0.0,
    wind_forcing_c: float | None = 0.0,
    upper_air_forcing_c: float | None = 0.0,
    shallow_inv_forcing_c: float | None = 0.0,
    snow_melt_pin: float | None = 0.0,
    rem_climb_c: float | None = None,
    p_peak_locked: float | None = None,
    peak_regime: str | None = None,
    post_pk_adv: float | None = 0.0,
    hard_excluded_buckets: Sequence[str] = (),
    is_integer_metar: bool | None = None,
    disagree_penalty_k: float = 0.25,
    sigma_fut_eff_c: float | None = None,
    p0_mu_c: float | None = None,
    suspend_lock_cap: bool = False,
    brake_mode: str = "legacy_disagree_k",
    brake_entropy_c: float = 0.055,
    brake_lcb_lambda: float = 0.75,
    brake_var_c0: float = 0.06,
    brake_center_c1: float = 0.02,
    p0_probabilities: Mapping[str, float] | None = None,
) -> dict[str, Any] | None:
    """Compute conservative execution belief ``P_exec(B_k)``.

    - ``p1_entropy_brake`` (production Stage-A-free mode): consumes ONLY calibrated ``P1``
      with 1-DOF normalized Shannon entropy brake ``max(0, P1(k) - c_H * H_norm(P1))``,
      completely decoupled from Stage-A ``P_seb`` and ``p_peak_locked``.
    - ``legacy_disagree_k`` / ``lcb_var_brake``: retained strictly for historical replay parity.
    """
    parsed = _geometry_width_and_centers(geometry)
    if parsed is None:
        return None
    geom_buckets, centers_c, bucket_width_c = parsed
    ordered = [str(b) for b in ordered_buckets]
    if ordered != geom_buckets or not ordered:
        return None

    hard_set = {str(b) for b in (hard_excluded_buckets or ())}
    live_indices = [i for i, b in enumerate(ordered) if b not in hard_set]
    if not live_indices:
        return None
    min_live_idx = live_indices[0]

    b_mode = str(brake_mode or "legacy_disagree_k").strip().lower()
    if b_mode not in {BRAKE_MODE_P1_ENTROPY, BRAKE_MODE_LEGACY_DISAGREE_K, BRAKE_MODE_LCB_VAR}:
        raise ValueError(f"unsupported_seb_brake_mode:{b_mode!r}")
    pure_p1 = b_mode == BRAKE_MODE_P1_ENTROPY

    # Normalize P1 over non-excluded support (in pure_p1 mode, never depend on p_seb)
    raw_p1 = p1_probabilities if isinstance(p1_probabilities, Mapping) and p1_probabilities else p_seb
    raw_ps = raw_p1 if (pure_p1 and (not isinstance(p_seb, Mapping) or not p_seb)) else p_seb
    p1_vec: list[float] = []
    ps_vec: list[float] = []
    for i, b in enumerate(ordered):
        if b in hard_set:
            p1_vec.append(0.0)
            ps_vec.append(0.0)
        else:
            v1 = _finite_float(raw_p1.get(b)) if isinstance(raw_p1, Mapping) else None
            vs = _finite_float(raw_ps.get(b)) if isinstance(raw_ps, Mapping) else None
            if v1 is None or v1 < 0.0:
                return None
            if pure_p1 and (vs is None or vs < 0.0):
                vs = v1
            if vs is None or vs < 0.0:
                return None
            p1_vec.append(float(v1))
            ps_vec.append(float(vs))

    s1 = sum(p1_vec)
    ss = sum(ps_vec)
    if s1 <= 0.0 or ss <= 0.0:
        return None
    p1_vec = [v / s1 for v in p1_vec]
    ps_vec = [v / ss for v in ps_vec]

    tau_raw_reg = _finite_float(tau)
    tv = max(0.0, min(1.0, float(tau_raw_reg) if tau_raw_reg is not None else 0.5))
    cool_v = max(0.0, float(_finite_float(cooling_from_peak_c) or 0.0))
    # In pure_p1 mode, derive floor-bucket lock probability strictly from calibrated P1[b0] (zero Stage-A P_seb leak)
    p_lk_v = float(p1_vec[min_live_idx]) if pure_p1 else _finite_float(p_peak_locked)
    pk_reg_v = str(peak_regime or "").strip().upper() or None
    padv_v = max(0.0, float(_finite_float(post_pk_adv) or 0.0))
    # Charter 53: 37 ICAO whole-°C stations have 1.0°C bucket width; 12 US ASOS stations have 2°F = 1.111°C
    eff_int_metar = bool(bucket_width_c < 1.05) if is_integer_metar is None else bool(is_integer_metar)
    dis_k = max(0.0, float(_finite_float(disagree_penalty_k) if disagree_penalty_k is not None else 0.25))
    b_ent_c = max(0.0, float(_finite_float(brake_entropy_c) if brake_entropy_c is not None else 0.055))
    b_lam = max(0.0, min(1.0, float(_finite_float(brake_lcb_lambda) if brake_lcb_lambda is not None else 0.75)))
    b_c0 = max(0.0, float(_finite_float(brake_var_c0) if brake_var_c0 is not None else 0.06))
    b_c1 = max(0.0, float(_finite_float(brake_center_c1) if brake_center_c1 is not None else 0.02))

    p1_ent_norm = 0.0
    if len(live_indices) >= 2:
        ent_raw = -sum(
            p1_vec[i] * math.log(max(p1_vec[i], 1e-12))
            for i in live_indices
            if p1_vec[i] > 0.0
        )
        p1_ent_norm = max(0.0, min(1.0, ent_raw / math.log(float(len(live_indices)))))

    d_center_val = 0.0
    if b_mode == BRAKE_MODE_LCB_VAR:
        e_p1 = sum(p1_vec[i] * float(centers_c[i]) for i in live_indices)
        e_ps = sum(ps_vec[i] * float(centers_c[i]) for i in live_indices)
        sig0_L_val = 0.0
        if isinstance(p0_probabilities, Mapping) and p0_probabilities:
            p0_live = [max(0.0, float(_finite_float(p0_probabilities.get(ordered[i])) or 0.0)) for i in live_indices]
            s0_live = sum(p0_live)
            if s0_live > 0.0:
                p0_norm = [v / s0_live for v in p0_live]
                mu0_L_val = sum(p0_norm[j] * float(centers_c[idx]) for j, idx in enumerate(live_indices))
                var0_L_val = sum(p0_norm[j] * ((float(centers_c[idx]) - mu0_L_val) ** 2) for j, idx in enumerate(live_indices))
                sig0_L_val = math.sqrt(max(var0_L_val, 0.0))
        denom_c = max(sig0_L_val, float(bucket_width_c), 1e-6)
        d_center_val = abs(e_p1 - e_ps) / denom_c

    p_exec_map: dict[str, float] = {}
    p1_out: dict[str, float] = {}
    ps_out: dict[str, float] = {}
    for i, b in enumerate(ordered):
        p1_v = p1_vec[i]
        ps_v = ps_vec[i]
        p1_out[b] = round(p1_v, 6)
        ps_out[b] = round(ps_v, 6)
        if b in hard_set or i < min_live_idx:
            p_exec_map[b] = 0.0
            continue
        if pure_p1:
            pe = max(0.0, p1_v - b_ent_c * p1_ent_norm)
        elif b_mode == BRAKE_MODE_LCB_VAR:
            blend_v = (1.0 - b_lam) * p1_v + b_lam * ps_v
            pen_v = b_c0 * p1_v * (1.0 - p1_v) + b_c1 * d_center_val
            pe = max(0.0, min(p1_v, blend_v) - pen_v)
        else:
            pe = max(0.0, p1_v - dis_k * abs(p1_v - ps_v))
        p_exec_map[b] = round(pe, 6)

    mode_idx = max(live_indices, key=lambda idx: (p_exec_map[ordered[idx]], -idx))
    mode_bucket = ordered[mode_idx]

    live_p1_sorted = sorted((p1_vec[i] for i in live_indices), reverse=True)
    p1_lead = (
        round(float(live_p1_sorted[0] - live_p1_sorted[1]), 6)
        if len(live_p1_sorted) >= 2
        else round(float(live_p1_sorted[0]), 6)
    )
    sf_eff = _finite_float(sigma_fut_eff_c)
    sigma_tilde = round(float(sf_eff) / float(bucket_width_c), 6) if (sf_eff is not None and sf_eff > 0.0 and bucket_width_c > 0.0) else None
    p0_mu_v = _finite_float(p0_mu_c)
    p0_base_idx: int | None = None
    if p0_mu_v is not None:
        shi = geometry.get("shi")
        if isinstance(shi, Sequence) and len(shi) == len(centers_c):
            p0_base_idx = len(centers_c) - 1
            for k_i in range(len(centers_c) - 1):
                hi_v = _finite_float(shi[k_i])
                if hi_v is not None and p0_mu_v < hi_v:
                    p0_base_idx = k_i
                    break
        else:
            p0_base_idx = min(range(len(centers_c)), key=lambda k_i: abs(p0_mu_v - float(centers_c[k_i])))

    regime = classify_seb_bsm_regime(
        tau=tv,
        cooling_from_peak_c=cool_v,
        rad_forcing_c=rad_forcing_c,
        wind_forcing_c=wind_forcing_c,
        upper_air_forcing_c=upper_air_forcing_c,
        shallow_inv_forcing_c=shallow_inv_forcing_c,
        is_integer_metar=eff_int_metar,
        snow_melt_pin=snow_melt_pin,
        rem_climb_c=rem_climb_c,
        p_peak_locked=p_lk_v,
        peak_regime=pk_reg_v,
        post_pk_adv=padv_v,
        is_floor_bucket=(mode_idx == min_live_idx),
        is_upward_vs_p0=(mode_idx >= p0_base_idx if p0_base_idx is not None else None),
        suspend_lock_cap=bool(suspend_lock_cap),
    )
    if suspend_lock_cap:
        lock_late_confirmed = False
    elif p_lk_v is not None:
        lock_late_confirmed = bool(p_lk_v >= LOCK_CAP_MIN_PEAK_LOCKED)
    else:
        if eff_int_metar:
            lock_late_confirmed = bool((tv >= 0.72 and cool_v >= 0.40) or (tv >= 0.50 and cool_v >= 1.10))
        else:
            lock_late_confirmed = bool((tv >= 0.72 and cool_v >= 0.40) or (tv >= 0.55 and cool_v >= 0.85))
    out_belief = {
        "seb_regime": regime,
        "lock_late_confirmed": lock_late_confirmed,
        "p_peak_locked": round(p_lk_v, 5) if p_lk_v is not None else None,
        "peak_regime": pk_reg_v,
        "post_pk_adv": round(padv_v, 4),
        "alpha_seb": 0.0,
        "disagree_penalty_k": round(dis_k, 4),
        "brake_mode": b_mode,
        "brake_entropy_c": round(b_ent_c, 6),
        "p1_entropy_norm": round(p1_ent_norm, 6),
        "pure_p1_mode": pure_p1,
        "brake_lcb_lambda": round(b_lam, 4),
        "brake_var_c0": round(b_c0, 4),
        "brake_center_c1": round(b_c1, 4),
        "brake_d_center": round(d_center_val, 6),
        "tau": round(tv, 5),
        "cooling_from_peak_c": round(cool_v, 4),
        "rad_forcing_c": round(float(_finite_float(rad_forcing_c) or 0.0), 4),
        "wind_forcing_c": round(float(_finite_float(wind_forcing_c) or 0.0), 4),
        "upper_air_forcing_c": round(float(_finite_float(upper_air_forcing_c) or 0.0), 4),
        "shallow_inv_forcing_c": round(float(_finite_float(shallow_inv_forcing_c) or 0.0), 4),
        "is_integer_metar": eff_int_metar,
        "p1_lead": p1_lead,
        "sigma_tilde": sigma_tilde,
        "p0_base_idx": p0_base_idx,
        "min_live_idx": min_live_idx,
        "min_live_bucket": ordered[min_live_idx],
        "mode_idx": mode_idx,
        "mode_bucket": mode_bucket,
        "mode_p_exec": p_exec_map[mode_bucket],
        "bucket_width_c": round(bucket_width_c, 6),
        "centers_c": [round(float(c), 4) for c in centers_c],
        "p1": p1_out,
        "p_seb": ps_out,
        "p_exec": p_exec_map,
    }
    if suspend_lock_cap:
        out_belief["suspend_lock_cap"] = True
    return out_belief


def regime_required_edge(
    *,
    seb_regime: str,
    local_hour: int,
    tau: float | None,
    cfg: Mapping[str, Any],
    lock_late_confirmed: bool = True,
) -> float:
    tau_f = _finite_float(tau)
    e_cat = float(cfg.get("edge_catalyst", 0.085))
    e_sur = float(cfg.get("edge_surge", e_cat))
    e_ste = float(cfg.get("edge_steady", 0.135))
    e_lat = float(cfg.get("edge_late_lock", 0.070))
    late_tau = float(_finite_float(cfg.get("late_lock_min_tau")) or 0.75)
    is_late = (tau_f >= late_tau - 1e-9) if tau_f is not None else (int(local_hour) >= 15)
    if seb_regime == REGIME_LOCK_CAP and lock_late_confirmed and is_late:
        return e_lat
    if seb_regime == REGIME_LOCK_CAP:
        return e_cat
    if seb_regime == REGIME_SURGE_SWING:
        return e_sur
    return e_ste


def effective_1b_caps(
    *,
    cfg: Mapping[str, Any],
    settlement_unit: str | None = None,
    local_hour: int = 13,
    stake_usdc: float = 2.0,
    tau: float | None = None,
) -> tuple[float, float]:
    """Resolve effective ``(max_ask, max_leg_notional_usdc)`` for ``TAKER_1B``.

    - Base stations: ``max_ask`` (default ``0.76``) paired with ``max(max_leg_notional_usdc, stake * 1.3)``.
    - US ``°F`` stations in afternoon solar phase (``tau >= f_afternoon_min_tau`` [0.45] when ``tau``
      is finite, falling back to ``local_hour >= f_afternoon_start_hour`` [13] only when ``tau`` is None):
      unlocks ``f_afternoon_max_ask`` (default ``0.86``) and ``f_afternoon_max_leg_notional_usdc`` (``4.5``).
    """
    eff_max_ask = float(cfg.get("max_ask", 0.76))
    eff_max_leg_notional = max(
        float(cfg.get("max_leg_notional_usdc", 3.85)),
        round(float(stake_usdc) * 1.3, 2),
    )
    if str(settlement_unit or "").strip().upper() == "F":
        f_start = _finite_float(cfg.get("f_afternoon_start_hour"))
        f_min_tau = _finite_float(cfg.get("f_afternoon_min_tau"))
        f_ask = _finite_float(cfg.get("f_afternoon_max_ask"))
        f_notional = _finite_float(cfg.get("f_afternoon_max_leg_notional_usdc"))
        tau_f = _finite_float(tau)
        if tau_f is not None and f_min_tau is not None and f_min_tau > 0.0:
            in_f_afternoon = tau_f >= float(f_min_tau) - 1e-9
        else:
            in_f_afternoon = f_start is not None and int(local_hour) >= int(f_start)
        if in_f_afternoon and f_ask is not None and float(f_ask) > eff_max_ask:
            eff_max_ask = float(f_ask)
            if f_notional is not None:
                eff_max_leg_notional = max(eff_max_leg_notional, float(f_notional))
    return eff_max_ask, eff_max_leg_notional


def _is_frontal_peak_lock_exempt(
    *,
    p_peak_locked: float | None = None,
    peak_regime: str | None = None,
    post_pk_adv: float | None = None,
    rmax_c: float | None = None,
    cooling_from_peak_c: float | None = None,
    p0_mu_c: float | None = None,
) -> bool:
    """Only empirically verified overnight cold-front peak locks (``rmax >= p0_mu`` and
    ``cooling >= 0.8°C`` with no nocturnal warm advection ``post_pk_adv <= 0.05``) may
    exempt ``min_entry_tau = 0.30`` (Pack B B1: removes the ``p_peak_locked >= 0.65``
    pre-sunrise early-entry loophole).
    """
    _ = p_peak_locked
    is_noct_adv = (
        str(peak_regime or "").strip().upper() == "NOCTURNAL_WARM_ADV"
        or (_finite_float(post_pk_adv) or 0.0) > LOCK_CAP_MAX_POST_PK_ADV + 1e-9
    )
    if is_noct_adv:
        return False
    return is_overnight_frontal_peak_locked(
        rmax_c=rmax_c,
        cooling_from_peak_c=cooling_from_peak_c,
        p0_mu_c=p0_mu_c,
    )


def hours_to_peak_entry_refusal(
    *,
    local_hour: int,
    hours_to_peak: float | None,
    max_entry_hours_to_peak: float | None = 6.0,
    p_peak_locked: float | None = None,
    peak_regime: str | None = None,
    post_pk_adv: float | None = None,
    rmax_c: float | None = None,
    cooling_from_peak_c: float | None = None,
    p0_mu_c: float | None = None,
    fallback_entry_hours: Sequence[int] = (10, 11, 12, 13, 14, 15, 16, 17),
) -> str | None:
    """Dynamic thermal-peak entry gate for ``seb_edge_stop`` (exempting genuine frontal peak locks)."""
    max_h2p = _finite_float(max_entry_hours_to_peak)
    if max_h2p is None or max_h2p <= 0.0:
        return None
    if _is_frontal_peak_lock_exempt(
        p_peak_locked=p_peak_locked,
        peak_regime=peak_regime,
        post_pk_adv=post_pk_adv,
        rmax_c=rmax_c,
        cooling_from_peak_c=cooling_from_peak_c,
        p0_mu_c=p0_mu_c,
    ):
        return None
    h2p = _finite_float(hours_to_peak)
    if h2p is None:
        if int(local_hour) not in {int(h) for h in fallback_entry_hours}:
            return f"hours_to_peak_missing_outside_fallback_h{int(local_hour)}"
        return None
    if h2p > max_h2p + 1e-9:
        return f"hours_to_peak_too_early:{h2p:.2f}>{max_h2p:.2f}"
    return None


def solar_tau_entry_refusal(
    *,
    tau: float | None,
    min_entry_tau: float | None = 0.0,
    local_hour: int | None = None,
    p_peak_locked: float | None = None,
    peak_regime: str | None = None,
    post_pk_adv: float | None = None,
    rmax_c: float | None = None,
    cooling_from_peak_c: float | None = None,
    p0_mu_c: float | None = None,
    fallback_entry_hours: Sequence[int] = (10, 11, 12, 13, 14, 15, 16, 17),
) -> str | None:
    """Dimensionless clear-sky solar-progress ``tau`` entry gate for ``seb_edge_stop`` (zero hardcoded clock)."""
    min_t = _finite_float(min_entry_tau)
    if min_t is None or min_t <= 0.0:
        return None
    if _is_frontal_peak_lock_exempt(
        p_peak_locked=p_peak_locked,
        peak_regime=peak_regime,
        post_pk_adv=post_pk_adv,
        rmax_c=rmax_c,
        cooling_from_peak_c=cooling_from_peak_c,
        p0_mu_c=p0_mu_c,
    ):
        return None
    tv = _finite_float(tau)
    if tv is None:
        if local_hour is not None and int(local_hour) not in {int(h) for h in fallback_entry_hours}:
            return f"entry_solar_tau_missing_outside_fallback_h{int(local_hour)}"
        return None
    if tv < min_t - 1e-9:
        return f"entry_solar_tau_too_early:{tv:.3f}<{min_t:.2f}"
    return None


def size_dominant_maker_quote(
    book_row: Mapping[str, Any] | None,
    stake_usdc: float,
    *,
    p_exec_val: float,
    tick_size: Any,
    min_shares: float = DEFAULT_MIN_ORDER_SHARES,
    min_maker_edge: float = 0.20,
    min_maker_bid: float = 0.25,
    max_maker_bid: float = 0.62,
    min_maker_spread: float = 0.08,
    max_leg_notional_usdc: float = 3.2,
) -> dict[str, Any]:
    """Size a passive 15-min GTD ``post_only`` BUY YES on a wide-spread dominant Mode."""
    out: dict[str, Any] = {
        "limit_price": None,
        "shares": None,
        "cost_usdc": None,
        "best_ask": None,
        "best_bid": None,
        "spread": None,
        "refusal": None,
    }
    feat = book_features(book_row)
    bb = _finite_float(feat.get("best_bid"))
    ba = _finite_float(feat.get("best_ask"))
    out["best_bid"] = bb
    out["best_ask"] = ba
    if bb is None or not (0.0 < bb < 1.0):
        out["refusal"] = "maker_no_bid"
        return out
    if bb > float(max_maker_bid) + 1e-9:
        out["refusal"] = f"maker_bid_above_cap:{bb:.3f}>{float(max_maker_bid):.3f}"
        return out
    if ba is None or not (0.0 < ba < 1.0):
        out["refusal"] = "maker_no_ask"
        return out
    sp = round(ba - bb, 6)
    out["spread"] = sp
    if sp < float(min_maker_spread) - 1e-9:
        out["refusal"] = f"maker_spread_narrow:{sp:.3f}<{float(min_maker_spread):.3f}"
        return out

    tick = _finite_float(tick_size)
    if tick is None or tick <= 0.0:
        tick = 0.01
    fair_cap = float(p_exec_val) - float(min_maker_edge)
    raw_px = min(bb + tick, ba - tick, float(max_maker_bid), fair_cap)
    price = round(math.floor((raw_px + 1e-9) / tick) * tick, 6)
    if price < float(min_maker_bid) - 1e-9:
        out["refusal"] = f"maker_bid_below_floor:{price:.3f}<{float(min_maker_bid):.3f}"
        return out
    if price > float(max_maker_bid) + 1e-9:
        out["refusal"] = f"maker_bid_above_cap:{price:.3f}>{float(max_maker_bid):.3f}"
        return out
    if price >= ba - 1e-9:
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
    if shares is None or shares < float(min_shares) - 1e-9:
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


STEADY_WALL_DEPTH_STAKE_MULT: float = 5.0
STEADY_WALL_MIN_REF_USDC: float = 15.0
PREPEAK_HORIZON_ANCHOR_HOURS: float = 3.0


def steady_ask_depth_wall_penalty(
    *,
    seb_regime: str,
    ask_depth_usdc: float | None,
    stake_usdc: float,
    wall_k: float,
) -> float:
    """1-DOF dimensionless seller-wall elasticity for neutral-physics ``STEADY`` regime (SW2).

    Only activates when ``seb_regime == REGIME_STEADY`` and top-of-book ask notional
    exceeds ``max(15.0, 5 * stake_usdc)``: ``wall_k * ln(ask_depth_usdc / ref_depth)``.
    Returns ``0.0`` for ``LOCK_CAP`` / ``SURGE_SWING``, thin books, or ``wall_k <= 0``.
    """
    k = _finite_float(wall_k)
    dep = _finite_float(ask_depth_usdc)
    st = _finite_float(stake_usdc)
    if seb_regime != REGIME_STEADY or k is None or k <= 0.0 or dep is None or dep <= 0.0:
        return 0.0
    ref_depth = max(
        STEADY_WALL_MIN_REF_USDC,
        STEADY_WALL_DEPTH_STAKE_MULT * (st if (st is not None and st > 0.0) else 3.0),
    )
    if dep <= ref_depth:
        return 0.0
    return round(k * math.log(dep / ref_depth), 6)


def prepeak_horizon_penalty(
    *,
    seb_regime: str,
    hours_to_peak: float | None,
    horizon_k: float,
    anchor_hours: float = PREPEAK_HORIZON_ANCHOR_HOURS,
) -> float:
    """1-DOF continuous pre-peak horizon elasticity across all regimes (T3 + CAND-1).

    Activates for all regimes (``STEADY`` / ``LOCK_CAP`` / ``SURGE_SWING``; CAND-1
    removes the ``SURGE_SWING`` exemption, -1 special-case branch) whenever
    ``hours_to_peak > anchor_hours`` (default ``3.0h``):
    ``horizon_k * (hours_to_peak - anchor_hours)``.
    Returns ``0.0`` for missing/non-finite ``hours_to_peak``,
    ``hours_to_peak <= anchor_hours``, or ``horizon_k <= 0``.
    """
    _ = seb_regime
    k = _finite_float(horizon_k)
    h2p = _finite_float(hours_to_peak)
    anc = _finite_float(anchor_hours)
    if (
        k is None
        or k <= 0.0
        or h2p is None
        or anc is None
        or h2p <= anc
    ):
        return 0.0
    return round(k * (h2p - anc), 6)


def prepeak_solar_tau_penalty(
    *,
    tau: float | None,
    tau_k: float,
    anchor_tau: float = 0.30,
    frontal_locked: bool = False,
) -> float:
    """1-DOF dimensionless early-solar uncertainty premium ``tau_k * max(0, anchor_tau - tau)``.

    Applied via ``max(prepeak_horizon_penalty, prepeak_solar_tau_penalty)`` so ``hours_to_peak``
    and ``tau`` uncertainty floors never double-stack (long days bind on ``hours_to_peak``;
    short winter days / west-of-timezone mornings bind on ``tau``).
    """
    if frontal_locked:
        return 0.0
    k = _finite_float(tau_k)
    tv = _finite_float(tau)
    anc = _finite_float(anchor_tau)
    if k is None or k <= 0.0 or tv is None or anc is None or tv >= anc:
        return 0.0
    return round(k * (anc - tv), 6)


def low_price_falling_knife_penalty(
    *,
    ask_drop_60m: float | None,
    best_ask: float | None,
    fk_k: float,
) -> float:
    """1-DOF anchor-free Kelly-complement 60m falling-knife premium (COMP).

    ``fk_k * max(0, -ask_drop_60m) * (1 - best_ask)`` — strictly equivalent to
    raising the required binary Kelly fraction by ``fk_k * max(0, -ask_drop_60m)``.
    Zero when ``ask_drop_60m >= 0`` (steady/rising price) or ``best_ask`` is out of ``(0, 1)``.
    """
    k = _finite_float(fk_k)
    d60 = _finite_float(ask_drop_60m)
    ba = _finite_float(best_ask)
    if k is None or k <= 0.0 or d60 is None or d60 >= 0.0 or ba is None or not (0.0 < ba < 1.0):
        return 0.0
    return round(float(k) * (-float(d60)) * (1.0 - float(ba)), 6)


def open_peak_edge_floor(
    *,
    open_edge: float,
    p_peak_locked: float | None = None,
    peak_regime: str | None = None,
    post_pk_adv: float | None = None,
    suspend_lock_cap: bool = False,
) -> float:
    """1-DOF continuous upstream-probability open-peak edge floor (FINAL_ALL3 / M3p).

    ``open_edge * (1 - eff_peak_locked)`` where ``eff_peak_locked = 0`` during
    nocturnal warm advection (``peak_regime == 'NOCTURNAL_WARM_ADV'`` or
    ``post_pk_adv > LOCK_CAP_MAX_POST_PK_ADV``) or ``suspend_lock_cap``, else
    ``clip(p_peak_locked, 0, 1)``. Replaces the 11-threshold discrete regime
    edge step table with a single anchor-free continuous probability curve.
    """
    e0 = max(0.0, float(_finite_float(open_edge) or 0.0))
    if e0 <= 0.0:
        return 0.0
    p_lk = max(0.0, min(1.0, float(_finite_float(p_peak_locked) or 0.0)))
    padv = max(0.0, float(_finite_float(post_pk_adv) or 0.0))
    is_noct = (
        str(peak_regime or "").strip().upper() == "NOCTURNAL_WARM_ADV"
        or padv > LOCK_CAP_MAX_POST_PK_ADV
    )
    eff_lk = 0.0 if (is_noct or bool(suspend_lock_cap)) else p_lk
    return round(e0 * (1.0 - eff_lk), 6)


def steady_min_kelly_edge_floor(
    *,
    seb_regime: str,
    best_ask: float | None,
    min_kelly_f: float,
) -> float:
    """1-DOF dimensionless binary Full-Kelly edge floor across all regimes (Plan A / G1).

    Requires ``adj_edge / (1 - best_ask) >= min_kelly_f``, i.e.
    ``adj_edge >= min_kelly_f * (1 - best_ask)`` (applied via ``max`` against the
    base/wall/horizon required edge so penalties never double-stack).
    Applies uniformly to ``STEADY``, ``LOCK_CAP``, and ``SURGE_SWING`` (-1 special-case
    branch; rejected thin-edge ``SURGE_SWING`` 1B candidates natively fall through to
    ``TAKER_2B`` when ``tau >= 0.45``). Returns ``0.0`` for invalid ``best_ask`` or
    ``min_kelly_f <= 0``.
    """
    _ = seb_regime
    k = _finite_float(min_kelly_f)
    ba = _finite_float(best_ask)
    if (
        k is None
        or k <= 0.0
        or ba is None
        or not (0.0 < ba < 1.0)
    ):
        return 0.0
    return round(k * (1.0 - ba), 6)


def bayes_product_rival_odds_ratio(
    *,
    ordered_buckets: Sequence[str],
    target_idx: int,
    min_live_idx: int,
    hard_excluded_buckets: Sequence[str] | set[str] | frozenset[str],
    p1_map: Mapping[str, float],
    by_bucket: Mapping[str, Mapping[str, Any]],
    max_spread_cap: float = 0.10,
) -> float:
    """0-DOF cross-bucket Bayesian product dominance ratio for ``TAKER_1B``.

    Computes ``max_{j != k*} [P1(j) * q_mid_safe(j)] / [P1(k*) * q_mid_safe(k*)]``
    across all live non-excluded rival buckets ``j`` with valid two-sided quotes
    (``0 < bid_j <= ask_j``). Under Bayes' rule fusing model ``P1`` with market
    prior ``q_mid``, target bucket ``k*`` stays the posterior mode iff ratio <= 1.0.
    Rival asks are spread-capped at ``min(ask_j, bid_j + max_spread_cap)`` so
    empty-book stub asks (e.g. ``bid=0.01, ask=0.95``) cannot fabricate fake dominance.
    """
    n = len(ordered_buckets)
    if not (0 <= target_idx < n):
        return 0.0
    hard_set = (
        hard_excluded_buckets
        if isinstance(hard_excluded_buckets, (set, frozenset))
        else {str(b) for b in (hard_excluded_buckets or ())}
    )
    target_bkt = str(ordered_buckets[target_idx])
    p1_star = max(1e-9, float(p1_map.get(target_bkt, 0.0)))
    f_star = book_features(by_bucket.get(target_bkt))
    ba_s = _finite_float(f_star.get("best_ask"))
    bb_s = _finite_float(f_star.get("best_bid"))
    if ba_s is None or bb_s is None or bb_s <= 0.0 or ba_s <= 0.0 or bb_s > ba_s:
        return 0.0
    sp_cap = max(0.01, float(max_spread_cap))
    eff_ask_s = min(ba_s, min(1.0, bb_s + sp_cap))
    q_mid_star = max(1e-6, 0.5 * (bb_s + eff_ask_s))

    max_ratio = 0.0
    for j in range(max(0, int(min_live_idx)), n):
        if j == target_idx:
            continue
        b_j = str(ordered_buckets[j])
        if b_j in hard_set:
            continue
        fj = book_features(by_bucket.get(b_j))
        ba_j = _finite_float(fj.get("best_ask"))
        bb_j = _finite_float(fj.get("best_bid"))
        if ba_j is None or bb_j is None or bb_j <= 0.0 or ba_j <= 0.0 or bb_j > ba_j:
            continue
        eff_ask_j = min(ba_j, min(1.0, bb_j + sp_cap))
        q_mid_j = 0.5 * (bb_j + eff_ask_j)
        p1_j = max(0.0, float(p1_map.get(b_j, 0.0)))
        ratio_j = (p1_j / p1_star) * (q_mid_j / q_mid_star)
        if ratio_j > max_ratio:
            max_ratio = ratio_j
    return round(max_ratio, 6)


def detect_mode_inversion_1b(
    *,
    ordered_buckets: Sequence[str],
    selected_bucket: str,
    p1_map: Mapping[str, float],
    by_bucket: Mapping[str, Mapping[str, Any]],
    min_live_idx: int = 0,
    hard_excluded_buckets: Sequence[str] | set[str] | frozenset[str] = (),
) -> tuple[bool, str | None]:
    """0-DOF orderbook mode-inversion consensus check on a ``TAKER_1B`` candidate (Z1b).

    Returns ``(True, market_mode_bucket)`` whenever a live non-excluded rival bucket
    (``idx >= min_live_idx`` and ``P1(mkt) > 0``) strictly leads ``selected_bucket`` in
    two-sided orderbook midpoint (``mid(mkt) > mid(sel)``). Eliminates the borrowed
    ``0.72 / 0.18`` magic thresholds so ``TAKER_1B`` never fires prematurely against a
    higher-consensus live rival bucket, either deferring early entry or falling through
    cleanly to ``TAKER_2B``.
    """
    hard_set = (
        hard_excluded_buckets
        if isinstance(hard_excluded_buckets, (set, frozenset))
        else {str(b) for b in (hard_excluded_buckets or ())}
    )
    sel_bkt = str(selected_bucket or "")
    mids: dict[str, float] = {}
    start_idx = max(0, int(min_live_idx))
    for idx in range(start_idx, len(ordered_buckets)):
        b_str = str(ordered_buckets[idx])
        if b_str in hard_set:
            continue
        if float(p1_map.get(b_str, 0.0)) <= 0.0 and b_str != sel_bkt:
            continue
        f = book_features(by_bucket.get(b_str))
        bb = _finite_float(f.get("best_bid"))
        ba = _finite_float(f.get("best_ask"))
        if bb is not None and ba is not None and bb > 0.0 and ba >= bb:
            mids[b_str] = 0.5 * (bb + ba)
    if not mids or sel_bkt not in mids:
        return False, None
    mkt_mode_bkt = max(mids.keys(), key=lambda b: mids[b])
    if mkt_mode_bkt == sel_bkt or mids[mkt_mode_bkt] <= mids[sel_bkt] + 1e-6:
        return False, mkt_mode_bkt
    return True, mkt_mode_bkt


def check_mode_inversion_1b_bayes_kelly_bypass(
    *,
    ordered_buckets: Sequence[str],
    selected_bucket: str,
    p1_map: Mapping[str, float],
    by_bucket: Mapping[str, Mapping[str, Any]],
    eff_drop_60m: float | None,
    steady_min_kelly_f: float,
    max_spread_cap: float,
    min_live_idx: int = 0,
    hard_excluded_buckets: Sequence[str] | set[str] | frozenset[str] = (),
) -> tuple[bool, float]:
    """0-DOF single-bucket Bayes-Kelly posterior dominance bypass under mode inversion (C2 / B2d).

    Exact 1-bucket mathematical mirror of Plan B5a's 2-bucket ``pi_Bayes(B1 u B2) >= 1 - f_K``:
    when a stale rival bucket leads in orderbook midpoint (``mid(mkt) > mid(k*)``), ``TAKER_1B``
    bypasses the dead-end inversion veto iff:
      1. The target bucket has NOT suffered a 60-minute price/midpoint drop
         (``eff_drop_60m >= 0`` — distinguishing dormant stale quotes from active falling knives);
      2. Normalized joint Bayes posterior ``pi_Bayes(k*) >= 1 - steady_min_kelly_f``
         (zero new magic constants; reuses ``compute_live_bayes_posterior_map`` and ``f_K``).
    """
    d60 = _finite_float(eff_drop_60m)
    if d60 is not None and d60 < -1e-6:
        return False, 0.0
    pi_map, _ = compute_live_bayes_posterior_map(
        ordered_buckets=ordered_buckets,
        min_live_idx=min_live_idx,
        hard_excluded_buckets=hard_excluded_buckets,
        p1_map=p1_map,
        by_bucket=by_bucket,
        max_spread_cap=max_spread_cap,
    )
    pi_sel = round(float(pi_map.get(str(selected_bucket), 0.0)), 6)
    fk = max(0.0, float(_finite_float(steady_min_kelly_f) or 0.0))
    floor = max(0.0, 1.0 - fk)
    return (pi_sel >= floor - 1e-9), pi_sel


def min5_post_rounding_net_ev_1b_refusal(
    *,
    shares: float,
    cost_usdc: float,
    p_exec: float,
    p1: float,
    req_edge: float,
    spread: float | None,
    spread_penalty_k: float = 0.35,
    spread_free_allowance: float = 0.04,
    min_model_confirm_edge: float = 0.04,
    recycle_friction_per_share: float = CERTAIN_WIN_RECYCLE_FRICTION_PER_SHARE,
) -> str | None:
    """Verify true net EV after 5-share minimum venue rounding & ``0.999`` recycle friction (``TAKER_1B``)."""
    sh = _finite_float(shares)
    cost = _finite_float(cost_usdc)
    if sh is None or cost is None or sh <= 0.0 or cost <= 0.0:
        return None
    eff_px = cost / sh
    fric = max(0.0, float(recycle_friction_per_share))
    sp_v = _finite_float(spread)
    sp_cost = (
        float(spread_penalty_k) * max(0.0, sp_v - float(spread_free_allowance))
        if sp_v is not None
        else 0.0
    )
    ev_net = float(p_exec) * (sh - fric * sh) - cost
    net_edge_after_round = (float(p_exec) * (1.0 - fric)) - eff_px - sp_cost
    if (
        ev_net <= 0.0
        or net_edge_after_round < float(req_edge) - 1e-9
        or (float(p1) - eff_px) < float(min_model_confirm_edge) - 1e-9
    ):
        return f"min5_1b_net_ev_fail:ev={ev_net:.4f},net_ed={net_edge_after_round:.4f}<{float(req_edge):.4f}"
    return None


def min5_post_rounding_net_ev_2b_refusal(
    *,
    shares_1: float,
    shares_2: float,
    p1_1: float,
    p1_2: float,
    total_cost_usdc: float,
    min_pair_share_ev_roi_2b: float = 0.06,
    recycle_friction_per_share: float = CERTAIN_WIN_RECYCLE_FRICTION_PER_SHARE,
) -> str | None:
    """Verify true net EV & share-weighted ROI after 5-share rounding & ``0.999`` recycle friction (``TAKER_2B``)."""
    q1 = _finite_float(shares_1)
    q2 = _finite_float(shares_2)
    tot_cost = _finite_float(total_cost_usdc)
    if q1 is None or q2 is None or tot_cost is None or tot_cost <= 0.0:
        return None
    fric = max(0.0, float(recycle_friction_per_share))
    ev_net = float(p1_1) * q1 * (1.0 - fric) + float(p1_2) * q2 * (1.0 - fric) - tot_cost
    min_roi = float(min_pair_share_ev_roi_2b)
    if ev_net <= 0.0 or (ev_net / tot_cost) < min_roi - 1e-9:
        return f"min5_2b_net_ev_fail:ev={ev_net:.4f},roi={ev_net / tot_cost:.4f}<{min_roi:.4f}"
    return None


def compute_live_bayes_posterior_map(
    *,
    ordered_buckets: Sequence[str],
    min_live_idx: int,
    hard_excluded_buckets: Sequence[str] | set[str] | frozenset[str],
    p1_map: Mapping[str, float],
    by_bucket: Mapping[str, Mapping[str, Any]],
    max_spread_cap: float = 0.10,
) -> tuple[dict[str, float], dict[str, float]]:
    """0-DOF normalized Bayes posterior ``pi_Bayes(k) = P1(k)*q_mid_safe(k) / sum_m P1(m)*q_mid_safe(m)``."""
    hard_set = (
        hard_excluded_buckets
        if isinstance(hard_excluded_buckets, (set, frozenset))
        else {str(b) for b in (hard_excluded_buckets or ())}
    )
    sp_cap = max(0.01, float(max_spread_cap))
    w_map: dict[str, float] = {}
    for j in range(max(0, int(min_live_idx)), len(ordered_buckets)):
        bj = str(ordered_buckets[j])
        if bj in hard_set:
            continue
        fj = book_features(by_bucket.get(bj))
        bb = _finite_float(fj.get("best_bid"))
        ba = _finite_float(fj.get("best_ask"))
        if bb is None or ba is None or bb <= 0.0 or ba <= 0.0 or bb > ba:
            continue
        eff_ask = min(ba, min(1.0, bb + sp_cap))
        q_mid = max(1e-6, 0.5 * (bb + eff_ask))
        p1_j = max(0.0, float(p1_map.get(bj, 0.0)))
        if p1_j > 0.0:
            w_map[bj] = p1_j * q_mid
    sw = sum(w_map.values())
    pi_map = {k: (v / sw) for k, v in w_map.items()} if sw > 1e-12 else {}
    return pi_map, w_map


def check_zero_magic_2b_v_bracket(
    *,
    pe1: float,
    pe2: float,
    ask1: float,
    ask2: float,
    max_leg_ask: float,
    steady_min_kelly_f: float,
    pi_bayes_pair: float | None = None,
) -> bool:
    """0-New-Parameter Bimodal V-Bracket Gate for ``TAKER_2B`` (Plan B5a).

    Replaces all 6 legacy ``2B`` magic cutoffs (``0.72 / 0.18 / 0.35 / 0.85 / +6% / lambda=0.06``)
    using only ``1B``'s existing ``steady_min_kelly_f`` (``f_K``) and ``max_ask``:
      1. Single-leg ask ceiling parity: ``max(ask1, ask2) <= max_leg_ask``;
      2. Dual-Kelly outside miss cap: ``pe1 + pe2 >= 1 - f_K``;
      3. V-shaped bimodal balance envelope:
         ``min(pe1, pe2) >= max(1 - (pe1 + pe2), f_K * max(pe1, pe2))``
         (whose analytical vertex ``f_K / (1 + 2*f_K) = 0.28 / 1.56 = 0.1795`` derives ``0.18``);
      4. 0-DOF Bayesian union posterior dominance: ``pi_Bayes(B1 u B2) >= 1 - f_K``.
    """
    if float(ask1) > float(max_leg_ask) + 1e-9 or float(ask2) > float(max_leg_ask) + 1e-9:
        return False
    fk = max(0.0, float(steady_min_kelly_f))
    dual_floor = 1.0 - fk
    pe_sum = float(pe1) + float(pe2)
    if pe_sum < dual_floor - 1e-9:
        return False
    pe_weak = min(float(pe1), float(pe2))
    pe_strong = max(float(pe1), float(pe2))
    v_floor = max(1.0 - pe_sum, fk * pe_strong)
    if pe_weak < v_floor - 1e-9:
        return False
    if pi_bayes_pair is not None and float(pi_bayes_pair) < dual_floor - 1e-9:
        return False
    return True


def resolve_2b_notional_caps(
    cfg: Mapping[str, Any],
    *,
    min_shares: float = DEFAULT_MIN_ORDER_SHARES,
) -> tuple[float, float, float, float]:
    """Canonical ``TAKER_2B`` notional geometry shared 100% by production & L2 replay judges.

    Eliminates the legacy ``1.5 * 1.5 = 2.25x`` implicit override that inflated
    ``max_pair_notional_usdc`` from ``$4.50`` to ``$9.00`` in live while offline judges
    enforced ``$4.50``:
      - When ``stake_usdc <= max(4.5, max_leg_notional_usdc)`` (e.g. active ``4.0 <= 4.5``),
        ``dial_scale = 1.0`` so ``(pair_stake, max_leg_2b, max_pair_2b)`` matches configured
        ``(pair_stake_usdc, max(4.5, max_leg_notional_usdc), max_pair_notional_usdc)`` literally;
      - When ``stake_usdc`` is dialled above ``base_leg_cap_2b`` via ``STAKE_DIALS``,
        scales ``(pair_stake, max_leg_2b, max_pair_2b)`` proportionally by ``dial_scale``;
      - Returns scale-invariant ``max_cost_per_min_share = base_pair_cap / min_shares``
        (``4.50 / 5.0 = 0.900``), locking ``W_min / C_tot >= (1 - fric) / 0.900 = +11.0%``
        minimum conditional win ROI across all stake dial levels.
    """
    stake = max(0.0, float(_finite_float(cfg.get("stake_usdc")) or 3.0))
    base_pair_stake = max(0.01, float(_finite_float(cfg.get("pair_stake_usdc")) or 3.0))
    raw_leg_cap = max(0.01, float(_finite_float(cfg.get("max_leg_notional_usdc")) or 3.85))
    base_leg_cap_2b = max(4.5, raw_leg_cap)
    base_pair_cap = max(0.01, float(_finite_float(cfg.get("max_pair_notional_usdc")) or 4.5))
    dial_scale = max(1.0, stake / base_leg_cap_2b)
    pair_stake = round(base_pair_stake * dial_scale, 2)
    max_leg_2b = round(base_leg_cap_2b * dial_scale, 2)
    max_pair_2b = round(base_pair_cap * dial_scale, 2)
    m_sh = max(1.0, float(min_shares))
    max_cost_per_min_sh = round(base_pair_cap / m_sh, 6)
    return pair_stake, max_leg_2b, max_pair_2b, max_cost_per_min_sh


def post_rounding_2b_conditional_kelly_refusal(
    *,
    shares_1: float,
    shares_2: float,
    pe_1: float,
    pe_2: float,
    total_cost_usdc: float,
    spread_sum: float | None,
    steady_min_kelly_f: float,
    spread_penalty_k: float = 0.35,
    spread_free_allowance: float = 0.04,
    extra_edge_req: float = 0.0,
    max_cost_per_min_share: float | None = None,
    recycle_friction_per_share: float = CERTAIN_WIN_RECYCLE_FRICTION_PER_SHARE,
) -> str | None:
    """0-New-Parameter post-5-share-rounding conditional-payout Kelly conservation for ``TAKER_2B`` (Plan B5a + P1)."""
    q1 = _finite_float(shares_1)
    q2 = _finite_float(shares_2)
    tot_c = _finite_float(total_cost_usdc)
    if q1 is None or q2 is None or tot_c is None or tot_c <= 0.0:
        return None
    fric = max(0.0, float(recycle_friction_per_share))
    net_mult = max(0.0, 1.0 - fric)
    q_min = min(q1, q2)
    if q_min * net_mult <= tot_c + 1e-6:
        return f"post_round_2b_min_leg_unprofitable:{q_min * net_mult:.4f}<={tot_c:.4f}"
    if max_cost_per_min_share is not None and float(max_cost_per_min_share) > 0.0:
        eff_cost_per_min_sh = tot_c / max(1e-9, q_min)
        if eff_cost_per_min_sh > float(max_cost_per_min_share) + 1e-9:
            return f"post_round_2b_min_share_cost_high:{eff_cost_per_min_sh:.4f}>{float(max_cost_per_min_share):.4f}"
    pe_s = float(pe_1) + float(pe_2)
    gross_ev_net = (q1 * float(pe_1) + q2 * float(pe_2)) * net_mult
    w_bar = (gross_ev_net / pe_s) if pe_s > 1e-9 else 0.0
    if w_bar <= tot_c + 1e-6:
        return f"post_round_2b_cond_payout_unprofitable:{w_bar:.4f}<={tot_c:.4f}"
    ev_net = gross_ev_net - tot_c
    q_eff = (w_bar / net_mult) if net_mult > 1e-9 else 0.5 * (q1 + q2)
    sp_v = _finite_float(spread_sum)
    sp_unit = (
        float(spread_penalty_k) * max(0.0, sp_v - 2.0 * float(spread_free_allowance))
        if sp_v is not None
        else 0.0
    )
    sp_tot = q_eff * sp_unit
    req_surplus = max(0.0, float(steady_min_kelly_f)) * (w_bar - tot_c) + q_eff * max(0.0, float(extra_edge_req))
    if (ev_net - sp_tot) < req_surplus - 1e-9:
        return f"post_round_2b_kelly_fail:{ev_net - sp_tot:.4f}<{req_surplus:.4f}"
    return None


def select_seb_bsm_p1_action(
    *,
    ordered_buckets: Sequence[str],
    belief: Mapping[str, Any],
    book_buckets: Sequence[Mapping[str, Any]],
    hard_excluded_buckets: Sequence[str] = (),
    blocked_buckets: Sequence[str] = (),
    local_hour: int = 13,
    settlement_unit: str | None = None,
    hours_to_peak: float | None = None,
    cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Select the optimal action across Tier-1A ``TAKER_1B``, Tier-1B ``TAKER_2B``,
    and Tier-2 ``MAKER_1B`` using Mode-Anchored ``SEB-BSM x P1`` joint belief.
    """
    c = dict(SEB_EDGE_STOP_DEFAULT_SETTINGS)
    if cfg:
        c.update(cfg)

    by_bucket: dict[str, Mapping[str, Any]] = {
        str(row["bucket"]): row
        for row in (book_buckets or ())
        if isinstance(row, Mapping) and row.get("bucket") is not None
    }
    ordered = [str(b) for b in ordered_buckets]
    hard_set = {str(b) for b in (hard_excluded_buckets or ())}
    blocked_set = {str(b) for b in (blocked_buckets or ())}

    p_exec = belief["p_exec"]
    p1_map = belief["p1"]
    ps_map = belief["p_seb"]
    seb_regime = str(belief["seb_regime"])
    tau = float(belief["tau"])
    min_live_idx = int(belief["min_live_idx"])
    mode_idx = int(belief["mode_idx"])
    mode_bkt = str(belief["mode_bucket"])
    max_pe = float(belief["mode_p_exec"])

    p1_lead_v = _finite_float(belief.get("p1_lead"))
    if p1_lead_v is None:
        live_p1_vals = sorted(
            (float(p1_map.get(ordered[i], 0.0)) for i in range(min_live_idx, len(ordered)) if ordered[i] not in hard_set),
            reverse=True,
        )
        p1_lead_v = (
            float(live_p1_vals[0] - live_p1_vals[1])
            if len(live_p1_vals) >= 2
            else (float(live_p1_vals[0]) if live_p1_vals else 0.0)
        )
    open_peak_e0 = _finite_float(c.get("open_peak_edge_floor"))
    use_open_peak_cont = open_peak_e0 is not None and open_peak_e0 > 0.0
    pure_p1 = is_pure_p1_mode(belief=belief, cfg=c)
    has_legacy_regime_edges = isinstance(cfg, Mapping) and any(
        k in cfg for k in ("edge_catalyst", "edge_steady", "edge_surge", "edge_late_lock")
    )
    use_pure_kelly_only = (
        (not use_open_peak_cont)
        and (not has_legacy_regime_edges)
        and float(_finite_float(c.get("steady_min_kelly_f")) or 0.0) > 0.0
    )
    knife_k = max(0.0, float(_finite_float(c.get("knife_edge_penalty_k")) or 0.0))
    knife_add = knife_k * math.exp(-max(0.0, float(p1_lead_v)) / 0.025) if knife_k > 0.0 else 0.0
    uncens_k = max(0.0, float(_finite_float(c.get("uncensored_sigma_penalty_k")) or 0.0))
    sigma_tilde_v = _finite_float(belief.get("sigma_tilde"))
    p0_base_idx = belief.get("p0_base_idx")
    has_dir_fields = "rad_forcing_c" in belief and "wind_forcing_c" in belief
    lock_late_ok = bool(belief.get("lock_late_confirmed", True))

    def _resolve_bucket_regime_and_req(idx: int) -> tuple[str, float]:
        if has_dir_fields:
            b_reg = classify_seb_bsm_regime(
                tau=tau,
                cooling_from_peak_c=_finite_float(belief.get("cooling_from_peak_c")),
                rad_forcing_c=_finite_float(belief.get("rad_forcing_c")),
                wind_forcing_c=_finite_float(belief.get("wind_forcing_c")),
                upper_air_forcing_c=_finite_float(belief.get("upper_air_forcing_c")),
                shallow_inv_forcing_c=_finite_float(belief.get("shallow_inv_forcing_c")),
                is_integer_metar=bool(belief.get("is_integer_metar", False)),
                p_peak_locked=_finite_float(belief.get("p_peak_locked")),
                peak_regime=str(belief["peak_regime"]) if belief.get("peak_regime") else None,
                post_pk_adv=_finite_float(belief.get("post_pk_adv")),
                is_floor_bucket=(idx == min_live_idx),
                is_upward_vs_p0=(idx >= int(p0_base_idx) if p0_base_idx is not None else None),
                suspend_lock_cap=bool(belief.get("suspend_lock_cap", False)),
            )
        else:
            b_reg = seb_regime
        if use_open_peak_cont:
            base_r = open_peak_edge_floor(
                open_edge=float(open_peak_e0),
                p_peak_locked=_finite_float(belief.get("p_peak_locked")),
                peak_regime=str(belief["peak_regime"]) if belief.get("peak_regime") else None,
                post_pk_adv=_finite_float(belief.get("post_pk_adv")),
                suspend_lock_cap=bool(belief.get("suspend_lock_cap", False)),
            )
        elif use_pure_kelly_only:
            base_r = 0.0
        else:
            base_r = regime_required_edge(
                seb_regime=b_reg,
                local_hour=local_hour,
                tau=tau,
                cfg=c,
                lock_late_confirmed=lock_late_ok,
            )
        uncens_add = (
            uncens_k * max(0.0, float(sigma_tilde_v) - 0.65)
            if (uncens_k > 0.0 and sigma_tilde_v is not None and idx > min_live_idx)
            else 0.0
        )
        return b_reg, round(base_r + knife_add + uncens_add, 6)

    mode_regime, req_edge = _resolve_bucket_regime_and_req(mode_idx)
    min_pe_mode = float(c.get("min_p_exec_mode", 0.32))
    comode_gap = float(c.get("comode_max_gap", 0.0))
    min_confirm = float(c.get("min_model_confirm_edge", 0.04))
    min_ask = float(c.get("min_ask", 0.18))
    max_ask, _ = effective_1b_caps(
        cfg=c,
        settlement_unit=settlement_unit,
        local_hour=local_hour,
        stake_usdc=float(c.get("stake_usdc", 2.0)),
        tau=tau if "tau" in (cfg or {}) or bool(c.get("min_entry_tau")) else None,
    )
    max_spread = float(c.get("max_spread", 0.18))
    req_bayes_dom_1b = bool(c.get("require_bayes_product_dominance_1b", False))
    sp_pen = float(c.get("spread_penalty_k", 0.35))
    sp_free = float(c.get("spread_free_allowance", 0.04))
    wall_k = max(0.0, float(_finite_float(c.get("steady_ask_depth_wall_k")) or 0.0))
    wall_stake_ref = float(_finite_float(c.get("stake_usdc")) or 3.0)
    horizon_k = max(0.0, float(_finite_float(c.get("prepeak_horizon_penalty_k")) or 0.0))
    tau_pre_k = max(0.0, float(_finite_float(c.get("tau_prepeak_penalty_k")) or 0.0))
    tau_pre_anc = float(_finite_float(c.get("tau_prepeak_anchor")) or 0.30)
    fk_low_k = max(0.0, float(_finite_float(c.get("falling_knife_low_px_k")) or 0.0))
    steady_min_kelly_f = max(0.0, float(_finite_float(c.get("steady_min_kelly_f")) or 0.0))
    h2p_eff = _finite_float(hours_to_peak) if hours_to_peak is not None else _finite_float(belief.get("hours_to_peak"))
    frontal_lk_belief = _is_frontal_peak_lock_exempt(
        p_peak_locked=_finite_float(belief.get("p_peak_locked")),
        peak_regime=str(belief["peak_regime"]) if belief.get("peak_regime") else None,
        post_pk_adv=_finite_float(belief.get("post_pk_adv")),
        rmax_c=_finite_float(belief.get("rmax_c")),
        cooling_from_peak_c=_finite_float(belief.get("cooling_from_peak_c")),
        p0_mu_c=_finite_float(belief.get("p0_mu_c")),
    )

    # Build Mode diagnostic even if gated out, for monitor & audit visibility
    mode_row = by_bucket.get(mode_bkt)
    mode_feat = book_features(mode_row)
    mode_ba = _finite_float(mode_feat.get("best_ask"))
    mode_bb = _finite_float(mode_feat.get("best_bid"))
    mode_sp = _finite_float(mode_feat.get("spread"))
    mode_dep_sh = _finite_float(mode_feat.get("ask_depth_shares"))
    mode_d60_ask = _finite_float((mode_row or {}).get("ask_drop_60m")) if isinstance(mode_row, Mapping) else None
    mode_d60_mid = _finite_float((mode_row or {}).get("mid_drop_60m")) if isinstance(mode_row, Mapping) else None
    mode_d60 = (
        min(mode_d60_ask, mode_d60_mid)
        if (mode_d60_ask is not None and mode_d60_mid is not None)
        else (mode_d60_ask if mode_d60_ask is not None else mode_d60_mid)
    )
    mode_dep_usdc = (
        round(mode_ba * mode_dep_sh, 4)
        if (mode_ba is not None and mode_dep_sh is not None and mode_dep_sh > 0.0)
        else None
    )
    mode_wall_add = steady_ask_depth_wall_penalty(
        seb_regime=mode_regime,
        ask_depth_usdc=mode_dep_usdc,
        stake_usdc=wall_stake_ref,
        wall_k=wall_k,
    )
    mode_h2p_raw = prepeak_horizon_penalty(
        seb_regime=mode_regime,
        hours_to_peak=h2p_eff,
        horizon_k=horizon_k,
    )
    mode_tau_add = prepeak_solar_tau_penalty(
        tau=tau,
        tau_k=tau_pre_k,
        anchor_tau=tau_pre_anc,
        frontal_locked=frontal_lk_belief,
    )
    mode_h2p_add = max(mode_h2p_raw, mode_tau_add)
    mode_fk_add = low_price_falling_knife_penalty(
        ask_drop_60m=mode_d60,
        best_ask=mode_ba,
        fk_k=fk_low_k,
    )
    mode_kelly_floor = steady_min_kelly_edge_floor(
        seb_regime=mode_regime,
        best_ask=mode_ba,
        min_kelly_f=steady_min_kelly_f,
    )
    req_edge = round(max(req_edge + mode_wall_add + mode_h2p_add, mode_kelly_floor) + mode_fk_add, 6)
    mode_raw_edge = round(max_pe - mode_ba, 6) if mode_ba is not None else None
    mode_eff_sp = mode_sp if mode_sp is not None else 0.08
    mode_adj_edge = (
        round(mode_raw_edge - sp_pen * max(0.0, mode_eff_sp - sp_free), 6)
        if mode_raw_edge is not None else None
    )
    mode_bayes_ratio = bayes_product_rival_odds_ratio(
        ordered_buckets=ordered,
        target_idx=mode_idx,
        min_live_idx=min_live_idx,
        hard_excluded_buckets=hard_set,
        p1_map=p1_map,
        by_bucket=by_bucket,
        max_spread_cap=max_spread,
    )
    best_raw = {
        "bucket": mode_bkt,
        "p1": float(p1_map.get(mode_bkt, 0.0)),
        "p_seb": float(ps_map.get(mode_bkt, 0.0)),
        "p_exec": max_pe,
        "seb_regime": mode_regime,
        "best_bid": mode_bb,
        "best_ask": mode_ba,
        "mid": round(0.5 * (mode_bb + mode_ba), 6) if (mode_bb is not None and mode_ba is not None) else None,
        "spread": mode_sp,
        "ask_depth_usdc": mode_dep_usdc,
        "ask_drop_60m": mode_d60_ask,
        "mid_drop_60m": mode_d60_mid,
        "eff_drop_60m": mode_d60,
        "hours_to_peak": round(h2p_eff, 4) if h2p_eff is not None else None,
        "steady_wall_penalty": mode_wall_add,
        "prepeak_horizon_penalty": mode_h2p_add,
        "prepeak_tau_penalty": mode_tau_add,
        "falling_knife_penalty": mode_fk_add,
        "steady_kelly_floor": mode_kelly_floor,
        "bayes_product_rival_ratio": mode_bayes_ratio,
        "edge": mode_raw_edge,
        "adj_edge": mode_adj_edge,
        "req_edge": round(req_edge, 6),
        "book_row": mode_row,
    }

    if max_pe < min_pe_mode - 1e-9:
        return {
            "selected": None,
            "best_raw": best_raw,
            "refusal": f"mode_p_exec_below_min:{max_pe:.3f}<{min_pe_mode:.3f}",
        }

    # --- Tier 1A: Strict Same-Mode TAKER_1B (0-param mode(P1) == mode(P_seb) + comode_max_gap=0.0) ---
    live_idx_list = [i for i in range(min_live_idx, len(ordered)) if ordered[i] not in hard_set]
    p1_mode_idx = (
        max(live_idx_list, key=lambda idx: (float(p1_map.get(ordered[idx], 0.0)), -idx))
        if live_idx_list else None
    )
    ps_mode_idx = (
        max(live_idx_list, key=lambda idx: (float(ps_map.get(ordered[idx], 0.0)), -idx))
        if live_idx_list else None
    )
    dual_same_mode = True if pure_p1 else (p1_mode_idx is not None and p1_mode_idx == ps_mode_idx)
    best_raw["p1_mode_bucket"] = ordered[p1_mode_idx] if p1_mode_idx is not None else None
    best_raw["p_seb_mode_bucket"] = ordered[ps_mode_idx] if ps_mode_idx is not None else None

    best_1b: dict[str, Any] | None = None
    for idx in (live_idx_list if dual_same_mode else ()):
        b_name = ordered[idx]
        if b_name in hard_set or b_name in blocked_set:
            continue
        pe_v = float(p_exec.get(b_name, 0.0))
        if pe_v < max_pe - comode_gap - 1e-9 or pe_v < min_pe_mode - 1e-9:
            continue
        row = by_bucket.get(b_name)
        feat = book_features(row)
        ba = _finite_float(feat.get("best_ask"))
        bb = _finite_float(feat.get("best_bid"))
        sp = _finite_float(feat.get("spread"))
        if ba is None or bb is None or sp is None or not (min_ask - 1e-9 <= ba <= max_ask + 1e-9):
            continue
        eff_sp = sp
        if eff_sp > max_spread + 1e-9:
            continue
        p1_v = float(p1_map.get(b_name, 0.0))
        ps_v = float(ps_map.get(b_name, 0.0))
        if p1_v < ba + min_confirm - 1e-9 or ((not pure_p1) and ps_v < ba + min_confirm - 1e-9):
            continue
        bkt_bayes_ratio = (
            mode_bayes_ratio
            if idx == mode_idx
            else bayes_product_rival_odds_ratio(
                ordered_buckets=ordered,
                target_idx=idx,
                min_live_idx=min_live_idx,
                hard_excluded_buckets=hard_set,
                p1_map=p1_map,
                by_bucket=by_bucket,
                max_spread_cap=max_spread,
            )
        )
        if req_bayes_dom_1b and bkt_bayes_ratio > 1.0 + 1e-9:
            continue
        bkt_regime, bkt_req_edge = _resolve_bucket_regime_and_req(idx)
        bkt_dep_sh = _finite_float(feat.get("ask_depth_shares"))
        bkt_dep_usdc = (
            round(ba * bkt_dep_sh, 4)
            if (bkt_dep_sh is not None and bkt_dep_sh > 0.0)
            else None
        )
        bkt_wall_add = steady_ask_depth_wall_penalty(
            seb_regime=bkt_regime,
            ask_depth_usdc=bkt_dep_usdc,
            stake_usdc=wall_stake_ref,
            wall_k=wall_k,
        )
        bkt_h2p_raw = prepeak_horizon_penalty(
            seb_regime=bkt_regime,
            hours_to_peak=h2p_eff,
            horizon_k=horizon_k,
        )
        bkt_tau_add = prepeak_solar_tau_penalty(
            tau=tau,
            tau_k=tau_pre_k,
            anchor_tau=tau_pre_anc,
            frontal_locked=frontal_lk_belief,
        )
        bkt_h2p_add = max(bkt_h2p_raw, bkt_tau_add)
        bkt_d60_ask = _finite_float((row or {}).get("ask_drop_60m")) if isinstance(row, Mapping) else None
        bkt_d60_mid = _finite_float((row or {}).get("mid_drop_60m")) if isinstance(row, Mapping) else None
        bkt_d60 = (
            min(bkt_d60_ask, bkt_d60_mid)
            if (bkt_d60_ask is not None and bkt_d60_mid is not None)
            else (bkt_d60_ask if bkt_d60_ask is not None else bkt_d60_mid)
        )
        bkt_fk_add = low_price_falling_knife_penalty(
            ask_drop_60m=bkt_d60,
            best_ask=ba,
            fk_k=fk_low_k,
        )
        bkt_kelly_floor = steady_min_kelly_edge_floor(
            seb_regime=bkt_regime,
            best_ask=ba,
            min_kelly_f=steady_min_kelly_f,
        )
        bkt_req_edge = round(max(bkt_req_edge + bkt_wall_add + bkt_h2p_add, bkt_kelly_floor) + bkt_fk_add, 6)
        raw_ed = round(pe_v - ba, 6)
        adj_ed = round(raw_ed - sp_pen * max(0.0, eff_sp - sp_free), 6)
        if adj_ed >= bkt_req_edge - 1e-9:
            score = adj_ed * pe_v
            cand = {
                "execution_mode": MODE_TAKER_1B,
                "score": score,
                "bucket": b_name,
                "p1": p1_v,
                "p_seb": ps_v,
                "p_exec": pe_v,
                "seb_regime": bkt_regime,
                "best_bid": bb,
                "best_ask": ba,
                "mid": round(0.5 * (bb + ba), 6) if bb is not None else round(ba - 0.04, 6),
                "spread": sp,
                "ask_depth_usdc": bkt_dep_usdc,
                "ask_drop_60m": bkt_d60_ask,
                "mid_drop_60m": bkt_d60_mid,
                "eff_drop_60m": bkt_d60,
                "hours_to_peak": round(h2p_eff, 4) if h2p_eff is not None else None,
                "steady_wall_penalty": bkt_wall_add,
                "prepeak_horizon_penalty": bkt_h2p_add,
                "prepeak_tau_penalty": bkt_tau_add,
                "falling_knife_penalty": bkt_fk_add,
                "steady_kelly_floor": bkt_kelly_floor,
                "bayes_product_rival_ratio": bkt_bayes_ratio,
                "edge": raw_ed,
                "adj_edge": adj_ed,
                "req_edge": round(bkt_req_edge, 6),
                "book_row": row,
            }
            if best_1b is None or score > best_1b["score"]:
                best_1b = cand

    mode_inv_veto_reason: str | None = None
    if best_1b is not None and bool(c.get("mode_inversion_1b_veto_to_2b", False)):
        inv_hit, mkt_mode_bkt = detect_mode_inversion_1b(
            ordered_buckets=ordered,
            selected_bucket=str(best_1b["bucket"]),
            p1_map=p1_map,
            by_bucket=by_bucket,
            min_live_idx=min_live_idx,
            hard_excluded_buckets=hard_set,
        )
        if inv_hit and mkt_mode_bkt is not None:
            bypassed = False
            if bool(c.get("mode_inversion_1b_bayes_kelly_bypass", False)):
                bypassed, pi_sel = check_mode_inversion_1b_bayes_kelly_bypass(
                    ordered_buckets=ordered,
                    selected_bucket=str(best_1b["bucket"]),
                    p1_map=p1_map,
                    by_bucket=by_bucket,
                    eff_drop_60m=_finite_float(best_1b.get("eff_drop_60m")),
                    steady_min_kelly_f=steady_min_kelly_f,
                    min_live_idx=min_live_idx,
                    hard_excluded_buckets=hard_set,
                    max_spread_cap=max_spread,
                )
                best_raw["mode_inversion_1b_pi_bayes"] = pi_sel
                best_1b["mode_inversion_1b_pi_bayes"] = pi_sel
            if bypassed:
                best_raw["mode_inversion_1b_bayes_kelly_bypassed"] = True
                best_raw["market_mode_bucket"] = mkt_mode_bkt
                best_1b["mode_inversion_1b_bayes_kelly_bypassed"] = True
            else:
                best_raw["mode_inversion_1b_vetoed"] = True
                best_raw["market_mode_bucket"] = mkt_mode_bkt
                mode_inv_veto_reason = f"mode_inversion_1b_vetoed:{best_1b['bucket']}<mkt_mode={mkt_mode_bkt}"
                best_1b = None

    if best_1b is not None:
        return {"selected": best_1b, "best_raw": best_raw, "refusal": None}

    # --- Tier 1B: Strict Non-Cannibalizing Fallback Bimodal Adjacent TAKER_2B ---
    # Only fires when Tier-1A TAKER_1B did NOT trigger (zero cannibalization of qualifying 1B winners).
    best_2b: dict[str, Any] | None = None
    if (
        bool(c.get("enable_2b_cover", True))
        and int(local_hour) >= int(c.get("min_hour_2b", 12))
        and tau >= float(c.get("min_tau_2b", 0.45)) - 1e-9
    ):
        use_zero_magic_2b = bool(c.get("enable_zero_magic_2b_v_bracket", False))
        min_pair_pe = float(c.get("min_pair_p_exec", 0.72))
        min_leg_pe = float(c.get("min_leg_p_exec_2b", 0.18))
        min_csum = 0.02 if use_zero_magic_2b else float(c.get("min_pair_cost_2b", 0.35))
        max_csum = 0.99 if use_zero_magic_2b else float(c.get("max_pair_cost_2b", 0.85))
        max_sp_sum = float(c.get("max_pair_spread_sum_2b", 0.24))
        min_leg_ask_2b = max(0.01, float(_finite_float(c.get("pair_min_leg_ask")) or 0.04))
        lam_2b = 0.0 if use_zero_magic_2b else max(0.0, float(_finite_float(c.get("logit_market_prior_lambda_2b")) or 0.0))
        pi_map_2b: dict[str, float] = {}
        if use_zero_magic_2b:
            pi_map_2b, _ = compute_live_bayes_posterior_map(
                ordered_buckets=ordered,
                min_live_idx=min_live_idx,
                hard_excluded_buckets=hard_set,
                p1_map=p1_map,
                by_bucket=by_bucket,
                max_spread_cap=max_spread,
            )

        for k in range(min_live_idx, len(ordered) - 1):
            b1_name, b2_name = ordered[k], ordered[k + 1]
            if b1_name in hard_set or b2_name in hard_set:
                continue
            if b1_name in blocked_set or b2_name in blocked_set:
                continue
            r1, r2 = by_bucket.get(b1_name), by_bucket.get(b2_name)
            f1, f2 = book_features(r1), book_features(r2)
            a1, a2 = _finite_float(f1.get("best_ask")), _finite_float(f2.get("best_ask"))
            bb1, bb2 = _finite_float(f1.get("best_bid")), _finite_float(f2.get("best_bid"))
            if a1 is None or a2 is None or bb1 is None or bb2 is None:
                continue
            if a1 < min_leg_ask_2b - 1e-9 or a2 < min_leg_ask_2b - 1e-9:
                continue
            csum = round(a1 + a2, 6)
            if use_zero_magic_2b:
                if csum >= 0.99:
                    continue
            elif not (min_csum - 1e-9 <= csum <= max_csum + 1e-9):
                continue
            tk1 = _finite_float((r1 or {}).get("price_tick_size")) if isinstance(r1, Mapping) else None
            tk2 = _finite_float((r2 or {}).get("price_tick_size")) if isinstance(r2, Mapping) else None
            pe1 = shrink_prob_logit_market_prior(
                float(p_exec.get(b1_name, 0.0)), ask=a1, bid=bb1, tick_size=tk1, mkt_lambda=lam_2b,
            )
            pe2 = shrink_prob_logit_market_prior(
                float(p_exec.get(b2_name, 0.0)), ask=a2, bid=bb2, tick_size=tk2, mkt_lambda=lam_2b,
            )
            pe_sum = round(pe1 + pe2, 6)
            if use_zero_magic_2b:
                pi_pair_v = (
                    float(pi_map_2b.get(b1_name, 0.0)) + float(pi_map_2b.get(b2_name, 0.0))
                    if pi_map_2b
                    else None
                )
                if not check_zero_magic_2b_v_bracket(
                    pe1=pe1,
                    pe2=pe2,
                    ask1=a1,
                    ask2=a2,
                    max_leg_ask=max_ask,
                    steady_min_kelly_f=steady_min_kelly_f,
                    pi_bayes_pair=pi_pair_v,
                ):
                    continue
            else:
                if pe1 < min_leg_pe - 1e-9 or pe2 < min_leg_pe - 1e-9:
                    continue
                if pe_sum < min_pair_pe - 1e-9:
                    continue
            p1_1 = shrink_prob_logit_market_prior(
                float(p1_map.get(b1_name, 0.0)), ask=a1, bid=bb1, tick_size=tk1, mkt_lambda=lam_2b,
            )
            p1_2 = shrink_prob_logit_market_prior(
                float(p1_map.get(b2_name, 0.0)), ask=a2, bid=bb2, tick_size=tk2, mkt_lambda=lam_2b,
            )
            ps_1 = shrink_prob_logit_market_prior(
                float(ps_map.get(b1_name, 0.0)), ask=a1, bid=bb1, tick_size=tk1, mkt_lambda=lam_2b,
            )
            ps_2 = shrink_prob_logit_market_prior(
                float(ps_map.get(b2_name, 0.0)), ask=a2, bid=bb2, tick_size=tk2, mkt_lambda=lam_2b,
            )
            p1_sum = round(p1_1 + p1_2, 6)
            ps_sum = round(ps_1 + ps_2, 6)
            if p1_sum < csum + min_confirm - 1e-9 or ((not pure_p1) and ps_sum < csum + min_confirm - 1e-9):
                continue
            sp1 = _finite_float(f1.get("spread"))
            sp2 = _finite_float(f2.get("spread"))
            if sp1 is None or sp2 is None:
                continue
            sp_sum = sp1 + sp2
            if sp_sum > max_sp_sum + 1e-9:
                continue
            raw_ed2 = round(pe_sum - csum, 6)
            adj_ed2 = round(raw_ed2 - sp_pen * max(0.0, sp_sum - 2.0 * sp_free), 6)
            req_2b = (
                round(steady_min_kelly_f * max(0.0, 1.0 - csum), 6)
                if steady_min_kelly_f > 0.0
                else (0.085 if k == min_live_idx else 0.105)
            )
            if adj_ed2 >= req_2b - 1e-9:
                sc2 = adj_ed2 * pe_sum
                cand2 = {
                    "execution_mode": MODE_TAKER_2B,
                    "score": sc2,
                    "buckets": (b1_name, b2_name),
                    "bucket": f"{b1_name}+{b2_name}",
                    "p1": round(p1_sum, 6),
                    "p_seb": round(ps_sum, 6),
                    "p_exec": pe_sum,
                    "seb_regime": mode_regime,
                    "pair_cost_sum": csum,
                    "spread": round(sp_sum, 6),
                    "edge": raw_ed2,
                    "adj_edge": adj_ed2,
                    "req_edge": round(req_2b, 6),
                    "leg_rows": (r1, r2),
                    "leg_probs": (
                        {"p1": p1_1, "p_seb": ps_1, "p_exec": pe1, "bid": bb1, "ask": a1, "spread": sp1},
                        {"p1": p1_2, "p_seb": ps_2, "p_exec": pe2, "bid": bb2, "ask": a2, "spread": sp2},
                    ),
                }
                if best_2b is None or sc2 > best_2b["score"]:
                    best_2b = cand2

    if best_2b is not None:
        return {"selected": best_2b, "best_raw": best_raw, "refusal": None}

    # --- Tier 2: Dominant-Mode Wide-Spread Passive MAKER_1B ---
    if (
        bool(c.get("enable_maker_wide", True))
        and tau >= float(c.get("min_tau_maker", 0.35)) - 1e-9
        and mode_bkt not in hard_set
        and mode_bkt not in blocked_set
        and max_pe >= float(c.get("min_p_exec_maker", 0.65)) - 1e-9
        and mode_ba is not None
        and mode_bb is not None
        and mode_sp is not None
        and mode_sp >= float(c.get("min_maker_spread", 0.08)) - 1e-9
    ):
        tick_est = _finite_float((mode_row or {}).get("price_tick_size")) or 0.01
        min_mk_edge = float(c.get("min_maker_edge", 0.20))
        min_mk_conf = float(c.get("min_maker_model_confirm_edge", 0.12))
        min_mk_bid = float(c.get("min_maker_bid", 0.25))
        max_mk_bid = float(c.get("max_maker_bid", 0.62))
        raw_mk = min(mode_bb + tick_est, mode_ba - tick_est, max_mk_bid, max_pe - min_mk_edge)
        px_mk = round(math.floor((raw_mk + 1e-9) / tick_est) * tick_est, 6)
        p1_m = float(p1_map.get(mode_bkt, 0.0))
        ps_m = float(ps_map.get(mode_bkt, 0.0))
        if (
            mode_bb <= max_mk_bid + 1e-9
            and min_mk_bid - 1e-9 <= px_mk <= max_mk_bid + 1e-9
            and px_mk < mode_ba - 1e-9
            and p1_m >= px_mk + min_mk_conf - 1e-9
            and (pure_p1 or ps_m >= px_mk + min_mk_conf - 1e-9)
            and (max_pe - px_mk) >= min_mk_edge - 1e-9
        ):
            mk_ed = round(max_pe - px_mk, 6)
            return {
                "selected": {
                    "execution_mode": MODE_MAKER_1B,
                    "score": mk_ed * max_pe,
                    "bucket": mode_bkt,
                    "p1": p1_m,
                    "p_seb": ps_m,
                    "p_exec": max_pe,
                    "seb_regime": seb_regime,
                    "best_bid": mode_bb,
                    "best_ask": mode_ba,
                    "mid": round(0.5 * (mode_bb + mode_ba), 6),
                    "spread": mode_sp,
                    "maker_price_preview": px_mk,
                    "edge": mk_ed,
                    "adj_edge": mk_ed,
                    "req_edge": min_mk_edge,
                    "book_row": mode_row,
                },
                "best_raw": best_raw,
                "refusal": None,
            }

    if mode_inv_veto_reason:
        return {
            "selected": None,
            "best_raw": best_raw,
            "refusal": mode_inv_veto_reason,
        }
    if not dual_same_mode:
        return {
            "selected": None,
            "best_raw": best_raw,
            "refusal": f"dual_model_mode_mismatch:{best_raw.get('p1_mode_bucket')}_vs_{best_raw.get('p_seb_mode_bucket')}",
        }
    if mode_bkt in hard_set:
        return {
            "selected": None,
            "best_raw": best_raw,
            "refusal": f"mode_hard_excluded:{mode_bkt}",
        }
    if mode_bkt in blocked_set:
        return {
            "selected": None,
            "best_raw": best_raw,
            "refusal": f"parallel_same_bucket_held:{mode_bkt}",
        }
    if mode_ba is None:
        return {"selected": None, "best_raw": best_raw, "refusal": "mode_no_ask"}
    if not (min_ask - 1e-9 <= mode_ba <= max_ask + 1e-9):
        return {
            "selected": None,
            "best_raw": best_raw,
            "refusal": f"mode_ask_outside:{mode_ba:.3f}",
        }
    if mode_eff_sp > max_spread + 1e-9:
        return {
            "selected": None,
            "best_raw": best_raw,
            "refusal": f"mode_spread_wide:{mode_eff_sp:.3f}>{max_spread:.3f}",
        }
    if (
        float(p1_map.get(mode_bkt, 0.0)) < mode_ba + min_confirm - 1e-9
        or ((not pure_p1) and float(ps_map.get(mode_bkt, 0.0)) < mode_ba + min_confirm - 1e-9)
    ):
        return {
            "selected": None,
            "best_raw": best_raw,
            "refusal": "p1_confirm_failed" if pure_p1 else "dual_model_confirm_failed",
        }
    if req_bayes_dom_1b and mode_bayes_ratio > 1.0 + 1e-9:
        return {
            "selected": None,
            "best_raw": best_raw,
            "refusal": f"mode_bayes_product_dominated:{mode_bayes_ratio:.3f}>1.000",
        }
    return {
        "selected": None,
        "best_raw": best_raw,
        "refusal": f"adj_edge_below_req:{(mode_adj_edge or 0.0):.3f}<{req_edge:.3f}",
    }


def select_seb_edge_candidate(
    *,
    ordered_buckets: Sequence[str],
    p_seb: Mapping[str, float],
    book_buckets: Sequence[Mapping[str, Any]],
    hard_excluded_buckets: Sequence[str] = (),
    min_edge: float = 0.12,
    min_ask: float = 0.08,
    max_ask: float = 0.65,
    max_spread: float = 0.05,
) -> dict[str, Any]:
    """Legacy v1 single-bucket pure-``P_seb`` candidate selector (retained for diagnostics)."""
    by_bucket: dict[str, Mapping[str, Any]] = {
        str(row["bucket"]): row
        for row in (book_buckets or ())
        if isinstance(row, Mapping) and row.get("bucket") is not None
    }
    hard_set = {str(b) for b in (hard_excluded_buckets or ())}
    best_qual: dict[str, Any] | None = None
    best_eligible: dict[str, Any] | None = None
    best_raw: dict[str, Any] | None = None
    seen_eligible_book = False

    for b in ordered_buckets:
        b_name = str(b)
        if b_name in hard_set:
            continue
        p_val = _finite_float(p_seb.get(b_name))
        if p_val is None or p_val <= 0.0:
            continue
        row = by_bucket.get(b_name)
        feat = book_features(row)
        ba = _finite_float(feat.get("best_ask"))
        bb = _finite_float(feat.get("best_bid"))
        sp = _finite_float(feat.get("spread"))
        if ba is None or bb is None or sp is None:
            continue
        edge = round(p_val - ba, 6)
        mid = round(0.5 * (bb + ba), 6)
        item = {
            "bucket": b_name,
            "p_seb": round(p_val, 6),
            "best_ask": ba,
            "best_bid": bb,
            "mid": mid,
            "spread": sp,
            "edge": edge,
            "book_row": row,
        }
        if best_raw is None or edge > best_raw["edge"]:
            best_raw = item
        if not (float(min_ask) - 1e-9 <= ba <= float(max_ask) + 1e-9):
            continue
        if sp > float(max_spread) + 1e-9:
            continue
        seen_eligible_book = True
        if best_eligible is None or edge > best_eligible["edge"]:
            best_eligible = item
        if edge >= float(min_edge) - 1e-9:
            if best_qual is None or edge > best_qual["edge"]:
                best_qual = item

    if best_qual is not None:
        return {"candidate": best_qual, "best_raw": best_raw, "refusal": None}
    if best_raw is None:
        return {"candidate": None, "best_raw": None, "refusal": "no_two_sided_book"}
    if not seen_eligible_book or best_eligible is None:
        return {
            "candidate": None,
            "best_raw": best_raw,
            "refusal": f"no_bucket_in_ask_spread_window:best_ask={best_raw['best_ask']:.3f},spread={best_raw['spread']:.3f}",
        }
    return {
        "candidate": None,
        "best_raw": best_eligible,
        "refusal": f"edge_below_min:{best_eligible['edge']:.3f}<{float(min_edge):.3f}",
    }


def evaluate_stop_loss_mid(
    *,
    entry_px: float,
    p_seb_bucket: float,
    best_bid: float | None,
    best_ask: float | None,
    p1_bucket: float | None = None,
    is_dead_bucket: bool = False,
    stop_min_bid: float = 0.02,
    max_stop_spread: float = 0.05,
    stop_policy: str = "dual_model_mid",
    stop_walk_ticks: int = 1,
    tick_size: float = 0.01,
) -> dict[str, Any]:
    """Active stop-loss evaluator: trigger ONLY when losing (``bid < entry_px``)
    AND (bucket hard-excluded OR model invalidation):
      - ``p1_bid_net`` (0-DOF net-EV production policy): ``P1(t) < exec_sell_px(t)``
        where ``exec_sell_px = max(stop_min_bid, bid - stop_walk_ticks * max(tick, 0.01))``
        is the actual realizable FAK sell floor after spread & walk friction;
      - ``p1_mid`` (legacy pure-``P1``): ``P1(t) <= ref_mid(t)``;
      - ``dual_model_mid`` (legacy): BOTH ``P1(t) <= ref_mid(t)`` and ``P_seb(t) <= ref_mid(t)``.
    ``ref_mid`` caps wide illiquid asks at ``best_bid + max_stop_spread`` so dead-book
    wide asks cannot block genuine downside stop-outs.
    """
    bb = _finite_float(best_bid)
    if bb is None or bb < float(stop_min_bid) - 1e-9:
        return {
            "trigger": False,
            "losing": False,
            "invalidated": False,
            "mid": None,
            "exec_sell_px": None,
            "edge_vs_mid": None,
            "edge_vs_exec_sell": None,
            "reason": "stop_bid_below_floor",
        }
    ba = _finite_float(best_ask)
    sp_cap = max(0.01, float(max_stop_spread))
    raw_ask = ba if (ba is not None and 0.0 < ba < 1.0) else min(1.0, bb + sp_cap)
    eff_ask = min(raw_ask, min(1.0, bb + sp_cap))
    mid = round(0.5 * (bb + eff_ask), 6)
    tk = _finite_float(tick_size) or 0.01
    stop_step = max(tk, 0.01) if tk < 0.01 else tk
    exec_sell_px = max(float(stop_min_bid), round(bb - max(0, int(stop_walk_ticks)) * stop_step, 6))
    ps_val = float(p_seb_bucket)
    p1_val = float(p1_bucket) if p1_bucket is not None else ps_val
    epx = float(entry_px)
    losing = bb < epx - 1e-9
    pol = str(stop_policy or STOP_POLICY_DUAL_MODEL_MID).strip().lower()
    if pol == STOP_POLICY_P1_BID_NET:
        invalidated = bool(is_dead_bucket) or (p1_val < exec_sell_px - 1e-9)
        edge_ref = p1_val
    elif pol == STOP_POLICY_P1_MID:
        invalidated = bool(is_dead_bucket) or (p1_val <= mid + 1e-9)
        edge_ref = p1_val
    else:
        invalidated = bool(is_dead_bucket) or (ps_val <= mid + 1e-9 and p1_val <= mid + 1e-9)
        edge_ref = max(ps_val, p1_val)
    trigger = bool(losing and invalidated)
    reason = (
        "stop_loss_dead_bucket"
        if (trigger and is_dead_bucket)
        else (
            "stop_loss_bid_net_triggered"
            if (trigger and pol == STOP_POLICY_P1_BID_NET)
            else "stop_loss_mid_triggered"
            if trigger
            else ("not_losing" if not losing else "edge_still_positive")
        )
    )
    return {
        "trigger": trigger,
        "losing": losing,
        "invalidated": invalidated,
        "mid": mid,
        "exec_sell_px": exec_sell_px,
        "edge_vs_mid": round(edge_ref - mid, 6),
        "edge_vs_exec_sell": round(p1_val - exec_sell_px, 6),
        "reason": reason,
    }


def evaluate_overpriced_take_profit(
    *,
    entry_px: float,
    p_exec_bucket: float,
    p_seb_bucket: float,
    best_bid: float | None,
    best_ask: float | None,
    p1_bucket: float | None = None,
    is_dead_bucket: bool = False,
    tick_size: float = 0.01,
    walk_ticks: int = 1,
    stop_min_bid: float = 0.02,
    overpriced_margin: float = 0.05,
    dual_confirm_margin: float = 0.03,
    min_net_gain: float = 0.04,
    max_bid: float = 0.96,
) -> dict[str, Any]:
    """Dual-Model Overpriced Swing Take-Profit (``SELL_TP``):

    Triggers ONLY when:
      1. Bucket is alive (dead buckets belong to ``SELL_STOP``),
      2. ``best_bid <= max_bid`` (above ``0.96`` holds for ``$1.00`` or ``0.999`` recycle),
      3. Executable FOK sell floor ``sell_px >= entry_px + min_net_gain``,
      4. Market bid has overshot joint belief: ``best_bid >= P_exec + overpriced_margin``,
      5. BOTH ``P1 <= best_bid - dual_confirm_margin`` and ``P_seb <= best_bid - dual_confirm_margin``.
    """
    if is_dead_bucket:
        return {
            "trigger": False,
            "sell_price": None,
            "net_gain": None,
            "overprice_vs_exec": None,
            "mid": None,
            "reason": "tp_dead_bucket",
        }
    bb = _finite_float(best_bid)
    if bb is None or bb < float(stop_min_bid) - 1e-9:
        return {
            "trigger": False,
            "sell_price": None,
            "net_gain": None,
            "overprice_vs_exec": None,
            "mid": None,
            "reason": "tp_bid_below_floor",
        }
    ba = _finite_float(best_ask)
    eff_ask = ba if (ba is not None and 0.0 < ba < 1.0) else min(1.0, bb + 0.03)
    mid = round(0.5 * (bb + eff_ask), 6)
    if bb > float(max_bid) + 1e-9:
        return {
            "trigger": False,
            "sell_price": None,
            "net_gain": None,
            "overprice_vs_exec": round(bb - float(p_exec_bucket), 6),
            "mid": mid,
            "reason": "tp_near_certain_hold",
        }
    tk = _finite_float(tick_size) or 0.01
    step = max(tk, 0.01) if tk < 0.01 else tk
    sell_px = max(float(stop_min_bid), round(bb - max(0, int(walk_ticks)) * step, 6))
    net_gain = round(sell_px - float(entry_px), 6)
    overprice = round(bb - float(p_exec_bucket), 6)
    if net_gain < float(min_net_gain) - 1e-9:
        return {
            "trigger": False,
            "sell_price": sell_px,
            "net_gain": net_gain,
            "overprice_vs_exec": overprice,
            "mid": mid,
            "reason": "tp_gain_below_min",
        }
    if overprice < float(overpriced_margin) - 1e-9:
        return {
            "trigger": False,
            "sell_price": sell_px,
            "net_gain": net_gain,
            "overprice_vs_exec": overprice,
            "mid": mid,
            "reason": "tp_not_overpriced",
        }
    ps_val = float(p_seb_bucket)
    p1_val = float(p1_bucket) if p1_bucket is not None else ps_val
    dual_cap = bb - float(dual_confirm_margin) + 1e-9
    if p1_val > dual_cap or ps_val > dual_cap:
        return {
            "trigger": False,
            "sell_price": sell_px,
            "net_gain": net_gain,
            "overprice_vs_exec": overprice,
            "mid": mid,
            "reason": "tp_model_still_bullish",
        }
    return {
        "trigger": True,
        "sell_price": sell_px,
        "net_gain": net_gain,
        "overprice_vs_exec": overprice,
        "mid": mid,
        "reason": "take_profit_overpriced_triggered",
    }


# ---------------------------------------------------------------------------
# Reading committed SEB_v2 + P1 physical inputs and ledger state.


def _latest_seb_physical_inputs(
    conn: sqlite3.Connection,
    station_id: str,
    event_date: str,
    at_utc: str,
    *,
    disagree_penalty_k: float = 0.25,
    enable_subint_quantization: bool = True,
    brake_mode: str = "legacy_disagree_k",
    brake_entropy_c: float = 0.055,
    brake_lcb_lambda: float = 0.75,
    brake_var_c0: float = 0.06,
    brake_center_c1: float = 0.02,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read committed ``p0_seb_bayes`` P1 posterior, pure ``P_seb``, and ``SEB-BSM`` joint belief."""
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
        return None, "seb_evidence_missing"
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
        return None, "seb_evidence_hash_mismatch"
    try:
        assert_mos_current_root(conn, env, at_utc=at_utc)
    except ContractError as exc:
        return None, f"seb_evidence_invalid:{exc}"

    raw_upd = env.lineage.get("mos_bayes_update_json")
    try:
        upd = json.loads(raw_upd) if isinstance(raw_upd, str) else dict(raw_upd or {})
    except (ValueError, TypeError):
        return None, "seb_update_json_invalid"
    if not isinstance(upd, Mapping):
        return None, "seb_update_json_invalid"

    ev_hour_raw = upd.get("evidence_hour")
    geometry = upd.get("geometry")
    if ev_hour_raw is None or not isinstance(geometry, Mapping):
        return None, "seb_physical_fields_incomplete"
    try:
        evidence_hour = int(ev_hour_raw)
    except (TypeError, ValueError):
        return None, "seb_evidence_hour_invalid"

    seb_rec = upd.get("seb_bayes_p1") if isinstance(upd.get("seb_bayes_p1"), Mapping) else {}
    math_rec = upd.get("math_receipt") if isinstance(upd.get("math_receipt"), Mapping) else {}

    raw_mu_fut_c = _finite_float(seb_rec.get("mu_fut_c"))
    if raw_mu_fut_c is None:
        raw_mu_fut_c = _finite_float(math_rec.get("mu_fut_c"))
    raw_sigma_fut_c = _finite_float(seb_rec.get("sigma_fut_c"))
    if raw_sigma_fut_c is None:
        raw_sigma_fut_c = _finite_float(math_rec.get("effective_noise_sd_c"))

    mu_fut_c = _finite_float(seb_rec.get("mu_fut_eff_c"))
    if mu_fut_c is None:
        mu_fut_c = _finite_float(math_rec.get("mu_fut_eff_c"))
    if mu_fut_c is None:
        mu_fut_c = raw_mu_fut_c

    sigma_fut_c = _finite_float(seb_rec.get("sigma_fut_half_eff_c"))
    if sigma_fut_c is None:
        sigma_fut_c = raw_sigma_fut_c
    sigma_fut_full_eff_c = _finite_float(seb_rec.get("sigma_fut_eff_c"))
    if sigma_fut_full_eff_c is None:
        sigma_fut_full_eff_c = _finite_float(math_rec.get("sigma_fut_eff_c"))

    nu = _finite_float(seb_rec.get("nu"))
    if nu is None:
        nu = _finite_float(math_rec.get("nu"))
    if mu_fut_c is None or sigma_fut_c is None or nu is None:
        return None, "seb_student_t_params_missing"

    ex_indices_raw = seb_rec.get("excluded_indices")
    if not isinstance(ex_indices_raw, Sequence):
        ex_indices_raw = math_rec.get("excluded_indices") or ()
    hard_ex_raw = str(env.lineage.get("hard_excluded_buckets") or "NONE")
    hard_excluded = [] if hard_ex_raw == "NONE" else [x.strip() for x in hard_ex_raw.split(",") if x.strip()]

    tau = _finite_float(seb_rec.get("tau"))
    if tau is None:
        tau = _finite_float(math_rec.get("tau"))
    cool_c = _finite_float(math_rec.get("cooling_from_peak_c"))
    if cool_c is None:
        cool_c = 0.0
    rad_f = _finite_float(seb_rec.get("rad_forcing_c"))
    if rad_f is None:
        rad_f = _finite_float(math_rec.get("sky_forcing_c")) or _finite_float(upd.get("sky_forcing_c")) or 0.0
    wind_f = _finite_float(seb_rec.get("wind_forcing_c"))
    if wind_f is None:
        wind_f = _finite_float(math_rec.get("wind_forcing_c")) or 0.0
    ua_f = _finite_float(seb_rec.get("upper_air_forcing_c")) or 0.0
    inv_f = _finite_float(seb_rec.get("shallow_inv_forcing_c")) or 0.0
    snow_pin = _finite_float(seb_rec.get("snow_melt_pin")) or 0.0
    rem_climb = _finite_float(seb_rec.get("rem_climb_c"))
    if rem_climb is None:
        cfut_v = _finite_float(seb_rec.get("c_fut_max_c"))
        if cfut_v is None:
            cfut_v = _finite_float(math_rec.get("reference_forecast_c"))
        rmax_v = _finite_float(seb_rec.get("rmax_c"))
        if rmax_v is None:
            rmax_v = _finite_float(math_rec.get("hard_bound_c"))
        if rmax_v is None:
            hb_p = upd.get("hard_bound_proof") if isinstance(upd.get("hard_bound_proof"), Mapping) else {}
            rmax_v = _finite_float(hb_p.get("hard_bound_c"))
        if cfut_v is not None and rmax_v is not None:
            rem_climb = cfut_v - rmax_v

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
    soft_guard_rec = (
        seb_rec.get("soft_bound_guard")
        if isinstance(seb_rec.get("soft_bound_guard"), Mapping)
        else (upd.get("soft_bound_guard") if isinstance(upd.get("soft_bound_guard"), Mapping) else None)
    )
    suspend_lock_cap = bool(
        seb_rec.get("suspend_lock_cap")
        or math_rec.get("suspend_lock_cap")
        or (soft_guard_rec is not None and bool(soft_guard_rec.get("suspend_lock_cap", True)))
        or str(env.lineage.get("mos_bayes_suspend_lock_cap") or "").strip().lower() == "true"
    )
    ordered_geom = geometry.get("ordered_buckets") if isinstance(geometry.get("ordered_buckets"), Sequence) else None
    canon_pseb = seb_rec.get("canonical_pseb_vec") if isinstance(seb_rec.get("canonical_pseb_vec"), Sequence) else None
    _canon_pseb_ok = False
    if ordered_geom is not None and canon_pseb is not None and len(canon_pseb) == len(ordered_geom):
        try:
            _ord_b = [str(b) for b in ordered_geom]
            _hard_ex_set = set(hard_excluded)
            _vals = [0.0 if _ord_b[i] in _hard_ex_set else max(0.0, float(canon_pseb[i])) for i in range(len(_ord_b))]
            _vsum = sum(_vals)
            if _vsum > 0.0 and all(math.isfinite(v) for v in _vals):
                if abs(_vsum - 1.0) > 1e-12:
                    _vals = [v / _vsum for v in _vals]
                ordered_buckets = _ord_b
                p_seb = {ordered_buckets[i]: float(_vals[i]) for i in range(len(ordered_buckets))}
                computed = (ordered_buckets, p_seb)
                _canon_pseb_ok = True
        except (TypeError, ValueError):
            _canon_pseb_ok = False
    if _canon_pseb_ok:
        pass
    elif mix_pi_bk is not None and mix_dmu_bk is not None:
        w_tail_seb = _finite_float(seb_rec.get("a2floor_w_tail")) or 0.0
        loc_tail_seb = _finite_float(seb_rec.get("a2floor_loc_c"))
        sig_tail_seb = _finite_float(seb_rec.get("a2floor_sigma_c"))
        nu_tail_seb = _finite_float(seb_rec.get("a2floor_nu"))
        boxcar_mode_seb = str(seb_rec.get("boxcar_mode") or math_rec.get("boxcar_mode") or "LEGACY")
        computed = compute_canonical_mixture_seb_bucket_probabilities(
            geometry=geometry,
            mu_lock_c=float(mu_fut_c),
            dmu_break_c=float(mix_dmu_bk),
            pi_break=float(mix_pi_bk),
            dmu_adv_c=float(mix_dmu_adv or 0.0),
            pi_adv=float(mix_pi_adv or 0.0),
            sigma_fut_eff_c=float(sigma_fut_full_eff_c if sigma_fut_full_eff_c is not None else sigma_fut_c),
            nu=float(nu),
            tau=tau,
            excluded_indices=ex_indices_raw,
            hard_excluded_buckets=hard_excluded,
            w_tail=w_tail_seb,
            loc_tail_c=loc_tail_seb,
            sigma_tail_c=sig_tail_seb if sig_tail_seb is not None else 1.25,
            nu_tail=nu_tail_seb if nu_tail_seb is not None else 5.0,
            boxcar_mode=boxcar_mode_seb,
        )
    elif enable_subint_quantization:
        computed = compute_subint_seb_probabilities(
            geometry=geometry,
            mu_fut_c=mu_fut_c,
            sigma_fut_c=sigma_fut_c,
            nu=nu,
            tau=tau,
            cooling_from_peak_c=cool_c,
            rad_forcing_c=rad_f,
            wind_forcing_c=wind_f,
            upper_air_forcing_c=ua_f,
            shallow_inv_forcing_c=inv_f,
            excluded_indices=ex_indices_raw,
            hard_excluded_buckets=hard_excluded,
        )
    else:
        computed = compute_pure_seb_probabilities(
            geometry=geometry,
            mu_fut_c=mu_fut_c,
            sigma_fut_c=sigma_fut_c,
            nu=nu,
            excluded_indices=ex_indices_raw,
            hard_excluded_buckets=hard_excluded,
        )
    if computed is None:
        return None, "seb_pure_prob_compute_failed"
    ordered_buckets, p_seb = computed

    p_peak_locked = _finite_float(seb_rec.get("p_peak_locked"))
    if p_peak_locked is None:
        p_peak_locked = _finite_float(math_rec.get("p_peak_locked"))
    if p_peak_locked is None:
        hard_ex_set = set(hard_excluded)
        live_bkts = [b for b in ordered_buckets if b not in hard_ex_set]
        if live_bkts:
            p_peak_locked = _finite_float(p_seb.get(live_bkts[0]))
    # A2_PLUS_H2P (0 DOF): prefer permanently decoupled true post-day-peak risk-control labels
    # relative to c_pk_day; gracefully fall back to legacy fields on older committed envelopes.
    peak_regime_raw = seb_rec.get("peak_regime_true") or seb_rec.get("peak_regime")
    peak_regime = str(peak_regime_raw).strip().upper() if peak_regime_raw else None
    post_pk_adv = _finite_float(seb_rec.get("post_pk_adv_true"))
    if post_pk_adv is None:
        post_pk_adv = _finite_float(seb_rec.get("post_pk_adv"))
    if post_pk_adv is None:
        post_pk_adv = 0.0
    hours_to_peak = _finite_float(seb_rec.get("hours_to_peak_true"))
    if hours_to_peak is None:
        hours_to_peak = _finite_float(seb_rec.get("hours_to_peak"))
    if hours_to_peak is None:
        hours_to_peak = _finite_float(math_rec.get("hours_to_peak"))
    peak_hour_local = _finite_float(seb_rec.get("peak_hour_local"))
    if peak_hour_local is None:
        peak_hour_local = _finite_float(math_rec.get("peak_hour_local"))

    p1_probs = {str(k): float(v) for k, v in env.probabilities.items()}
    p0_mu_val = _finite_float(upd.get("forecast_tmax_c"))
    p0_root_probs: dict[str, float] | None = None
    _rid = str(env.lineage.get("p0_root_checkpoint_id") or upd.get("root_checkpoint_id") or "")
    if _rid:
        _prow = conn.execute(
            "SELECT probabilities_json FROM basket_probability_envelope WHERE checkpoint_id=?",
            (_rid,),
        ).fetchone()
        if _prow and _prow[0]:
            try:
                _pmap = json.loads(_prow[0])
                if isinstance(_pmap, Mapping):
                    p0_root_probs = {str(k): float(v) for k, v in _pmap.items()}
            except Exception:
                p0_root_probs = None
    joint = compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered_buckets,
        geometry=geometry,
        p1_probabilities=p1_probs,
        p_seb=p_seb,
        mu_fut_c=mu_fut_c,
        tau=tau,
        cooling_from_peak_c=cool_c,
        rad_forcing_c=rad_f,
        wind_forcing_c=wind_f,
        upper_air_forcing_c=ua_f,
        shallow_inv_forcing_c=inv_f,
        snow_melt_pin=snow_pin,
        rem_climb_c=rem_climb,
        p_peak_locked=p_peak_locked,
        peak_regime=peak_regime,
        post_pk_adv=post_pk_adv,
        hard_excluded_buckets=hard_excluded,
        disagree_penalty_k=disagree_penalty_k,
        sigma_fut_eff_c=sigma_fut_full_eff_c if sigma_fut_full_eff_c is not None else sigma_fut_c,
        p0_mu_c=p0_mu_val,
        suspend_lock_cap=suspend_lock_cap,
        brake_mode=brake_mode,
        brake_entropy_c=brake_entropy_c,
        brake_lcb_lambda=brake_lcb_lambda,
        brake_var_c0=brake_var_c0,
        brake_center_c1=brake_center_c1,
        p0_probabilities=p0_root_probs,
    )
    if joint is None:
        return None, "seb_joint_belief_compute_failed"

    root_id = str(env.lineage.get("p0_root_checkpoint_id") or upd.get("root_checkpoint_id") or "")
    root_sha = str(env.lineage.get("p0_root_content_sha256") or upd.get("root_content_sha256") or "")

    ev_mode = str(env.lineage.get("mos_bayes_evidence_mode") or "UNKNOWN")
    sat_src = str(env.lineage.get("mos_satellite_source_mode") or "UNKNOWN")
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

    try:
        model_age_seconds = max(0.0, (_utc(at_utc) - _utc(env.decision_at_utc)).total_seconds())
    except Exception:
        model_age_seconds = 0.0

    p0_mu_val = _finite_float(upd.get("forecast_tmax_c"))
    rmax_val = _finite_float(seb_rec.get("rmax_c"))
    if rmax_val is None:
        rmax_val = _finite_float(math_rec.get("hard_bound_c"))
    if rmax_val is None:
        hb_p2 = upd.get("hard_bound_proof") if isinstance(upd.get("hard_bound_proof"), Mapping) else {}
        rmax_val = _finite_float(hb_p2.get("hard_bound_c"))

    return {
        "model_envelope_id": env.checkpoint_id,
        "posterior_version": env.posterior_version,
        "model_decision_at_utc": env.decision_at_utc,
        "model_age_seconds": round(model_age_seconds, 2),
        "model_envelope_sha256": env.content_sha256,
        "p0_root_checkpoint_id": root_id,
        "p0_root_content_sha256": root_sha,
        "geometry": geometry,
        "ordered_buckets": ordered_buckets,
        "bucket_width_c": joint["bucket_width_c"],
        "mu_fut_c": float(mu_fut_c),
        "sigma_fut_c": float(sigma_fut_c),
        "raw_mu_fut_c": float(raw_mu_fut_c) if raw_mu_fut_c is not None else float(mu_fut_c),
        "raw_sigma_fut_c": float(raw_sigma_fut_c) if raw_sigma_fut_c is not None else float(sigma_fut_c),
        "sigma_fut_full_eff_c": float(sigma_fut_full_eff_c) if sigma_fut_full_eff_c is not None else float(sigma_fut_c),
        "nu": float(nu),
        "p0_mu_c": p0_mu_val,
        "p0_probabilities": p0_root_probs,
        "rmax_c": rmax_val,
        "p1": joint["p1"],
        "p_seb": joint["p_seb"],
        "p_exec": joint["p_exec"],
        "belief": joint,
        "seb_regime": joint["seb_regime"],
        "p_peak_locked": joint["p_peak_locked"],
        "peak_regime": joint["peak_regime"],
        "post_pk_adv": joint["post_pk_adv"],
        "hours_to_peak": round(float(hours_to_peak), 2) if hours_to_peak is not None else None,
        "peak_hour_local": round(float(peak_hour_local), 3) if peak_hour_local is not None else None,
        "cooling_from_peak_c": float(cool_c),
        "rad_forcing_c": float(rad_f),
        "wind_forcing_c": float(wind_f),
        "upper_air_forcing_c": float(ua_f),
        "shallow_inv_forcing_c": float(inv_f),
        "snow_melt_pin": float(snow_pin),
        "rem_climb_c": float(rem_climb) if rem_climb is not None else None,
        "evidence_hour": evidence_hour,
        "hard_excluded_buckets": hard_excluded,
        "evidence_mode": ev_mode,
        "satellite_source_mode": sat_src,
        "satellite_degraded_today": sat_degraded_today,
        "tau": round(max(0.0, min(1.0, float(tau))), 5) if tau is not None else None,
        "raw_expected_tmax_c": _finite_float(seb_rec.get("raw_expected_tmax_c")),
        "canonical_observation_event_id": str(env.lineage.get("canonical_observation_event_id") or ""),
        "suspend_lock_cap": bool(suspend_lock_cap),
    }, None


def _evidence_clock_refusal(
    *,
    local_hour: int,
    ev_hour: int,
    model_age_seconds: float | None,
    cfg: Mapping[str, Any],
) -> str | None:
    """Validate bounded evidence freshness (fixing satellite-lag deadlock while preventing stale replay)."""
    if bool(cfg.get("require_current_evidence_hour", False)):
        max_lag = 0
    else:
        max_lag = max(0, int(cfg.get("max_evidence_lag_hours", 1)))
    lag = int(local_hour) - int(ev_hour)
    if lag < 0 or lag > max_lag:
        return "evidence_hour_stale"
    max_age = _finite_float(cfg.get("max_model_age_seconds"))
    # P1-2: Enforce max_model_age_seconds unconditionally for ALL lag >= 0 (never dead code when max_lag=0)
    if max_age is not None and model_age_seconds is not None and model_age_seconds > float(max_age):
        return "model_envelope_stale"
    return None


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
        f" FROM {EVALUATION_TABLE} WHERE lane=? AND action=? AND sent=1 AND event_date=?",
        (LANE, ACTION_BUY, day),
    ).fetchone()
    return float(row[0] or 0.0)


def _cross_lane_overlap_state(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    dedup_mode: str = "parallel_same_bucket",
) -> dict[str, Any]:
    """Return separate ``own_held`` and ``obs_held`` bucket sets plus station-day block flag."""
    mode = str(dedup_mode or "parallel_same_bucket").strip().lower()
    checked_lanes = (LANE_OBS_VS_FC_SHIFT, LANE)
    own_held: set[str] = set()
    obs_held: set[str] = set()
    any_obs_overlap = False

    decouple_obs_a = mode == "decouple_a_resonance_b"
    if _table_exists(conn, "basket_target_order_intents") and _table_exists(conn, "auto_trade_decisions"):
        has_rec = _table_exists(conn, "basket_target_order_reconciliations")
        rec_join = (
            " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id = i.order_intent_id"
            if has_rec else ""
        )
        filled_expr = (
            "(i.state = 'filled' OR COALESCE(r.filled_size, 0.0) > 0.0"
            " OR i.state NOT IN ('failed','cancelled'))"
            if has_rec
            else "(i.state NOT IN ('failed','cancelled'))"
        )
        rows = conn.execute(
            f"SELECT i.bucket, i.decision_id, json_extract(i.intent_json, '$.lane'),"
            f" COALESCE(json_extract(i.intent_json, '$.plan.sub_lane'), json_extract(i.intent_json, '$.sub_lane'), '')"
            f" FROM basket_target_order_intents i"
            f" JOIN auto_trade_decisions d ON d.decision_id = i.decision_id"
            f"{rec_join}"
            f" WHERE d.station_id=? AND d.event_date=? AND i.order_action='BUY'"
            f" AND {filled_expr}",
            (station_id, event_date),
        ).fetchall()
        for bkt, dec_id, json_lane, sub_ln in rows:
            ln = str(json_lane or "").strip()
            if not ln:
                dec_s = str(dec_id or "")
                for candidate_ln in checked_lanes:
                    if dec_s.startswith(f"{candidate_ln}_decision_"):
                        ln = candidate_ln
                        break
            if ln == LANE_OBS_VS_FC_SHIFT:
                if decouple_obs_a and str(sub_ln or "").strip() == "A_morning_1b":
                    continue
                any_obs_overlap = True
                if bkt:
                    obs_held.add(str(bkt))
            elif ln == LANE:
                if bkt:
                    own_held.add(str(bkt))

    if _table_exists(conn, "obs_vs_fc_shift_lane_evaluation"):
        sub_filter = " AND COALESCE(sub_lane, '') != 'A_morning_1b'" if decouple_obs_a else ""
        for (bkt,) in conn.execute(
            "SELECT DISTINCT bucket FROM obs_vs_fc_shift_lane_evaluation"
            f" WHERE lane=? AND station_id=? AND event_date=? AND shadow_control=0 AND filled_shares > 0{sub_filter}",
            (LANE_OBS_VS_FC_SHIFT, station_id, event_date),
        ).fetchall():
            any_obs_overlap = True
            if bkt:
                obs_held.add(str(bkt))

    blocked_sd = bool(mode == "residual_station_day" and any_obs_overlap)
    return {
        "own_held": own_held,
        "obs_held": obs_held,
        "held": own_held | obs_held,
        "blocked_station_day": blocked_sd,
    }


def _parallel_overlap_buckets(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    dedup_mode: str = "parallel_same_bucket",
) -> tuple[set[str], bool]:
    """Return ``(held_buckets, any_station_day_overlap)`` across active lanes."""
    st = _cross_lane_overlap_state(
        conn, station_id=station_id, event_date=event_date, dedup_mode=dedup_mode
    )
    return set(st["held"]), bool(st["blocked_station_day"])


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
        "filled_buy_shares": 0.0,
        "ledger_filled": False,
        "entry_groups_filled": set(),
        "has_filled_2b_pair": False,
        "incomplete_2b_pair": None,
        "tp_filled_count": 0,
        "stop_filled_count": 0,
        "exited_buckets": set(),
        "last_buy_ev_hour": None,
        "last_exit_ev_hour": None,
        "resting_maker_open": False,
        "sends_by_bucket": {},
        "orders_by_bucket": {},
        "unsent_at_by_bucket": {},
        "fok_unfilled_at_by_bucket": {},
        "stop_sends_by_bucket": {},
        "stop_total_sends_by_bucket": {},
        "stop_failed_at_by_bucket": {},
        "stop_failed_snapshot_by_bucket": {},
        "refusals_by_key": set(),
    }
    pair_groups: dict[str, dict[str, Any]] = {}
    eval_intents_filled: set[str] = set()
    for (
        eval_id, action, bucket, ev_h, filled, sent, refusal, intent, pair_gid, at, snap_id,
        pair_other, price_raw, cost_raw, send_raw,
    ) in conn.execute(
        f"SELECT evaluation_id, action, bucket, evidence_hour, filled_shares, sent, refusal,"
        f" order_intent_id, pair_group_id, evaluated_at_utc, snapshot_id,"
        f" pair_other_bucket, price, cost_usdc, send_json"
        f" FROM {EVALUATION_TABLE} WHERE lane=? AND station_id=? AND event_date=? ORDER BY evaluated_at_utc",
        (LANE, station_id, event_date),
    ):
        act = str(action or ACTION_BUY)
        b = str(bucket or "")
        f_sh = float(filled or 0.0)
        if act == ACTION_BUY:
            out["filled_buy_shares"] += f_sh
            if pair_gid:
                pg = pair_groups.setdefault(str(pair_gid), {"filled_legs": {}, "partner_by_bucket": {}})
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
                grp = str(pair_gid or intent or eval_id)
                out["entry_groups_filled"].add(grp)
                if ev_h is not None:
                    eh_i = int(ev_h)
                    if out["last_buy_ev_hour"] is None or eh_i > out["last_buy_ev_hour"]:
                        out["last_buy_ev_hour"] = eh_i
            out["sends_by_bucket"][b] = out["sends_by_bucket"].get(b, 0) + int(sent or 0)
            is_resting = str(refusal or "").startswith("resting:")
            if is_resting:
                out["resting_maker_open"] = True
            if intent:
                out["orders_by_bucket"][b] = out["orders_by_bucket"].get(b, 0) + 1
                if not f_sh > 0.0 and not is_resting:
                    if _is_fok_unfilled_refusal(refusal):
                        prev_f = out["fok_unfilled_at_by_bucket"].get(b) or ""
                        if str(at) > prev_f:
                            out["fok_unfilled_at_by_bucket"][b] = str(at)
                    elif not sent and str(refusal or "") != "pair_aborted_first_leg_unfilled":
                        prev = out["unsent_at_by_bucket"].get(b) or ""
                        if str(at) > prev:
                            out["unsent_at_by_bucket"][b] = str(at)
        elif act in (ACTION_SELL_STOP, ACTION_SELL_TP):
            if intent:
                sent_flag = int(sent or 0)
                if sent_flag > 0:
                    out["stop_total_sends_by_bucket"][b] = out["stop_total_sends_by_bucket"].get(b, 0) + sent_flag
                if f_sh <= 0.0:
                    if sent_flag > 0:
                        out["stop_sends_by_bucket"][b] = out["stop_sends_by_bucket"].get(b, 0) + sent_flag
                    prev_sf = out["stop_failed_at_by_bucket"].get(b) or ""
                    if str(at) >= prev_sf:
                        out["stop_failed_at_by_bucket"][b] = str(at)
                        out["stop_failed_snapshot_by_bucket"][b] = str(snap_id or "")
            if f_sh > 0.0:
                if b:
                    out["exited_buckets"].add(b)
                if ev_h is not None:
                    eh_i = int(ev_h)
                    if out["last_exit_ev_hour"] is None or eh_i > out["last_exit_ev_hour"]:
                        out["last_exit_ev_hour"] = eh_i
                if act == ACTION_SELL_TP:
                    out["tp_filled_count"] += 1
                else:
                    out["stop_filled_count"] += 1
        if refusal:
            ref_prefix = str(refusal).split(":", 1)[0]
            out["refusals_by_key"].add((act, ev_h, b, ref_prefix))

    if _table_exists(conn, "basket_target_order_intents"):
        has_rec = _table_exists(conn, "basket_target_order_reconciliations")
        rec_join = (
            " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id = e.order_intent_id"
            if has_rec else ""
        )
        rec_cond = " OR COALESCE(r.filled_size, 0.0) > 0.0" if has_rec else ""
        rec_sz_expr = "COALESCE(r.filled_size, i.requested_size, 0.0)" if has_rec else "COALESCE(i.requested_size, 0.0)"
        rec_not_expr = "COALESCE(r.filled_notional_usdc, 0.0)" if has_rec else "0.0"
        for e_id, p_gid, i_id, ev_h, b_led, p_oth_led, px_led, c_led, sz_led, not_led in conn.execute(
            f"SELECT e.evaluation_id, e.pair_group_id, e.order_intent_id, e.evidence_hour,"
            f" COALESCE(e.bucket, ''), COALESCE(e.pair_other_bucket, ''),"
            f" COALESCE(e.price, i.limit_price, 0.0), COALESCE(e.cost_usdc, 0.0), {rec_sz_expr}, {rec_not_expr}"
            f" FROM {EVALUATION_TABLE} e JOIN basket_target_order_intents i"
            f" ON i.order_intent_id = e.order_intent_id{rec_join}"
            f" WHERE e.lane=? AND e.action=? AND e.station_id=? AND e.event_date=?"
            f" AND (i.state='filled'{rec_cond})",
            (LANE, ACTION_BUY, station_id, event_date),
        ).fetchall():
            out["ledger_filled"] = True
            out["entry_groups_filled"].add(str(p_gid or i_id or e_id))
            if p_gid and str(i_id or "") not in eval_intents_filled and b_led:
                pg = pair_groups.setdefault(str(p_gid), {"filled_legs": {}, "partner_by_bucket": {}})
                if p_oth_led:
                    pg["partner_by_bucket"][str(b_led)] = str(p_oth_led)
                sh_v = float(sz_led or 0.0)
                if sh_v > 0.0:
                    c_v = (
                        float(not_led)
                        if float(not_led or 0.0) > 0.0
                        else (float(c_led) if float(c_led or 0.0) > 0.0 else round(sh_v * float(px_led or 0.0), 6))
                    )
                    fl = pg["filled_legs"].setdefault(str(b_led), {"shares": 0.0, "cost_usdc": 0.0})
                    fl["shares"] += sh_v
                    fl["cost_usdc"] += c_v
            if ev_h is not None:
                eh_i = int(ev_h)
                if out["last_buy_ev_hour"] is None or eh_i > out["last_buy_ev_hour"]:
                    out["last_buy_ev_hour"] = eh_i

    out["has_filled_2b_pair"] = any(len(pg["filled_legs"]) >= 2 for pg in pair_groups.values())
    if not out["has_filled_2b_pair"]:
        for p_gid_k, pg in pair_groups.items():
            if len(pg["filled_legs"]) == 1:
                b_f, info_f = next(iter(pg["filled_legs"].items()))
                b_m = pg["partner_by_bucket"].get(b_f)
                if (
                    b_m
                    and b_m != b_f
                    and b_m not in pg["filled_legs"]
                    and b_f not in out["exited_buckets"]
                    and b_m not in out["exited_buckets"]
                ):
                    sh_f = float(info_f["shares"])
                    cost_f = float(info_f["cost_usdc"])
                    out["incomplete_2b_pair"] = {
                        "pair_group_id": str(p_gid_k),
                        "filled_bucket": str(b_f),
                        "missing_bucket": str(b_m),
                        "filled_shares": sh_f,
                        "filled_cost_usdc": round(cost_f, 6),
                        "filled_price": round(cost_f / max(sh_f, 1e-9), 6),
                    }
    return out


def _record(conn: sqlite3.Connection, row: Mapping[str, Any]) -> dict[str, Any]:
    body = dict(row)
    body["lane"] = LANE
    body.setdefault("action", ACTION_BUY)
    body.setdefault("side", "YES")
    body.setdefault("sent", 0)
    body.setdefault("filled_shares", 0.0)
    body["evaluation_id"] = f"{INTENT_PREFIX}_eval_" + content_sha256({
        k: body.get(k)
        for k in (
            "lane", "action", "execution_mode", "station_id", "event_date",
            "evidence_hour", "bucket", "evaluated_at_utc", "refusal", "order_intent_id",
        )
    })[:32]
    cols = ",".join(body)
    conn.execute(
        f"INSERT OR IGNORE INTO {EVALUATION_TABLE}({cols}) VALUES({','.join('?' for _ in body)})",
        tuple(body.values()),
    )
    return body


# ---------------------------------------------------------------------------
# Resting GTD Maker lifecycle sync and Fast-React auto-cancel.


def _sync_resting_evaluations(conn: sqlite3.Connection, *, now_utc: str) -> int:
    """Reconcile resting Maker GTD ``seb_edge_stop`` rows with ``basket_target_order_intents``."""
    if not _table_exists(conn, "basket_target_order_intents"):
        return 0
    has_rec = _table_exists(conn, "basket_target_order_reconciliations")
    rec_join = (
        " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id = e.order_intent_id"
        if has_rec else ""
    )
    rec_sel = "COALESCE(r.filled_size, 0.0), COALESCE(r.state, '')" if has_rec else "0.0, ''"
    rows = conn.execute(
        f"SELECT e.action, e.order_intent_id, e.shares, e.filled_shares, e.refusal, i.state, {rec_sel}"
        f" FROM {EVALUATION_TABLE} e"
        f" JOIN basket_target_order_intents i ON i.order_intent_id = e.order_intent_id"
        f"{rec_join}"
        f" WHERE e.lane=? AND e.sent=1 AND e.order_intent_id IS NOT NULL",
        (LANE,),
    ).fetchall()
    updated = 0
    for act_raw, intent_id, req_shares, prev_filled_raw, cur_refusal, i_state, rec_filled, rec_state in rows:
        act = str(act_raw or ACTION_BUY)
        prev_filled = float(prev_filled_raw or 0.0)
        f_sz = float(rec_filled or 0.0)
        st = str(i_state or "")
        r_st = str(rec_state or "")
        target_filled = f_sz if f_sz > 0.0 else (float(req_shares or 0.0) if st == "filled" else 0.0)
        if target_filled > 0.0:
            is_terminal = st in {"filled", "cancelled", "failed"}
            desired_ref = None if is_terminal else ("resting:PARTIAL_FILL" if act == ACTION_BUY else None)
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


def _open_resting_maker_scopes(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    if not _table_exists(conn, "basket_target_order_reconciliations"):
        return set()
    rows = conn.execute(
        "SELECT DISTINCT d.station_id, d.event_date"
        " FROM basket_target_order_intents i"
        " JOIN auto_trade_decisions d ON d.decision_id = i.decision_id"
        " JOIN basket_target_order_reconciliations r ON r.order_intent_id = i.order_intent_id"
        " WHERE i.state IN ('submitted','reconcile_required')"
        "   AND r.state IN ('pending','unknown')"
        "   AND i.order_action = 'BUY'"
        "   AND json_extract(i.intent_json, '$.lane') = ?"
        "   AND json_extract(i.intent_json, '$.post_only') IN (1, 'true', true)",
        (LANE,),
    ).fetchall()
    return {(str(r[0]), str(r[1])) for r in rows}


def _cancel_invalidated_maker_orders(
    conn: sqlite3.Connection,
    *,
    now_utc: str,
    cfg: Mapping[str, Any],
    read_inputs: Callable[[sqlite3.Connection, str, str, str], tuple[dict[str, Any] | None, str | None]] | None = None,
    cancel_client: Any = None,
    only_scopes: set[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Immediately cancel resting ``MAKER_1B`` GTD orders when dead-bucket or edge decays."""
    if not _table_exists(conn, "basket_target_order_reconciliations"):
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

    reader = _reader_for_cfg(cfg, read_inputs)
    min_keep_edge = float(cfg.get("maker_cancel_min_edge", 0.10))
    cancelled: list[dict[str, Any]] = []
    attributed: dict[str, float] = {}
    client = cancel_client
    for intent_id, st, dt, bkt, req_sz, lpx, ex_oid, f_sz, f_not, tok_id in open_rows:
        if only_scopes is not None and (str(st), str(dt)) not in only_scopes:
            continue
        inputs, err = reader(conn, str(st), str(dt), now_utc)
        cancel_reason = None
        if inputs is None:
            if "mos_canonical_hard_fact_superseded" in str(err or ""):
                cancel_reason = "hard_fact_superseded"
            else:
                continue
        else:
            b_str = str(bkt)
            if b_str in {str(x) for x in (inputs.get("hard_excluded_buckets") or ())}:
                cancel_reason = "dead_bucket"
            else:
                pe_map = inputs.get("p_exec") or inputs.get("p_seb") or {}
                pe_now = float(pe_map.get(b_str, 0.0))
                if pe_now < float(lpx) + min_keep_edge - 1e-9:
                    cancel_reason = f"maker_edge_decayed:{pe_now - float(lpx):.3f}<{min_keep_edge:.3f}"
        if not cancel_reason:
            continue
        try:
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
                "idempotency_key": f"{intent_id}:cancel:{cancel_reason.split(':', 1)[0]}",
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
# Open own positions & Dual-Model Active Stop-Loss pass (Step A).


_ZOMBIE_UNLOCK_P1_MAX = 0.005


def _walked_bid_depth(
    book_row: Mapping[str, Any] | None,
    *,
    best_bid: float,
    sell_price: float,
) -> float:
    """Cumulative real L2 bid depth (shares) available at or above ``sell_price``."""
    if not isinstance(book_row, Mapping):
        return 0.0
    lvls = book_row.get("bid_levels")
    if isinstance(lvls, Sequence) and lvls:
        total = 0.0
        for lv in lvls:
            if not isinstance(lv, Mapping):
                continue
            px = _finite_float(lv.get("price"))
            sh = _finite_float(lv.get("shares"))
            if px is None or sh is None or sh <= 0.0:
                continue
            if px >= float(sell_price) - 1e-9:
                total += float(sh)
        return round(total, 6)
    quote = yes_quote(book_row)
    bs = _finite_float(quote.get("bid_size")) or 0.0
    return float(bs) if float(best_bid) >= float(sell_price) - 1e-9 else 0.0


def _is_bucket_physically_dead_from_canonical(
    canonical_conn: sqlite3.Connection | None,
    target_conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    bucket: str,
) -> bool:
    """Direct canonical-bounds physical dead-bucket check independent of P0/P1 envelope availability
    or civil stop_local_hours, enabling 24h immediate hard stop-loss on nocturnal warm advection.

    Strictly aligned with ``mos_bayes_runtime.read_scope`` / ``build_result``:
      1. ``SOFT_PATH_SOURCE_LANES`` (IEM 1m / MADIS 5m) fall back to ``source_lane='awc'`` bounds;
      2. When ``max_observation_id`` resolves in ``reported_trajectory_observations``, validate
         settling report eligibility / reviewed correction status and extract exact ``RMK`` T-group
         temperature + resolution (``0.1°C`` vs ``1.0°C``);
      3. Shift whole-degree Celsius bounds on non-``1°C`` ladders (US ``2°F`` markets) via
         ``quantization_safe_hard_bound_c`` and honor active dirty-METAR soft-bound floors so
         whole-degree rounding (e.g. ``22°C`` for ``21.7°C = 71.1°F`` inside ``70-71°F``) never
         falsely stop-outs a live winning bucket.
    """
    if canonical_conn is None:
        return False
    try:
        has_tbl = canonical_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='reported_trajectory_canonical_station_day_bounds'"
        ).fetchone()
        if has_tbl is None:
            return False
        bcols = {
            str(r[1])
            for r in canonical_conn.execute(
                "PRAGMA table_info(reported_trajectory_canonical_station_day_bounds)"
            ).fetchall()
        }
        if "observed_max_c" not in bcols:
            return False

        from .metar_precision import (  # noqa: PLC0415
            REMARK_RESOLUTION_C,
            WHOLE_DEGREE_RESOLUTION_C,
            official_temperature_c,
        )
        from .metar_trajectory import (  # noqa: PLC0415
            SOFT_PATH_SOURCE_LANES,
            hard_bound_excluded_buckets,
            quantization_safe_hard_bound_c,
        )
        from .settlement_basis import report_settles  # noqa: PLC0415

        lane_expr = "selected_source_lane" if "selected_source_lane" in bcols else "''"
        obs_id_expr = "max_observation_id" if "max_observation_id" in bcols else "''"
        tz_expr = "settlement_timezone" if "settlement_timezone" in bcols else "''"
        row = canonical_conn.execute(
            f"SELECT observed_max_c, {lane_expr}, {obs_id_expr}, {tz_expr}"
            " FROM reported_trajectory_canonical_station_day_bounds"
            " WHERE station_id=? AND event_date=? LIMIT 1",
            (str(station_id), str(event_date)),
        ).fetchone()
        if row is None:
            return False
        winner_lane = str(row[1] or "").strip().lower()
        tz_name = str(row[3] or "").strip()
        if winner_lane in SOFT_PATH_SOURCE_LANES:
            has_awc_tbl = canonical_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='reported_trajectory_station_day_bounds'"
            ).fetchone()
            if has_awc_tbl is None:
                return False
            abcols = {
                str(r[1])
                for r in canonical_conn.execute(
                    "PRAGMA table_info(reported_trajectory_station_day_bounds)"
                ).fetchall()
            }
            max_col = "reported_max_c" if "reported_max_c" in abcols else (
                "observed_max_c" if "observed_max_c" in abcols else ""
            )
            if not max_col:
                return False
            a_obs_expr = "max_observation_id" if "max_observation_id" in abcols else "''"
            a_tz_expr = "settlement_timezone" if "settlement_timezone" in abcols else "''"
            awc_row = canonical_conn.execute(
                f"SELECT {max_col}, {a_obs_expr}, {a_tz_expr}"
                " FROM reported_trajectory_station_day_bounds"
                " WHERE source_lane='awc' AND station_id=? AND event_date=? LIMIT 1",
                (str(station_id), str(event_date)),
            ).fetchone()
            if awc_row is None:
                return False
            obs_max = _finite_float(awc_row[0])
            obs_id = str(awc_row[1] or "").strip()
            if not tz_name:
                tz_name = str(awc_row[2] or "").strip()
            expected_lane = "awc"
        else:
            obs_max = _finite_float(row[0])
            obs_id = str(row[2] or "").strip()
            expected_lane = winner_lane

        if obs_max is None:
            return False

        mkt = _registry_rows(
            target_conn, canonical_conn, station_id=station_id, event_date=event_date, outcome=bucket
        ).get(bucket) or {}
        reg_raw = mkt.get("registry_json")
        if not reg_raw:
            return False
        reg = json.loads(str(reg_raw)) if isinstance(reg_raw, str) else reg_raw
        if not isinstance(reg, Mapping):
            return False
        if not tz_name:
            tz_name = str(reg.get("settlement_timezone") or "").strip()
        hi = _finite_float(reg.get("upper_c"))
        if hi is None:
            hi_raw = _finite_float(reg.get("upper"))
            if hi_raw is None:
                # Open-top tail ("or higher") can never be physically ruled out.
                return False
            # Production reported_trajectory_market_registry_v1 stores integer closed label
            # ``upper`` + ``settlement_unit`` ("C" or "F"), NOT continuous Celsius ``upper_c``.
            # Match p0_producer.bucket_intervals_from_registry_rows: add the +0.5 rounding edge
            # before converting F -> C, and fail closed if settlement_unit is missing/unknown.
            unit = str(reg.get("settlement_unit") or reg.get("unit") or "").strip().upper()
            if unit == "C":
                hi = float(hi_raw) + 0.5
            elif unit == "F":
                hi = (float(hi_raw) + 0.5 - 32.0) * 5.0 / 9.0
            else:
                return False
        if hi is None:
            return False

        reported_c = float(obs_max)
        resolution_c = (
            REMARK_RESOLUTION_C
            if abs(reported_c - round(reported_c)) > 1e-6
            else WHOLE_DEGREE_RESOLUTION_C
        )
        has_obs_tbl = (
            canonical_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='reported_trajectory_observations'"
            ).fetchone()
            is not None
        )
        if obs_id and has_obs_tbl:
            ocols = {
                str(r[1])
                for r in canonical_conn.execute(
                    "PRAGMA table_info(reported_trajectory_observations)"
                ).fetchall()
            }
            rt_expr = "report_type" if "report_type" in ocols else "''"
            raw_expr = "raw_text" if "raw_text" in ocols else "''"
            corr_expr = "correction_suspected" if "correction_suspected" in ocols else "0"
            sl_expr = "source_lane" if "source_lane" in ocols else "''"
            obs_row = canonical_conn.execute(
                f"SELECT station_id, {sl_expr}, {rt_expr}, reported_temperature_c, {raw_expr}, {corr_expr}"
                " FROM reported_trajectory_observations WHERE observation_id=? LIMIT 1",
                (obs_id,),
            ).fetchone()
            if obs_row is None:
                return False
            if str(obs_row[0] or "").strip().upper() != str(station_id).strip().upper():
                return False
            obs_lane = str(obs_row[1] or "").strip().lower()
            if expected_lane and obs_lane and obs_lane != expected_lane:
                return False
            rep_temp = _finite_float(obs_row[3])
            if rep_temp is None or abs(float(rep_temp) - float(obs_max)) > 0.6:
                return False
            rep_type = str(obs_row[2] or "").strip()
            if "report_type" in ocols and (
                not rep_type or not report_settles(str(station_id), str(event_date), rep_type)
            ):
                return False
            if int(obs_row[5] or 0) == 1:
                has_reviews = canonical_conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table'"
                    " AND name='reported_trajectory_station_halt_reviews'"
                ).fetchone()
                if has_reviews is None:
                    return False
                rev_rows = canonical_conn.execute(
                    "SELECT review_id, decision, reviewed_at"
                    " FROM reported_trajectory_station_halt_reviews"
                    " WHERE source_lane='awc' AND station_id=? AND event_date=?"
                    " AND triggering_observation_id=?"
                    " ORDER BY reviewed_at ASC, review_id ASC",
                    (str(station_id), str(event_date), obs_id),
                ).fetchall()
                if not rev_rows or str(rev_rows[-1][1] or "").strip().upper() not in {
                    "CLEAR_REFERENCE_ONLY",
                    "CLEAR_WITH_REPLACEMENT",
                }:
                    return False
            reported_c = float(rep_temp)
            raw_text = obs_row[4]
            if isinstance(raw_text, str) and raw_text.strip():
                _, resolution_c = official_temperature_c(
                    raw_text, whole_degree_c=round(reported_c)
                )
            else:
                resolution_c = (
                    REMARK_RESOLUTION_C
                    if abs(reported_c - round(reported_c)) > 1e-6
                    else WHOLE_DEGREE_RESOLUTION_C
                )

        upper_map = {str(bucket): float(hi)}
        safe_bound_c = float(
            quantization_safe_hard_bound_c(
                float(reported_c),
                upper_map,
                resolution_c=float(resolution_c),
            )
        )
        if has_obs_tbl and tz_name:
            from .awc_station_day_bounds import evaluate_awc_station_day_guard  # noqa: PLC0415

            guard = evaluate_awc_station_day_guard(
                canonical_conn,
                station_id=str(station_id),
                event_date=str(event_date),
                settlement_timezone=tz_name,
            )
            if guard and guard.get("soft_bound_active"):
                alt_raw = _finite_float(guard.get("soft_floor_alt_c"))
                eps_raw = float(guard.get("soft_floor_eps") or 0.0)
                if alt_raw is not None and 0.0 < eps_raw < 1.0:
                    alt_res = (
                        REMARK_RESOLUTION_C
                        if abs(alt_raw - round(alt_raw)) > 1e-6
                        else WHOLE_DEGREE_RESOLUTION_C
                    )
                    alt_safe = float(
                        quantization_safe_hard_bound_c(
                            float(alt_raw), upper_map, resolution_c=alt_res
                        )
                    )
                    if alt_safe < safe_bound_c:
                        safe_bound_c = alt_safe

        return str(bucket) in set(
            hard_bound_excluded_buckets([str(bucket)], upper_map, float(safe_bound_c))
        )
    except Exception:  # noqa: BLE001
        return False


def _open_own_positions(
    conn: sqlite3.Connection,
    *,
    now_utc: str,
    lookback_days: int,
    include_obs_b_orphans: bool = False,
    include_unsellable_short_fills: bool = False,
) -> list[dict[str, Any]]:
    """Return all settled/filled single-leg YES positions opened by ``seb_edge_stop``
    (and optionally unhedged single-leg ``OBS_B`` orphan fills for stop-loss custody)."""
    oldest_day = (_utc(now_utc).date() - timedelta(days=max(1, int(lookback_days) + 1))).isoformat()
    has_intents = _table_exists(conn, "basket_target_order_intents")
    has_rec = _table_exists(conn, "basket_target_order_reconciliations")
    if not has_intents:
        return []

    rec_join = (
        " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id = e.order_intent_id"
        if has_rec else ""
    )
    rec_sz = "COALESCE(r.filled_size, 0.0)" if has_rec else "0.0"
    rec_not = "COALESCE(r.filled_notional_usdc, 0.0)" if has_rec else "0.0"
    rows = conn.execute(
        f"SELECT e.station_id, e.event_date, e.settlement_timezone, e.bucket,"
        f" e.evidence_hour, e.price, e.filled_shares, e.order_intent_id, e.pair_group_id,"
        f" i.token_id, i.limit_price, i.state, {rec_sz}, {rec_not}"
        f" FROM {EVALUATION_TABLE} e"
        f" JOIN basket_target_order_intents i ON i.order_intent_id = e.order_intent_id"
        f"{rec_join}"
        f" WHERE e.lane=? AND e.action=? AND e.sent=1 AND e.event_date>=?"
        f" ORDER BY e.evaluated_at_utc ASC",
        (LANE, ACTION_BUY, oldest_day),
    ).fetchall()

    filled_buckets_by_pair: dict[str, set[str]] = {}
    for _st, _day, _tz, bkt, _ev_h, _e_px, e_filled, _intent_id, pair_gid, _tok, _lim_px, i_state, r_sz, _r_not in rows:
        if not pair_gid or str(i_state) in {"prepared", "submitting", "submitted", "reconcile_required"}:
            continue
        filled_chk = float(r_sz or 0.0) if float(r_sz or 0.0) > 0.0 else float(e_filled or 0.0)
        if filled_chk > 1e-9 and bkt:
            filled_buckets_by_pair.setdefault(str(pair_gid), set()).add(str(bkt))

    by_leg: dict[tuple[str, str, str], dict[str, Any]] = {}
    for st, day, tz, bkt, ev_h, e_px, e_filled, intent_id, pair_gid, token_id, lim_px, i_state, r_sz, r_not in rows:
        # Complete 2-leg 2B pairs hold to settlement (or 0.999 recycle) as an integrated cover;
        # stranded 1-leg half-fills remain covered by active stop-loss and dead-bucket monitoring.
        if pair_gid and len(filled_buckets_by_pair.get(str(pair_gid), ())) >= 2:
            continue
        if str(i_state) in {"prepared", "submitting", "submitted", "reconcile_required"}:
            continue
        filled = float(r_sz or 0.0)
        if filled <= 0.0:
            filled = float(e_filled or 0.0)
        if filled <= 1e-9:
            continue
        notional = float(r_not or 0.0)
        if notional <= 0.0:
            px_ref = _finite_float(e_px) or _finite_float(lim_px) or 0.0
            notional = filled * px_ref
        key = (str(st), str(day), str(bkt))
        slot = by_leg.setdefault(key, {
            "station_id": str(st),
            "event_date": str(day),
            "settlement_timezone": str(tz or ""),
            "bucket": str(bkt),
            "token_id": str(token_id or ""),
            "bought_shares": 0.0,
            "bought_notional": 0.0,
            "entry_evidence_hour": None,
            "buy_intent_ids": [],
            "source_lane": LANE,
        })
        slot["bought_shares"] += filled
        slot["bought_notional"] += notional
        if token_id:
            slot["token_id"] = str(token_id)
        if ev_h is not None:
            eh_i = int(ev_h)
            if slot["entry_evidence_hour"] is None or eh_i > slot["entry_evidence_hour"]:
                slot["entry_evidence_hour"] = eh_i
        slot["buy_intent_ids"].append(str(intent_id))

    if include_obs_b_orphans and _table_exists(conn, "obs_vs_fc_shift_lane_evaluation"):
        obs_rows = conn.execute(
            f"SELECT e.station_id, e.event_date, e.settlement_timezone, e.bucket,"
            f" e.evidence_hour, e.price, e.filled_shares, e.order_intent_id, e.pair_group_id,"
            f" i.token_id, i.limit_price, i.state, {rec_sz}, {rec_not}"
            f" FROM obs_vs_fc_shift_lane_evaluation e"
            f" JOIN basket_target_order_intents i ON i.order_intent_id = e.order_intent_id"
            f"{rec_join}"
            f" WHERE e.lane=? AND e.sub_lane='B_afternoon_2b' AND e.shadow_control=0"
            f"   AND e.sent=1 AND e.pair_group_id IS NOT NULL AND e.pair_group_id<>''"
            f"   AND e.event_date>=?"
            f" ORDER BY e.evaluated_at_utc ASC",
            (LANE_OBS_VS_FC_SHIFT, oldest_day),
        ).fetchall()
        obs_filled_by_pair: dict[str, set[str]] = {}
        obs_inflight_pairs: set[str] = set()
        for _st, _day, _tz, bkt, _ev_h, _e_px, e_filled, _iid, pgid, _tok, _lpx, ist, rsz, _rnot in obs_rows:
            if not pgid:
                continue
            if str(ist) in {"prepared", "submitting", "submitted", "reconcile_required"}:
                obs_inflight_pairs.add(str(pgid))
                continue
            fchk = float(rsz or 0.0) if float(rsz or 0.0) > 0.0 else float(e_filled or 0.0)
            if fchk > 1e-9 and bkt:
                obs_filled_by_pair.setdefault(str(pgid), set()).add(str(bkt))
        for st, day, tz, bkt, ev_h, e_px, e_filled, intent_id, pgid, token_id, lim_px, i_state, r_sz, r_not in obs_rows:
            # Only take custody of unhedged single-leg OBS_B orphans (exactly 1 filled leg and no in-flight partner)
            if not pgid or str(pgid) in obs_inflight_pairs or len(obs_filled_by_pair.get(str(pgid), ())) != 1:
                continue
            if str(i_state) in {"prepared", "submitting", "submitted", "reconcile_required"}:
                continue
            filled = float(r_sz or 0.0) if float(r_sz or 0.0) > 0.0 else float(e_filled or 0.0)
            if filled <= 1e-9:
                continue
            notional = float(r_not or 0.0)
            if notional <= 0.0:
                px_ref = _finite_float(e_px) or _finite_float(lim_px) or 0.0
                notional = filled * px_ref
            key = (str(st), str(day), str(bkt))
            slot = by_leg.setdefault(key, {
                "station_id": str(st),
                "event_date": str(day),
                "settlement_timezone": str(tz or ""),
                "bucket": str(bkt),
                "token_id": str(token_id or ""),
                "bought_shares": 0.0,
                "bought_notional": 0.0,
                "entry_evidence_hour": None,
                "buy_intent_ids": [],
                "source_lane": "obs_vs_fc_shift_orphan_b",
            })
            slot["bought_shares"] += filled
            slot["bought_notional"] += notional
            if token_id:
                slot["token_id"] = str(token_id)
            if ev_h is not None:
                eh_i = int(ev_h)
                if slot["entry_evidence_hour"] is None or eh_i > slot["entry_evidence_hour"]:
                    slot["entry_evidence_hour"] = eh_i
            slot["buy_intent_ids"].append(str(intent_id))

    positions: list[dict[str, Any]] = []
    for slot in by_leg.values():
        if has_rec:
            sold, open_sell = lane_sold_and_open(
                conn,
                lane=LANE,
                station_id=slot["station_id"],
                event_date=slot["event_date"],
                bucket=slot["bucket"],
            )
        else:
            row_s = conn.execute(
                f"SELECT COALESCE(SUM(filled_shares), 0.0) FROM {EVALUATION_TABLE}"
                f" WHERE lane=? AND action IN (?,?) AND station_id=? AND event_date=? AND bucket=?",
                (LANE, ACTION_SELL_STOP, ACTION_SELL_TP, slot["station_id"], slot["event_date"], slot["bucket"]),
            ).fetchone()
            sold, open_sell = float(row_s[0] or 0.0), False
        rem = _floor_cents(max(0.0, slot["bought_shares"] - sold))
        # When include_unsellable_short_fills=True (used by entry dedup/overlap), preserve
        # unsold short-filled buys (e.g. 4.99 shares) so they never go invisible; for stop-loss
        # & daemon wakeups, require >= DEFAULT_MIN_ORDER_SHARES since <5 shares cannot be sold.
        min_active = (
            0.01 - 1e-9
            if (include_unsellable_short_fills and sold <= 1e-9)
            else (DEFAULT_MIN_ORDER_SHARES - 1e-6)
        )
        if rem < min_active:
            continue
        entry_px = round(slot["bought_notional"] / max(slot["bought_shares"], 1e-9), 6)
        positions.append({
            **slot,
            "sold_shares": round(sold, 6),
            "open_sell": bool(open_sell),
            "remaining_shares": rem,
            "entry_price": entry_px,
        })
    return positions


def _run_stop_loss_pass(
    target_conn: sqlite3.Connection,
    canonical_conn: sqlite3.Connection | None,
    *,
    now_utc: str,
    cfg: Mapping[str, Any],
    manifest_root: Callable[[], Mapping[str, Any] | None],
    transport: Transport,
    live_submit_authorized: bool,
    read_inputs: Callable[[sqlite3.Connection, str, str, str], tuple[dict[str, Any] | None, str | None]],
    position_reader: PositionReader,
    cancel_client: Any | None = None,
    only_scopes: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    enable_stop = bool(cfg.get("enable_stop_loss", True))
    enable_tp = bool(cfg.get("enable_overpriced_tp", True)) and str(cfg.get("rule")) != LEGACY_RULE_V1
    if not enable_stop and not enable_tp:
        return {
            "checked": 0, "triggered": 0, "tp_triggered": 0,
            "submitted": 0, "filled": 0, "tp_filled": 0,
            "receipts": [], "skipped": {},
        }

    now = _utc(now_utc)
    stop_hours = {int(h) for h in (cfg.get("stop_local_hours") or (10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21))}
    require_newer_ev_hour = bool(cfg.get("stop_require_newer_evidence_hour", True))
    require_consistent_sat = bool(cfg.get("require_consistent_sat_mode", True))
    stop_min_bid = float(cfg.get("stop_min_bid", 0.02))
    stop_walk_ticks = max(0, int(cfg.get("stop_walk_ticks", 1)))
    stop_min_bid_depth = float(cfg.get("stop_min_bid_depth_shares", 1.0))
    max_stop_attempts = int(cfg.get("max_stop_attempts_per_leg", 4))
    fresh_sec = float(cfg.get("send_book_fresh_seconds", 60.0))
    live = cfg.get("live_ws_book", True) is True
    stop_policy_raw = str(cfg.get("stop_policy") or STOP_POLICY_P1_BID_NET).strip().lower()
    if is_pure_p1_mode(cfg=cfg) and stop_policy_raw == STOP_POLICY_DUAL_MODEL_MID:
        stop_policy_eff = STOP_POLICY_P1_MID
    else:
        stop_policy_eff = stop_policy_raw
    use_dual_stop = stop_policy_eff != "stop_loss_mid"
    tp_overpriced_margin = float(cfg.get("tp_overpriced_margin", 0.05))
    tp_dual_confirm_margin = float(cfg.get("tp_dual_model_confirm_margin", 0.03))
    tp_min_net_gain = float(cfg.get("tp_min_net_gain", 0.04))
    tp_max_bid = float(cfg.get("tp_max_bid", 0.96))

    positions = _open_own_positions(
        target_conn,
        now_utc=now_utc,
        lookback_days=int(cfg.get("lookback_days", 1)),
        include_obs_b_orphans=True,
    )
    if only_scopes is not None:
        positions = [p for p in positions if (p["station_id"], p["event_date"]) in only_scopes]
    skipped: dict[str, int] = {}
    receipts: list[dict[str, Any]] = []
    checked = triggered = tp_triggered = submitted = filled = tp_filled = 0

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    for pos in positions:
        checked += 1
        station_id = pos["station_id"]
        event_date = pos["event_date"]
        tz_name = pos["settlement_timezone"]
        bucket = pos["bucket"]
        token_id = pos["token_id"]
        entry_px = float(pos["entry_price"])
        entry_ev_h = pos["entry_evidence_hour"]
        remaining = float(pos["remaining_shares"])

        if pos["open_sell"]:
            skip("stop_open_sell_exists")
            continue
        if remaining < DEFAULT_MIN_ORDER_SHARES - 1e-6:
            skip("stop_below_min_venue_shares")
            continue
        if not tz_name or not token_id:
            skip("stop_position_metadata_missing")
            continue

        try:
            day_state = settlement_day_state(event_date, as_of_utc=now_utc, settlement_timezone=tz_name)
        except Exception:  # noqa: BLE001
            skip("stop_timezone_invalid")
            continue
        if day_state.get("state") == "closed":
            skip("stop_day_closed")
            continue
        try:
            local_dt = now.astimezone(ZoneInfo(tz_name))
        except Exception:  # noqa: BLE001
            skip("stop_timezone_invalid")
            continue
        if local_dt.date().isoformat() != event_date:
            skip("stop_not_event_day")
            continue
        local_hour = int(local_dt.hour)

        # Physical dead-bucket pre-check from canonical station-day bounds so confirmed
        # dead buckets bypass civil stop_local_hours (23:00-06:59 nocturnal warm advection),
        # P0 root-switch read_inputs outages, and model clock lag gates.
        canonical_dead = _is_bucket_physically_dead_from_canonical(
            canonical_conn,
            target_conn,
            station_id=station_id,
            event_date=event_date,
            bucket=bucket,
        )
        if local_hour not in stop_hours and not canonical_dead:
            skip("stop_outside_hours")
            continue

        history = _history(target_conn, station_id, event_date)
        max_total_stop_sends = max(max_stop_attempts * 3, 12)
        if (
            history["stop_sends_by_bucket"].get(bucket, 0) >= max_stop_attempts
            or history["stop_total_sends_by_bucket"].get(bucket, 0) >= max_total_stop_sends
        ):
            skip("stop_attempt_cap_reached")
            continue

        inputs, err = read_inputs(target_conn, station_id, event_date, now_utc)
        if inputs is None:
            if not canonical_dead:
                skip(f"stop_{err or 'inputs_unavailable'}")
                continue
            inputs = {
                "evidence_hour": local_hour,
                "hard_excluded_buckets": [bucket],
                "p_seb": {bucket: 0.0},
                "p1": {bucket: 0.0},
                "p_exec": {bucket: 0.0},
                "evidence_mode": "CANONICAL_DEAD_FALLBACK",
            }

        ev_hour = int(inputs["evidence_hour"])
        is_dead = canonical_dead or (bucket in {str(x) for x in (inputs.get("hard_excluded_buckets") or ())})
        if not is_dead:
            stop_clock_cfg = {
                **cfg,
                "max_evidence_lag_hours": int(cfg.get("stop_max_evidence_lag_hours", 1)),
            }
            ev_err = _evidence_clock_refusal(
                local_hour=local_hour,
                ev_hour=ev_hour,
                model_age_seconds=inputs.get("model_age_seconds"),
                cfg=stop_clock_cfg,
            )
            if ev_err:
                skip(f"stop_{ev_err}")
                continue
            # P1-1: Enforce canonical observation freshness + transit guard before p1_mid soft stop-loss
            # (confirmed physical dead buckets remain 100% exempt so hard stops execute immediately).
            obs_fresh_err = canonical_observation_freshness_refusal(
                canonical_conn,
                station_id=station_id,
                event_date=event_date,
                now_utc=now_utc,
                envelope_observation_id=inputs.get("canonical_observation_event_id"),
                envelope_decision_at_utc=inputs.get("model_decision_at_utc"),
                max_observation_age_seconds=_finite_float(cfg.get("max_observation_age_seconds")),
            )
            if obs_fresh_err is not None:
                skip(f"stop_{obs_fresh_err}")
                continue
            transit_err = observation_transit_or_stale_floor_refusal(
                canonical_conn,
                station_id=station_id,
                now_utc=now_utc,
            )
            if transit_err is not None:
                skip(f"stop_{transit_err}")
                continue
        if (not is_dead) and require_consistent_sat and bool(inputs.get("satellite_degraded_today")):
            skip("stop_sat_mode_degraded_dropout")
            continue

        same_ev_hour = bool((not is_dead) and require_newer_ev_hour and entry_ev_h is not None and ev_hour <= int(entry_ev_h))
        if same_ev_hour and not enable_tp:
            skip("stop_same_evidence_hour")
            continue

        p_seb_bucket = float((inputs.get("p_seb") or {}).get(bucket, 0.0))
        p1_map = inputs.get("p1")
        p1_bucket = float(p1_map.get(bucket, 0.0)) if isinstance(p1_map, Mapping) and use_dual_stop else None
        p_exec_bucket = float((inputs.get("p_exec") or {}).get(bucket, p_seb_bucket))

        book, book_err = _book(
            target_conn, manifest_root(),
            station_id=station_id, event_date=event_date,
            now_utc=now_utc, fresh_seconds=fresh_sec, live=live,
        )
        if book is None:
            skip(f"stop_{book_err or 'book_unavailable'}")
            continue
        by_bucket = {
            str(b["bucket"]): b
            for b in (book.get("buckets") or ())
            if isinstance(b, Mapping) and b.get("bucket") is not None
        }
        book_row = by_bucket.get(bucket)
        quote = yes_quote(book_row)
        best_bid = _finite_float(quote.get("bid"))
        best_ask = _finite_float(quote.get("ask"))
        bid_size = _finite_float(quote.get("bid_size"))
        tick_est = _finite_float((book_row or {}).get("price_tick_size")) or 0.01

        stop_dec = (
            evaluate_stop_loss_mid(
                entry_px=entry_px,
                p_seb_bucket=p_seb_bucket,
                p1_bucket=p1_bucket,
                is_dead_bucket=is_dead,
                best_bid=best_bid,
                best_ask=best_ask,
                stop_min_bid=stop_min_bid,
                max_stop_spread=float(cfg.get("max_stop_spread", 0.05)),
                stop_policy=stop_policy_eff,
                stop_walk_ticks=stop_walk_ticks,
                tick_size=tick_est,
            )
            if (enable_stop and not same_ev_hour)
            else {"trigger": False, "mid": None, "exec_sell_px": None, "edge_vs_mid": None, "edge_vs_exec_sell": None, "reason": "stop_same_evidence_hour" if same_ev_hour else "stop_disabled"}
        )
        tp_dec = (
            evaluate_overpriced_take_profit(
                entry_px=entry_px,
                p_exec_bucket=p_exec_bucket,
                p_seb_bucket=p_seb_bucket,
                p1_bucket=p1_bucket,
                is_dead_bucket=is_dead,
                best_bid=best_bid,
                best_ask=best_ask,
                tick_size=tick_est,
                walk_ticks=stop_walk_ticks,
                stop_min_bid=stop_min_bid,
                overpriced_margin=tp_overpriced_margin,
                dual_confirm_margin=tp_dual_confirm_margin,
                min_net_gain=tp_min_net_gain,
                max_bid=tp_max_bid,
            )
            if (enable_tp and not stop_dec["trigger"])
            else {"trigger": False, "mid": stop_dec.get("mid"), "overprice_vs_exec": None, "reason": "tp_disabled"}
        )

        if stop_dec["trigger"]:
            exit_action = ACTION_SELL_STOP
            exit_mode = "SELL_STOP_FAK"
            exit_order_type = "FAK"
            exit_mid = stop_dec["mid"]
            exit_edge = stop_dec["edge_vs_mid"]
            exit_reason = stop_dec["reason"]
            intent_tag = "stop"
            triggered += 1
        elif tp_dec["trigger"]:
            exit_action = ACTION_SELL_TP
            exit_mode = "SELL_TP_FOK"
            exit_order_type = "FOK"
            exit_mid = tp_dec["mid"]
            exit_edge = round(-float(tp_dec["overprice_vs_exec"] or 0.0), 6)
            exit_reason = tp_dec["reason"]
            intent_tag = "tp"
            triggered += 1
            tp_triggered += 1
        else:
            if same_ev_hour:
                skip("stop_same_evidence_hour")
            else:
                skip(f"stop_hold:{stop_dec['reason']}")
            continue

        # Cooldown after a failed (0-fill) stop send so fast daemon cycles do not
        # burn all max_stop_attempts_per_leg against the same thin bid in <60s.
        last_stop_fail_at = history["stop_failed_at_by_bucket"].get(bucket)
        if last_stop_fail_at:
            try:
                fail_elapsed = (now - _utc(last_stop_fail_at)).total_seconds()
            except ValueError:
                fail_elapsed = float("inf")
            last_fail_snap = history["stop_failed_snapshot_by_bucket"].get(bucket) or ""
            cur_snap = str(book.get("snapshot_id") or "")
            unsent_cd = float(cfg.get("unsent_retry_seconds", 180.0))
            if cur_snap and cur_snap == last_fail_snap and fail_elapsed < unsent_cd:
                skip("stop_same_snapshot_cooldown")
                continue
            stop_retry_cd = max(30.0, float(cfg.get("fok_retry_seconds", 5.0)))
            if fail_elapsed < stop_retry_cd:
                skip("stop_retry_cooldown")
                continue

        hours_left = hours_to_settlement(event_date, as_of_utc=now_utc, settlement_timezone=tz_name)
        base_eval: dict[str, Any] = {
            "action": exit_action,
            "execution_mode": exit_mode,
            "seb_regime": inputs.get("seb_regime"),
            "station_id": station_id,
            "event_date": event_date,
            "bucket": bucket,
            "side": "YES",
            "evaluated_at_utc": now_utc,
            "local_time": local_dt.isoformat(timespec="seconds"),
            "local_hour": local_hour,
            "evidence_hour": ev_hour,
            "entry_evidence_hour": entry_ev_h,
            "rule_version": RULE_VERSION,
            "posterior_version": inputs.get("posterior_version"),
            "settlement_timezone": tz_name,
            "hours_to_settlement": round(float(hours_left), 3),
            "evidence_mode": inputs.get("evidence_mode"),
            "satellite_source_mode": inputs.get("satellite_source_mode"),
            "p0_root_checkpoint_id": inputs.get("p0_root_checkpoint_id"),
            "model_envelope_id": inputs.get("model_envelope_id"),
            "model_decision_at_utc": inputs.get("model_decision_at_utc"),
            "mu_fut_c": inputs.get("mu_fut_c"),
            "sigma_fut_c": inputs.get("sigma_fut_c"),
            "nu": inputs.get("nu"),
            "p1_prob": round(p1_bucket, 6) if p1_bucket is not None else None,
            "p_seb": round(p_seb_bucket, 6),
            "p_exec": round(p_exec_bucket, 6),
            "entry_price": entry_px,
            "yes_bid": best_bid,
            "yes_ask": best_ask,
            "yes_mid": exit_mid,
            "spread": round(best_ask - best_bid, 6) if (best_ask is not None and best_bid is not None) else None,
            "edge": exit_edge,
            "bid_depth_shares": bid_size,
            "snapshot_id": book.get("snapshot_id"),
            "book_source": book.get("book_source"),
            "book_observed_at": book.get("observed_at"),
            "book_age_seconds": book.get("age_seconds"),
            "features_json": json.dumps(
                {
                    "exit_reason": exit_reason,
                    "stop_policy": stop_policy_eff,
                    "exec_sell_px": stop_dec.get("exec_sell_px"),
                    "edge_vs_exec_sell": stop_dec.get("edge_vs_exec_sell"),
                    "remaining_lane_shares": remaining,
                    "buy_intent_ids": pos["buy_intent_ids"],
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
        }

        def refuse_stop(reason: str) -> None:
            key = (exit_action, ev_hour, bucket, reason.split(":", 1)[0])
            if key not in history["refusals_by_key"]:
                _record(target_conn, {**base_eval, "refusal": reason})
                history["refusals_by_key"].add(key)

        if bid_size is None or bid_size < stop_min_bid_depth - 1e-9:
            refuse_stop(f"stop_thin_bid_depth:{0.0 if bid_size is None else bid_size:.2f}<{stop_min_bid_depth:.2f}")
            continue

        market = _registry_rows(
            target_conn, canonical_conn, station_id=station_id, event_date=event_date, outcome=bucket
        ).get(bucket) or {}
        if market.get("accepting_orders") is not None and int(market["accepting_orders"] or 0) != 1:
            refuse_stop("stop_market_closed")
            continue

        if exit_action in (ACTION_SELL_STOP, ACTION_SELL_TP):
            from .certain_win_recycle import retire_token_offers_for_stop  # noqa: PLC0415

            rec_cancel = retire_token_offers_for_stop(
                target_conn, token_id=token_id, now_utc=now_utc, client=cancel_client,
            )
            if rec_cancel.get("pending"):
                first_pend = rec_cancel["pending"][0]
                refuse_stop(f"stop_recycle_cancel_pending:{first_pend.get('reason') or 'unknown'}")
                continue

        try:
            pos_resp = position_reader(token_id)
        except Exception as exc:  # noqa: BLE001
            refuse_stop(f"stop_position_read_error:{type(exc).__name__}")
            continue
        if not isinstance(pos_resp, Mapping) or pos_resp.get("ok") is not True:
            refuse_stop("stop_position_read_failed")
            continue
        venue_shares_raw = _finite_float(pos_resp.get("shares"))
        if venue_shares_raw is None or venue_shares_raw <= 1e-9:
            refuse_stop("stop_no_venue_shares")
            continue
        venue_shares = _floor_cents(venue_shares_raw)
        capped_shares = _floor_cents(min(remaining, venue_shares))

        tick = _finite_float(market.get("tick_size") or (book_row or {}).get("price_tick_size")) or 0.01
        min_shares = _finite_float(market.get("min_size") or (book_row or {}).get("min_order_size")) or DEFAULT_MIN_ORDER_SHARES
        stop_step = max(tick, 0.01) if tick < 0.01 else tick
        sell_price = max(stop_min_bid, round(float(best_bid) - stop_walk_ticks * stop_step, 6))
        if sell_price >= 1.0 or sell_price <= 0.0:
            refuse_stop("stop_price_invalid")
            continue
        if exit_action == ACTION_SELL_TP and sell_price < entry_px + tp_min_net_gain - 1e-9:
            refuse_stop("tp_gain_below_min_after_tick")
            continue

        # Anti-<5-share dust guard on real multi-level L2 bid depth:
        # if FAK against bid_levels >= sell_price would leave an unsellable (0, min_shares) tail,
        # trim to (capped_shares - min_shares) when >= min_shares so the remainder stays sellable,
        # otherwise defer until bid depth clears the whole leg cleanly.
        target_sell_shares = capped_shares
        if exit_action == ACTION_SELL_STOP and exit_order_type == "FAK" and best_bid is not None:
            l2_bid_sh = _walked_bid_depth(book_row, best_bid=float(best_bid), sell_price=sell_price)
            rem_after_fak = max(0.0, capped_shares - l2_bid_sh)
            if 1e-6 < rem_after_fak < float(min_shares) - 1e-6:
                trimmed = _floor_cents(capped_shares - float(min_shares))
                if trimmed + 1e-9 >= float(min_shares):
                    target_sell_shares = trimmed
                else:
                    refuse_stop(f"stop_would_leave_unsellable_dust:{rem_after_fak:.2f}<{float(min_shares):.0f}")
                    continue

        send_shares = _sendable_sell_shares(sell_price, target_sell_shares)
        if send_shares is None or send_shares + 1e-9 < float(min_shares):
            refuse_stop(f"stop_below_min_size:{0.0 if send_shares is None else send_shares:.2f}<{float(min_shares):.2f}")
            continue

        proceeds_est = round(sell_price * float(send_shares), 6)
        stop_plan = {
            "schema": SCHEMA,
            "rule": RULE_VERSION,
            "rule_name": str(cfg.get("rule") or RULE),
            "lane": LANE,
            "action": exit_action,
            "exit_reason": exit_reason,
            "station_id": station_id,
            "event_date": event_date,
            "settlement_timezone": tz_name,
            "bucket": bucket,
            "side": "YES",
            "token_id": token_id,
            "order_type": exit_order_type,
            "post_only": False,
            "limit_price": sell_price,
            "fok_price_floor": sell_price,
            "shares": float(send_shares),
            "proceeds_usdc_est": proceeds_est,
            "entry_price": entry_px,
            "entry_evidence_hour": entry_ev_h,
            "evidence_hour": ev_hour,
            "p1_prob": round(p1_bucket, 6) if p1_bucket is not None else None,
            "p_seb": round(p_seb_bucket, 6),
            "p_exec": round(p_exec_bucket, 6),
            "yes_bid": best_bid,
            "yes_ask": best_ask,
            "yes_mid": exit_mid,
            "venue_shares": venue_shares,
            "lane_remaining_shares": remaining,
            "snapshot_id": book.get("snapshot_id"),
            "model_envelope_id": inputs.get("model_envelope_id"),
        }
        intent_id = f"{INTENT_PREFIX}_{intent_tag}_{content_sha256({'plan': stop_plan, 'at': now_utc})[:32]}"
        _record(target_conn, {
            **base_eval,
            "price": sell_price,
            "shares": float(send_shares),
            "cost_usdc": proceeds_est,
            "refusal": None,
            "order_intent_id": intent_id,
        })

        entry = send_exit_sell(
            target_conn,
            lane=LANE,
            intent_id=intent_id,
            station_id=station_id,
            event_date=event_date,
            settlement_timezone=tz_name,
            bucket=bucket,
            token_id=token_id,
            price=sell_price,
            shares=float(send_shares),
            order_type=exit_order_type,
            post_only=False,
            fok_price_floor=sell_price,
            tick_size=tick,
            outcome_side="YES",
            intent_body={
                "schema": SCHEMA,
                "rule": RULE_VERSION,
                "strategy_id": STRATEGY_ID,
                "plan": stop_plan,
            },
            transport=transport,
            live_submit_authorized=live_submit_authorized,
        )
        sent = bool(entry.get("exchange_post_started"))
        matched = float(entry.get("matched_size") or 0.0)
        submitted += int(sent)
        filled += int(matched > 0.0)
        if exit_action == ACTION_SELL_TP and matched > 0.0:
            tp_filled += 1
        if matched > 0.0:
            outcome = None
        elif not sent:
            outcome = f"{intent_tag}_send:{entry.get('reason') or entry.get('state')}"
        else:
            outcome = f"{intent_tag}_send:{entry.get('event_type') or 'killed'}:{entry.get('reason') or ''}".rstrip(":")
        send_meta = {
            "state": entry.get("state"),
            "event_type": entry.get("event_type"),
            "reason": entry.get("reason"),
            "matched_size": matched,
            "matched_notional_usdc": float(entry.get("matched_notional_usdc") or 0.0),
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
                json.dumps(send_meta, ensure_ascii=False, sort_keys=True),
                intent_id,
            ),
        )
        receipts.append({
            "action": exit_action,
            "exit_reason": exit_reason,
            "station_id": station_id,
            "event_date": event_date,
            "bucket": bucket,
            "entry_price": entry_px,
            "sell_price": sell_price,
            "p1_prob": round(p1_bucket, 6) if p1_bucket is not None else None,
            "p_seb": round(p_seb_bucket, 6),
            "p_exec": round(p_exec_bucket, 6),
            "yes_mid": exit_mid,
            "shares": float(send_shares),
            "order_intent_id": intent_id,
            **send_meta,
        })

    return {
        "checked": checked,
        "triggered": triggered,
        "tp_triggered": tp_triggered,
        "submitted": submitted,
        "filled": filled,
        "tp_filled": tp_filled,
        "skipped": skipped,
        "receipts": receipts,
    }


# ---------------------------------------------------------------------------
# Entry planning (Step B) and unified execution entrypoint.


def _reader_for_cfg(
    cfg: Mapping[str, Any],
    read_inputs: Callable[[sqlite3.Connection, str, str, str], tuple[dict[str, Any] | None, str | None]] | None,
) -> Callable[[sqlite3.Connection, str, str, str], tuple[dict[str, Any] | None, str | None]]:
    """Bind valuation kernel parameters onto the default physical inputs reader."""
    if read_inputs is not None:
        return read_inputs
    dis_k = float(cfg.get("disagree_penalty_k", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("disagree_penalty_k", 0.0)))
    subint = bool(cfg.get("enable_subint_quantization", True))
    b_mode = str(cfg.get("brake_mode", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("brake_mode", BRAKE_MODE_P1_ENTROPY)))
    b_ent_c = float(cfg.get("brake_entropy_c", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("brake_entropy_c", 0.055)))
    b_lam = float(cfg.get("brake_lcb_lambda", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("brake_lcb_lambda", 0.75)))
    b_c0 = float(cfg.get("brake_var_c0", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("brake_var_c0", 0.06)))
    b_c1 = float(cfg.get("brake_center_c1", SEB_EDGE_STOP_DEFAULT_SETTINGS.get("brake_center_c1", 0.02)))
    return lambda conn, st, day, at_utc: _latest_seb_physical_inputs(
        conn,
        st,
        day,
        at_utc,
        disagree_penalty_k=dis_k,
        enable_subint_quantization=subint,
        brake_mode=b_mode,
        brake_entropy_c=b_ent_c,
        brake_lcb_lambda=b_lam,
        brake_var_c0=b_c0,
        brake_center_c1=b_c1,
    )


def _normalize_inputs_belief(
    inputs: Mapping[str, Any],
    *,
    cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Ensure ``belief`` dict is present and matches ``cfg`` valuation penalty parameter."""
    target_dis_k = (
        _finite_float(cfg.get("disagree_penalty_k"))
        if isinstance(cfg, Mapping) and "disagree_penalty_k" in cfg
        else None
    )
    target_b_mode = (
        str(cfg.get("brake_mode")).strip().lower()
        if isinstance(cfg, Mapping) and cfg.get("brake_mode")
        else None
    )
    target_b_ent = _finite_float(cfg.get("brake_entropy_c")) if isinstance(cfg, Mapping) and "brake_entropy_c" in cfg else None
    target_b_lam = _finite_float(cfg.get("brake_lcb_lambda")) if isinstance(cfg, Mapping) and "brake_lcb_lambda" in cfg else None
    target_b_c0 = _finite_float(cfg.get("brake_var_c0")) if isinstance(cfg, Mapping) and "brake_var_c0" in cfg else None
    target_b_c1 = _finite_float(cfg.get("brake_center_c1")) if isinstance(cfg, Mapping) and "brake_center_c1" in cfg else None
    existing = inputs.get("belief")
    ex_mode_fallback = (
        str(existing.get("brake_mode")).strip().lower()
        if isinstance(existing, Mapping) and existing.get("brake_mode")
        else None
    )
    if isinstance(existing, Mapping):
        ex_mode = str(existing.get("brake_mode") or "legacy_disagree_k").strip().lower()
        mode_ok = target_b_mode is None or ex_mode == target_b_mode
        eff_mode = target_b_mode or ex_mode
        if eff_mode == BRAKE_MODE_P1_ENTROPY:
            dis_ok = True
            lcb_ok = (
                target_b_ent is None
                or (
                    _finite_float(existing.get("brake_entropy_c")) is not None
                    and abs(float(existing["brake_entropy_c"]) - target_b_ent) <= 1e-6
                )
            )
        else:
            dis_ok = target_dis_k is None or (
                _finite_float(existing.get("disagree_penalty_k")) is not None
                and abs(float(existing["disagree_penalty_k"]) - target_dis_k) <= 1e-6
            )
            lcb_ok = True
            if eff_mode == BRAKE_MODE_LCB_VAR:
                lcb_ok = (
                    (target_b_lam is None or (_finite_float(existing.get("brake_lcb_lambda")) is not None and abs(float(existing["brake_lcb_lambda"]) - target_b_lam) <= 1e-6))
                    and (target_b_c0 is None or (_finite_float(existing.get("brake_var_c0")) is not None and abs(float(existing["brake_var_c0"]) - target_b_c0) <= 1e-6))
                    and (target_b_c1 is None or (_finite_float(existing.get("brake_center_c1")) is not None and abs(float(existing["brake_center_c1"]) - target_b_c1) <= 1e-6))
                )
        if dis_ok and mode_ok and lcb_ok:
            out_b = dict(existing)
            if "rmax_c" not in out_b and inputs.get("rmax_c") is not None:
                out_b["rmax_c"] = _finite_float(inputs.get("rmax_c"))
            if "p0_mu_c" not in out_b and inputs.get("p0_mu_c") is not None:
                out_b["p0_mu_c"] = _finite_float(inputs.get("p0_mu_c"))
            return out_b
    ordered = inputs.get("ordered_buckets")
    geometry = inputs.get("geometry")
    p_seb = inputs.get("p_seb")
    mu_fut = _finite_float(inputs.get("mu_fut_c"))
    if not isinstance(ordered, Sequence) or not isinstance(geometry, Mapping) or not isinstance(p_seb, Mapping) or mu_fut is None:
        return dict(existing) if isinstance(existing, Mapping) else None
    recomp = compute_seb_bsm_p1_joint_belief(
        ordered_buckets=ordered,
        geometry=geometry,
        p1_probabilities=inputs.get("p1") if isinstance(inputs.get("p1"), Mapping) else None,
        p_seb=p_seb,
        mu_fut_c=mu_fut,
        tau=_finite_float(inputs.get("tau")),
        cooling_from_peak_c=_finite_float(inputs.get("cooling_from_peak_c")),
        rad_forcing_c=_finite_float(inputs.get("rad_forcing_c")),
        wind_forcing_c=_finite_float(inputs.get("wind_forcing_c")),
        upper_air_forcing_c=_finite_float(inputs.get("upper_air_forcing_c")),
        shallow_inv_forcing_c=_finite_float(inputs.get("shallow_inv_forcing_c")),
        snow_melt_pin=_finite_float(inputs.get("snow_melt_pin")),
        rem_climb_c=_finite_float(inputs.get("rem_climb_c")),
        p_peak_locked=_finite_float(inputs.get("p_peak_locked")),
        peak_regime=str(inputs["peak_regime"]) if inputs.get("peak_regime") else None,
        post_pk_adv=_finite_float(inputs.get("post_pk_adv")),
        hard_excluded_buckets=inputs.get("hard_excluded_buckets") or (),
        disagree_penalty_k=target_dis_k if target_dis_k is not None else 0.0,
        sigma_fut_eff_c=_finite_float(inputs.get("sigma_fut_full_eff_c")) or _finite_float(inputs.get("sigma_fut_c")),
        p0_mu_c=_finite_float(inputs.get("p0_mu_c")),
        suspend_lock_cap=bool(inputs.get("suspend_lock_cap", False)),
        brake_mode=target_b_mode or ex_mode_fallback or BRAKE_MODE_P1_ENTROPY,
        brake_entropy_c=target_b_ent if target_b_ent is not None else 0.055,
        brake_lcb_lambda=target_b_lam if target_b_lam is not None else 0.75,
        brake_var_c0=target_b_c0 if target_b_c0 is not None else 0.06,
        brake_center_c1=target_b_c1 if target_b_c1 is not None else 0.02,
        p0_probabilities=inputs.get("p0_probabilities") if isinstance(inputs.get("p0_probabilities"), Mapping) else None,
    )
    if isinstance(recomp, dict):
        if inputs.get("rmax_c") is not None:
            recomp["rmax_c"] = _finite_float(inputs.get("rmax_c"))
        if inputs.get("p0_mu_c") is not None:
            recomp["p0_mu_c"] = _finite_float(inputs.get("p0_mu_c"))
    return recomp


def plan_seb_edge_stop(
    target_conn: sqlite3.Connection,
    canonical_conn: sqlite3.Connection | None,
    *,
    now_utc: str,
    cfg: Mapping[str, Any],
    gate: Admission,
    manifest_root: Callable[[], Mapping[str, Any] | None],
    read_inputs: Callable[[sqlite3.Connection, str, str, str], tuple[dict[str, Any] | None, str | None]] | None = None,
    only_scopes: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Plan ``SEB-BSM x P1`` Mode-Anchored ``TAKER_1B`` / ``TAKER_2B`` / ``MAKER_1B`` entries."""
    now = _utc(now_utc)
    entry_hours = {int(h) for h in (cfg.get("entry_local_hours") or (9, 10, 11, 12, 13, 14, 15, 16, 17, 18))}
    min_depth = float(cfg.get("min_ask_depth_usdc", 1.50))
    stake = float(cfg["stake_usdc"])
    max_leg_notional = max(
        float(cfg.get("max_leg_notional_usdc", 3.85)),
        round(stake * 1.3, 2),
    )
    pair_stake, max_leg_2b_base, max_pair_notional, max_cost_per_min_sh_2b = resolve_2b_notional_caps(cfg)
    walk_ticks = max(0, int(cfg.get("walk_ticks", 1)))
    dedup_mode = str(cfg.get("dedup_mode") or "parallel_same_bucket")
    require_consistent_sat = bool(cfg.get("require_consistent_sat_mode", True))
    fee_rate = float(cfg.get("taker_fee_rate", 0.0))
    fok_retry_sec = float(cfg.get("fok_retry_seconds", 5.0))
    daily_cap = float(cfg["max_daily_cost_usdc"])
    budget_left_by_day: dict[str, float] = {}

    def _budget_left(ev_day: str) -> float:
        if ev_day not in budget_left_by_day:
            budget_left_by_day[ev_day] = daily_cap - lane_cost_today(
                target_conn, now_utc=now_utc, event_date=ev_day
            )
        return budget_left_by_day[ev_day]
    reader = _reader_for_cfg(cfg, read_inputs)
    is_legacy_v1 = str(cfg.get("rule")) == LEGACY_RULE_V1
    enable_tp_reentry = bool(cfg.get("enable_overpriced_tp", True)) and not is_legacy_v1
    max_entries_sd = 1 if is_legacy_v1 else max(1, int(cfg.get("max_entries_per_station_day", 2)))
    open_1b_buckets_by_scope: dict[tuple[str, str], set[str]] = {}
    open_sell_scopes: set[tuple[str, str]] = set()
    for p in _open_own_positions(
        target_conn,
        now_utc=now_utc,
        lookback_days=int(cfg.get("lookback_days", 1)),
        include_unsellable_short_fills=True,
    ):
        sc_key = (p["station_id"], p["event_date"])
        open_1b_buckets_by_scope.setdefault(sc_key, set()).add(str(p["bucket"]))
        if p.get("open_sell"):
            open_sell_scopes.add(sc_key)

    plans: list[dict[str, Any]] = []
    evaluations: list[dict[str, Any]] = []
    skipped: dict[str, int] = {}
    cash_reserved_usdc = 0.0

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    scopes = _active_v10_scopes(
        target_conn,
        now_utc=now_utc,
        lookback_days=int(cfg.get("lookback_days", 1)),
        only_scopes=only_scopes,
    )

    for station_id, event_date, tz_name in scopes:
        if gate(station_id, target_conn).get("admitted") is not True:
            skip("station_not_admitted")
            continue
        try:
            day_state = settlement_day_state(event_date, as_of_utc=now_utc, settlement_timezone=tz_name)
        except Exception:  # noqa: BLE001
            skip("timezone_invalid")
            continue
        if day_state.get("state") == "closed":
            skip("day_closed")
            continue
        try:
            local_dt = now.astimezone(ZoneInfo(tz_name))
        except Exception:  # noqa: BLE001
            skip("timezone_invalid")
            continue
        if local_dt.date().isoformat() != event_date:
            skip("not_event_day")
            continue
        local_hour = int(local_dt.hour)
        if local_hour not in entry_hours:
            skip("outside_entry_hours")
            continue

        history = _history(target_conn, station_id, event_date)
        if history["resting_maker_open"]:
            skip("resting_maker_open_station_day")
            continue
        n_filled_groups = len(history["entry_groups_filled"])
        if n_filled_groups == 0 and (history["filled_buy_shares"] > 0.0 or history["ledger_filled"]):
            n_filled_groups = 1
        inc_2b = history.get("incomplete_2b_pair")
        completing_2b_candidate = bool(
            inc_2b is not None
            and not is_legacy_v1
            and not history["has_filled_2b_pair"]
            and (station_id, event_date) not in open_sell_scopes
        )
        # Hard station-day cap checks that do not require model inputs:
        # - Legacy v1 caps at 1 entry;
        # - Non-legacy caps at max_entries_sd (default 2) and never re-enters after a complete 2B pair;
        # - Half-filled 1-leg 2B pairs (completing_2b_candidate) remain eligible to complete Leg 2;
        # - Never re-enters while a stop/TP sell order is still open in flight.
        if n_filled_groups >= 1 and not completing_2b_candidate and (
            is_legacy_v1
            or n_filled_groups >= max_entries_sd
            or history["has_filled_2b_pair"]
            or (station_id, event_date) in open_sell_scopes
        ):
            skip("already_filled_station_day")
            continue

        inputs, err = reader(target_conn, station_id, event_date, now_utc)
        if inputs is None:
            skip(err or "seb_inputs_unavailable")
            continue

        hard_ex_set = {str(b) for b in (inputs.get("hard_excluded_buckets") or ())}
        scope_open_bkts = open_1b_buckets_by_scope.get((station_id, event_date), set())
        live_open_1b_bkts = scope_open_bkts - hard_ex_set
        dead_open_1b_bkts = scope_open_bkts & hard_ex_set
        prefetched_book: dict[str, Any] | None = None
        if live_open_1b_bkts and not is_legacy_v1:
            p1_map_z = inputs.get("p1")
            if isinstance(p1_map_z, Mapping) and all(
                (_finite_float(p1_map_z.get(b)) is not None and float(_finite_float(p1_map_z.get(b))) < _ZOMBIE_UNLOCK_P1_MAX - 1e-12)
                for b in live_open_1b_bkts
            ):
                prefetched_book, _pb_err = _book(
                    target_conn, manifest_root(),
                    station_id=station_id, event_date=event_date,
                    now_utc=now_utc,
                    fresh_seconds=float(cfg.get("send_book_fresh_seconds", 60.0)),
                    live=cfg.get("live_ws_book", True) is True,
                )
                if prefetched_book is not None:
                    pb_by_bkt = {
                        str(r.get("bucket")): r
                        for r in (prefetched_book.get("buckets") or ())
                        if isinstance(r, Mapping) and r.get("bucket") is not None
                    }
                    stop_min_bid_z = float(cfg.get("stop_min_bid", 0.02))
                    zombie_dead = {
                        b for b in live_open_1b_bkts
                        if (_finite_float(yes_quote(pb_by_bkt.get(b)).get("bid")) is None)
                        or float(_finite_float(yes_quote(pb_by_bkt.get(b)).get("bid")) or 0.0) < stop_min_bid_z - 1e-9
                    }
                    if zombie_dead:
                        live_open_1b_bkts = live_open_1b_bkts - zombie_dead
                        dead_open_1b_bkts = dead_open_1b_bkts | zombie_dead
        completing_2b = bool(
            completing_2b_candidate
            and inc_2b is not None
            and str(inc_2b["filled_bucket"]) not in hard_ex_set
            and str(inc_2b["missing_bucket"]) not in hard_ex_set
            and live_open_1b_bkts <= {str(inc_2b["filled_bucket"])}
        )

        round2_reason: str | None = None
        if n_filled_groups >= 1 and not completing_2b:
            if (
                is_legacy_v1
                or n_filled_groups >= max_entries_sd
                or history["has_filled_2b_pair"]
                or (station_id, event_date) in open_sell_scopes
            ):
                skip("already_filled_station_day")
                continue
            tp_reentry_ok = (
                enable_tp_reentry
                and history["tp_filled_count"] >= n_filled_groups
                and history["stop_filled_count"] == 0
                and not scope_open_bkts
            )
            stop_reentry_ok = (
                (not is_legacy_v1)
                and history["stop_filled_count"] > 0
                and not live_open_1b_bkts
            )
            dead_reentry_ok = (
                (not is_legacy_v1)
                and bool(dead_open_1b_bkts)
                and not live_open_1b_bkts
            )
            if tp_reentry_ok:
                round2_reason = "tp"
            elif stop_reentry_ok:
                round2_reason = "stop"
            elif dead_reentry_ok:
                round2_reason = "dead_bucket"
            else:
                skip("already_filled_station_day")
                continue

        round2_unlocked = round2_reason is not None
        ev_hour = int(inputs["evidence_hour"])
        last_action_ev_hour = max(
            (h for h in (history["last_buy_ev_hour"], history["last_exit_ev_hour"]) if h is not None),
            default=None,
        )
        if round2_unlocked and last_action_ev_hour is not None and ev_hour <= int(last_action_ev_hour):
            skip("reentry_wait_next_evidence_hour")
            continue
        ev_err = _evidence_clock_refusal(
            local_hour=local_hour,
            ev_hour=ev_hour,
            model_age_seconds=inputs.get("model_age_seconds"),
            cfg=cfg,
        )
        if ev_err:
            skip(ev_err)
            continue
        max_h2p_cfg = _finite_float(cfg.get("max_entry_hours_to_peak", 6.0))
        if max_h2p_cfg is not None and max_h2p_cfg > 0.0:
            h2p_err = hours_to_peak_entry_refusal(
                local_hour=ev_hour,
                hours_to_peak=_finite_float(inputs.get("hours_to_peak")),
                max_entry_hours_to_peak=max_h2p_cfg,
                p_peak_locked=_finite_float(inputs.get("p_peak_locked")),
                peak_regime=inputs.get("peak_regime"),
                post_pk_adv=_finite_float(inputs.get("post_pk_adv")),
                rmax_c=_finite_float(inputs.get("rmax_c")),
                cooling_from_peak_c=_finite_float(inputs.get("cooling_from_peak_c")),
                p0_mu_c=_finite_float(inputs.get("p0_mu_c")),
            )
            if h2p_err:
                skip(h2p_err)
                continue
        min_tau_cfg = _finite_float(cfg.get("min_entry_tau", 0.0))
        if min_tau_cfg is not None and min_tau_cfg > 0.0:
            tau_entry_err = solar_tau_entry_refusal(
                tau=_finite_float(inputs.get("tau")),
                min_entry_tau=min_tau_cfg,
                local_hour=ev_hour,
                p_peak_locked=_finite_float(inputs.get("p_peak_locked")),
                peak_regime=inputs.get("peak_regime"),
                post_pk_adv=_finite_float(inputs.get("post_pk_adv")),
                rmax_c=_finite_float(inputs.get("rmax_c")),
                cooling_from_peak_c=_finite_float(inputs.get("cooling_from_peak_c")),
                p0_mu_c=_finite_float(inputs.get("p0_mu_c")),
            )
            if tau_entry_err:
                skip(tau_entry_err)
                continue
        if bool(cfg.get("enable_morning_solar_tau_gate", False)):
            tau_err = morning_solar_tau_refusal(
                lane_kind="seb_edge_stop",
                local_hour=ev_hour,
                tau=_finite_float(inputs.get("tau")),
                rmax_c=_finite_float(inputs.get("rmax_c")),
                cooling_from_peak_c=_finite_float(inputs.get("cooling_from_peak_c")),
                p0_mu_c=_finite_float(inputs.get("p0_mu_c")),
                snow_melt_pin=_finite_float(inputs.get("snow_melt_pin")),
                max_morning_hour=13,
            )
            if tau_err:
                skip(tau_err)
                continue
        obs_sync_err = canonical_observation_freshness_refusal(
            canonical_conn,
            station_id=station_id,
            event_date=event_date,
            envelope_observation_id=inputs.get("canonical_observation_event_id"),
            envelope_decision_at_utc=inputs.get("model_decision_at_utc"),
            now_utc=now_utc,
            max_observation_age_seconds=_finite_float(cfg.get("max_observation_age_seconds")),
        )
        if obs_sync_err:
            skip(obs_sync_err)
            continue
        transit_err = observation_transit_or_stale_floor_refusal(
            canonical_conn,
            station_id=station_id,
            now_utc=now_utc,
            is_active_floor_bucket=False,
        )
        if transit_err:
            skip(transit_err)
            continue
        if require_consistent_sat and bool(inputs.get("satellite_degraded_today")):
            skip("sat_mode_degraded_dropout")
            continue

        if prefetched_book is not None:
            book, book_err = prefetched_book, None
        else:
            book, book_err = _book(
                target_conn, manifest_root(),
                station_id=station_id, event_date=event_date,
                now_utc=now_utc,
                fresh_seconds=float(cfg.get("send_book_fresh_seconds", 60.0)),
                live=cfg.get("live_ws_book", True) is True,
            )
        if book is None:
            skip(book_err or "book_unavailable")
            continue

        overlap_state = _cross_lane_overlap_state(
            target_conn, station_id=station_id, event_date=event_date, dedup_mode=dedup_mode
        )
        if overlap_state["blocked_station_day"]:
            skip("residual_station_day_held")
            continue
        own_held_bkts = set(overlap_state["own_held"])
        obs_held_bkts = set(overlap_state["obs_held"])
        live_obs_held_bkts = obs_held_bkts - hard_ex_set
        if dedup_mode in {"same_bucket_resonance", "decouple_a_resonance_b"}:
            # Same-bucket resonance allowed against live obs_held_bkts (under decouple_a_resonance_b,
            # obs_held_bkts excludes Sub-lane A so Sub-lane A never blocks SEB on any bucket).
            conflict_bkts = (
                {str(b) for b in inputs["ordered_buckets"] if str(b) not in live_obs_held_bkts}
                if live_obs_held_bkts
                else set()
            )
            held_bkts = own_held_bkts | conflict_bkts
        elif dedup_mode == "none":
            held_bkts = own_held_bkts
        else:
            held_bkts = own_held_bkts | obs_held_bkts

        belief = _normalize_inputs_belief(inputs, cfg=cfg)
        if belief is None:
            skip("seb_belief_invalid")
            continue

        st_unit = _station_settlement_unit(
            target_conn, canonical_conn, station_id=station_id, event_date=event_date
        )
        eff_max_ask, scope_max_leg_notional = effective_1b_caps(
            cfg=cfg,
            settlement_unit=st_unit,
            local_hour=local_hour,
            stake_usdc=stake,
            tau=_finite_float(inputs.get("tau")) if bool(cfg.get("min_entry_tau")) else None,
        )
        own_no_bkts = own_no_held_buckets(
            target_conn, station_id=station_id, event_date=event_date
        )

        if completing_2b and inc_2b is not None:
            # L1: Complete the missing partner leg of a half-filled TAKER_2B pair under the
            # original pair_group_id while both legs remain alive, combined pair cost <= max_pair_cost_2b,
            # both outcomes retain positive payout, and dual-model share-weighted EV clears +6%.
            b_f = str(inc_2b["filled_bucket"])
            b_m = str(inc_2b["missing_bucket"])
            px_f = float(inc_2b["filled_price"])
            sh_f = float(inc_2b["filled_shares"])
            cost_f = float(inc_2b["filled_cost_usdc"])
            pair_gid_comp = str(inc_2b["pair_group_id"])
            by_bkt_comp = {str(r.get("bucket")): r for r in book["buckets"] if isinstance(r, Mapping)}
            row_f = by_bkt_comp.get(b_f)
            feat_f = book_features(row_f)
            bb_f = _finite_float(feat_f.get("best_bid"))
            row_m = by_bkt_comp.get(b_m)
            feat_m = book_features(row_m)
            ba_m = _finite_float(feat_m.get("best_ask"))
            bb_m = _finite_float(feat_m.get("best_bid"))
            sp_m = _finite_float(feat_m.get("spread"))
            use_zm_comp = bool(cfg.get("enable_zero_magic_2b_v_bracket", False))
            lam_2b_comp = 0.0 if use_zm_comp else max(0.0, float(_finite_float(cfg.get("logit_market_prior_lambda_2b")) or 0.0))
            tk_f_c = _finite_float((row_f or {}).get("price_tick_size")) if isinstance(row_f, Mapping) else None
            tk_m_c = _finite_float((row_m or {}).get("price_tick_size")) if isinstance(row_m, Mapping) else None
            pe_f = shrink_prob_logit_market_prior(
                float(belief["p_exec"].get(b_f, 0.0)), ask=px_f, bid=bb_f, tick_size=tk_f_c, mkt_lambda=lam_2b_comp,
            )
            pe_m = shrink_prob_logit_market_prior(
                float(belief["p_exec"].get(b_m, 0.0)), ask=ba_m, bid=bb_m, tick_size=tk_m_c, mkt_lambda=lam_2b_comp,
            )
            p1_f = shrink_prob_logit_market_prior(
                float(belief["p1"].get(b_f, 0.0)), ask=px_f, bid=bb_f, tick_size=tk_f_c, mkt_lambda=lam_2b_comp,
            )
            p1_m = shrink_prob_logit_market_prior(
                float(belief["p1"].get(b_m, 0.0)), ask=ba_m, bid=bb_m, tick_size=tk_m_c, mkt_lambda=lam_2b_comp,
            )
            ps_f = shrink_prob_logit_market_prior(
                float(belief["p_seb"].get(b_f, 0.0)), ask=px_f, bid=bb_f, tick_size=tk_f_c, mkt_lambda=lam_2b_comp,
            )
            ps_m = shrink_prob_logit_market_prior(
                float(belief["p_seb"].get(b_m, 0.0)), ask=ba_m, bid=bb_m, tick_size=tk_m_c, mkt_lambda=lam_2b_comp,
            )
            pair_pe_c = round(pe_f + pe_m, 6)
            pair_p1_c = round(p1_f + p1_m, 6)
            pair_ps_c = round(ps_f + ps_m, 6)
            raw_csum_c = round(px_f + ba_m, 6) if ba_m is not None else None
            raw_ed_c = round(pair_pe_c - raw_csum_c, 6) if raw_csum_c is not None else None
            hours_left = hours_to_settlement(event_date, as_of_utc=now_utc, settlement_timezone=tz_name)
            base_2b_comp: dict[str, Any] = {
                "action": ACTION_BUY,
                "execution_mode": MODE_TAKER_2B,
                "seb_regime": belief.get("seb_regime"),
                "pair_group_id": pair_gid_comp,
                "pair_leg_index": 2,
                "pair_other_bucket": b_f,
                "pair_cost_sum": raw_csum_c,
                "side": "YES",
                "station_id": station_id,
                "event_date": event_date,
                "bucket": b_m,
                "evaluated_at_utc": now_utc,
                "local_time": local_dt.isoformat(timespec="seconds"),
                "local_hour": local_hour,
                "evidence_hour": ev_hour,
                "entry_evidence_hour": ev_hour,
                "rule_version": RULE_VERSION,
                "posterior_version": inputs.get("posterior_version"),
                "settlement_timezone": tz_name,
                "hours_to_settlement": round(float(hours_left), 3),
                "evidence_mode": inputs.get("evidence_mode"),
                "satellite_source_mode": inputs.get("satellite_source_mode"),
                "p0_root_checkpoint_id": inputs.get("p0_root_checkpoint_id"),
                "model_envelope_id": inputs.get("model_envelope_id"),
                "model_decision_at_utc": inputs.get("model_decision_at_utc"),
                "mu_fut_c": inputs.get("mu_fut_c"),
                "sigma_fut_c": inputs.get("sigma_fut_c"),
                "nu": inputs.get("nu"),
                "p1_prob": round(p1_m, 6),
                "p_seb": round(ps_m, 6),
                "p_exec": round(pe_m, 6),
                "yes_bid": bb_m,
                "yes_ask": ba_m,
                "spread": sp_m,
                "edge": raw_ed_c,
                "adj_edge": raw_ed_c,
                "snapshot_id": book.get("snapshot_id"),
                "book_source": book.get("book_source"),
                "book_observed_at": book.get("observed_at"),
                "book_age_seconds": book.get("age_seconds"),
                "features_json": json.dumps(
                    {
                        "pair_leg2_completion": True,
                        "filled_partner_bucket": b_f,
                        "filled_partner_price": px_f,
                        "filled_partner_shares": sh_f,
                        "tau": belief["tau"],
                        "seb_regime": belief["seb_regime"],
                        "hours_to_peak": inputs.get("hours_to_peak"),
                        "settlement_unit": st_unit,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
            }

            def refuse_2b_comp(reason: str, extra: Mapping[str, Any] | None = None) -> None:
                key = (ACTION_BUY, ev_hour, b_m, reason.split(":", 1)[0])
                if key not in history["refusals_by_key"]:
                    row = _record(target_conn, {**base_2b_comp, **dict(extra or {}), "refusal": reason})
                    evaluations.append(row)
                    history["refusals_by_key"].add(key)

            geom_ivs_c = (
                (inputs.get("geometry") or {}).get("bucket_intervals_c")
                if isinstance(inputs.get("geometry"), Mapping)
                else None
            )
            if isinstance(geom_ivs_c, Mapping):
                up_c: list[float] = []
                open_tail_c = False
                for tb_c in (b_f, b_m):
                    iv_c = geom_ivs_c.get(tb_c)
                    if not isinstance(iv_c, Sequence) or len(iv_c) < 2 or iv_c[1] is None or _finite_float(iv_c[1]) is None:
                        open_tail_c = True
                        break
                    up_c.append(float(_finite_float(iv_c[1])))
                if (not open_tail_c) and up_c:
                    madis_err_c = madis_soft_bucket_exceeded_refusal(
                        canonical_conn,
                        station_id=station_id,
                        bucket_upper_c=max(up_c),
                        now_utc=now_utc,
                    )
                    if madis_err_c:
                        skip(madis_err_c)
                        continue

            if not bool(cfg.get("enable_2b_cover", True)):
                refuse_2b_comp("2b_cover_disabled")
                continue
            if b_m in held_bkts or b_m in history["exited_buckets"]:
                refuse_2b_comp("parallel_same_bucket_held")
                continue
            if use_zm_comp:
                steady_kf_comp = max(0.0, float(_finite_float(cfg.get("steady_min_kelly_f")) or 0.0))
                if not check_zero_magic_2b_v_bracket(
                    pe1=pe_f,
                    pe2=pe_m,
                    ask1=px_f,
                    ask2=float(ba_m if ba_m is not None else 0.0),
                    max_leg_ask=eff_max_ask,
                    steady_min_kelly_f=steady_kf_comp,
                    pi_bayes_pair=None,
                ):
                    refuse_2b_comp(f"pair_belief_decayed:{pe_m:.3f}/{pair_pe_c:.3f}")
                    continue
            else:
                min_leg_pe_c = float(cfg.get("min_leg_p_exec_2b", 0.18))
                min_pair_pe_c = float(cfg.get("min_pair_p_exec", 0.72))
                if pe_m < min_leg_pe_c - 1e-9 or pair_pe_c < min_pair_pe_c - 1e-9:
                    refuse_2b_comp(f"pair_belief_decayed:{pe_m:.3f}/{pair_pe_c:.3f}")
                    continue
            market_m = _registry_rows(
                target_conn, canonical_conn, station_id=station_id, event_date=event_date, outcome=b_m
            ).get(b_m) or {}
            if not market_m:
                refuse_2b_comp("market_missing")
                continue
            if market_m.get("accepting_orders") is not None and int(market_m["accepting_orders"] or 0) != 1:
                refuse_2b_comp("market_closed")
                continue
            tok_m = str(market_m.get("yes_token") or (row_m or {}).get("token_id") or "")
            if not tok_m:
                refuse_2b_comp("token_missing")
                continue
            if b_m in own_no_bkts:
                refuse_2b_comp("own_no_held_same_bucket")
                continue
            open_orders_c = [
                o for o in open_buy_orders_on_station_day(target_conn, station_id, event_date)
                if str(o.get("lane")) == LANE or str(o.get("bucket")) in {b_f, b_m}
            ]
            if open_orders_c:
                refuse_2b_comp(f"open_buy_order:{open_orders_c[0]['state']}")
                continue
            if history["sends_by_bucket"].get(b_m, 0) >= int(cfg.get("max_attempts_per_bucket", 3)):
                refuse_2b_comp("attempt_cap_reached")
                continue
            if history["orders_by_bucket"].get(b_m, 0) >= int(cfg.get("max_orders_per_bucket", 8)):
                refuse_2b_comp("order_cap_reached")
                continue
            last_unsent_c = history["unsent_at_by_bucket"].get(b_m)
            if last_unsent_c:
                try:
                    if (now - _utc(last_unsent_c)).total_seconds() < float(cfg.get("unsent_retry_seconds", 180.0)):
                        refuse_2b_comp("unsent_retry_cooldown")
                        continue
                except ValueError:
                    pass
            last_fok_c = history["fok_unfilled_at_by_bucket"].get(b_m)
            if last_fok_c:
                try:
                    if (now - _utc(last_fok_c)).total_seconds() < fok_retry_sec:
                        skip("fok_retry_cooldown")
                        continue
                except ValueError:
                    pass

            max_pair_c_2b = 0.99 if use_zm_comp else float(cfg.get("max_pair_cost_2b", 0.85))
            rem_px_cap_2b = min(eff_max_ask, round(max_pair_c_2b - px_f, 6)) if use_zm_comp else round(max_pair_c_2b - px_f, 6)
            min_leg_ask_2b_comp = max(0.01, float(_finite_float(cfg.get("pair_min_leg_ask")) or 0.04))
            if ba_m is None or not (0.0 < ba_m < 1.0):
                refuse_2b_comp("pair_no_ask")
                continue
            if ba_m < min_leg_ask_2b_comp - 1e-12:
                refuse_2b_comp(f"pair_leg_ask_low:{ba_m:.3f}<{min_leg_ask_2b_comp:.3f}")
                continue
            if rem_px_cap_2b < min_leg_ask_2b_comp - 1e-12 or ba_m > rem_px_cap_2b + 1e-12:
                refuse_2b_comp(
                    f"pair_cost_above_cap:{px_f + ba_m:.3f}>{max_pair_c_2b:.3f}",
                    {"pair_cost_sum": round(px_f + ba_m, 6)},
                )
                continue
            eff_sp_m = sp_m if sp_m is not None else 0.08
            if eff_sp_m > float(cfg.get("max_pair_spread_sum_2b", 0.24)) + 1e-9:
                refuse_2b_comp(f"spread_too_wide:{eff_sp_m:.3f}")
                continue
            eff_pair_stake_c, kelly_leg_cap_c = resolve_kelly_leg_sizing(
                eff_edge=max(0.0, float(raw_ed_c or 0.0)),
                price=float(raw_csum_c or max_pair_c_2b),
                cfg=cfg,
                fallback_stake=pair_stake,
                fallback_max_leg_notional=max(4.5, max_leg_notional),
            )
            eff_leg_cap_c = max(4.5, max_leg_notional, kelly_leg_cap_c)
            eff_pair_cap_c = (
                max(5.5, min(7.5, round(eff_pair_stake_c * 1.4, 2)))
                if bool(cfg.get("kelly_sizing_enabled", False))
                else max_pair_notional
            )
            payout_cap_c = math.floor(max(0.0, sh_f - cost_f - 0.01) * 100.0) / 100.0
            leg2_hard_cap_c = min(eff_leg_cap_c, max(0.0, eff_pair_cap_c - cost_f), payout_cap_c)
            if leg2_hard_cap_c < MIN_MARKETABLE_NOTIONAL_USDC - 1e-9:
                refuse_2b_comp("pair_above_notional_cap")
                continue
            target_leg2_c = min(
                max(MIN_MARKETABLE_NOTIONAL_USDC, eff_pair_stake_c - cost_f, sh_f * ba_m),
                leg2_hard_cap_c,
            )
            min_s_m = _finite_float(market_m.get("min_size")) or DEFAULT_MIN_ORDER_SHARES
            take_m = small_stake_taker_take(
                row_m,
                target_leg2_c,
                tick_size=market_m.get("tick_size"),
                min_shares=min_s_m,
                walk_ticks=walk_ticks,
                min_ask_depth_usdc=min_depth,
                max_leg_notional_usdc=leg2_hard_cap_c,
                max_price_cap=rem_px_cap_2b,
            )
            if take_m.get("refusal"):
                refuse_2b_comp(str(take_m["refusal"]))
                continue
            px_m = float(take_m["limit_price"])
            sh_m = float(take_m["shares"])
            cost_m = round(px_m * sh_m, 6)
            pair_sum_c = round(px_f + px_m, 6)
            tot_c_c = round(cost_f + cost_m, 6)
            min_confirm_c = float(cfg.get("min_model_confirm_edge", 0.04))
            if pair_sum_c > max_pair_c_2b + 1e-12:
                refuse_2b_comp(f"pair_cost_above_cap:{pair_sum_c:.3f}>{max_pair_c_2b:.3f}", {"pair_cost_sum": pair_sum_c})
                continue
            if min(sh_f, sh_m) <= tot_c_c + 1e-6:
                refuse_2b_comp("pair_unprofitable_after_grid", {"pair_cost_sum": pair_sum_c})
                continue
            pure_p1_comp = is_pure_p1_mode(belief=belief, cfg=cfg)
            if pair_p1_c < pair_sum_c + min_confirm_c - 1e-9 or ((not pure_p1_comp) and pair_ps_c < pair_sum_c + min_confirm_c - 1e-9):
                refuse_2b_comp("pair_p1_unconfirmed" if pure_p1_comp else "pair_dual_model_unconfirmed", {"pair_cost_sum": pair_sum_c})
                continue
            ed_final_c = round(pair_pe_c - pair_sum_c, 6)
            sp_pen_c = float(cfg.get("spread_penalty_k", 0.35))
            sp_free_c = float(cfg.get("spread_free_allowance", 0.04))
            adj_ed_final_c = round(ed_final_c - sp_pen_c * max(0.0, eff_sp_m - sp_free_c), 6)
            steady_kf_c = max(0.0, float(_finite_float(cfg.get("steady_min_kelly_f")) or 0.0))
            if steady_kf_c > 0.0:
                req_kf_c = round(steady_kf_c * max(0.0, 1.0 - pair_sum_c), 6)
                if adj_ed_final_c < req_kf_c - 1e-9:
                    refuse_2b_comp(
                        f"pair_adj_edge_low:{adj_ed_final_c:.3f}<{req_kf_c:.3f}",
                        {"pair_cost_sum": pair_sum_c},
                    )
                    continue
            min_share_ev_roi_c = float(cfg.get("min_pair_share_ev_roi_2b", 0.06))
            if min_share_ev_roi_c > 0.0:
                ev_p1_c = sh_f * p1_f + sh_m * p1_m
                ev_ps_c = sh_f * ps_f + sh_m * ps_m
                ev_min_c = ev_p1_c if pure_p1_comp else min(ev_p1_c, ev_ps_c)
                if tot_c_c > 0.0 and ev_min_c < tot_c_c * (1.0 + min_share_ev_roi_c) - 1e-9:
                    refuse_2b_comp(
                        f"pair_share_ev_low:{ev_min_c / tot_c_c - 1.0:+.3f}<{min_share_ev_roi_c:+.3f}",
                        {"pair_cost_sum": pair_sum_c},
                    )
                    continue
            if use_zm_comp:
                zm_comp_err = post_rounding_2b_conditional_kelly_refusal(
                    shares_1=sh_f,
                    shares_2=sh_m,
                    pe_1=pe_f,
                    pe_2=pe_m,
                    total_cost_usdc=tot_c_c,
                    spread_sum=eff_sp_m,
                    steady_min_kelly_f=steady_kf_c,
                    spread_penalty_k=sp_pen_c,
                    spread_free_allowance=sp_free_c,
                    max_cost_per_min_share=max_cost_per_min_sh_2b,
                )
                if zm_comp_err:
                    refuse_2b_comp(zm_comp_err, {"pair_cost_sum": pair_sum_c})
                    continue
            if bool(cfg.get("min5_post_rounding_net_ev_filter", False)):
                min5_comp_err = min5_post_rounding_net_ev_2b_refusal(
                    shares_1=sh_f,
                    shares_2=sh_m,
                    p1_1=p1_f,
                    p1_2=p1_m,
                    total_cost_usdc=tot_c_c,
                    min_pair_share_ev_roi_2b=min_share_ev_roi_c,
                )
                if min5_comp_err:
                    refuse_2b_comp(min5_comp_err, {"pair_cost_sum": pair_sum_c})
                    continue
            fee_m = taker_fee_usdc(px_m, sh_m, fee_rate)
            day_budget_left = _budget_left(event_date)
            if cost_m + fee_m > day_budget_left + 1e-9:
                refuse_2b_comp(f"daily_budget_exhausted:{day_budget_left:.2f}<{cost_m + fee_m:.2f}")
                continue
            cash_err_c = _cash_refusal(
                target_conn, now_utc=now_utc, needed=cost_m + fee_m, reserved_usdc=cash_reserved_usdc,
            )
            if cash_err_c:
                refuse_2b_comp(cash_err_c)
                continue
            leg_eval_c = {
                **base_2b_comp,
                "pair_cost_sum": pair_sum_c,
                "edge": ed_final_c,
                "adj_edge": adj_ed_final_c,
                "ask_depth_shares": take_m.get("ask_depth_shares"),
                "ask_depth_usdc": take_m.get("ask_depth_usdc"),
            }
            plan_leg_c: dict[str, Any] = {
                "schema": SCHEMA,
                "rule": RULE_VERSION,
                "rule_name": str(cfg.get("rule") or RULE),
                "lane": LANE,
                "action": ACTION_BUY,
                "execution_mode": MODE_TAKER_2B,
                "pair_group_id": pair_gid_comp,
                "pair_leg_index": 2,
                "pair_other_bucket": b_f,
                "pair_cost_sum": pair_sum_c,
                "title": TITLE,
                "station_id": station_id,
                "event_date": event_date,
                "settlement_timezone": tz_name,
                "stage": "P1",
                "bucket": b_m,
                "side": "YES",
                "token_id": tok_m,
                "execution_candidate": EXECUTION_CANDIDATE,
                "order_type": "FOK",
                "post_only": False,
                "limit_price": px_m,
                "fok_price_cap": px_m,
                "expiration": None,
                "shares": sh_m,
                "cost_usdc": cost_m,
                "fee_usdc_est": fee_m,
                "taker_fee_rate": fee_rate,
                "tick_size": market_m.get("tick_size"),
                "min_size": market_m.get("min_size"),
                "stake_usdc": target_leg2_c,
                "attempt": history["sends_by_bucket"].get(b_m, 0) + 1,
                "model_envelope_sha256": inputs.get("model_envelope_sha256"),
                "p0_root_content_sha256": inputs.get("p0_root_content_sha256"),
                **{k: leg_eval_c.get(k) for k in (
                    "seb_regime", "hours_to_settlement", "local_time", "local_hour", "evidence_hour",
                    "posterior_version", "evidence_mode", "satellite_source_mode",
                    "p0_root_checkpoint_id", "model_envelope_id", "model_decision_at_utc",
                    "mu_fut_c", "sigma_fut_c", "nu", "p1_prob", "p_seb", "p_exec",
                    "yes_bid", "yes_ask", "spread", "edge", "adj_edge",
                    "ask_depth_shares", "ask_depth_usdc", "snapshot_id", "book_source",
                    "book_observed_at", "book_age_seconds",
                )},
            }
            plan_leg_c["order_intent_id"] = f"{INTENT_PREFIX}_{content_sha256({'plan': plan_leg_c, 'at': now_utc})[:32]}"
            evaluations.append(_record(target_conn, {
                **leg_eval_c,
                "price": px_m,
                "shares": sh_m,
                "cost_usdc": cost_m,
                "fee_usdc_est": fee_m,
                "refusal": None,
                "order_intent_id": plan_leg_c["order_intent_id"],
            }))
            plans.append(plan_leg_c)
            budget_left_by_day[event_date] = day_budget_left - (cost_m + fee_m)
            cash_reserved_usdc += (cost_m + fee_m)
            continue

        if is_legacy_v1:
            sel_v1 = select_seb_edge_candidate(
                ordered_buckets=inputs["ordered_buckets"],
                p_seb=inputs["p_seb"],
                book_buckets=book["buckets"],
                hard_excluded_buckets=inputs["hard_excluded_buckets"],
                min_edge=float(cfg.get("min_edge", 0.12)),
                min_ask=float(cfg.get("min_ask", 0.08)),
                max_ask=float(cfg.get("max_ask", 0.65)),
                max_spread=float(cfg.get("max_spread", 0.05)),
            )
            c_v1 = sel_v1["candidate"]
            if c_v1 is None:
                skip(str(sel_v1["refusal"] or "no_candidate").split(":", 1)[0])
                continue
            selected = {
                **c_v1,
                "execution_mode": MODE_TAKER_1B,
                "p1": float(belief["p1"].get(c_v1["bucket"], c_v1["p_seb"])),
                "p_exec": float(belief["p_exec"].get(c_v1["bucket"], c_v1["p_seb"])),
                "seb_regime": belief["seb_regime"],
                "adj_edge": c_v1["edge"],
                "req_edge": float(cfg.get("min_edge", 0.12)),
            }
            if str(selected["bucket"]) in held_bkts:
                skip("parallel_same_bucket_held")
                continue
            if str(selected["bucket"]) in own_no_bkts:
                skip("own_no_held_same_bucket")
                continue
        else:
            sel = select_seb_bsm_p1_action(
                ordered_buckets=inputs["ordered_buckets"],
                belief=belief,
                book_buckets=book["buckets"],
                hard_excluded_buckets=inputs["hard_excluded_buckets"],
                blocked_buckets=sorted(held_bkts | set(history["exited_buckets"]) | dead_open_1b_bkts | own_no_bkts),
                local_hour=local_hour,
                settlement_unit=st_unit,
                hours_to_peak=_finite_float(inputs.get("hours_to_peak")),
                cfg=cfg,
            )
            selected = sel["selected"]
            if selected is None:
                skip(str(sel["refusal"] or "no_candidate").split(":", 1)[0])
                continue

        exec_mode = str(selected["execution_mode"])
        target_bkts_sel = (
            [str(b) for b in (selected.get("buckets") or ())]
            if exec_mode == MODE_TAKER_2B
            else ([str(selected.get("bucket"))] if selected.get("bucket") else [])
        )
        if (
            str(belief.get("min_live_bucket") or "") in target_bkts_sel
            and float(inputs.get("cooling_from_peak_c") or 0.0) < 0.15
        ):
            floor_err = observation_transit_or_stale_floor_refusal(
                canonical_conn,
                station_id=station_id,
                now_utc=now_utc,
                is_active_floor_bucket=True,
            )
            if floor_err:
                skip(floor_err)
                continue
        geom_intervals = (
            (inputs.get("geometry") or {}).get("bucket_intervals_c")
            if isinstance(inputs.get("geometry"), Mapping)
            else None
        )
        target_upper_c: float | None = None
        if isinstance(geom_intervals, Mapping):
            target_bkts = (
                list(selected.get("buckets") or ())
                if exec_mode == MODE_TAKER_2B
                else ([selected.get("bucket")] if selected.get("bucket") else [])
            )
            upper_vals: list[float] = []
            open_upper_tail = False
            for tb in target_bkts:
                iv = geom_intervals.get(str(tb))
                if not isinstance(iv, Sequence) or len(iv) < 2 or iv[1] is None:
                    open_upper_tail = True
                    break
                uv = _finite_float(iv[1])
                if uv is None:
                    open_upper_tail = True
                    break
                upper_vals.append(uv)
            if (not open_upper_tail) and upper_vals:
                target_upper_c = max(upper_vals)
        if target_upper_c is not None:
            madis_err = madis_soft_bucket_exceeded_refusal(
                canonical_conn,
                station_id=station_id,
                bucket_upper_c=target_upper_c,
                now_utc=now_utc,
            )
            if madis_err:
                skip(madis_err)
                continue
        hours_left = hours_to_settlement(event_date, as_of_utc=now_utc, settlement_timezone=tz_name)
        common_eval = {
            "action": ACTION_BUY,
            "execution_mode": exec_mode,
            "seb_regime": selected.get("seb_regime"),
            "side": "YES",
            "station_id": station_id,
            "event_date": event_date,
            "evaluated_at_utc": now_utc,
            "local_time": local_dt.isoformat(timespec="seconds"),
            "local_hour": local_hour,
            "evidence_hour": ev_hour,
            "entry_evidence_hour": ev_hour,
            "rule_version": RULE_VERSION,
            "posterior_version": inputs.get("posterior_version"),
            "settlement_timezone": tz_name,
            "hours_to_settlement": round(float(hours_left), 3),
            "evidence_mode": inputs.get("evidence_mode"),
            "satellite_source_mode": inputs.get("satellite_source_mode"),
            "p0_root_checkpoint_id": inputs.get("p0_root_checkpoint_id"),
            "model_envelope_id": inputs.get("model_envelope_id"),
            "model_decision_at_utc": inputs.get("model_decision_at_utc"),
            "mu_fut_c": inputs.get("mu_fut_c"),
            "sigma_fut_c": inputs.get("sigma_fut_c"),
            "nu": inputs.get("nu"),
            "snapshot_id": book.get("snapshot_id"),
            "book_source": book.get("book_source"),
            "book_observed_at": book.get("observed_at"),
            "book_age_seconds": book.get("age_seconds"),
            "features_json": json.dumps(
                {
                    "dedup_mode": dedup_mode,
                    "round2_reentry_reason": round2_reason,
                    "cross_lane_resonance": bool(
                        dedup_mode in {"same_bucket_resonance", "decouple_a_resonance_b"}
                        and selected.get("bucket") is not None
                        and str(selected.get("bucket")) in live_obs_held_bkts
                    ),
                    "tau": belief["tau"],
                    "alpha_seb": belief["alpha_seb"],
                    "seb_regime": belief["seb_regime"],
                    "brake_mode": belief.get("brake_mode"),
                    "brake_entropy_c": belief.get("brake_entropy_c"),
                    "p1_entropy_norm": belief.get("p1_entropy_norm"),
                    "brake_lcb_lambda": belief.get("brake_lcb_lambda"),
                    "brake_var_c0": belief.get("brake_var_c0"),
                    "brake_center_c1": belief.get("brake_center_c1"),
                    "brake_d_center": belief.get("brake_d_center"),
                    "p_peak_locked": belief.get("p_peak_locked"),
                    "peak_regime": belief.get("peak_regime"),
                    "post_pk_adv": belief.get("post_pk_adv"),
                    "req_edge": selected.get("req_edge"),
                    "hours_to_peak": inputs.get("hours_to_peak"),
                    "ask_drop_60m": selected.get("ask_drop_60m"),
                    "steady_wall_penalty": selected.get("steady_wall_penalty"),
                    "prepeak_horizon_penalty": selected.get("prepeak_horizon_penalty"),
                    "prepeak_tau_penalty": selected.get("prepeak_tau_penalty"),
                    "falling_knife_penalty": selected.get("falling_knife_penalty"),
                    "steady_kelly_floor": selected.get("steady_kelly_floor"),
                    "bayes_product_rival_ratio": selected.get("bayes_product_rival_ratio"),
                    "rad_forcing_c": inputs.get("rad_forcing_c"),
                    "wind_forcing_c": inputs.get("wind_forcing_c"),
                    "upper_air_forcing_c": inputs.get("upper_air_forcing_c"),
                    "shallow_inv_forcing_c": inputs.get("shallow_inv_forcing_c"),
                    "bucket_width_c": inputs.get("bucket_width_c"),
                    "settlement_unit": st_unit,
                    "effective_max_ask": eff_max_ask,
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
        }

        # --- Branch 1: Dual-Bucket Cover (TAKER_2B) ---
        if exec_mode == MODE_TAKER_2B:
            b1_name, b2_name = selected["buckets"]
            r1, r2 = selected["leg_rows"]
            lp1, lp2 = selected["leg_probs"]
            base_2b = {
                **common_eval,
                "bucket": f"{b1_name}+{b2_name}",
                "pair_cost_sum": selected["pair_cost_sum"],
                "p1_prob": selected["p1"],
                "p_seb": selected["p_seb"],
                "p_exec": selected["p_exec"],
                "spread": selected["spread"],
                "edge": selected["edge"],
                "adj_edge": selected["adj_edge"],
            }

            def refuse_2b(reason: str) -> None:
                key = (ACTION_BUY, ev_hour, f"{b1_name}+{b2_name}", reason.split(":", 1)[0])
                if key not in history["refusals_by_key"]:
                    row = _record(target_conn, {**base_2b, "refusal": reason})
                    evaluations.append(row)
                    history["refusals_by_key"].add(key)

            m_rows = _registry_rows(target_conn, canonical_conn, station_id=station_id, event_date=event_date)
            m1, m2 = m_rows.get(b1_name) or {}, m_rows.get(b2_name) or {}
            if not m1 or not m2:
                refuse_2b("market_missing")
                continue
            if (
                (m1.get("accepting_orders") is not None and int(m1["accepting_orders"] or 0) != 1)
                or (m2.get("accepting_orders") is not None and int(m2["accepting_orders"] or 0) != 1)
            ):
                refuse_2b("market_closed")
                continue
            tok1 = str(m1.get("yes_token") or (r1 or {}).get("token_id") or "")
            tok2 = str(m2.get("yes_token") or (r2 or {}).get("token_id") or "")
            if not tok1 or not tok2:
                refuse_2b("token_missing")
                continue

            open_orders = [
                o for o in open_buy_orders_on_station_day(target_conn, station_id, event_date)
                if str(o.get("lane")) == LANE or str(o.get("bucket")) in {b1_name, b2_name}
            ]
            if open_orders:
                refuse_2b(f"open_buy_order:{open_orders[0]['state']}")
                continue
            if max(history["sends_by_bucket"].get(b1_name, 0), history["sends_by_bucket"].get(b2_name, 0)) >= int(cfg.get("max_attempts_per_bucket", 3)):
                refuse_2b("attempt_cap_reached")
                continue
            if max(history["orders_by_bucket"].get(b1_name, 0), history["orders_by_bucket"].get(b2_name, 0)) >= int(cfg.get("max_orders_per_bucket", 8)):
                refuse_2b("order_cap_reached")
                continue
            last_unsent_2b = max(
                history["unsent_at_by_bucket"].get(b1_name) or "",
                history["unsent_at_by_bucket"].get(b2_name) or "",
            )
            if last_unsent_2b:
                try:
                    if (now - _utc(last_unsent_2b)).total_seconds() < float(cfg.get("unsent_retry_seconds", 180.0)):
                        refuse_2b("unsent_retry_cooldown")
                        continue
                except ValueError:
                    pass
            last_fok_2b = max(
                history["fok_unfilled_at_by_bucket"].get(b1_name) or "",
                history["fok_unfilled_at_by_bucket"].get(b2_name) or "",
            )
            if last_fok_2b:
                try:
                    if (now - _utc(last_fok_2b)).total_seconds() < fok_retry_sec:
                        skip("fok_retry_cooldown")
                        continue
                except ValueError:
                    pass

            min_s1 = _finite_float(m1.get("min_size")) or DEFAULT_MIN_ORDER_SHARES
            min_s2 = _finite_float(m2.get("min_size")) or DEFAULT_MIN_ORDER_SHARES
            eff_pair_stake, kelly_leg_cap_2b = resolve_kelly_leg_sizing(
                eff_edge=float(selected["adj_edge"]),
                price=float(selected["pair_cost_sum"]),
                cfg=cfg,
                fallback_stake=pair_stake,
                fallback_max_leg_notional=max_leg_2b_base,
            )
            eff_leg_cap_2b = max(max_leg_2b_base, kelly_leg_cap_2b)
            eff_pair_cap_2b = (
                max(5.5, min(7.5, round(eff_pair_stake * 1.4, 2)))
                if bool(cfg.get("kelly_sizing_enabled", False))
                else max_pair_notional
            )
            min_leg_ask_2b_cfg = max(0.01, float(_finite_float(cfg.get("pair_min_leg_ask")) or 0.04))
            sized_pair = dual_bucket_equal_payout_take(
                r1,
                r2,
                eff_pair_stake,
                tick_size_1=m1.get("tick_size"),
                tick_size_2=m2.get("tick_size"),
                min_shares_1=min_s1,
                min_shares_2=min_s2,
                walk_ticks=walk_ticks,
                max_pair_cost=(0.99 if bool(cfg.get("enable_zero_magic_2b_v_bracket", False)) else float(cfg.get("max_pair_cost_2b", 0.85))),
                min_leg_ask=min_leg_ask_2b_cfg,
                min_leg_depth_usdc=min_depth,
                max_leg_notional_usdc=eff_leg_cap_2b,
                max_pair_notional_usdc=eff_pair_cap_2b,
            )
            if sized_pair.get("refusal"):
                refuse_2b(str(sized_pair["refusal"]))
                continue

            # Post-walk confirm & spread-adjusted Kelly edge re-check
            pure_p1_2b = is_pure_p1_mode(belief=belief, cfg=cfg)
            walked_csum_2b = float(sized_pair["pair_cost_sum"])
            min_confirm_2b = float(cfg.get("min_model_confirm_edge", 0.04))
            p1_sum_2b = float(lp1["p1"]) + float(lp2["p1"])
            ps_sum_2b = float(lp1["p_seb"]) + float(lp2["p_seb"])
            pe_sum_2b = float(lp1["p_exec"]) + float(lp2["p_exec"])
            if p1_sum_2b < walked_csum_2b + min_confirm_2b - 1e-9 or ((not pure_p1_2b) and ps_sum_2b < walked_csum_2b + min_confirm_2b - 1e-9):
                refuse_2b(
                    f"{'pair_p1_unconfirmed_after_walk' if pure_p1_2b else 'pair_dual_model_unconfirmed_after_walk'}:{walked_csum_2b:.3f}"
                )
                continue
            sp_pen_2b = float(cfg.get("spread_penalty_k", 0.35))
            sp_free_2b = float(cfg.get("spread_free_allowance", 0.04))
            sp_sum_2b = float(_finite_float(selected.get("spread")) or 0.0)
            adj_ed_2b_walk = round(pe_sum_2b - walked_csum_2b - sp_pen_2b * max(0.0, sp_sum_2b - 2.0 * sp_free_2b), 6)
            steady_kf_2b = max(0.0, float(_finite_float(cfg.get("steady_min_kelly_f")) or 0.0))
            req_2b_walk = (
                round(steady_kf_2b * max(0.0, 1.0 - walked_csum_2b), 6)
                if steady_kf_2b > 0.0
                else float(selected.get("req_edge") or 0.085)
            )
            if adj_ed_2b_walk < req_2b_walk - 1e-9:
                refuse_2b(f"pair_adj_edge_low_after_walk:{adj_ed_2b_walk:.3f}<{req_2b_walk:.3f}")
                continue

            # Exact share-weighted expected ROI check for independent leg shares (q1 != q2)
            min_share_ev_roi = float(cfg.get("min_pair_share_ev_roi_2b", 0.06))
            if min_share_ev_roi > 0.0:
                q1_s = float(sized_pair["legs"][0]["shares"])
                q2_s = float(sized_pair["legs"][1]["shares"])
                tot_c_s = float(sized_pair["total_cost_usdc"])
                ev_p1_2b = q1_s * float(lp1["p1"]) + q2_s * float(lp2["p1"])
                ev_ps_2b = q1_s * float(lp1["p_seb"]) + q2_s * float(lp2["p_seb"])
                ev_min_2b = ev_p1_2b if pure_p1_2b else min(ev_p1_2b, ev_ps_2b)
                if tot_c_s > 0.0 and ev_min_2b < tot_c_s * (1.0 + min_share_ev_roi) - 1e-9:
                    refuse_2b(f"pair_share_ev_low:{ev_min_2b / tot_c_s - 1.0:+.3f}<{min_share_ev_roi:+.3f}")
                    continue
            if bool(cfg.get("enable_zero_magic_2b_v_bracket", False)):
                px1_w = float(sized_pair["legs"][0]["limit_price"])
                px2_w = float(sized_pair["legs"][1]["limit_price"])
                if px1_w > eff_max_ask + 1e-9 or px2_w > eff_max_ask + 1e-9:
                    refuse_2b(f"pair_leg_above_max_ask_after_walk:{max(px1_w, px2_w):.3f}>{eff_max_ask:.3f}")
                    continue
                zm_2b_err = post_rounding_2b_conditional_kelly_refusal(
                    shares_1=float(sized_pair["legs"][0]["shares"]),
                    shares_2=float(sized_pair["legs"][1]["shares"]),
                    pe_1=float(lp1["p_exec"]),
                    pe_2=float(lp2["p_exec"]),
                    total_cost_usdc=float(sized_pair["total_cost_usdc"]),
                    spread_sum=sp_sum_2b,
                    steady_min_kelly_f=steady_kf_2b,
                    spread_penalty_k=sp_pen_2b,
                    spread_free_allowance=sp_free_2b,
                    max_cost_per_min_share=max_cost_per_min_sh_2b,
                )
                if zm_2b_err:
                    refuse_2b(zm_2b_err)
                    continue
            if bool(cfg.get("min5_post_rounding_net_ev_filter", False)):
                min5_2b_err = min5_post_rounding_net_ev_2b_refusal(
                    shares_1=float(sized_pair["legs"][0]["shares"]),
                    shares_2=float(sized_pair["legs"][1]["shares"]),
                    p1_1=float(lp1["p1"]),
                    p1_2=float(lp2["p1"]),
                    total_cost_usdc=float(sized_pair["total_cost_usdc"]),
                    min_pair_share_ev_roi_2b=min_share_ev_roi,
                )
                if min5_2b_err:
                    refuse_2b(min5_2b_err)
                    continue

            leg_specs = [
                (b1_name, b2_name, tok1, m1, lp1, sized_pair["legs"][0]),
                (b2_name, b1_name, tok2, m2, lp2, sized_pair["legs"][1]),
            ]
            # Send thinner ask-depth leg first so an unfilled thin leg aborts cleanly before spending leg 2
            leg_specs.sort(key=lambda item: float(item[5].get("ask_depth_usdc") or 0.0))

            total_cost = sum(float(x[5]["cost_usdc"]) for x in leg_specs)
            total_fee = sum(taker_fee_usdc(float(x[5]["limit_price"]), float(x[5]["shares"]), fee_rate) for x in leg_specs)
            day_budget_left = _budget_left(event_date)
            if total_cost + total_fee > day_budget_left + 1e-9:
                refuse_2b(f"daily_budget_exhausted:{day_budget_left:.2f}<{total_cost + total_fee:.2f}")
                continue
            cash_err = _cash_refusal(
                target_conn, now_utc=now_utc, needed=total_cost + total_fee, reserved_usdc=cash_reserved_usdc,
            )
            if cash_err:
                refuse_2b(cash_err)
                continue

            pair_gid = f"{INTENT_PREFIX}_pair_" + content_sha256({
                "station": station_id, "day": event_date, "ev": ev_hour,
                "buckets": [b1_name, b2_name], "at": now_utc,
            })[:24]
            for leg_i, (bkt, other_bkt, tok, mkt, lprob, lsz) in enumerate(leg_specs, start=1):
                px = float(lsz["limit_price"])
                sh = float(lsz["shares"])
                cst = float(lsz["cost_usdc"])
                fee = taker_fee_usdc(px, sh, fee_rate)
                leg_eval = {
                    **common_eval,
                    "pair_group_id": pair_gid,
                    "pair_leg_index": leg_i,
                    "pair_other_bucket": other_bkt,
                    "pair_cost_sum": sized_pair["pair_cost_sum"],
                    "bucket": bkt,
                    "p1_prob": round(float(lprob["p1"]), 6),
                    "p_seb": round(float(lprob["p_seb"]), 6),
                    "p_exec": round(float(lprob["p_exec"]), 6),
                    "yes_bid": lprob["bid"],
                    "yes_ask": lprob["ask"],
                    "spread": lprob["spread"],
                    "edge": selected["edge"],
                    "adj_edge": selected["adj_edge"],
                    "ask_depth_shares": lsz.get("ask_depth_shares"),
                    "ask_depth_usdc": lsz.get("ask_depth_usdc"),
                }
                plan_leg: dict[str, Any] = {
                    "schema": SCHEMA,
                    "rule": RULE_VERSION,
                    "rule_name": str(cfg.get("rule") or RULE),
                    "lane": LANE,
                    "action": ACTION_BUY,
                    "execution_mode": MODE_TAKER_2B,
                    "pair_group_id": pair_gid,
                    "pair_leg_index": leg_i,
                    "pair_other_bucket": other_bkt,
                    "pair_cost_sum": sized_pair["pair_cost_sum"],
                    "title": TITLE,
                    "station_id": station_id,
                    "event_date": event_date,
                    "settlement_timezone": tz_name,
                    "stage": "P1",
                    "bucket": bkt,
                    "side": "YES",
                    "token_id": tok,
                    "execution_candidate": EXECUTION_CANDIDATE,
                    "order_type": "FOK",
                    "post_only": False,
                    "limit_price": px,
                    "fok_price_cap": px,
                    "expiration": None,
                    "shares": sh,
                    "cost_usdc": cst,
                    "fee_usdc_est": fee,
                    "taker_fee_rate": fee_rate,
                    "tick_size": mkt.get("tick_size"),
                    "min_size": mkt.get("min_size"),
                    "stake_usdc": pair_stake,
                    "attempt": history["sends_by_bucket"].get(bkt, 0) + 1,
                    "model_envelope_sha256": inputs.get("model_envelope_sha256"),
                    "p0_root_content_sha256": inputs.get("p0_root_content_sha256"),
                    **{k: leg_eval.get(k) for k in (
                        "seb_regime", "hours_to_settlement", "local_time", "local_hour", "evidence_hour",
                        "posterior_version", "evidence_mode", "satellite_source_mode",
                        "p0_root_checkpoint_id", "model_envelope_id", "model_decision_at_utc",
                        "mu_fut_c", "sigma_fut_c", "nu", "p1_prob", "p_seb", "p_exec",
                        "yes_bid", "yes_ask", "spread", "edge", "adj_edge",
                        "ask_depth_shares", "ask_depth_usdc", "snapshot_id", "book_source",
                        "book_observed_at", "book_age_seconds",
                    )},
                }
                plan_leg["order_intent_id"] = f"{INTENT_PREFIX}_{content_sha256({'plan': plan_leg, 'at': now_utc})[:32]}"
                evaluations.append(_record(target_conn, {
                    **leg_eval,
                    "price": px,
                    "shares": sh,
                    "cost_usdc": cst,
                    "fee_usdc_est": fee,
                    "refusal": None,
                    "order_intent_id": plan_leg["order_intent_id"],
                }))
                plans.append(plan_leg)
            budget_left_by_day[event_date] = day_budget_left - (total_cost + total_fee)
            cash_reserved_usdc += (total_cost + total_fee)
            continue

        # --- Branch 2: Single-Bucket TAKER_1B or Dominant-Mode MAKER_1B ---
        bucket = str(selected["bucket"])
        base_1b: dict[str, Any] = {
            **common_eval,
            "bucket": bucket,
            "p1_prob": round(float(selected["p1"]), 6),
            "p_seb": round(float(selected["p_seb"]), 6),
            "p_exec": round(float(selected["p_exec"]), 6),
            "yes_bid": selected.get("best_bid"),
            "yes_ask": selected.get("best_ask"),
            "yes_mid": selected.get("mid"),
            "spread": selected.get("spread"),
            "edge": selected.get("edge"),
            "adj_edge": selected.get("adj_edge"),
        }

        def refuse_1b(reason: str, extra: Mapping[str, Any] | None = None) -> None:
            key = (ACTION_BUY, ev_hour, bucket, reason.split(":", 1)[0])
            if key not in history["refusals_by_key"]:
                row = _record(target_conn, {**base_1b, **dict(extra or {}), "refusal": reason})
                evaluations.append(row)
                history["refusals_by_key"].add(key)

        market = _registry_rows(
            target_conn, canonical_conn, station_id=station_id, event_date=event_date, outcome=bucket
        ).get(bucket) or {}
        if not market:
            refuse_1b("market_missing")
            continue
        if market.get("accepting_orders") is not None and int(market["accepting_orders"] or 0) != 1:
            refuse_1b("market_closed")
            continue
        token = str(market.get("yes_token") or (selected.get("book_row") or {}).get("token_id") or "")
        if not token:
            refuse_1b("token_missing")
            continue

        open_orders = [
            o for o in open_buy_orders_on_station_day(target_conn, station_id, event_date)
            if not rests_on_another_bucket(o, bucket, own_lane=LANE)
            and (str(o.get("lane")) == LANE or str(o.get("bucket")) == bucket)
        ]
        if open_orders:
            refuse_1b(f"open_buy_order:{open_orders[0]['state']}")
            continue

        sends = history["sends_by_bucket"].get(bucket, 0)
        if sends >= int(cfg.get("max_attempts_per_bucket", 3)):
            refuse_1b("attempt_cap_reached")
            continue
        if history["orders_by_bucket"].get(bucket, 0) >= int(cfg.get("max_orders_per_bucket", 8)):
            refuse_1b("order_cap_reached")
            continue
        last_unsent = history["unsent_at_by_bucket"].get(bucket)
        if last_unsent:
            try:
                if (now - _utc(last_unsent)).total_seconds() < float(cfg.get("unsent_retry_seconds", 180.0)):
                    refuse_1b("unsent_retry_cooldown")
                    continue
            except ValueError:
                pass
        last_fok = history["fok_unfilled_at_by_bucket"].get(bucket)
        if last_fok:
            try:
                if (now - _utc(last_fok)).total_seconds() < fok_retry_sec:
                    skip("fok_retry_cooldown")
                    continue
            except ValueError:
                pass

        min_shares = _finite_float(market.get("min_size")) or DEFAULT_MIN_ORDER_SHARES
        is_maker = exec_mode == MODE_MAKER_1B
        size_extra: dict[str, Any] = {}

        if is_maker:
            gtd_sec = max(GTD_MIN_HORIZON_SECONDS, int(cfg.get("maker_gtd_seconds", 900)))
            max_exp_sec = max(0, int(float(hours_left) * 3600.0) - 60)
            if max_exp_sec < GTD_MIN_HORIZON_SECONDS:
                refuse_1b("maker_horizon_too_short")
                continue
            eff_gtd = min(gtd_sec, max_exp_sec)
            expiration = int(now.timestamp()) + eff_gtd
            mk_sized = size_dominant_maker_quote(
                selected["book_row"],
                stake,
                p_exec_val=float(selected["p_exec"]),
                tick_size=market.get("tick_size"),
                min_shares=min_shares,
                min_maker_edge=float(cfg.get("min_maker_edge", 0.20)),
                min_maker_bid=float(cfg.get("min_maker_bid", 0.25)),
                max_maker_bid=float(cfg.get("max_maker_bid", 0.62)),
                min_maker_spread=float(cfg.get("min_maker_spread", 0.08)),
                max_leg_notional_usdc=scope_max_leg_notional,
            )
            if mk_sized.get("refusal"):
                refuse_1b(str(mk_sized["refusal"]))
                continue
            price = float(mk_sized["limit_price"])
            shares = float(mk_sized["shares"])
            cost = float(mk_sized["cost_usdc"])
            fee = 0.0
            exec_cand = MAKER_EXECUTION_CANDIDATE
            ord_type = "GTD"
            post_only = True
            fok_cap = None
        else:
            req_e = float(selected.get("req_edge") or 0.08)
            wall_pen_1b = max(0.0, float(_finite_float(selected.get("steady_wall_penalty")) or 0.0))
            h2p_pen_1b = max(0.0, float(_finite_float(selected.get("prepeak_horizon_penalty")) or 0.0))
            fk_pen_1b = max(0.0, float(_finite_float(selected.get("falling_knife_penalty")) or 0.0))
            adj_ed_1b = _finite_float(selected.get("adj_edge"))
            kelly_eff_edge_1b = (
                (adj_ed_1b - wall_pen_1b - h2p_pen_1b - fk_pen_1b) if adj_ed_1b is not None else None
            )
            sp_pen_1b = float(cfg.get("spread_penalty_k", 0.35))
            sp_free_1b = float(cfg.get("spread_free_allowance", 0.04))
            sp_val_1b = _finite_float(selected.get("spread"))
            sp_cost_1b = round(sp_pen_1b * max(0.0, sp_val_1b - sp_free_1b), 6) if sp_val_1b is not None else 0.0
            pure_p1_1b = is_pure_p1_mode(belief=belief, cfg=cfg)
            min_confirm_1b = float(cfg.get("min_model_confirm_edge", 0.04))
            confirm_cap_1b = (
                round(float(selected["p1"]) - min_confirm_1b, 6)
                if pure_p1_1b
                else round(min(float(selected["p1"]), float(selected["p_seb"])) - min_confirm_1b, 6)
            )
            max_buy_cap = min(eff_max_ask, round(float(selected["p_exec"]) - req_e - sp_cost_1b, 6), confirm_cap_1b)
            target_stake_1b, hard_cap_1b = resolve_kelly_leg_sizing(
                eff_edge=kelly_eff_edge_1b,
                price=_finite_float(selected.get("best_ask")),
                cfg=cfg,
                fallback_stake=stake,
                fallback_max_leg_notional=scope_max_leg_notional,
            )
            if bool(cfg.get("kelly_sizing_enabled", False)):
                try:
                    feat_obj = json.loads(str(base_1b.get("features_json") or "{}"))
                except ValueError:
                    feat_obj = {}
                feat_obj["kelly_sizing_enabled"] = True
                feat_obj["kelly_target_stake_usdc"] = target_stake_1b
                feat_obj["kelly_max_leg_notional_usdc"] = hard_cap_1b
                base_1b["features_json"] = json.dumps(feat_obj, ensure_ascii=False, sort_keys=True)
            sized = small_stake_taker_take(
                selected["book_row"],
                target_stake_1b,
                tick_size=market.get("tick_size"),
                min_shares=min_shares,
                walk_ticks=walk_ticks,
                min_ask_depth_usdc=min_depth,
                max_leg_notional_usdc=hard_cap_1b,
                max_price_cap=max_buy_cap,
                walk_only_when_needed=True,
            )
            size_extra = {
                "ask_depth_shares": sized.get("ask_depth_shares"),
                "ask_depth_usdc": sized.get("ask_depth_usdc"),
            }
            if sized.get("refusal"):
                refuse_1b(str(sized["refusal"]), size_extra)
                continue
            price = float(sized["limit_price"])
            min_confirm_1b = float(cfg.get("min_model_confirm_edge", 0.04))
            if float(selected["p1"]) < price + min_confirm_1b - 1e-9 or ((not pure_p1_1b) and float(selected["p_seb"]) < price + min_confirm_1b - 1e-9):
                refuse_1b(
                    f"{'p1_confirm_failed_after_walk' if pure_p1_1b else 'dual_model_confirm_failed_after_walk'}:{price:.3f}",
                    size_extra,
                )
                continue
            adj_ed_walk_1b = round(float(selected["p_exec"]) - price - sp_cost_1b, 6)
            if adj_ed_walk_1b < req_e - 1e-9:
                refuse_1b(f"adj_edge_below_req_after_walk:{adj_ed_walk_1b:.3f}<{req_e:.3f}", size_extra)
                continue
            shares = float(sized["shares"])
            cost = float(sized["cost_usdc"])
            if bool(cfg.get("min5_post_rounding_net_ev_filter", False)):
                min5_1b_err = min5_post_rounding_net_ev_1b_refusal(
                    shares=shares,
                    cost_usdc=cost,
                    p_exec=float(selected["p_exec"]),
                    p1=float(selected["p1"]),
                    req_edge=req_e,
                    spread=sp_val_1b,
                    spread_penalty_k=sp_pen_1b,
                    spread_free_allowance=sp_free_1b,
                    min_model_confirm_edge=min_confirm_1b,
                )
                if min5_1b_err:
                    refuse_1b(min5_1b_err, size_extra)
                    continue
            fee = taker_fee_usdc(price, shares, fee_rate)
            exec_cand = EXECUTION_CANDIDATE
            ord_type = "FOK"
            post_only = False
            fok_cap = price
            expiration = None

        day_budget_left = _budget_left(event_date)
        if cost + fee > day_budget_left + 1e-9:
            refuse_1b(f"daily_budget_exhausted:{day_budget_left:.2f}<{cost + fee:.2f}", size_extra)
            continue
        cash_err = _cash_refusal(
            target_conn, now_utc=now_utc, needed=cost + fee, reserved_usdc=cash_reserved_usdc,
        )
        if cash_err:
            refuse_1b(cash_err, size_extra)
            continue

        plan: dict[str, Any] = {
            "schema": SCHEMA,
            "rule": RULE_VERSION,
            "rule_name": str(cfg.get("rule") or RULE),
            "lane": LANE,
            "action": ACTION_BUY,
            "execution_mode": exec_mode,
            "pair_group_id": None,
            "title": TITLE,
            "station_id": station_id,
            "event_date": event_date,
            "settlement_timezone": tz_name,
            "stage": "P1",
            "bucket": bucket,
            "side": "YES",
            "token_id": token,
            "execution_candidate": exec_cand,
            "order_type": ord_type,
            "post_only": post_only,
            "limit_price": price,
            "fok_price_cap": fok_cap,
            "expiration": expiration,
            "shares": shares,
            "cost_usdc": cost,
            "fee_usdc_est": fee,
            "taker_fee_rate": (0.0 if post_only else fee_rate),
            "tick_size": market.get("tick_size"),
            "min_size": market.get("min_size"),
            "stake_usdc": (stake if is_maker else target_stake_1b),
            "attempt": sends + 1,
            "model_envelope_sha256": inputs.get("model_envelope_sha256"),
            "p0_root_content_sha256": inputs.get("p0_root_content_sha256"),
            **{
                k: base_1b.get(k)
                for k in (
                    "seb_regime", "hours_to_settlement", "local_time", "local_hour", "evidence_hour",
                    "posterior_version", "evidence_mode", "satellite_source_mode",
                    "p0_root_checkpoint_id", "model_envelope_id", "model_decision_at_utc",
                    "mu_fut_c", "sigma_fut_c", "nu", "p1_prob", "p_seb", "p_exec",
                    "yes_bid", "yes_ask", "yes_mid", "spread", "edge", "adj_edge",
                    "snapshot_id", "book_source", "book_observed_at", "book_age_seconds",
                )
            },
            **size_extra,
        }
        plan["order_intent_id"] = f"{INTENT_PREFIX}_{content_sha256({'plan': plan, 'at': now_utc})[:32]}"
        evaluations.append(_record(target_conn, {
            **base_1b,
            **size_extra,
            "price": price,
            "shares": shares,
            "cost_usdc": cost,
            "fee_usdc_est": fee,
            "refusal": None,
            "order_intent_id": plan["order_intent_id"],
        }))
        budget_left_by_day[event_date] = day_budget_left - (cost + fee)
        cash_reserved_usdc += (cost + fee)
        plans.append(plan)

    return {
        "plans": plans,
        "evaluations": evaluations,
        "skipped": skipped,
    }


_LAST_PAUSED_RING_WARM_MONO: float = 0.0
_LAST_PAUSED_RING_WARM_KEY: str = ""


def _warm_live_ws_ask_ring_readonly(
    target_conn: sqlite3.Connection,
    *,
    ws_manifest_path: Any,
    now_utc: str,
    lookback_days: int = 1,
) -> int:
    """Read-only official WS best-ask ring warm-up while LIVE PAUSED (zero SQLite writes, zero orders)."""
    global _LAST_PAUSED_RING_WARM_MONO, _LAST_PAUSED_RING_WARM_KEY
    try:
        key = f"{ws_manifest_path or 'default'}|{now_utc[:16]}"
        now_m = time.monotonic()
        if (
            ws_manifest_path is None
            and _LAST_PAUSED_RING_WARM_KEY == key
            and (now_m - _LAST_PAUSED_RING_WARM_MONO) < 40.0
        ):
            return 0
        root = _ws_manifest_root(ws_manifest_path)
        if not isinstance(root, Mapping):
            return 0
        _LAST_PAUSED_RING_WARM_MONO = now_m
        _LAST_PAUSED_RING_WARM_KEY = key
        scopes: list[tuple[str, str]] = []
        seen_scopes: set[tuple[str, str]] = set()
        # ``live_ws_snapshot`` immediately returns None for any scope absent from
        # ``root["scope_manifests"]``, so iterating ``scope_manifests`` directly
        # warms the exact identical set of live scopes without a 1.2s scan across
        # ``basket_probability_envelope``.
        for raw_key in (root.get("scope_manifests") or {}):
            if isinstance(raw_key, str) and "|" in raw_key:
                st, ev_d = raw_key.split("|", 1)
                if st and ev_d and (st, ev_d) not in seen_scopes:
                    seen_scopes.add((st, ev_d))
                    scopes.append((st, ev_d))
        warmed = 0
        for st, ev_d in scopes:
            try:
                snap = live_ws_snapshot(
                    target_conn,
                    root,
                    station_id=st,
                    event_date=ev_d,
                    now_utc=now_utc,
                    include_listing_days=True,
                )
                if snap is not None:
                    warmed += 1
            except Exception:  # noqa: BLE001
                continue
        return warmed
    except Exception:  # noqa: BLE001
        return 0


def execute_seb_edge_stop(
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
    position_reader: PositionReader | None = None,
    cancel_client: Any = None,
    only_scopes: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Run one pass of ``seb_edge_stop`` v2: sync/cancel resting Makers -> Stop-Loss -> Entries."""
    paused = pause_flag_path is not None and pause_flag_path.exists()
    stopped = (
        "live_paused" if paused
        else "live_intent_disarmed" if not lane_orders.live_intent_armed()
        else None
    )
    if stopped:
        if ws_manifest_path is not None or pause_flag_path == PAUSE_FLAG_PATH:
            cfg_paused = {**SEB_EDGE_STOP_DEFAULT_SETTINGS, **dict(settings or lane_settings(LANE))}
            if cfg_paused.get("enabled") is True and cfg_paused.get("live_ws_book", True) is True:
                _warm_live_ws_ask_ring_readonly(
                    target_conn,
                    ws_manifest_path=ws_manifest_path,
                    now_utc=now_utc,
                    lookback_days=int(cfg_paused.get("lookback_days", 1)),
                )
        return {
            "schema": "seb_edge_stop_lane_receipt_v1",
            "lane": LANE,
            "title": TITLE,
            "state": stopped,
            "evaluated": 0,
            "planned": 0,
            "submitted": 0,
            "filled": 0,
            "resting_synced": 0,
            "maker_cancelled": [],
            "stop_loss": {"checked": 0, "triggered": 0, "submitted": 0, "filled": 0},
        }
    cfg = {**SEB_EDGE_STOP_DEFAULT_SETTINGS, **dict(settings or lane_settings(LANE))}
    if cfg.get("enabled") is not True:
        return {
            "schema": "seb_edge_stop_lane_receipt_v1",
            "lane": LANE,
            "title": TITLE,
            "state": "lane_paused",
            "evaluated": 0,
            "planned": 0,
            "submitted": 0,
            "filled": 0,
            "resting_synced": 0,
            "maker_cancelled": [],
            "stop_loss": {"checked": 0, "triggered": 0, "submitted": 0, "filled": 0},
        }
    if str(cfg.get("rule")) not in ACCEPTED_RULES:
        raise ValueError(f"seb_edge_stop_rule_unknown:{cfg.get('rule')}")

    ensure_lane_schema(target_conn)
    cycles_settled = settle_stuck_lane_cycles(target_conn)
    resting_synced = _sync_resting_evaluations(target_conn, now_utc=now_utc)
    gate = admission or (lambda station, conn: live_station_admission(station, conn=conn))
    live = cfg.get("live_ws_book", True) is True
    manifest: dict[str, Any] = {}

    def manifest_root() -> Mapping[str, Any] | None:
        if "root" not in manifest:
            manifest["root"] = _ws_manifest_root(ws_manifest_path) if live else None
        return manifest["root"]

    # Always keep the bounded live-WS ask/mid ring warm across all active scopes,
    # even during active live trading (throttled internally to >=40s), so early-morning
    # and US-F scopes never enter cold-start blind to falling-knife price drops.
    if live and (ws_manifest_path is not None or pause_flag_path == PAUSE_FLAG_PATH):
        _warm_live_ws_ask_ring_readonly(
            target_conn,
            ws_manifest_path=ws_manifest_path,
            now_utc=now_utc,
            lookback_days=int(cfg.get("lookback_days", 1)),
        )

    reader = _reader_for_cfg(cfg, read_inputs)
    pos_reader = position_reader or default_position_reader

    # Step 0: Immediately cancel resting GTD Maker orders whose bucket died or lost edge.
    maker_cancelled = _cancel_invalidated_maker_orders(
        target_conn,
        now_utc=now_utc,
        cfg=cfg,
        read_inputs=reader,
        cancel_client=cancel_client,
        only_scopes=only_scopes,
    )

    # Step A: Active dual-model physical-invalidation stop-loss on own losing positions.
    stop_res = _run_stop_loss_pass(
        target_conn,
        canonical_conn,
        now_utc=now_utc,
        cfg=cfg,
        manifest_root=manifest_root,
        transport=transport,
        live_submit_authorized=live_submit_authorized,
        read_inputs=reader,
        position_reader=pos_reader,
        cancel_client=cancel_client,
        only_scopes=only_scopes,
    )

    # Step B: Mode-Anchored SEB-BSM x P1 hybrid entries (TAKER_1B / TAKER_2B / MAKER_1B).
    planned = plan_seb_edge_stop(
        target_conn,
        canonical_conn,
        now_utc=now_utc,
        cfg=cfg,
        gate=gate,
        manifest_root=manifest_root,
        read_inputs=reader,
        only_scopes=only_scopes,
    )
    receipts: list[dict[str, Any]] = []
    aborted_pairs: set[str] = set()
    submitted = filled = 0

    for plan in planned["plans"]:
        pair_gid = plan.get("pair_group_id")
        if pair_gid and str(pair_gid) in aborted_pairs:
            abort_meta = {
                "state": "aborted",
                "event_type": "PAIR_ABORTED_FIRST_LEG_UNFILLED",
                "reason": "pair_aborted_first_leg_unfilled",
                "matched_size": 0.0,
                "matched_notional_usdc": 0.0,
                "exchange_post_started": False,
                "at": now_utc,
            }
            target_conn.execute(
                f"UPDATE {EVALUATION_TABLE} SET sent=0, filled_shares=0, refusal=?, send_json=?"
                " WHERE order_intent_id=?",
                (
                    "pair_aborted_first_leg_unfilled",
                    json.dumps(abort_meta, ensure_ascii=False, sort_keys=True),
                    plan["order_intent_id"],
                ),
            )
            receipts.append({
                "action": ACTION_BUY,
                "execution_mode": plan.get("execution_mode"),
                "station_id": plan["station_id"],
                "event_date": plan["event_date"],
                "bucket": plan["bucket"],
                "order_intent_id": plan["order_intent_id"],
                **abort_meta,
            })
            continue

        is_maker = bool(plan.get("post_only"))
        details = {
            "schema": "seb_edge_stop_lane_decision_v2",
            "lane": LANE,
            "title": TITLE,
            "rule": plan["rule"],
            "decision_signature": {"stage": "P1", "lane": LANE, "rule": plan["rule"]},
            "forward_evidence_binding": {
                "decision_at_utc": now_utc,
                "probability_stage": "P1",
                "probability_decision_at_utc": plan.get("model_decision_at_utc"),
                "probability_artifact_sha256": plan.get("model_envelope_sha256"),
                "probability_envelope_id": plan.get("model_envelope_id"),
                "p0_root_envelope_id": plan.get("p0_root_checkpoint_id"),
                "ws_snapshot_id": plan["snapshot_id"],
            },
            "plan": plan,
        }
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
        send_meta = {
            "state": entry.get("state"),
            "event_type": entry.get("event_type"),
            "reason": entry.get("reason"),
            "matched_size": matched,
            "matched_notional_usdc": float(entry.get("matched_notional_usdc") or 0.0),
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
                json.dumps(send_meta, ensure_ascii=False, sort_keys=True),
                plan["order_intent_id"],
            ),
        )
        receipts.append({
            "action": ACTION_BUY,
            "execution_mode": plan.get("execution_mode"),
            "seb_regime": plan.get("seb_regime"),
            "station_id": plan["station_id"],
            "event_date": plan["event_date"],
            "evidence_hour": plan["evidence_hour"],
            "bucket": plan["bucket"],
            "p1_prob": plan.get("p1_prob"),
            "p_seb": plan.get("p_seb"),
            "p_exec": plan.get("p_exec"),
            "edge": plan.get("edge"),
            "adj_edge": plan.get("adj_edge"),
            "spread": plan.get("spread"),
            "price": plan["limit_price"],
            "shares": plan["shares"],
            "order_intent_id": plan["order_intent_id"],
            **send_meta,
        })

    return {
        "schema": "seb_edge_stop_lane_receipt_v1",
        "lane": LANE,
        "title": TITLE,
        "rule": RULE_VERSION,
        "state": "ok",
        "settings": cfg,
        "evaluated": len(planned["evaluations"]),
        "planned": len(planned["plans"]),
        "submitted": submitted,
        "filled": filled,
        "skipped": planned["skipped"],
        "refusals": sorted({str(e["refusal"]) for e in planned["evaluations"] if e.get("refusal")}),
        "cycles_settled": cycles_settled,
        "resting_synced": resting_synced,
        "maker_cancelled": maker_cancelled,
        "stop_loss": stop_res,
        "receipts": receipts,
    }


__all__ = [
    "ACCEPTED_RULES",
    "ACTION_BUY",
    "ACTION_SELL_STOP",
    "ACTION_SELL_TP",
    "BRAKE_MODE_LCB_VAR",
    "BRAKE_MODE_LEGACY_DISAGREE_K",
    "BRAKE_MODE_P1_ENTROPY",
    "CERTAIN_WIN_RECYCLE_FRICTION_PER_SHARE",
    "EVALUATION_TABLE",
    "EXECUTION_CANDIDATE",
    "INTENT_PREFIX",
    "LANE",
    "MAKER_EXECUTION_CANDIDATE",
    "MODE_MAKER_1B",
    "MODE_TAKER_1B",
    "MODE_TAKER_2B",
    "REGIME_LOCK_CAP",
    "REGIME_STEADY",
    "REGIME_SURGE_SWING",
    "RULE",
    "RULE_VERSION",
    "SCHEMA",
    "STOP_POLICY_DUAL_MODEL_MID",
    "STOP_POLICY_P1_MID",
    "TITLE",
    "check_mode_inversion_1b_bayes_kelly_bypass",
    "check_zero_magic_2b_v_bracket",
    "classify_seb_bsm_regime",
    "compute_live_bayes_posterior_map",
    "compute_pure_seb_probabilities",
    "compute_seb_bsm_p1_joint_belief",
    "detect_mode_inversion_1b",
    "ensure_lane_schema",
    "evaluate_overpriced_take_profit",
    "evaluate_stop_loss_mid",
    "execute_seb_edge_stop",
    "is_pure_p1_mode",
    "lane_cost_today",
    "low_price_falling_knife_penalty",
    "min5_post_rounding_net_ev_1b_refusal",
    "min5_post_rounding_net_ev_2b_refusal",
    "open_peak_edge_floor",
    "plan_seb_edge_stop",
    "resolve_2b_notional_caps",
    "post_rounding_2b_conditional_kelly_refusal",
    "prepeak_horizon_penalty",
    "prepeak_solar_tau_penalty",
    "regime_required_edge",
    "select_seb_bsm_p1_action",
    "select_seb_edge_candidate",
    "size_dominant_maker_quote",
    "solar_tau_entry_refusal",
    "steady_ask_depth_wall_penalty",
    "steady_min_kelly_edge_floor",
]
