"""Compile activated calibrated native-member ensembles into P0 packets."""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Callable, Any
from zoneinfo import ZoneInfo

from .contracts import (
    MIN_USABLE_FRESHNESS_SECONDS,
    ContractError,
    ProbabilityEnvelope,
    assert_mintable_freshness_window,
    content_sha256,
)

# Weight-zero tolerance for provisional riders; matches the kernel's EPS.
EPS = 1e-9
from .atomic_ledger import note_ledger_span
from .station_registry import station_coordinates
from .station_season import station_season_bin
from .center_width_calibration import (
    F_FAR_TAIL_METHOD_TAG,
    FAR_PEAK_CEILING_METHOD_TAG,
    is_f_ladder,
    served_bucket_axis,
)
from .center_width_store import (
    CENTER_WIDTH_METHOD_TAG,
    STATION_WIDTH_METHOD_TAG,
    load_center_width,
    load_center_width_floor,
    load_center_width_slices,
    load_center_width_mode_shoulder,
    load_center_width_tiers,
    load_station_width,
    pinned_center_width_sha,
    pinned_station_width_sha,
)
from .cross_consensus import (
    CONSENSUS_BRIDGE_METHOD_TAG,
    RADIATION_SHIFT_METHOD_TAG,
    pinned_radiation_shift_sigmas,
    served_radiation_shift_sigmas,
    distribution_sigma_c,
    forecast_clearness_shift_sigma,
    SYNOPTIC_COOLING_METHOD_TAG,
    apply_neighbour_direction_tilt,
    neighbour_direction_serves,
    forecast_radiation_shift_sigma,
    bridged_cross_probability,
)
from .fusion_blend import overlay_system_weights
from .deterministic_feature_correction import (
    shadow_receipt as deterministic_feature_shadow_receipt,
)
from . import p0_ngr
from .stable_pool import (
    P0_MEMBERSHIP_MODE,
    P0_MEMBERSHIP_MODE_STABLE_POOL,
    STABLE_POOL_WEIGHT_RULE,
)
from .settlement_time import hours_to_settlement_if_known
from .spread_adjusted_pool import (
    SLP_METHOD_TAG,
    slp_bin_for,
    slp_shrink_for,
    slp_spread_factor,
)
from .served_shape import (
    CenterWidthLayer,
    apply_served_table_layers,
    model_center_c as served_model_center_c,
    with_f_far_tail,
    with_mode_shoulder,
    with_peak_ceiling,
    with_width_slice,
)
from .future_temperature_curve import (
    MIN_SAME_DAY_CURVE_POINTS,
    build_native_family_temperature_curve,
    build_root_future_temperature_curve,
)
from .native_ensemble_contract import (
    P0_PROBABILITY_PATHWAY,
    TAF_NATIVE_ENSEMBLE_LIVE_FINGERPRINT_SCHEMA,
    validate_cross_native_ensemble_weights,
    validate_native_ensemble_transport_gate,
)
from .native_archive_lead import lead_hour_bucket_for_run
from .native_ensemble_oos import (
    BIAS_CORRECTION_FORM,
    SINGLE_SYSTEM_KERNEL_RULE,
    SINGLE_SYSTEM_KERNEL_RULE_STRETCH,
    SINGLE_SYSTEM_KERNEL_RULES,
    _member_kernel_bandwidth_c,
    _resolved_bias_c,
    _resolved_s3b_shift_c,
)
from .native_ensemble_training_facts import taf_restatement_is_current
from .native_ensemble_authority import (
    NativeOosSnapshot,
    pointer_activation_mismatch_reasons,
    pointer_for_scope,
    station_has_pointer,
    validate_native_oos_snapshot_manifest,
)
from .open_meteo_ensemble import (
    FORWARD_OOS_TEMPORAL_SCOPE,
    OBSERVATIONAL_EVIDENCE_ROLE,
    SCHEMA as FORWARD_PACKET_SCHEMA,
)
from .official_native_forward_packet import (
    MIXED_NATIVE_CYCLES,
    POINT_FORECAST_SYSTEMS,
    SCHEMA as OFFICIAL_FORWARD_PACKET_SCHEMA,
    is_fusion_excluded_point_system,
)
from .ssot import native_ensemble_foundation_schema_status
# Charter 224: the stages' one model-zero floor, imported last -- materialization
# is already loaded by the imports above, so this binds it without a cycle.
from .materialization import PROBABILITY_MODEL_ZERO_FLOOR, floor_probabilities


SCHEMA = "calibrated_native_cross_ensemble_p0_packet_v1"
# v2: member bias may vary with the member's own forecast level
# (``level_terciles_v1``, user ruling 2026-08-27).  The bump is the point,
# not a formality -- posterior_version now bounds the centre/width evidence
# clock (the AST fingerprint only watches), so a serving change that keeps
# its version steals evidence from a fit describing a shape nobody serves.
# v3: the width the stage serves, which three changes moved between 09-03 and
# 09-07 without anyone bumping this string -- the centre/width layer wired at
# lambda 0.75, charter 86 retiring the climate blend, and the station width
# table at 0.5 on 32 of 45 stations.  Together they took P0's served sigma from
# 1.6 to 0.70 bucket steps.  The bump was owed on 09-06 and was not made
# because it would have anchored the evidence clock at the day it was typed;
# it says 2026-09-06T04:18Z in ``serving_arithmetic.STAGE_VERSION_EFFECTIVE_FROM``
# instead, which is the moment the last of the three actually reached serving.
# v4: the station width table retired (2026-09-10T15:27Z).  On every cell
# served after it went live the served distribution lost to a bounded 1.5x
# widening (+0.19 nat, sd(z) 1.40/1.85 on the two normal days), so the lane's
# new incumbent veto took it out; served sigma goes back from 0.70 to about
# 1.2 bucket steps.  Cells served under the 0.5 scale must not train the next
# width fit, hence the bump, with its start declared at the deactivation.
# v5: charter 134, the stable qualified pool.  Every OOS_READY native system
# with a run sits, weights are the skill rule shrunk toward the family
# baseline (kappa 0.5), and the subset contest no longer seats anything.  The
# served distribution changes on every scope the contest seated a strict
# subset for (88% of replayed updates), so the width, band and lambda lanes
# must not keep training on contest-era cells; the start is declared at the
# deploy in ``serving_arithmetic.STAGE_VERSION_EFFECTIVE_FROM``.
# v6: charter 149, a member is calibrated under its own run's hour lead
# rather than the packet's.  A split rider's centre moves by the gap between
# its own fit and the wrong lead's (dry run over the 127 live packets on
# 2026-09-18: 79 centres moved, median 0.03C, max 0.64C; provisional members
# 25 -> 0), so every lane fitted on served claims starts again on the
# corrected output; the start is declared at the deploy.
# v7: charter 160, the radiation shift standardises the clearness index (the
# forecast over the top of the atmosphere's) against the station's own days
# before the event, and every lead serves 0.15 (h12_24's 0.35 retired).  The
# fleet's September centre moves warm by about 0.09C; the start is declared at
# the deploy.
# v8: charter 190, the centre/width layer carries an open edge bucket's mass
# as a tail instead of a point on its key centre (ZUUU 2026-09-22: "22°C or
# below" 1.1% -> 5.9%, 23°C 13.0% -> 8.1%, the false 23 > 24 peak gone), and
# the width fit reads the same axis serving does.  Every lane fitted on served
# claims starts again; the start is declared in ``serving_arithmetic``.
# v9: charter 198 (user ruling 2026-09-22), two serving defects in one bump.
# The width kernel reads the rung through the same function the trading
# layer does, so a Fahrenheit ladder's open-edge tail is scaled by 10/9 C
# instead of 1.056 C; and the activation read takes every valid activation
# of the scope instead of the 256 highest generations, which hid seats the
# rank would have chosen.
# Charter 204: AIFS ENS admitted to the stable pool.  Where it qualifies the
# pool is the five-system one and a packet without its run serves that
# pool's four-system missing-member view -- minted and certified with its
# own weights, not the five-system weights renormalised (charter 236 corrects
# the wording) -- so the four-family arithmetic moved too.
# Charter 210: the radiation shift is served at the fleet coefficient (0.07)
# on every artifact; the rows still serving a pinned 0.15 move.
# Charter 212: NOAA AIGEFS admitted to the stable pool as the fifth
# independent family; where it qualifies the pool gains a family and a packet
# without its run serves the pool's missing-member view.
# Charter 199 (2026-09-24): the fusion blend serves -- each compile's
# weights are the seat's re-fitted on the centre error and the pool CRPS of
# the settled day-ahead roots, half each, the seat weights as prior.
# Charter 216: every native ensemble member is calibrated by the shrunk
# bucket log-loss refit of its centre and spread.
# Charter 217: AIFS ENS is its own independence family -- the stable pool's
# baseline gives it a family's share instead of half of ECMWF's, it is capped
# on its own, and IFS with AIFS is a two-family pool.
# Charter 222: the radiation coefficient splits into a warm side (a day
# forecast clearer than the station's own last 180 days, 0.12) and a cold
# side (cloudier, 0.04), centred on that history, replacing the symmetric
# 0.07 on every artifact.
# Charter 224: the served vector ends at the stages' one model-zero floor
# (every bucket at least 1e-3), as P0-M and P1 have since 2026-08-26.
# Charter 222 (2026-09-25 ruling): the radiation pair moves to warm 0.18 /
# cold 0.06, the log score's optimum on production P0 without the
# zero-probability truths.
# Charter 199 (2026-09-25): the eleven US ASOS stations are blended like
# every other station instead of held at the seat weights.
# Charter 236: when no pool seat matches the packet exactly, the pool seats
# rank breadth, then the pool weight they keep, ahead of the instant they
# were minted -- a pair re-certified this morning no longer outranks the
# five-system view certified last night, and a same-size tie keeps the
# heavier systems instead of falling to the activation id.
# Charter 247 (2026-10-02 ruling 「肯定要解决」): a native ensemble's
# calibrated width is laid onto its members by widening the kernel
# (dress_v1), not by stretching the member spacing -- the two-humped
# single-system vectors were an artifact of the stretch.
# Charter 248 (2026-10-03 ruling 「修薄池远端，方向是尾重不是整体宽度」): the
# thin-pool far-lead slice is a tail mix on the stage pair, not a lambda
# replacing it.
# Charter 253 (2026-10-04 ruling 「先查峰，修概率」): past 36 hours no bucket
# is served above 0.45 -- the top bucket's excess goes to its neighbours.
# Charter 271 (2026-10-16 ruling 「做」): the width layer carries a
# mode-to-shoulder share per horizon bin, fitted nightly; identity until the
# lane admits one.
# Charter 281 (2026-10-25 ruling 「按 N2 形态重建 P0」): P0 is one distributional
# regression over the calibrated systems, the deterministic forecasts and the
# radiation score; the consensus shift (charter 279 补记七) is retired.
# 补记一 (same day 「重新拟合」): a served regression's centre is the
# envelope's model centre.
# 补记三 (2026-10-27 「Round the lead to whole hours」): the regression's lead
# term reads the hours to settlement floored to the hour (p0_ngr.lead_covariate).
# 补记四 (2026-11-25 「落地」): p0_ngr_v3 -- pure native 7 global + <=36h 4
# regional deterministic, L1 terrain + L2 empirical-Bayes station-shrunk bias,
# Student-t heavy-tail CDF + weak L2 reg (docs/research/p0_ngr_v3_eval_20261125).
# 补记五 (2026-11-26 「做2、3、4」): p0_ngr_v4 -- Charter 242 station x model
# shrunk weights enter NGR as family prior pi_f = w_st_f * exp(beta_f)
# (docs/research/p0_ngr_v4_eval_20261126, Charter 240 PASS vs v3).
# 补记十三 (2026-12-09 「不要退至旧链！宁愿停摆，也不要黑箱退化！解耦旧链」):
# old post-certificate P0 chain decoupled and removed; p0_ngr_v11 (4-layer
# Long-Short 120d/6.5d det + age/TotalVar + Skewed-t + Smooth Monotone Copula
# CDF recalibrator) serves directly or fails closed.
# 补记十四 (2026-12-16 「落地C8_CLD_LAT_SD」): p0_ngr_v12 adds 2 bounded
# physical scalars on non-dedicated stations: dimensionless latitude-weighted
# pre-event cloud mean mu_cld_lat <= 0 (strict-as-of forward cloudcover_mean)
# and radiation-conditioned scale sd_rad <= 0 in log(sd).
# 补记十五 (2026-12-16 「落地 C2_WIND_SD+PEAK 为 p0_ngr_v13」): p0_ngr_v13 adds
# 2 bounded physical scalars on non-dedicated stations: off-noon peak shift
# mu_peak_off_noon <= 0 and log daily-max 10m wind mixing scale sd_log_wind <= 0
# (74d strict-as-of 4-gate verified; upper-air/low-cloud refuted over 74d).
# 补记十六 (2026-12-18 「改」落地 D3a_ENS_RMSE_P20 为 p0_ngr_v14): 0-DOF upgrade
# of station x family ensemble skill multiplier ens_skill_mult from >=12h
# 1/MAE^1.25 (n0=25, floor=0.35 C) to all-band including lt12 1/RMSE^2.0
# (n0=20, floor=0.40 C), 76d strict-as-of walk-forward verified across all 3
# bands/months/halves and 5 clusters.
POSTERIOR_VERSION = "calibrated_native_cross_ensemble_p0_v40"
DEFAULT_FRESH_SECONDS = 6 * 60 * 60
# Systems whose members enter cross-ensemble artifacts without being model
# runs.  They carry an issuance instant, not a run initialisation, so they
# never vote on the lead-hour bucket -- the bucket belongs to the NWP runs.
# Cold-start chain for virgin lead buckets (the listing-at-entry ruling,
# 2026-08-14).  A newly reachable lead group -- h24_48 exists only since the
# D-2 capture lane opened -- has no trained weights of its own for its first
# forward-accumulation window.  Waiting starves the listing window the
# opening stage exists to trade, so serving borrows the nearest *shorter*
# trained bucket: shorter leads are strictly better-informed, so the borrow
# overstates nothing directional, only understates spread -- and the listing
# book it prices against is wider still.  The borrow is named in lineage,
# the trainer keeps stamping true buckets on every capture, and the exact
# bucket takes over the moment its own activation exists because it is
# always first in the chain.
HOUR_LEAD_BUCKET_FRESHNESS_ORDER = (
    "h00_12", "h12_24", "h24_48", "h48_plus",
)
# Charter 88 (user ruling, 2026-09-06: "h00_12 允许借 h12_24 同 run 的激活"):
# the shortest bucket has no shorter group to borrow from, and the day's
# last ECMWF/GEFS run (18Z, initialised after an Asian station's local
# midnight) lands in it with no activation fitted at that cycle -- the
# (h00_12, 18Z) facts only started accumulating on 2026-09-03, while the same
# cycle has weeks of fitted h12_24 activations.  So h00_12 may borrow the
# h12_24 activation *of the same run cycle*: the borrow is taken only when
# the exact bucket seats none of the packet's h00_12 systems at their own
# cycle and h12_24 does (``_activated_lead_bucket``), it is named in lineage
# (``same_run_lead_borrow_json``), and the exact bucket takes over the moment
# its own same-cycle activation exists because it is first in the chain.
# Unlike the cold-start borrows below this one reads a *longer* lead, so it
# overstates spread rather than understating it.
HOUR_LEAD_FALLBACK_CHAIN = {
    "h00_12": ("h00_12", "h12_24"),
    "h12_24": ("h12_24",),
    "h24_48": ("h24_48", "h12_24"),
    "h48_plus": ("h48_plus", "h24_48", "h12_24"),
}
NON_RUN_LEAD_BYSTANDER_SYSTEMS = frozenset({
    "OFFICIAL_AIRPORT_TAF_TX",
    "METAR_PHYSICAL_PATH_TMAX",
})
SAME_RUN_LEAD_BORROW_RULE = "h00_12_borrows_h12_24_same_run_v1"
# Charter 193 (三): a system whose cycles are read on different sampling
# grids never borrows across them.  ICON's 06Z/18Z runs publish t_2m only
# 6-hourly, its 00Z/12Z 3-hourly (charter 192 (五)); a daily maximum read on
# the 6-hour grid misses the afternoon step -- ZUUU's peak sits at 09Z, so a
# 06Z run's 6-hour maximum reads about 0.6C low -- and only a fit on the same
# grid carries that offset.  So neither a calibration borrowed from another
# cycle nor cross weights fitted with the system at another cycle may cross
# a grid; a member with no fit on its own grid is not seated.
STEP_CLASS_BORROW_RULE = "no_cross_sampling_grid_borrow_v1"
# Charter 204: systems that carry no family temperature curve by design.
# AIFS ENS publishes six-hourly 2t instants, not the period maxima the other
# families seal 3-hourly; a curve of its instants would only coarsen the P0
# root curve P1 reads (the intersection of the seated curves' valid times)
# and, on a same-day run with fewer than four instants left, drop it.  Such a
# system seats in the probability and stays out of the curve, which is formed
# from the systems that carry one (``ecmwf_aifs_ens_archive`` asserts the id).
# Charter 212: NOAA AIGEFS publishes six-hourly instants the same way.
# Charter 270: the operational AIGEFS replaced the EAGLE feed's id.
CURVELESS_SYSTEM_IDS = frozenset({"ECMWF_AIFS_ENS_GLOBAL", "NOAA_AIGEFS_OPS_025"})


@lru_cache(maxsize=None)
def _cycle_step_hours(system_id: str, run_cycle: str) -> int | None:
    """The sampling grid a system's cycle is read on, or None if uniform."""

    from .dwd_icon_eps_archive import (  # noqa: PLC0415 - heavy, lazy
        SYSTEM_ID as ICON_SYSTEM_ID,
        lead_step_hours as icon_lead_step_hours,
    )

    if str(system_id) != ICON_SYSTEM_ID:
        return None
    try:
        return int(icon_lead_step_hours(int(str(run_cycle)[:2])))
    except (ContractError, ValueError, TypeError):
        return None


def _same_step_cycles(system_id: str, run_cycle: str) -> tuple[str, ...] | None:
    """Cycles read on the same grid as this one; None when the system has one grid."""

    step = _cycle_step_hours(system_id, run_cycle)
    if step is None:
        return None
    return tuple(
        cycle
        for cycle in ("00Z", "06Z", "12Z", "18Z")
        if _cycle_step_hours(system_id, cycle) == step
    )


def _off_grid_systems(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    season_bin: str,
    packet_cycle_by_system: Mapping[str, str],
    leads_by_system: Mapping[str, Sequence[str]],
    decision_at_utc: str,
) -> set[str]:
    """Members on a non-primary grid with no production fit on that grid.

    Charter 193 (三): such a member could only be served on another grid's
    parameters (another cycle's fit, or its peers'), so the cross activations
    that would seat it are passed over.  Empty whenever no packet system reads
    a secondary grid -- today's every packet.
    """

    missing: set[str] = set()
    for system_id, run_cycle in sorted(packet_cycle_by_system.items()):
        cycles = _same_step_cycles(system_id, run_cycle)
        if cycles is None:
            continue
        primary = _cycle_step_hours(system_id, "00Z")
        if _cycle_step_hours(system_id, run_cycle) == primary:
            continue
        leads = tuple(dict.fromkeys(leads_by_system.get(system_id) or ()))
        if not leads:
            missing.add(system_id)
            continue
        row = conn.execute(
            "SELECT 1 FROM calibration_native_ensemble_activation "
            "WHERE artifact_kind='NATIVE_ENSEMBLE_SYSTEM_CALIBRATION' "
            "AND station_id=? AND ensemble_system_id_or_star=? "
            "AND season_bin=? "
            f"AND lead_bucket IN ({','.join('?' * len(leads))}) "
            f"AND run_cycle IN ({','.join('?' * len(cycles))}) "
            "AND available_system_set_hash_or_star='*' "
            "AND authority_scope='PRODUCTION_NO_LIVE_ONLY' "
            "AND valid_from_utc<=? AND valid_until_utc>? LIMIT 1",
            (
                station_id,
                system_id,
                season_bin,
                *leads,
                *cycles,
                decision_at_utc,
                decision_at_utc,
            ),
        ).fetchone()
        if row is None:
            missing.add(system_id)
    return missing


def _same_run_fresh_count(
    selected_ids: Sequence[str],
    fitted_cycle_mapping: Mapping[str, str],
    packet_cycle_mapping: Mapping[str, str],
    freshest_bucket_system_ids: Sequence[str],
) -> int:
    """How many of the packet's freshest-bucket systems this fit seats at their own run.

    Charter 88's tie-break: between activations the packet can be served
    under, the one that seats the systems carrying the day's freshest run --
    at the cycle they were actually fitted under -- outranks one seating only
    the older split riders.  Zero when the fit seats none of them.
    """

    fresh = set(freshest_bucket_system_ids)
    return sum(
        1
        for system_id in selected_ids
        if system_id in fresh
        and str(packet_cycle_mapping.get(system_id) or "")
        and str(fitted_cycle_mapping.get(system_id) or "")
        == str(packet_cycle_mapping.get(system_id) or "")
    )


def _json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


# The certified map is read off the artifact's own predictions by the table's
# unique (cross_ensemble_artifact_id, station_id, ...) index: a seek, where
# selecting by station and selection sha walked every prediction the station
# ever minted (about 11 s a compile on the 2026-09-25 resident).
CERTIFIED_FAMILY_MAP_SQL = (
    "SELECT system_family_ids_json "
    "FROM calibration_cross_native_ensemble_oos_prediction "
    "WHERE cross_ensemble_artifact_id=? AND station_id=? "
    "AND selection_evidence_sha256=? LIMIT 1"
)


def served_family_map(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    cross_artifact_id: str,
    selection_sha: str,
    registry_family_by_system: Mapping[str, str],
    family_caps: Mapping[str, float],
) -> dict[str, str]:
    """The family map a P0 is served under: the one its artifact was certified under.

    Charter 217 moved AIFS ENS out of the ECMWF family into its own.  An
    artifact minted before that was weighted, capped and gated on the old
    map, and its caps name only the old families, so validating it against
    the registry's new map would fail closed on every scope AIFS sits in
    until the OOS rotation re-mints it.  When a registered family is absent
    from the artifact's caps, the map is therefore taken whole from the
    artifact's own certified predictions -- the ``system_family_ids_json``
    its holdout rows were written with.  When the registry and the artifact
    agree, as they do for every artifact minted under the current map, the
    registry is the answer and nothing more is read.
    """

    families = {
        str(system_id): str(family_id)
        for system_id, family_id in registry_family_by_system.items()
    }
    if all(family_id in family_caps for family_id in families.values()):
        return families
    row = conn.execute(
        CERTIFIED_FAMILY_MAP_SQL,
        (cross_artifact_id, station_id, selection_sha),
    ).fetchone()
    try:
        certified = json.loads(str(row[0])) if row is not None else None
    except (TypeError, ValueError):
        certified = None
    if (
        not isinstance(certified, Mapping)
        or any(system_id not in certified for system_id in families)
        or any(
            str(certified[system_id]) not in family_caps
            for system_id in families
        )
    ):
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_family_map_uncertified"
        )
    return {
        system_id: str(certified[system_id]) for system_id in families
    }


def _season_bin(day: str) -> str:
    # Legacy calendar vocabulary, kept only for reading rows written before
    # charter 62's station-local labels.  The compile path no longer calls
    # it; do not key anything new with it.
    month = int(day[5:7])
    if month in (12, 1, 2):
        return "DJF"
    if month in (3, 4, 5):
        return "MAM"
    if month in (6, 7, 8):
        return "JJA"
    return "SON"


# Leads P0 may be compiled at, freshest first.  A shorter lead supersedes a
# longer one for the same station-day: the newest run replaces the previous
# P0 rather than sitting alongside it.
# Hour-lead vocabulary (charter 47): the calendar labels are retired and the
# packet builder now stamps the lead the run itself states.  The calendar
# trio stays admissible only while already-captured packets age out of the
# six-hour inbox window; the compiler re-derives its own training bucket from
# run initialisations regardless of this label.
SUPPORTED_P0_LEAD_BUCKETS = (
    "h00_12", "h12_24", "h24_48", "h48_plus", "d0", "d1", "d2",
)


def _lead_bucket(
    *,
    event_date: str,
    timezone_name: str,
    captured_at_utc: str,
) -> str:
    captured = datetime.fromisoformat(
        captured_at_utc.replace("Z", "+00:00")
    ).astimezone(ZoneInfo(timezone_name))
    delta = (
        datetime.fromisoformat(event_date).date()
        - captured.date()
    ).days
    return f"d{delta}" if delta >= 0 else f"d_minus_{abs(delta)}"


def _hour_lead_buckets(
    *,
    event_date: str,
    timezone_name: str,
    run_init_utc_by_system: Mapping[str, Any],
    observed_system_ids: Sequence[str],
) -> tuple[tuple[str, ...], dict[str, str]]:
    """The training groups this packet's runs touch, freshest first.

    OOS trains by how far ahead a run was issued rather than by the calendar
    label the collector wrote, because the two disagree badly: the calendar
    ``d1`` and ``d2`` groups overlap across 18-31h and ``d2`` alone spans 37h.
    P0 has to ask for weights under the same key they were fitted under, and
    that key is derived here from the runs the packet actually carries.

    ``None`` means no single hour bucket describes this packet -- either no run
    is stated at all, or the systems that state one were issued far enough
    apart to fall in different groups.  A cross-ensemble artifact holds systems
    that all share one bucket, so a genuinely split packet cannot match one,
    and saying so is different from guessing which half to believe.

    A system with no run initialisation is skipped rather than treated as a
    split.  It cannot be in a cross-ensemble artifact -- that requires a native
    run -- so it has no bucket to disagree about, and letting it veto the
    others made a bystander decide their key.  ZUUU carried ECCC as observed
    while excluding it for having no exact OOS activation; ECCC states no run,
    and the two systems actually used were both issued 22h ahead, yet the
    packet fell back to the calendar label and asked for weights under a key
    nothing is fitted under any more.
    """

    if not run_init_utc_by_system or not observed_system_ids:
        return (), {}
    try:
        day_start = datetime.fromisoformat(event_date).replace(
            tzinfo=ZoneInfo(timezone_name)
        ).astimezone(timezone.utc)
    except (ValueError, TypeError, KeyError):
        return (), {}
    bucket_by_system: dict[str, str] = {}
    for system_id in observed_system_ids:
        if system_id in NON_RUN_LEAD_BYSTANDER_SYSTEMS:
            # A revision stream states when it was issued, but it is not a
            # model run and holds no seat in the lead vocabulary: a TAF is
            # re-issued every six hours for the same day, so its issuance
            # lead is structurally one bucket fresher than the runs it rides
            # with, and letting it vote split every TAF-carrying packet --
            # the whole forward fleet fell back to the retired calendar
            # label and found nothing.  Same principle as the no-run-stated
            # skip below: a bystander must not decide the key.
            continue
        raw = str(run_init_utc_by_system.get(system_id) or "").strip()
        if not raw:
            continue
        try:
            run_init = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return (), {}
        if run_init.tzinfo is None or run_init.utcoffset() is None:
            return (), {}
        bucket_by_system[system_id] = lead_hour_bucket_for_run(
            day_start_utc=day_start, run_init=run_init
        )
    # A capture routinely mixes cycles across families -- each family is read
    # at its own newest published run, so after 06Z lands for ECMWF and GEFS
    # while ICON and ECCC still serve 00Z, the packet legitimately spans two
    # adjacent hour groups.  Treating that split as unresolvable fail-closed
    # the whole daytime fleet (28 scopes at once on 2026-08-14).  The split is
    # not an ambiguity to guess about: each bucket the packet touches is a
    # real trained grouping, so the caller tries them freshest-first and the
    # one with an admissible activation is the key -- named in lineage along
    # with every system whose own run sits outside it.
    ordered = tuple(
        bucket
        for bucket in HOUR_LEAD_BUCKET_FRESHNESS_ORDER
        if bucket in set(bucket_by_system.values())
    )
    return ordered, bucket_by_system


def _fast_activation_horizon(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    season_bin: str,
    candidate: str,
    decision_at_utc: str,
) -> str | None:
    """Conservative exact horizon (earliest closing ``valid_until_utc`` or
    opening ``valid_from_utc`` past ``decision_at_utc``) via two covering
    B-tree seeks instead of scanning all 10k+ wide rows of
    ``calibration_native_activation_evidence_idx`` (~100 ms vs 16,200 ms).

    Returns ``None`` if the store lacks the production indexes, so minimal
    test fixtures fall back to ``_window_digest_horizon``.
    """

    try:
        close_h = conn.execute(
            "SELECT MIN(valid_until_utc) FROM calibration_native_ensemble_activation "
            "INDEXED BY calibration_native_activation_window_idx "
            "WHERE station_id=? AND artifact_kind='CROSS_NATIVE_ENSEMBLE' "
            "AND season_bin=? AND lead_bucket=? AND valid_until_utc>?",
            (station_id, season_bin, candidate, decision_at_utc),
        ).fetchone()[0]
        open_h = conn.execute(
            "WITH RECURSIVE rc(v) AS ("
            "  SELECT MIN(run_cycle) FROM calibration_native_ensemble_activation "
            "  INDEXED BY calibration_native_activation_asof_idx "
            "  WHERE station_id=? AND artifact_kind='CROSS_NATIVE_ENSEMBLE' "
            "    AND season_bin=? AND lead_bucket=? "
            "  UNION ALL "
            "  SELECT (SELECT MIN(run_cycle) FROM calibration_native_ensemble_activation "
            "          INDEXED BY calibration_native_activation_asof_idx "
            "          WHERE station_id=? AND artifact_kind='CROSS_NATIVE_ENSEMBLE' "
            "            AND season_bin=? AND lead_bucket=? AND run_cycle>rc.v) "
            "  FROM rc WHERE rc.v IS NOT NULL"
            ") "
            "SELECT MIN(h) FROM ("
            "  SELECT ("
            "    SELECT MIN(valid_from_utc) FROM calibration_native_ensemble_activation "
            "    INDEXED BY calibration_native_activation_asof_idx "
            "    WHERE station_id=? AND artifact_kind='CROSS_NATIVE_ENSEMBLE' "
            "      AND season_bin=? AND lead_bucket=? AND run_cycle=rc.v AND valid_from_utc>?"
            "  ) AS h FROM rc WHERE rc.v IS NOT NULL "
            "  UNION ALL "
            "  SELECT MIN(valid_from_utc) AS h FROM calibration_native_ensemble_activation "
            "  INDEXED BY calibration_native_activation_asof_idx "
            "  WHERE station_id=? AND artifact_kind='CROSS_NATIVE_ENSEMBLE' "
            "    AND season_bin=? AND lead_bucket=? AND run_cycle IS NULL AND valid_from_utc>?"
            ")",
            (station_id, season_bin, candidate) * 3
            + (decision_at_utc, station_id, season_bin, candidate, decision_at_utc),
        ).fetchone()[0]
    except sqlite3.OperationalError:
        return None
    horizon = _NO_HORIZON
    if close_h is not None:
        horizon = min(horizon, str(close_h))
    if open_h is not None:
        horizon = min(horizon, str(open_h))
    return horizon


def _activated_lead_bucket(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    season_bin: str,
    decision_at_utc: str,
    observed_system_ids: Sequence[str],
    candidates: Sequence[str],
    packet_cycle_by_system: Mapping[str, str] | None = None,
    freshest_bucket_system_ids: Sequence[str] = (),
) -> str:
    """The first candidate lead bucket with an admissible cross activation.

    Candidates are ordered freshest-vocabulary first: the hour bucket the
    trainer now writes, then the calendar bucket earlier artifacts were keyed
    under.  Both are real trained groupings of the same rows, so falling back
    is not borrowing another lead's weights -- it is reading a coarser grouping
    that still contains this run.  Preferring the hour bucket matters because
    no new calendar-keyed artifact is written any more; without it P0 would
    coast on artifacts already in their validity window and then fail closed
    when they expire.

    Only admissibility is probed here -- scope window and whether the selected
    systems are among those observed.  The OOS-pass and lineage checks stay
    where they were: this chooses which grouping to ask under, not whether the
    answer is usable.

    Charter 88 (2026-09-06) adds one preference on top of chain order: a
    candidate whose admissible activation seats at least one of the packet's
    freshest-bucket systems *at that system's own run cycle* wins over an
    earlier candidate that seats none of them.  That is what lets an h00_12
    packet be served under h12_24 when only h12_24 was fitted at the day's
    last cycle; with no cycle map handed in the rule reduces to the old one.
    """

    observed = set(observed_system_ids)
    cycles = dict(packet_cycle_by_system or {})
    fresh = tuple(freshest_bucket_system_ids or ())
    # ``_LEAD_BUCKET_MEMO``: the answer for this packet shape, while neither
    # the activation nor the artifact table has a new row and the clock has
    # reached no row's edge in any candidate's scope.  When a table has grown
    # -- the OOS rotation re-mints a batch of scopes every ~20 minutes, and
    # any batch anywhere moves the marks -- the candidates' valid activation
    # ids are listed off the covering index (the read the horizon needs
    # anyway): the walk's answer is a function of those rows alone, each
    # immutable with its artifact, so the same ids are the same answer and
    # only a scope the batch actually re-minted is walked again.
    database_file = (
        _main_database_file(conn) if ADMITTED_SCOPE_MEMO_ENABLED else ""
    )
    marks = _append_marks(conn) if database_file else None
    memo_key = (
        database_file, station_id, season_bin, tuple(candidates),
        tuple(sorted(observed)), tuple(sorted(cycles.items())), fresh,
    )
    kept = _LEAD_BUCKET_MEMO.get(memo_key) if marks is not None else None
    if (
        kept is not None
        and kept[0] <= decision_at_utc < kept[1]
        and (
            kept[3] == (marks[0], marks[2])
            # A re-mint elsewhere: nothing appended for these scopes.
            or _appended_since(
                conn, database_file, marks,
                kept_marks=(kept[3][0], marks[1]),
                activation_keys=[
                    _activation_key("CROSS_NATIVE_ENSEMBLE", station_id, "*",
                                    season_bin, candidate)
                    for candidate in candidates
                ],
            ) is False
        )
    ):
        return kept[2]
    windows: tuple[tuple[bytes, str], ...] = ()
    all_fast = True
    if marks is not None:
        computed_windows: list[tuple[bytes, str]] = []
        for candidate in candidates:
            wkey = (database_file, station_id, season_bin, str(candidate))
            kept_w = _WINDOW_DIGEST_MEMO.get(wkey)
            if (
                kept_w is not None
                and kept_w[0] <= decision_at_utc < kept_w[1]
                and (
                    kept_w[3] == marks[0]
                    or _appended_since(
                        conn, database_file, marks,
                        kept_marks=(kept_w[3], marks[1]),
                        activation_keys=[_activation_key(
                            "CROSS_NATIVE_ENSEMBLE", station_id, "*",
                            season_bin, candidate,
                        )],
                    ) is False
                )
            ):
                computed_windows.append((kept_w[2], kept_w[1]))
                if not kept_w[2]:
                    all_fast = True
            else:
                fast_h = _fast_activation_horizon(
                    conn,
                    station_id=station_id,
                    season_bin=season_bin,
                    candidate=str(candidate),
                    decision_at_utc=decision_at_utc,
                )
                if fast_h is not None:
                    w_digest, w_horizon = b"", fast_h
                else:
                    all_fast = False
                    w_digest, w_horizon = _window_digest_horizon(conn.execute(
                        "SELECT a.activation_id,a.valid_from_utc,a.valid_until_utc "
                        "FROM calibration_native_ensemble_activation a "
                        "WHERE a.artifact_kind='CROSS_NATIVE_ENSEMBLE' "
                        "AND a.station_id=? AND a.season_bin=? AND a.lead_bucket=? "
                        "AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY' "
                        "AND a.valid_until_utc>?",
                        (station_id, season_bin, candidate, decision_at_utc),
                    ), decision_at_utc)
                after_w = _append_marks(conn)
                if after_w is not None and after_w[0] == marks[0]:
                    if len(_WINDOW_DIGEST_MEMO) >= WINDOW_DIGEST_MEMO_MAX:
                        _WINDOW_DIGEST_MEMO.clear()
                    _WINDOW_DIGEST_MEMO[wkey] = (
                        decision_at_utc, w_horizon, w_digest, marks[0],
                    )
                computed_windows.append((w_digest, w_horizon))
        windows = tuple(computed_windows)
    horizon = min((window[1] for window in windows), default=_NO_HORIZON)
    digests = tuple(window[0] for window in windows)
    if (
        not all_fast
        and kept is not None
        and digests
        and all(digests)
        and kept[4] == digests
    ):
        answer = kept[2]
    else:
        answer = _walk_activated_lead_bucket(
            conn,
            station_id=station_id,
            season_bin=season_bin,
            decision_at_utc=decision_at_utc,
            observed=observed,
            candidates=candidates,
            cycles=cycles,
            fresh=fresh,
        )
    # Kept only if nothing was added while it was read.
    if marks is not None and _append_marks(conn) == marks:
        if len(_LEAD_BUCKET_MEMO) >= LEAD_BUCKET_MEMO_MAX:
            _LEAD_BUCKET_MEMO.clear()
        _LEAD_BUCKET_MEMO[memo_key] = (
            decision_at_utc, horizon, answer, (marks[0], marks[2]), digests,
        )
    return answer


def _walk_activated_lead_bucket(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    season_bin: str,
    decision_at_utc: str,
    observed: set[str],
    candidates: Sequence[str],
    cycles: Mapping[str, str],
    fresh: tuple[str, ...],
) -> str:
    """``_activated_lead_bucket``'s walk, asked of the store."""

    first_admissible: str | None = None
    # Fast path: the inner loop is order-invariant (for a fixed ``candidate``,
    # it only asks whether *any* valid activation's selected system set is a
    # subset of ``observed`` and, when ``fresh and cycles`` are given, whether
    # any such row has ``_same_run_fresh_count > 0``).  Scanning the covering
    # index ``calibration_native_activation_evidence_idx`` grouped by
    # ``(available_system_set_hash_or_star, run_cycle_by_system_json)`` avoids
    # joining thousands of activation rows against the 560k-row artifact table
    # (~19ms vs ~2,350ms on scopes with ~5,000 valid generations), while still
    # verifying a real artifact witness and falling back to the exact JOIN if
    # any non-canonical hash or witness mismatch is seen.
    has_evidence_idx = (
        1 <= len(observed) <= 10
        and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' "
            "AND name='calibration_native_activation_evidence_idx'"
        ).fetchone() is not None
    )
    subset_by_hash: dict[str, list[str]] | None = None
    if has_evidence_idx:
        obs_sorted = sorted(observed)
        subset_by_hash = {
            content_sha256(list(sub)): list(sub)
            for size in range(1, len(obs_sorted) + 1)
            for sub in itertools.combinations(obs_sorted, size)
        }
    witness_ok: dict[tuple[str, str], bool] = {}

    def _artifact_matches(artifact_id: str, expected_selected: list[str], set_hash: str) -> bool:
        key = (artifact_id, set_hash)
        cached = witness_ok.get(key)
        if cached is not None:
            return cached
        art = conn.execute(
            "SELECT ensemble_system_ids_json "
            "FROM calibration_cross_native_ensemble_artifact "
            "WHERE cross_ensemble_artifact_id=?",
            (artifact_id,),
        ).fetchone()
        if art is None:
            witness_ok[key] = False
            return False
        try:
            actual = sorted({str(value) for value in json.loads(str(art[0]))})
        except (TypeError, ValueError):
            witness_ok[key] = False
            return False
        matched = actual == expected_selected
        witness_ok[key] = matched
        return matched

    for candidate in candidates:
        if subset_by_hash is not None:
            grouped = conn.execute(
                "SELECT a.available_system_set_hash_or_star,"
                "a.run_cycle_by_system_json,a.artifact_id "
                "FROM calibration_native_ensemble_activation a "
                "INDEXED BY calibration_native_activation_evidence_idx "
                "WHERE a.artifact_kind='CROSS_NATIVE_ENSEMBLE' "
                "AND a.station_id=? AND a.season_bin=? AND a.lead_bucket=? "
                "AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY' "
                "AND a.valid_from_utc<=? AND a.valid_until_utc>?",
                (
                    station_id,
                    season_bin,
                    candidate,
                    decision_at_utc,
                    decision_at_utc,
                ),
            )
            fallback_needed = False
            candidate_admissible = False
            seen_pairs: set[tuple[str, str]] = set()
            try:
                for set_hash_raw, rc_raw, artifact_id_raw in grouped:
                    set_hash = str(set_hash_raw or "")
                    if len(set_hash) != 64:
                        fallback_needed = True
                        break
                    selected = subset_by_hash.get(set_hash)
                    if selected is None:
                        continue
                    rc_text = str(rc_raw or "")
                    pair_key = (set_hash, rc_text)
                    if pair_key in seen_pairs:
                        continue
                    seen_pairs.add(pair_key)
                    art_id = str(artifact_id_raw or "")
                    if not (fresh and cycles):
                        if not _artifact_matches(art_id, selected, set_hash):
                            fallback_needed = True
                            break
                        return candidate
                    if not candidate_admissible:
                        if not _artifact_matches(art_id, selected, set_hash):
                            fallback_needed = True
                            break
                        candidate_admissible = True
                    try:
                        fitted = {
                            str(key): str(value)
                            for key, value in json.loads(rc_text or "{}").items()
                        }
                    except (TypeError, ValueError, AttributeError):
                        fitted = {}
                    if _same_run_fresh_count(selected, fitted, cycles, fresh) > 0:
                        if not _artifact_matches(art_id, selected, set_hash):
                            fallback_needed = True
                            break
                        return candidate
            finally:
                grouped.close()
            if not fallback_needed:
                if candidate_admissible and first_admissible is None:
                    first_admissible = candidate
                continue

        # Charter 185: ``+a.valid_until_utc`` leaves the planner the
        # generation index, which hands the rows over in exactly this ORDER
        # BY instead of reading every valid activation and sorting it; and
        # the rows are walked as they come, not fetched whole, because the
        # walk returns at the first admissible one.  Same rows, same order.
        # Charter 198: no row cap.  The walk still stops at the first row it
        # can answer on; "LIMIT 256" only ever changed the answer, never the
        # cost -- a charter-88 fresh-cycle seat past the 256th generation-
        # ordered row was invisible, while stable-pool scopes now hold up to
        # 753 valid activations (RJTT PEAK h00_12, 2026-09-22).
        rows = conn.execute(
            "SELECT r.ensemble_system_ids_json,a.run_cycle_by_system_json "
            "FROM calibration_native_ensemble_activation a "
            "JOIN calibration_cross_native_ensemble_artifact r "
            "ON r.cross_ensemble_artifact_id=a.artifact_id "
            "WHERE a.artifact_kind='CROSS_NATIVE_ENSEMBLE' "
            "AND a.station_id=? AND a.season_bin=? AND a.lead_bucket=? "
            "AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY' "
            "AND a.valid_from_utc<=? AND +a.valid_until_utc>? "
            "ORDER BY a.generation DESC,a.activation_id",
            (
                station_id,
                season_bin,
                candidate,
                decision_at_utc,
                decision_at_utc,
            ),
        )
        try:
            for row in rows:
                try:
                    selected = {str(value) for value in json.loads(str(row[0]))}
                except (TypeError, ValueError):
                    continue
                if not (selected and selected.issubset(observed)):
                    continue
                if first_admissible is None:
                    first_admissible = candidate
                if not (fresh and cycles):
                    # No cycle map: the pre-ruling rule, first admissible wins.
                    return candidate
                try:
                    fitted = {
                        str(key): str(value)
                        for key, value in json.loads(str(row[1] or "{}")).items()
                    }
                except (TypeError, ValueError, AttributeError):
                    fitted = {}
                if _same_run_fresh_count(sorted(selected), fitted, cycles, fresh) > 0:
                    return candidate
        finally:
            rows.close()
    if first_admissible is not None:
        return first_admissible
    return candidates[-1]


def _interval_probability(
    values: Sequence[float],
    intervals: Mapping[str, Sequence[float | None]],
    bandwidth_c: float | None = None,
) -> dict[str, float]:
    """Integrate a kernel-dressed sample over the bucket contract.

    A histogram of a few dozen discrete values serves zeros even beside its
    own mean: truth once settled at a calibrated center of 30.0C while the
    30C bucket held no member and was served as impossible.  Dressing each
    value with a normal kernel makes mass decay with distance the way the
    sample's own shape says it should -- a far bucket is small because the
    model puts little there, never zero because the sample is finite.  The
    open edge buckets integrate their whole tails, so the contract still
    receives exactly the full unit of mass.
    """

    if not values:
        raise ContractError("native_ensemble_p0_values_missing")
    current: list[float] = []
    for raw_value in values:
        value = float(raw_value)
        if not math.isfinite(value):
            raise ContractError("native_ensemble_p0_value_invalid")
        current.append(value)
    count = len(current)
    mean = sum(current) / count
    if count > 1:
        std = math.sqrt(
            sum((v - mean) ** 2 for v in current) / count
        )
    else:
        std = 0.0
    # Half a degree: the discreteness scale, not a smoothing choice --
    # Silverman-sized bandwidths were rejected by the holdout for widening
    # what the calibration had already sized.  Deviations shrink so sample
    # variance plus kernel variance reproduces the original: dressing may
    # not change the width the calibration chose, only make it smooth.
    # A caller may widen it explicitly -- a lone point member has no sample
    # variance, so its calibrated width must arrive through the kernel.
    bandwidth = 0.5 if bandwidth_c is None else float(bandwidth_c)
    if std > bandwidth:
        shrink = math.sqrt(1.0 - (bandwidth / std) ** 2)
        current = [mean + shrink * (v - mean) for v in current]
    sqrt2 = math.sqrt(2.0)

    def _cdf(x: float) -> float:
        return sum(
            0.5 * (1.0 + math.erf((x - mu) / (bandwidth * sqrt2)))
            for mu in current
        ) / count

    probability: dict[str, float] = {}
    for bucket, bounds in intervals.items():
        if (
            not isinstance(bounds, Sequence)
            or isinstance(bounds, (str, bytes, bytearray))
            or len(bounds) != 2
        ):
            raise ContractError(
                "native_ensemble_p0_bucket_interval_invalid"
            )
        lower, upper = bounds
        upper_mass = 1.0 if upper is None else _cdf(float(upper))
        lower_mass = 0.0 if lower is None else _cdf(float(lower))
        probability[str(bucket)] = max(0.0, upper_mass - lower_mass)
    total = sum(probability.values())
    if not 0.999 <= total <= 1.001:
        # The intervals no longer partition the line; a histogram would have
        # caught this per value, the integral catches it in aggregate.
        raise ContractError(
            "native_ensemble_p0_bucket_contract_not_exhaustive"
        )
    return {
        bucket: value / total
        for bucket, value in probability.items()
    }


_FULL_DAY_MEMBER_VALUES_CACHE: dict[
    tuple[str, int, str, str, str], tuple[tuple[str, str, str, float], ...]
] = {}
_FULL_DAY_MEMBER_VALUES_LOCK = threading.Lock()
_FULL_DAY_MEMBER_VALUES_CACHE_MAX = 4096


def _latest_full_day_member_values(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    system_id: str,
    timezone_name: str,
    decision_at_utc: str,
) -> tuple[list[float], str] | None:
    """Latest strict-as-of full-day (``native_run_init_utc <= local 00:00``) member vector from SSOT."""

    day_start = p0_ngr.local_day_start_utc(event_date, timezone_name)
    if day_start is None:
        return None
    mid_iso = day_start.strftime("%Y-%m-%dT%H:%M:%SZ")
    db_file = _main_database_file(conn)
    rows: Sequence[tuple[Any, ...]]
    if db_file:
        try:
            max_rowid = int(
                conn.execute(
                    "SELECT COALESCE(MAX(rowid), 0) "
                    "FROM calibration_native_ensemble_historical_member_run"
                ).fetchone()[0]
            )
            cache_key = (db_file, max_rowid, station_id, event_date, system_id)
            with _FULL_DAY_MEMBER_VALUES_LOCK:
                scope_rows = _FULL_DAY_MEMBER_VALUES_CACHE.get(cache_key)
            if scope_rows is None:
                raw_rows = conn.execute(
                    "SELECT native_run_init_utc, archive_query_at_utc, member_id, raw_tmax_c "
                    "FROM calibration_native_ensemble_historical_member_run "
                    "WHERE station_id=? AND target_local_date=? AND ensemble_system_id=? "
                    "AND qc_status='ACCEPTED'",
                    (station_id, event_date, system_id),
                ).fetchall()
                scope_rows = tuple(
                    (str(r[0] or ""), str(r[1] or ""), str(r[2]), float(r[3]))
                    for r in raw_rows
                    if r[3] is not None
                )
                with _FULL_DAY_MEMBER_VALUES_LOCK:
                    if len(_FULL_DAY_MEMBER_VALUES_CACHE) >= _FULL_DAY_MEMBER_VALUES_CACHE_MAX:
                        _FULL_DAY_MEMBER_VALUES_CACHE.clear()
                    _FULL_DAY_MEMBER_VALUES_CACHE[cache_key] = scope_rows
            rows = [
                r for r in scope_rows
                if r[0] and r[0] <= mid_iso and r[1] <= decision_at_utc
            ]
        except sqlite3.OperationalError:
            return None
    else:
        try:
            rows = conn.execute(
                "SELECT native_run_init_utc, archive_query_at_utc, member_id, raw_tmax_c "
                "FROM calibration_native_ensemble_historical_member_run "
                "WHERE station_id=? AND target_local_date=? AND ensemble_system_id=? "
                "AND qc_status='ACCEPTED' AND native_run_init_utc<=? AND archive_query_at_utc<=?",
                (station_id, event_date, system_id, mid_iso, decision_at_utc),
            ).fetchall()
        except sqlite3.OperationalError:
            return None
    if not rows:
        return None
    best_init = max(str(r[0]) for r in rows if r[0])
    by_member: dict[str, tuple[str, float]] = {}
    for init_u, q_u, m_id, val in rows:
        if str(init_u) != best_init or val is None:
            continue
        m_key = str(m_id)
        q_str = str(q_u or "")
        prev = by_member.get(m_key)
        if prev is None or q_str >= prev[0]:
            by_member[m_key] = (q_str, float(val))
    values = [v for _q, v in by_member.values()]
    if len(values) < 5:
        return None
    return values, best_init


def _calibrated_system_probability(
    *,
    values: Sequence[float],
    intervals: Mapping[str, Sequence[float | None]],
    bias_parameters: Mapping[str, Any],
    spread_parameters: Mapping[str, Any],
    reliability_parameters: Mapping[str, Any],
    soft_cap_llshift_c: float | None = None,
) -> dict[str, float]:
    current = [float(value) for value in values]
    mean = sum(current) / len(current)
    # The forms this build can reproduce, refused otherwise -- never served
    # as a silent constant in their place.  That silent fallback is the bug
    # this guard replaces: a level-dependent form was once fitted and gated
    # but never persisted, so every affected scope served a centre the OOS
    # gate never scored.  An absent field is the constant form (every
    # artifact before 2026-08-27 omits it).  The resolver is the trainer's
    # own -- ``native_ensemble_oos._resolved_bias_c`` -- so the centre served
    # here is the centre the certificate was earned on, by construction.
    correction_form = str(
        bias_parameters.get("correction_form") or "constant"
    )
    if correction_form not in ("constant", BIAS_CORRECTION_FORM):
        raise ContractError(
            "native_ensemble_p0_calibration_correction_form_unsupported"
        )
    bias = _resolved_bias_c(
        mean, bias_parameters, soft_cap_llshift_c=soft_cap_llshift_c,
    )
    # Every shift the artifact could ever apply is range-checked, not just
    # the one today's level selects: a bin holding an insane number is a
    # malformed artifact even on the days it is not chosen.
    all_biases = (
        [bias]
        if correction_form == "constant"
        else [float(value) for value in bias_parameters["bias_bin_shifts_c"]]
    )
    spread = float(spread_parameters["spread_factor"])
    reliability = float(
        reliability_parameters["reliability_weight"]
    )
    # Charter 247: the rule the artifact lays its width onto the members
    # with.  Absent on every artifact minted before the clause (stretch),
    # refused when it names a rule this build cannot run -- the same guard
    # as the correction form above, for the same reason.
    kernel_rule = str(
        spread_parameters.get("kernel_rule")
        or SINGLE_SYSTEM_KERNEL_RULE_STRETCH
    )
    if kernel_rule not in SINGLE_SYSTEM_KERNEL_RULES:
        raise ContractError(
            "native_ensemble_p0_calibration_kernel_rule_unsupported"
        )
    if (
        any(not -20.0 <= value <= 20.0 for value in all_biases)
        # The upper bound is the trainer's spread-factor cap in
        # native_ensemble_oos.py, not an independent judgement; the two must
        # move together or every artifact fitted at the cap is rejected here.
        or not 0.25 <= spread <= 5.0
        or not 0.0 < reliability <= 1.0
    ):
        raise ContractError(
            "native_ensemble_p0_calibration_parameters_invalid"
        )
    center = mean + bias
    corrected = [
        center + spread * (value - mean)
        for value in current
    ]
    # The kernel is the trainer's own resolver
    # (``native_ensemble_oos._member_kernel_bandwidth_c``), so the shape
    # served here is the shape the certificate was earned on: a lone member
    # (a point forecast) is dressed with its training residual, a dress_v1
    # artifact with a factor over 1 widens the kernel instead of the member
    # spacing (the variance-preserving shrink in ``_interval_probability``
    # lands the members back on their raw spacing), everything else keeps
    # the 0.5C kernel.
    member_probability = _interval_probability(
        corrected,
        intervals,
        bandwidth_c=_member_kernel_bandwidth_c(
            current, spread, spread_parameters
        ),
    )
    climate_samples = reliability_parameters.get("climate_samples_c")
    if not isinstance(climate_samples, list) or not climate_samples:
        raise ContractError(
            "native_ensemble_p0_reliability_samples_missing"
        )
    climate_probability = _interval_probability(
        [float(value) for value in climate_samples],
        intervals,
    )
    probability = {
        bucket: (
            reliability * member_probability[bucket]
            + (1.0 - reliability) * climate_probability[bucket]
        )
        for bucket in intervals
    }
    total = sum(probability.values())
    return {
        bucket: value / total
        for bucket, value in probability.items()
    }


def _ordered_buckets(
    intervals: Mapping[str, Sequence[float | None]],
) -> list[str]:
    def key(item: tuple[str, Sequence[float | None]]) -> tuple[float, float]:
        lower, upper = item[1]
        return (
            float("-inf") if lower is None else float(lower),
            float("inf") if upper is None else float(upper),
        )

    ordered = [str(bucket) for bucket, _bounds in sorted(
        intervals.items(),
        key=key,
    )]
    if len(ordered) != len(set(ordered)):
        raise ContractError("native_ensemble_p0_bucket_duplicate")
    return ordered


FORECAST_PHYSICS_HISTORY_DAYS = 180
_FORECAST_RADIATION_CACHE_TTL_SEC = 300.0
_FORECAST_RADIATION_CACHE_LOCK = threading.Lock()
_FORECAST_RADIATION_REFRESH_LOCK = threading.Lock()
# database_file -> (cached_mono, tail_sig, {station_id: [(local_date, sw), ...]})
_FORECAST_RADIATION_CACHE: dict[
    str, tuple[float, tuple[int, float | None, float | None, float | None], dict[str, list[tuple[str, float]]]]
] = {}
# database_file -> {station_id: {local_date: cloudcover_mean_pct}}
_FORECAST_CLOUDCOVER_CACHE: dict[str, dict[str, dict[str, float]]] = {}
# database_file -> {station_id: {local_date: windspeed_10m_max_kmh}}
_FORECAST_WINDMAX_CACHE: dict[str, dict[str, dict[str, float]]] = {}


def _load_forecast_radiation_index(
    conn: sqlite3.Connection,
) -> dict[str, list[tuple[str, float]]] | None:
    """Load and cache all reference_only radiation rows for a file-backed DB.

    The table holds ~11k rows (~0.18s to read once for all 49 stations),
    whereas issuing 3-4 uncached queries per ``compile_native_ensemble_p0``
    call stalled both ``reported-trajectory-worker_1`` and
    ``reported-trajectory-forecast-prefetch_0`` under concurrent SSOT load
    (up to 9.7s per query on 2026-12-02).  In-memory DBs bypass the cache so
    unit tests mutating rows in place always see immediate updates.

    Cache invalidation uses the table's own O(1) tail signature
    ``(max_rowid, tail_shortwave, tail_cloudcover)`` plus TTL, NOT ``conn.total_changes``:
    ``total_changes`` is per-connection across all tables, so sharing it in a
    DB-wide cache caused the writer thread (advancing ``total_changes`` on
    every unrelated commit) and the read-only prefetch thread
    (``total_changes == 0``) to ping-pong invalidate every lookup.
    """

    db_file = _main_database_file(conn)
    if not db_file:
        return None
    has_cloud_col = True
    has_wind_col = True
    try:
        tail_row = conn.execute(
            "SELECT rowid, shortwave_radiation_sum, cloudcover_mean, windspeed_10m_max "
            "FROM calibration_station_forecast_physics "
            "ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    except sqlite3.OperationalError:
        has_wind_col = False
        try:
            tail_row = conn.execute(
                "SELECT rowid, shortwave_radiation_sum, cloudcover_mean "
                "FROM calibration_station_forecast_physics "
                "ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        except sqlite3.OperationalError:
            has_cloud_col = False
            try:
                tail_row = conn.execute(
                    "SELECT rowid, shortwave_radiation_sum "
                    "FROM calibration_station_forecast_physics "
                    "ORDER BY rowid DESC LIMIT 1"
                ).fetchone()
            except sqlite3.Error:
                return None
    except sqlite3.Error:
        return None
    try:
        cnt_row = conn.execute("SELECT COUNT(*) FROM calibration_station_forecast_physics").fetchone()
        phys_row_count = int((cnt_row or [0])[0] or 0)
    except sqlite3.Error:
        phys_row_count = 0
    tail_sig = (
        (
            phys_row_count,
            int(tail_row[0]),
            float(tail_row[1]) if tail_row[1] is not None else None,
            float(tail_row[2]) if (has_cloud_col and len(tail_row) > 2 and tail_row[2] is not None) else None,
            float(tail_row[3]) if (has_wind_col and len(tail_row) > 3 and tail_row[3] is not None) else None,
        )
        if tail_row is not None
        else (0, 0, None, None, None)
    )
    now_mono = time.monotonic()
    with _FORECAST_RADIATION_CACHE_LOCK:
        cached = _FORECAST_RADIATION_CACHE.get(db_file)
        if (
            cached is not None
            and cached[1] == tail_sig
            and (now_mono - cached[0]) < _FORECAST_RADIATION_CACHE_TTL_SEC
        ):
            return cached[2]
    with _FORECAST_RADIATION_REFRESH_LOCK:
        now_mono = time.monotonic()
        with _FORECAST_RADIATION_CACHE_LOCK:
            cached = _FORECAST_RADIATION_CACHE.get(db_file)
            if (
                cached is not None
                and cached[1] == tail_sig
                and (now_mono - cached[0]) < _FORECAST_RADIATION_CACHE_TTL_SEC
            ):
                return cached[2]
        try:
            if has_cloud_col and has_wind_col:
                rows = conn.execute(
                    "SELECT station_id, local_date, shortwave_radiation_sum, cloudcover_mean, windspeed_10m_max "
                    "FROM calibration_station_forecast_physics "
                    "WHERE reference_only=1 AND (shortwave_radiation_sum IS NOT NULL OR cloudcover_mean IS NOT NULL OR windspeed_10m_max IS NOT NULL) "
                    "ORDER BY station_id, local_date DESC"
                ).fetchall()
            elif has_cloud_col:
                rows = conn.execute(
                    "SELECT station_id, local_date, shortwave_radiation_sum, cloudcover_mean "
                    "FROM calibration_station_forecast_physics "
                    "WHERE reference_only=1 AND (shortwave_radiation_sum IS NOT NULL OR cloudcover_mean IS NOT NULL) "
                    "ORDER BY station_id, local_date DESC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT station_id, local_date, shortwave_radiation_sum "
                    "FROM calibration_station_forecast_physics "
                    "WHERE reference_only=1 AND shortwave_radiation_sum IS NOT NULL "
                    "ORDER BY station_id, local_date DESC"
                ).fetchall()
        except sqlite3.Error:
            return None
        by_station: dict[str, list[tuple[str, float]]] = {}
        cloud_by_station: dict[str, dict[str, float]] = {}
        wind_by_station: dict[str, dict[str, float]] = {}
        for row in rows:
            st_k = str(row[0])
            d_k = str(row[1])
            if row[2] is not None:
                by_station.setdefault(st_k, []).append((d_k, float(row[2])))
            if has_cloud_col and len(row) > 3 and row[3] is not None:
                cloud_by_station.setdefault(st_k, {})[d_k] = float(row[3])
            if has_wind_col and len(row) > 4 and row[4] is not None:
                wind_by_station.setdefault(st_k, {})[d_k] = float(row[4])
        with _FORECAST_RADIATION_CACHE_LOCK:
            _FORECAST_RADIATION_CACHE[db_file] = (
                time.monotonic(),
                tail_sig,
                by_station,
            )
            _FORECAST_CLOUDCOVER_CACHE[db_file] = cloud_by_station
            _FORECAST_WINDMAX_CACHE[db_file] = wind_by_station
        return by_station


def _historical_forward_physics_row_as_of(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    as_of_utc: str | None,
) -> tuple[float | None, float | None, float | None] | None:
    """Strict-as-of (`captured_at_utc <= as_of_utc`, `capture_mode='forward'`) physics lookup for historical replays."""
    if not as_of_utc:
        return None
    try:
        as_of_day = str(as_of_utc)[:10]
        today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if len(as_of_day) == 10 and as_of_day >= (date.fromisoformat(today_iso) - timedelta(days=1)).isoformat():
            return None
        row = conn.execute(
            "SELECT shortwave_radiation_sum, cloudcover_mean, windspeed_10m_max "
            "FROM calibration_station_forecast_physics_version "
            "WHERE station_id=? AND local_date=? AND reference_only=1 "
            "AND capture_mode='forward' AND captured_at_utc<=? "
            "ORDER BY captured_at_utc DESC LIMIT 1",
            (station_id, event_date, str(as_of_utc)),
        ).fetchone()
        if row is not None:
            return (
                float(row[0]) if row[0] is not None else None,
                float(row[1]) if row[1] is not None else None,
                float(row[2]) if row[2] is not None else None,
            )
    except (sqlite3.Error, ValueError):
        return None
    return None


def _forecast_windspeed_10m_max(
    conn: sqlite3.Connection, *, station_id: str, event_date: str, as_of_utc: str | None = None
) -> float | None:
    """The models' forecast daily windspeed_10m_max (km/h) for this station-day (p0_ngr_v13)."""
    hist = _historical_forward_physics_row_as_of(conn, station_id=station_id, event_date=event_date, as_of_utc=as_of_utc)
    if hist is not None and hist[2] is not None:
        return hist[2]

    db_file = _main_database_file(conn)
    if db_file:
        _load_forecast_radiation_index(conn)
        with _FORECAST_RADIATION_CACHE_LOCK:
            wmap = _FORECAST_WINDMAX_CACHE.get(db_file)
            if wmap is not None:
                return (wmap.get(station_id) or {}).get(event_date)
    try:
        row = conn.execute(
            "SELECT windspeed_10m_max "
            "FROM calibration_station_forecast_physics "
            "WHERE station_id=? AND local_date=? AND reference_only=1",
            (station_id, event_date),
        ).fetchone()
    except sqlite3.Error:
        return None
    return float(row[0]) if row and row[0] is not None else None


def _forecast_cloudcover_mean(
    conn: sqlite3.Connection, *, station_id: str, event_date: str, as_of_utc: str | None = None
) -> float | None:
    """The models' forecast daily cloudcover_mean (%) for this station-day (p0_ngr_v12)."""
    hist = _historical_forward_physics_row_as_of(conn, station_id=station_id, event_date=event_date, as_of_utc=as_of_utc)
    if hist is not None and hist[1] is not None:
        return hist[1]

    db_file = _main_database_file(conn)
    if db_file:
        _load_forecast_radiation_index(conn)
        with _FORECAST_RADIATION_CACHE_LOCK:
            cmap = _FORECAST_CLOUDCOVER_CACHE.get(db_file)
            if cmap is not None:
                return (cmap.get(station_id) or {}).get(event_date)
    try:
        row = conn.execute(
            "SELECT cloudcover_mean "
            "FROM calibration_station_forecast_physics "
            "WHERE station_id=? AND local_date=? AND reference_only=1",
            (station_id, event_date),
        ).fetchone()
    except sqlite3.Error:
        return None
    return float(row[0]) if row and row[0] is not None else None


def _forecast_radiation_sum(
    conn: sqlite3.Connection, *, station_id: str, event_date: str, as_of_utc: str | None = None
) -> float | None:
    """The models' forecast daily shortwave radiation for this station-day."""
    hist = _historical_forward_physics_row_as_of(conn, station_id=station_id, event_date=event_date, as_of_utc=as_of_utc)
    if hist is not None and hist[0] is not None:
        return hist[0]

    index = _load_forecast_radiation_index(conn)
    if index is not None:
        for local_date, value in index.get(station_id, ()):
            if local_date == event_date:
                return value
            if local_date < event_date:
                break
        return None
    try:
        row = conn.execute(
            "SELECT shortwave_radiation_sum "
            "FROM calibration_station_forecast_physics "
            "WHERE station_id=? AND local_date=? AND reference_only=1",
            (station_id, event_date),
        ).fetchone()
    except sqlite3.Error:
        return None
    return float(row[0]) if row and row[0] is not None else None


def _forecast_radiation_history_dated(
    conn: sqlite3.Connection, *, station_id: str, event_date: str
) -> list[tuple[str, float]]:
    """Charter 160: the station's own radiation days before the event day.

    Dated, because each day is turned into a clearness index against its own
    date's top-of-atmosphere radiation; strictly earlier, because the rows for
    the days after the event are forward forecasts that were never history.
    """

    index = _load_forecast_radiation_index(conn)
    if index is not None:
        out: list[tuple[str, float]] = []
        for local_date, value in index.get(station_id, ()):
            if local_date < event_date:
                out.append((local_date, value))
                if len(out) >= FORECAST_PHYSICS_HISTORY_DAYS:
                    break
        return out
    try:
        rows = conn.execute(
            "SELECT local_date, shortwave_radiation_sum "
            "FROM calibration_station_forecast_physics "
            "WHERE station_id=? AND local_date<? AND reference_only=1 "
            "AND shortwave_radiation_sum IS NOT NULL "
            "ORDER BY local_date DESC LIMIT ?",
            (station_id, event_date, FORECAST_PHYSICS_HISTORY_DAYS),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [(str(row[0]), float(row[1])) for row in rows]


def _forecast_radiation_history(
    conn: sqlite3.Connection, *, station_id: str, event_date: str
) -> list[float]:
    """This station's own recent radiation record, excluding the event day.

    Radiation is a site quantity -- latitude, season and climate set its
    scale -- so it is standardised against the station's own history rather
    than a fleet constant, and the day being scored is excluded so it cannot
    standardise itself.
    """

    index = _load_forecast_radiation_index(conn)
    if index is not None:
        out: list[float] = []
        for local_date, value in index.get(station_id, ()):
            if local_date < event_date:
                out.append(value)
                if len(out) >= FORECAST_PHYSICS_HISTORY_DAYS:
                    break
        return out
    try:
        rows = conn.execute(
            "SELECT shortwave_radiation_sum "
            "FROM calibration_station_forecast_physics "
            "WHERE station_id=? AND local_date<? AND reference_only=1 "
            "AND shortwave_radiation_sum IS NOT NULL "
            "ORDER BY local_date DESC LIMIT ?",
            (station_id, event_date, FORECAST_PHYSICS_HISTORY_DAYS),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [float(row[0]) for row in rows]


def _shift_probability_c(
    probability: Mapping[str, float],
    *,
    ordered: Sequence[str],
    bucket_centers_c: Sequence[float],
    intervals: Mapping[str, Sequence[float | None]],
) -> dict[str, float]:
    """Move a bucketed distribution along the temperature axis.

    Each bucket's mass is carried to where its centre lands after the shift
    and split linearly between the two buckets it falls between, so a shift
    smaller than a bucket width still moves mass rather than rounding to
    nothing.  Mass leaving the edge stays in the edge bucket: the open-ended
    buckets are unbounded, so nothing falls off the end.
    """

    original_centers = _bucket_centers(intervals, ordered)
    shifted = {str(bucket): 0.0 for bucket in ordered}
    for index, bucket in enumerate(ordered):
        mass = float(probability[str(bucket)])
        if mass <= 0.0:
            continue
        target = float(bucket_centers_c[index])
        position = 0
        while (
            position + 1 < len(original_centers)
            and original_centers[position + 1] <= target
        ):
            position += 1
        if target <= original_centers[0]:
            shifted[str(ordered[0])] += mass
            continue
        if target >= original_centers[-1]:
            shifted[str(ordered[-1])] += mass
            continue
        lower_c = original_centers[position]
        upper_c = original_centers[position + 1]
        span = upper_c - lower_c
        weight_upper = (target - lower_c) / span if span > EPS else 0.0
        shifted[str(ordered[position])] += mass * (1.0 - weight_upper)
        shifted[str(ordered[position + 1])] += mass * weight_upper
    total = sum(shifted.values())
    if total <= 0.0:
        raise ContractError("native_ensemble_p0_shift_probability_empty")
    return {key: value / total for key, value in shifted.items()}


def _distribution_sigma_c(
    probability: Mapping[str, float],
    bucket_centers_c: Sequence[float],
) -> float:
    """The served distribution's own spread in degrees.

    Used only to express the conditioning signals in a scale-free way (a
    2C gap means something different on a 1C-spread day than on a 4C one).
    """

    ordered_values = list(probability.values())
    if len(ordered_values) != len(bucket_centers_c):
        raise ContractError("native_ensemble_p0_bucket_center_count_invalid")
    return distribution_sigma_c(ordered_values, bucket_centers_c)


# A median needs three points to be a median; over two peers it is their
# midpoint and one outlier carries it.  The constant is the FLOOR of the
# borrow cap, not the cap itself (charter 62): the working cap is the
# largest offset this station's own certified peers have measured, never
# below this fleet-wide floor.  It was the whole cap when +1.94C
# (NOAA_AIGEFS_025) was the largest offset anywhere; the certified fits
# have since measured +5.84C at RCSS, and clamping a tropical borrow to a
# temperate constant was itself a 1.5-3.8C cold error.
PROVISIONAL_BIAS_MIN_PEERS = 3
PROVISIONAL_BIAS_ABS_CAP_C = 2.0
# Charter 101: before borrowing a peer's parameters, ask the system for its
# own, fitted at the same station, season and lead bucket under a different
# run cycle.
#
# The provisional path was written for a system too young to have a fit.
# Measured 2026-09-06, that is not who walks it: the four incumbent global
# ensembles do, on 06Z and 12Z packets, because the training lane has fitted
# only 00Z and 18Z -- ECMWF and GEFS hold 14,178 and 14,373 artifacts each
# across all 45 stations and NOT ONE for 06Z or 12Z, while the serving lane
# began serving those cycles in early September (provisional envelopes rose
# 3% -> 10% between 09-02 and 09-04).  Every 06Z member went provisional,
# 111 of 111.  The scope is young; the model is not.
#
# And the peer borrow refuses far more often than it lends: 90 of ECMWF's 95
# provisional envelopes and 128 of GEFS's 134 fell to bias 0.0 for want of
# three certified peers, which serves the raw centre of a family measured to
# run 0.8C cold.  Widening cannot cover a centre offset; spread says how
# unsure a member is, bias says where it aims.
#
# The borrow is safe because it was measured, not assumed.  Across the 114
# (system, station, season, lead) combinations holding both a 00Z and an 18Z
# fit, the two run cycles' bias differs by a median of 0.198C (p90 0.552,
# max 1.255, signed mean +0.013 -- no systematic offset).  That is four to
# six times smaller than the 0.7-1.2C error the zero it replaces carries.
#
# No cap on this borrow, deliberately: the number is the system's own
# measurement, and the 2026-08-25 note above records what capping a borrow
# to a fleet constant cost when the station genuinely needed more.
CROSS_CYCLE_PARAMETER_BORROW = (
    os.environ.get("PM_CROSS_CYCLE_PARAMETER_BORROW", "").strip().lower()
    or "on"
)
if CROSS_CYCLE_PARAMETER_BORROW not in {"on", "off"}:
    raise RuntimeError(
        f"unknown cross cycle parameter borrow mode: "
        f"{CROSS_CYCLE_PARAMETER_BORROW}"
    )
def _bucket_centers(
    intervals: Mapping[str, Sequence[float | None]],
    ordered: Sequence[str],
) -> list[float]:
    """A representative temperature per bucket, for histogram shifting.

    Interior buckets take their midpoint.  An open edge bucket has no
    midpoint, so it takes the point half a degree beyond its finite bound --
    the same 1C pitch as its neighbours -- which only matters as the anchor
    the consensus shift measures distances against.

    The convention lives in ``center_width_calibration.served_bucket_axis``
    (charter 190), which the width fit reads too; this is its centres.
    """

    return _served_axis(intervals, ordered)[0]


def _served_axis(
    intervals: Mapping[str, Sequence[float | None]],
    ordered: Sequence[str],
) -> tuple[list[float], tuple[float | None, float | None]]:
    """``served_bucket_axis`` with this module's contract error."""

    try:
        return served_bucket_axis(intervals, ordered)
    except ValueError as exc:
        raise ContractError(
            "native_ensemble_p0_bucket_interval_invalid"
        ) from exc


def _bucket_for_value(
    value: float,
    intervals: Mapping[str, Sequence[float | None]],
) -> str:
    matches = [
        str(bucket)
        for bucket, bounds in intervals.items()
        if (
            len(bounds) == 2
            and (bounds[0] is None or value >= float(bounds[0]))
            and (bounds[1] is None or value < float(bounds[1]))
        )
    ]
    if len(matches) != 1:
        raise ContractError(
            "native_ensemble_p0_bucket_contract_not_exhaustive"
        )
    return matches[0]


_VALID_NATIVE_RUN_CYCLES = frozenset({"00Z", "06Z", "12Z", "18Z"})


def _taf_envelope_witness(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    decision_at_utc: str,
) -> dict[str, str] | None:
    """Latest pre-decision TAF TX for this station-day, or None.

    Measured on 24 celsius station-days, the forecaster's TX fell outside the
    model-center envelope 10 times and the settled bucket followed the TAF in
    7 of them.  An envelope that excludes the human forecast therefore forbids
    the winning bucket about a third of the time; the TX is admitted as one
    more center in the min/max below, widening but never narrowing.
    """

    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name='calibration_forward_taf_capture'"
    ).fetchone() is None:
        # A deployment without the TAF lane has no TAF evidence at all --
        # that is absence, not failure, mirroring the truth-exclusions rule
        # that a missing file means an empty set.
        return None
    try:
        rows = conn.execute(
            "SELECT tx_c, content_sha256, issued_at_utc, revision_sequence, "
            "revision_id, "
            "cloud_cover_fraction, precipitation_probability, wind_speed_mps "
            "FROM calibration_forward_taf_capture "
            "WHERE station_id=? AND event_date=? AND tx_c IS NOT NULL "
            # Knowable, not merely issued: a bulletin issued before the
            # decision but received after it did not exist for this compile.
            # Live, every row in the table was received before any compile
            # can read it, so this changes nothing there; a strict as-of
            # replay is where issue-time alone let a compile read a TAF that
            # had not arrived (review of 2026-09-13: issued 06:00, received
            # 10:00, selected at 08:00).
            "AND issued_at_utc<=? AND received_at_utc<=? "
            "ORDER BY issued_at_utc DESC, revision_sequence DESC",
            (station_id, event_date, decision_at_utc, decision_at_utc),
        ).fetchall()
    except sqlite3.Error as exc:
        # The TAF is mandatory envelope evidence, not an optional garnish: a
        # swallowed query error here compiles a narrower envelope that then
        # forbids the forecaster's bucket for the rest of the root's life.
        # "No TX issued" is a legitimate None; "could not ask" is not.
        raise ContractError(
            "FAIL_CLOSED_NO_P0:taf_envelope_witness_query_failed"
        ) from exc
    # 「以最新的为准」 (2026-09-23): a revision restated since carries its
    # newest restatement knowable now; the one it restated is not the TAF.
    # With no restatement the first row is the row ``LIMIT 1`` returned.
    known_ids = [candidate[4] for candidate in rows]
    row = next(
        (
            candidate for candidate in rows
            if taf_restatement_is_current(candidate[4], known_ids)
        ),
        None,
    )
    if row is None or row[0] is None:
        return None
    return {
        "tx_c": f"{float(row[0]):.12g}",
        "cloud_cover_fraction": row[5],
        "precipitation_probability": row[6],
        "wind_speed_mps": row[7],
        "capture_content_sha256": str(row[1] or ""),
        "issued_at_utc": str(row[2] or ""),
        "revision_sequence": str(row[3] if row[3] is not None else ""),
        "forecast_revision_id": str(row[4] or ""),
    }


def _station_issues_taf_tx(
    conn: sqlite3.Connection,
    *,
    station_id: str,
) -> bool:
    """Whether this airport has ever published a TAF TX group.

    A property of the aerodrome's own reporting practice, not of today's
    capture: 28 of the 45 stations never carry TX, so waiting for one is
    waiting forever.  Answered from the whole capture history rather than the
    current day so a quiet day at a TX-issuing station is not mistaken for a
    station that does not issue at all.
    """

    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name='calibration_forward_taf_capture'"
    ).fetchone() is None:
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM calibration_forward_taf_capture "
            "WHERE station_id=? AND tx_c IS NOT NULL LIMIT 1",
            (station_id,),
        ).fetchone()
    except sqlite3.Error as exc:
        # False here silently reclassifies a TX-issuing aerodrome as one
        # that never issues, and every downstream TAF obligation evaporates
        # with it.  An unanswerable question fails closed.
        raise ContractError(
            "FAIL_CLOSED_NO_P0:taf_station_capability_query_failed"
        ) from exc
    return row is not None


def _require_aggregator_fallback_authority(
    forward_packet: Mapping[str, Any],
) -> None:
    """Reject a republisher packet unless it carries its non-native limits.

    This is deliberately checked again at P0 compilation rather than relying
    on the candidate-store ingress: a forward inbox is a handoff boundary and
    must not be able to turn an Open-Meteo payload into native arrival proof.
    """

    authority = forward_packet.get("source_authority")
    if not isinstance(authority, Mapping):
        raise ContractError(
            "FAIL_CLOSED_NO_P0:aggregator_fallback_authority_missing"
        )
    if (
        authority.get("source_role") != "aggregator_republisher"
        or authority.get("native_run_init_known") is not False
        or authority.get("native_publication_at_known") is not False
        or authority.get("native_arrival_index_eligible") is not False
        or authority.get("formal_p0_eligible") is not False
        or authority.get("production_no_live_calibration_candidate")
        is not True
        or forward_packet.get("evidence_role")
        != OBSERVATIONAL_EVIDENCE_ROLE
        or forward_packet.get("oos_event_temporal_scope")
        != FORWARD_OOS_TEMPORAL_SCOPE
        or forward_packet.get("strict_oos_sample_eligible") is not False
        or forward_packet.get("can_substitute_for_formal_promotion")
        is not False
        or authority.get("evidence_role")
        != OBSERVATIONAL_EVIDENCE_ROLE
        or authority.get("oos_event_temporal_scope")
        != FORWARD_OOS_TEMPORAL_SCOPE
        or authority.get("counts_as_strict_oos") is not False
        or authority.get("historical_oos_contract_bound") is not False
        or authority.get("can_substitute_for_formal_promotion")
        is not False
    ):
        raise ContractError(
            "FAIL_CLOSED_NO_P0:aggregator_fallback_authority_invalid"
        )


def _official_forward_lineage(
    forward_packet: Mapping[str, Any],
    *,
    observed_system_ids: Sequence[str],
    captured: datetime,
) -> dict[str, Any]:
    """Resolve official packet timing without inventing a common cycle."""

    packet_cycle = str(forward_packet.get("run_cycle") or "").strip()
    packet_scope = str(
        forward_packet.get("run_cycle_scope") or ""
    ).strip()
    cycle_by_system_raw = forward_packet.get("run_cycle_by_system")
    init_by_system_raw = forward_packet.get("run_init_utc_by_system")
    query_by_system_raw = forward_packet.get(
        "archive_query_at_utc_by_system"
    )
    mixed = (
        packet_cycle == MIXED_NATIVE_CYCLES
        or packet_scope == "PER_SYSTEM_NATIVE_CYCLE"
    )
    observed = {str(system_id) for system_id in observed_system_ids}

    def _mapping_or_missing(
        value: Any,
        error: str,
    ) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise ContractError(error)
        resolved = {str(key): item for key, item in value.items()}
        if set(resolved) != observed:
            raise ContractError(error)
        return resolved

    def _timestamp(value: Any, error: str) -> datetime:
        try:
            parsed = datetime.fromisoformat(
                str(value or "").replace("Z", "+00:00")
            )
        except (TypeError, ValueError) as exc:
            raise ContractError(error) from exc
        if parsed.tzinfo is None:
            raise ContractError(error)
        return parsed.astimezone(captured.tzinfo)

    if mixed:
        cycle_by_system = _mapping_or_missing(
            cycle_by_system_raw,
            "native_ensemble_p0_mixed_cycle_lineage_missing",
        )
        init_by_system = _mapping_or_missing(
            init_by_system_raw,
            "native_ensemble_p0_mixed_init_lineage_missing",
        )
        query_by_system = _mapping_or_missing(
            query_by_system_raw,
            "native_ensemble_p0_mixed_arrival_lineage_missing",
        )
        for system_id in sorted(observed):
            cycle = str(cycle_by_system[system_id] or "").strip()
            if cycle not in _VALID_NATIVE_RUN_CYCLES:
                raise ContractError(
                    "native_ensemble_p0_mixed_cycle_lineage_invalid"
                )
            run_init = _timestamp(
                init_by_system[system_id],
                "native_ensemble_p0_mixed_init_lineage_invalid",
            )
            archive_query = _timestamp(
                query_by_system[system_id],
                "native_ensemble_p0_mixed_arrival_lineage_invalid",
            )
            # A point forecast's run_init is its issuance instant -- 11:05,
            # 17:08 -- and its cycle is the label that pairs it with model
            # cohorts, so the label-hour equality holds only for models.  The
            # packet builder already waives it for point systems; this
            # revalidation must agree with the builder or every MIXED packet
            # observing a TAF dies here after being built successfully.  The
            # ordering conditions stay for everyone: an issuance from the
            # future is wrong no matter what class of system claims it.
            if (
                (
                    system_id not in POINT_FORECAST_SYSTEMS
                    and run_init.hour != int(cycle[:2])
                )
                or archive_query < run_init
                or archive_query > captured
                or run_init > captured
            ):
                raise ContractError(
                    "native_ensemble_p0_mixed_lineage_timestamp_mismatch"
                )
        availability = forward_packet.get("availability_evidence")
        if not isinstance(availability, Mapping):
            raise ContractError(
                "native_ensemble_p0_mixed_availability_evidence_missing"
            )
        availability_by_system = availability.get("by_system")
        if not isinstance(availability_by_system, Mapping):
            raise ContractError(
                "native_ensemble_p0_mixed_availability_evidence_missing"
            )
        if {
            str(key) for key in availability_by_system
        } != observed:
            raise ContractError(
                "native_ensemble_p0_mixed_availability_evidence_incomplete"
            )
        availability_identity = {
            key: value
            for key, value in availability.items()
            if key != "content_sha256"
        }
        if (
            availability.get("content_sha256")
            != content_sha256(availability_identity)
        ):
            raise ContractError(
                "native_ensemble_p0_mixed_availability_evidence_invalid"
            )
        for system_id in sorted(observed):
            receipt = availability_by_system[system_id]
            if not isinstance(receipt, Mapping):
                raise ContractError(
                    "native_ensemble_p0_mixed_availability_evidence_invalid"
                )
            if (
                str(receipt.get("run_cycle") or "")
                != str(cycle_by_system[system_id])
                or str(receipt.get("run_init_utc") or "")
                != str(init_by_system[system_id])
                or str(receipt.get("archive_query_at_utc") or "")
                != str(query_by_system[system_id])
            ):
                raise ContractError(
                    "native_ensemble_p0_mixed_availability_evidence_mismatch"
                )
        return {
            "mixed": True,
            "run_cycle": MIXED_NATIVE_CYCLES,
            "run_cycle_scope": "PER_SYSTEM_NATIVE_CYCLE",
            "run_cycle_by_system": {
                system_id: str(cycle_by_system[system_id])
                for system_id in sorted(observed)
            },
            "run_init_utc_by_system": {
                system_id: str(init_by_system[system_id])
                for system_id in sorted(observed)
            },
            "archive_query_at_utc_by_system": {
                system_id: str(query_by_system[system_id])
                for system_id in sorted(observed)
            },
            "availability_evidence": dict(availability),
        }

    if packet_cycle not in _VALID_NATIVE_RUN_CYCLES:
        raise ContractError("native_ensemble_p0_official_scope_invalid")
    if cycle_by_system_raw is None:
        cycle_by_system = {
            system_id: packet_cycle
            for system_id in sorted(observed)
        }
    else:
        cycle_by_system = _mapping_or_missing(
            cycle_by_system_raw,
            "native_ensemble_p0_same_cycle_lineage_invalid",
        )
        if any(
            str(value or "").strip() != packet_cycle
            for value in cycle_by_system.values()
        ):
            raise ContractError(
                "native_ensemble_p0_same_cycle_lineage_mismatch"
            )
    init_by_system = (
        None
        if init_by_system_raw is None
        else _mapping_or_missing(
            init_by_system_raw,
            "native_ensemble_p0_same_cycle_init_lineage_invalid",
        )
    )
    query_by_system = (
        None
        if query_by_system_raw is None
        else _mapping_or_missing(
            query_by_system_raw,
            "native_ensemble_p0_same_cycle_arrival_lineage_invalid",
        )
    )
    if init_by_system is not None:
        for system_id in sorted(observed):
            run_init = _timestamp(
                init_by_system[system_id],
                "native_ensemble_p0_same_cycle_init_lineage_invalid",
            )
            # Same waiver as the mixed path: a point forecast's label pairs
            # it with the cohort, its issuance hour jitters.
            if (
                system_id not in POINT_FORECAST_SYSTEMS
                and run_init.hour != int(packet_cycle[:2])
            ) or run_init > captured:
                raise ContractError(
                    "native_ensemble_p0_same_cycle_init_lineage_mismatch"
                )
    if query_by_system is not None:
        for system_id in sorted(observed):
            archive_query = _timestamp(
                query_by_system[system_id],
                "native_ensemble_p0_same_cycle_arrival_lineage_invalid",
            )
            if archive_query > captured:
                raise ContractError(
                    "native_ensemble_p0_same_cycle_arrival_lineage_mismatch"
                )
    return {
        "mixed": False,
        "run_cycle": packet_cycle,
        "run_cycle_scope": "SAME_NATIVE_CYCLE",
        "run_cycle_by_system": cycle_by_system,
        "run_init_utc_by_system": init_by_system or {},
        "archive_query_at_utc_by_system": query_by_system or {},
        "availability_evidence": forward_packet.get(
            "availability_evidence"
        ),
    }


def seated_evidence_received_at(
    archive_query_at_utc_by_system: Mapping[str, Any] | None,
    *,
    seated_system_ids: Sequence[str],
) -> datetime | None:
    """The newest archive receipt among the systems a P0 actually seats.

    A packet's ``received_at_utc`` is the newest receipt of *any* archive in
    it, and the TTL used to run from there -- so an archive that entered the
    snapshot and was then left out of the blend renewed the probability of
    the systems that were in it.  Measured 2026-09-11..12: every one of the
    349 same-run P0 re-mints that extended freshness did so on an unseated
    archive, and KSFO 2026-09-11 at 01:39Z served a P0 built only on ICON and
    GEM from 00Z (received 07:53Z) as fresh until 07:31Z because ECMWF and
    GEFS 18Z -- both excluded from the blend -- had just been captured.

    The newest of the seated receipts rather than the oldest: it is the same
    reading ``available_at`` has always had ("the snapshot knows what its
    newest member knows"), restricted to the members that are in it.  None
    when a seated system has no readable receipt; callers fall back to the
    packet's own clock rather than invent one.

    One function for the compiler that mints the window and the capture probe
    that decides whether to re-read, so the two cannot come to disagree on
    what is usable.  When they did (the probe's own note in the worker), a
    packet the compiler refused kept satisfying the probe, no fresh capture
    was ever asked for, and the inbox aged out with nothing to replace it.
    """

    if not isinstance(archive_query_at_utc_by_system, Mapping):
        return None
    seated = [str(system_id) for system_id in seated_system_ids]
    if not seated:
        return None
    receipts: list[datetime] = []
    for system_id in seated:
        raw = str(archive_query_at_utc_by_system.get(system_id) or "").strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return None
        receipts.append(parsed.astimezone(timezone.utc))
    return max(receipts)


def _activation_rank(
    item: tuple[Any, Sequence[str], Sequence[str], int],
    *,
    observed_set: set[str],
    pool_first: bool,
    seats_usable: Callable[[Sequence[str]], bool] | None = None,
    retained_weight: Mapping[str, float] | None = None,
) -> tuple[Any, ...]:
    """Sort key over compatible activations, highest first.

    ``item`` is (activation row, seated system ids, cycle riders, same-run
    fresh count).  Under charter 134: a seat whose evidence keeps the P0
    usable first, then a pool seat, then exact packet match.  A pool seat
    then ranks breadth (charter 243), fewest riders, freshest runs, the pool
    weight it keeps (``retained_weight``, keyed by activation id), its
    activation instant, generation and id (charter 236); a contest row keeps
    its older order -- fewest riders, freshest runs, activation instant,
    breadth, generation, id.  See the comments at the call site for why
    each key sits where it does.

    ``seats_usable`` answers the freshness question the compile asks after
    choosing, for each candidate before it: the pool key alone put a view
    without the packet's freshest system ahead of a contest set that had it,
    and that P0 then failed ``seated_evidence_stale`` (ZGSZ and KHOU in the
    2026-09-14 05:22Z inbox, both served by the contest rule).  Read only
    with ``pool_first``, so the contest rule's order is unchanged.
    """

    row, member_ids, riders, fresh_count = item
    usable = (
        True
        if not pool_first or seats_usable is None
        else bool(seats_usable(member_ids))
    )
    pool_seat = (
        bool(pool_first) and STABLE_POOL_WEIGHT_RULE in str(row[15] or "")
    )
    exact = set(member_ids) == observed_set
    if pool_seat:
        # Charter 243 (2026-10-02): a pool seat ranks breadth before its
        # rider count and fresh count.  Every pool view is a certified seat
        # of currently qualified systems (charter 134), so the stale-contest
        # failure the rider key guarded against cannot recur under the pool;
        # what the key did in practice was seat the two or three systems
        # whose runs happened to match a fitted pairing exactly and leave
        # the other certified families out for hours (36-48h: 20% of the
        # time, <=36h: 10%, 2026-10-01).  Measured on the 2026-01..09 replay
        # (docs/research/seating_hour_bucket_split_20261002): seating every
        # observed system against the freshest-bucket seat alone, LogScore
        # -0.065 [-0.096, -0.038], Brier -0.011, CRPS -0.016; -0.123 where
        # only two had been seated.
        return (
            usable,
            pool_seat,
            exact,
            len(member_ids),
            -len(riders),
            int(fresh_count),
            float((retained_weight or {}).get(str(row[0]), 0.0)),
            str(row[4] or ""),
            int(row[3]),
            str(row[0]),
        )
    head = (
        usable,
        pool_seat,
        exact,
        -len(riders),
        int(fresh_count),
    )
    return (
        *head,
        str(row[4] or ""),
        len(member_ids),
        int(row[3]),
        str(row[0]),
    )


def pool_retained_weights(
    items: Sequence[tuple[Any, Sequence[str], Sequence[str], int]],
    weights_by_selection: Mapping[str, Mapping[str, float]],
) -> dict[str, float]:
    """Charter 236: the pool weight each seat keeps, keyed by activation id.

    Two same-size views of one pool differ only in whom they leave out, so
    the one to serve is the one leaving out the system the pool weighs
    least.  A system's weight is its mean over the same-size pool views that
    seat it (each view's own certified weights, ``row[13]`` naming its
    selection evidence); a view keeps the sum over its members.  Only
    ``items`` that are pool seats should be passed, and the number is a tie
    break under breadth -- it never outranks a larger view.
    """

    by_size: dict[int, dict[str, list[float]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row, member_ids, _riders, _fresh in items:
        weights = weights_by_selection.get(str(row[13] or "")) or {}
        for system_id in member_ids:
            if system_id in weights:
                by_size[len(member_ids)][str(system_id)].append(
                    float(weights[system_id])
                )
    retained: dict[str, float] = {}
    for row, member_ids, _riders, _fresh in items:
        means = by_size.get(len(member_ids)) or {}
        retained[str(row[0])] = sum(
            sum(means[str(system_id)]) / len(means[str(system_id)])
            for system_id in member_ids
            if means.get(str(system_id))
        )
    return retained


def _selection_weights_by_sha(
    conn: sqlite3.Connection, selection_shas: Sequence[str]
) -> dict[str, dict[str, float]]:
    """Certified seat weights per selection evidence, read in bounded batches."""

    ordered = sorted({str(sha) for sha in selection_shas if sha})
    weights: dict[str, dict[str, float]] = {}
    # ``_SELECTION_WEIGHTS_MEMO``: what an earlier compile read for a sha.
    database_file = (
        _main_database_file(conn)
        if ADMITTED_SCOPE_MEMO_ENABLED and ordered else ""
    )
    if database_file:
        unread = []
        for sha in ordered:
            kept = _SELECTION_WEIGHTS_MEMO.get((database_file, sha))
            if kept is None:
                unread.append(sha)
            else:
                weights[sha] = dict(kept)
        ordered = unread
    for start in range(0, len(ordered), 500):
        chunk = ordered[start:start + 500]
        for sha, text in conn.execute(
            "SELECT content_sha256,selected_weights_json "
            "FROM calibration_cross_native_ensemble_selection_evidence "
            f"WHERE content_sha256 IN ({','.join('?' * len(chunk))})",
            chunk,
        ).fetchall():
            try:
                parsed = json.loads(str(text or "{}"))
            except ValueError:
                continue
            if isinstance(parsed, Mapping):
                weights[str(sha)] = {
                    str(key): float(value)
                    for key, value in parsed.items()
                    if isinstance(value, (int, float))
                }
                if database_file:
                    if len(_SELECTION_WEIGHTS_MEMO) >= SELECTION_WEIGHTS_MEMO_MAX:
                        # Evict the oldest quarter instead of clearing the whole
                        # memo; clearing 100% when the active fleet exceeded
                        # 100k shas forced a 96 s re-read on every cycle.
                        drop = max(1, len(_SELECTION_WEIGHTS_MEMO) // 4)
                        for stale_key in list(_SELECTION_WEIGHTS_MEMO)[:drop]:
                            _SELECTION_WEIGHTS_MEMO.pop(stale_key, None)
                    _SELECTION_WEIGHTS_MEMO[(database_file, str(sha))] = dict(
                        weights[str(sha)]
                    )
    return weights


def _activations_ambiguous(
    activations: Sequence[tuple[Any, Sequence[str], Sequence[str], int]],
    *,
    pool_first: bool,
) -> bool:
    """Whether the two best compatible activations are indistinguishable.

    Equal on membership, riders, same-run fresh count, activation instant
    and generation means the rank could only separate them by id, and under
    the contest rule that is refused: two contest picks of one set are two
    different claims about the same holdout.  A pool seat on top is served
    instead (charter 134): both are certified seats of the same systems
    under one rule, and the content-addressed id picks the same one every
    cycle.  Measured on the deploy's first rotated station, WMKK
    2026-09-14T04:01Z, whose exact and shared-window cohorts minted the
    whole four-system pool at h00_12 under the labels 00Z and
    MIXED_NATIVE_CYCLES in one generation.
    """

    if len(activations) < 2:
        return False
    first, second = activations[0], activations[1]
    first_pool = STABLE_POOL_WEIGHT_RULE in str(first[0][15] or "")
    second_pool = STABLE_POOL_WEIGHT_RULE in str(second[0][15] or "")
    if pool_first and first_pool:
        return False
    return (
        first_pool == second_pool
        and len(first[1]) == len(second[1])
        and set(first[1]) == set(second[1])
        and len(first[2]) == len(second[2])
        and int(first[3]) == int(second[3])
        and str(first[0][4] or "") == str(second[0][4] or "")
        and int(first[0][3]) == int(second[0][3])
    )



def _ADMITTED_ROWS_SQL(activation_sql: str) -> str:
    """The activation read, re-aimed at a list of ids (see its caller)."""

    kind = "WHERE a.artifact_kind="
    if (
        activation_sql.count("AND a.station_id=? ") != 1
        or activation_sql.count(kind) != 1
    ):
        raise ContractError("native_p0_admitted_rows_sql_shape")
    # Both: with only the station hidden, a hundred ids sent the planner to
    # the artifact_kind index -- every CROSS activation in the store, 2 s a
    # call (2026-10-02 replay of 82 live packets, 26 s -> 130 s).
    return activation_sql.replace(
        "AND a.station_id=? ", "AND +a.station_id=? "
    ).replace(kind, "WHERE +a.artifact_kind=")


# The evidence test's answer for a scope, kept between compiles.
#
# The test walks every valid activation of the scope and seeks each one's
# artifact -- 1,400-2,800 random index pages a scope on a store five times
# the machine's memory -- then asks the pairing's latest evaluation, a hundred
# lookups more: 0.33 s and 0.18 s a compile, 108 s of a 511 s cycle
# (2026-10-03).  Its answer is a function of two sets only: the activations
# valid at the decision instant and the evaluations visible at it.  All three
# tables are append-only by trigger (``append_only``), so a row never changes
# under its id and a set that lists the same ids is the same set -- and both
# sets list off covering indexes in scope order, 11 ms and 36 ms.  The scopes
# move when a refit mints or a batch expires, once or twice a day each.
#
# Kept per database file and scope: the digest of the two id lists, the
# admitted activation ids, their rows read whole, and the evaluation rows of
# the admitted pairings (the loop below asks for exactly those again).  A
# store with no file -- a test's ``:memory:`` -- keeps nothing.  "0" restores
# the read on every compile, which is the same answer slower.
#
# Most compiles do not walk the two lists either (the walks were 71 ms a
# compile, 11 s a cycle, once the test itself was kept).  Both tables only
# grow, and a new row takes a rowid above every old one, so while each
# table's largest rowid is what it was when the scope was kept, the tables
# are what they were; what can still move the two sets is the clock --
# a valid activation reaching its ``valid_until``, a minted one reaching its
# ``valid_from``, an evaluation stamped ahead of the instant coming into
# view.  The walk that kept the scope notes the earliest such moment (its
# ``horizon``); from the instant it was kept until that moment, with both
# rowids unmoved, the sets are the ones kept and the answer is given without
# a walk.  Anything else -- a row added anywhere, the horizon reached, an
# instant before the one kept -- walks the lists and compares the digest.
ADMITTED_SCOPE_MEMO_ENABLED = (
    os.environ.get("PM_NATIVE_P0_ADMITTED_MEMO", "1").strip().lower()
    not in {"0", "off", "false", "no"}
)
ADMITTED_SCOPE_MEMO_MAX_SCOPES = 512
# Near-mark reach used to lower the increment base when a walk sees rows
# stamped just ahead of its decision instant.
ADMITTED_INCREMENT_ROWS_MAX = 20_000
SELECTION_WEIGHTS_MEMO_MAX = 400_000
# key -> (digest, admitted ids, admitted pairings' evaluation rows,
#         admitted rows whole, (kept at, horizon, rowid marks) or None,
#         (kept at, first row ahead, (activation, evaluation) base marks,
#          {admitted id: valid_until}) or None)
_ADMITTED_SCOPE_MEMO: dict[tuple[str, ...], tuple[Any, ...]] = {}
# The scope's previous entry, at an earlier instant (2026-10-16).  The
# compiles of one cycle do not share an instant: the forward loop asks at the
# moment an official capture lands, the checkpoints and the decision loop at
# the cycle's own instant, which is earlier -- and an answer is stepped only
# forward in time, so each capture sent the scopes it touched back to the
# walk (66-163 s spikes).  With the two latest entries kept, a compile steps
# from the latest one at or before its instant.
_ADMITTED_SCOPE_PRIOR: dict[tuple[str, ...], tuple[Any, ...]] = {}
# Up to twelve distinct recent instants per scope (2026-11-26, P0): four slots
# still evicted earlier instants when forward captures interleaved with replay
# compiles (40 full walks / 473 s in one cycle).
_ADMITTED_SCOPE_HISTORY_MAX = 12
_ADMITTED_SCOPE_HISTORY: dict[tuple[str, ...], list[tuple[Any, ...]]] = {}
# Persistent SSD cache for ``_ADMITTED_SCOPE_MEMO`` (P0, 2026-11-26): avoids
# 25-40 minute full cold walks across all ~150 scopes on every daemon restart.
# Every entry carries its exact append-only ``rowid_marks`` (``walk_base``),
# so ``_admitted_increment`` verifies it against the live SSOT rowids and
# automatically falls back to a full walk if anything is stale or missing.
_DISK_MEMO_SCHEMA_VERSION = 1
_DISK_MEMO_SAVE_MIN_INTERVAL_SEC = 300.0
_DISK_MEMO_SAVE_MIN_ROW_DELTA = 200
_DISK_MEMO_LOCK = threading.Lock()
_DISK_MEMO_PROBED: set[tuple[str, ...]] = set()
_DISK_MEMO_SAVED_STATE: dict[tuple[str, ...], tuple[int, int, float]] = {}


def _admitted_memo_disk_path(database_file: str) -> Path | None:
    """Path to the SSD-backed admitted-scope memo SQLite, or None if disabled."""

    override = os.environ.get("PM_NATIVE_P0_ADMITTED_MEMO_DB")
    if override is not None:
        text = override.strip()
        if text.lower() in {"", "0", "off", "false", "no"}:
            return None
        return Path(text).expanduser()
    if not database_file:
        return None
    try:
        from .database import (  # noqa: PLC0415
            DEFAULT_TARGET_DB,
            HOT_ROOT,
            resolve_target_database,
        )

        if Path(database_file).resolve() != resolve_target_database(DEFAULT_TARGET_DB):
            return None
        runtime_dir = HOT_ROOT / "runtime"
        if not runtime_dir.is_dir():
            return None
        return runtime_dir / "p0_admitted_scope_memo_v1.sqlite"
    except Exception:  # noqa: BLE001
        return None


def _encode_scope_entry(entry: tuple[Any, ...]) -> bytes:
    import zlib  # noqa: PLC0415

    digest, admitted_ids, admitted_evals, rows, horizon_state, inc_state = entry
    payload = {
        "v": _DISK_MEMO_SCHEMA_VERSION,
        "digest": bytes(digest).hex() if digest else "",
        "admitted_ids": list(admitted_ids),
        "admitted_evals": [
            [list(k), [list(r) for r in v]]
            for k, v in admitted_evals.items()
        ],
        "rows": [list(r) for r in rows],
        "horizon": (
            [horizon_state[0], horizon_state[1], list(horizon_state[2])]
            if horizon_state is not None else None
        ),
        "inc": (
            [
                inc_state[0], inc_state[1], list(inc_state[2]),
                dict(inc_state[3]),
            ]
            if inc_state is not None else None
        ),
    }
    return zlib.compress(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        level=1,
    )


def _decode_scope_entry(blob: bytes) -> tuple[Any, ...] | None:
    import zlib  # noqa: PLC0415

    try:
        payload = json.loads(zlib.decompress(blob).decode("utf-8"))
        if not isinstance(payload, dict) or payload.get("v") != _DISK_MEMO_SCHEMA_VERSION:
            return None
        digest = bytes.fromhex(str(payload.get("digest") or ""))
        admitted_ids = tuple(str(x) for x in (payload.get("admitted_ids") or ()))
        admitted_evals: dict[tuple[str, ...], tuple[tuple[Any, ...], ...]] = {}
        for item in payload.get("admitted_evals") or ():
            key_t = tuple(_MEMO_TEXT.setdefault(str(p), str(p)) for p in item[0])
            val_t = tuple(tuple(r) for r in item[1])
            admitted_evals[key_t] = val_t
        shared = (4, 5, 6, 8, 9, 10, 11, 12, 15)
        rows = tuple(
            tuple(
                _MEMO_TEXT.setdefault(val, val)
                if idx in shared and isinstance(val, str)
                else val
                for idx, val in enumerate(row)
            )
            for row in (payload.get("rows") or ())
        )
        h_raw = payload.get("horizon")
        horizon_state = (
            (str(h_raw[0]), str(h_raw[1]), (int(h_raw[2][0]), int(h_raw[2][1]), int(h_raw[2][2])))
            if isinstance(h_raw, list) and len(h_raw) == 3 else None
        )
        i_raw = payload.get("inc")
        inc_state = (
            (
                str(i_raw[0]), str(i_raw[1]),
                (int(i_raw[2][0]), int(i_raw[2][1])),
                {str(k): str(v) for k, v in (i_raw[3] or {}).items()},
            )
            if isinstance(i_raw, list) and len(i_raw) == 4 else None
        )
        if inc_state is None:
            return None
        return (digest, admitted_ids, admitted_evals, rows, horizon_state, inc_state)
    except Exception:  # noqa: BLE001
        return None


def _open_disk_memo_db(path: Path, *, read_only: bool) -> sqlite3.Connection:
    if read_only:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
        conn.execute("PRAGMA busy_timeout=2000")
        return conn
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS admitted_scope_memo ("
        "db_file TEXT NOT NULL,"
        "station_id TEXT NOT NULL,"
        "season_bin TEXT NOT NULL,"
        "lead_bucket TEXT NOT NULL,"
        "settlement_definition TEXT NOT NULL,"
        "schema_version INTEGER NOT NULL,"
        "updated_at_utc TEXT NOT NULL,"
        "payload_zlib BLOB NOT NULL,"
        "PRIMARY KEY (db_file, station_id, season_bin, lead_bucket, settlement_definition)"
        ")"
    )
    return conn


def _load_scope_entry_from_disk(memo_key: tuple[str, ...]) -> tuple[Any, ...] | None:
    if len(memo_key) != 5:
        return None
    db_path = _admitted_memo_disk_path(memo_key[0])
    if db_path is None or not db_path.is_file():
        return None
    with _DISK_MEMO_LOCK:
        try:
            conn = _open_disk_memo_db(db_path, read_only=True)
            try:
                row = conn.execute(
                    "SELECT payload_zlib FROM admitted_scope_memo "
                    "WHERE db_file=? AND station_id=? AND season_bin=? "
                    "AND lead_bucket=? AND settlement_definition=? "
                    "AND schema_version=?",
                    memo_key + (_DISK_MEMO_SCHEMA_VERSION,),
                ).fetchone()
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            return None
    if row is None or not row[0]:
        return None
    entry = _decode_scope_entry(bytes(row[0]))
    if entry is not None and entry[5] is not None:
        base = entry[5][2]
        _DISK_MEMO_SAVED_STATE[memo_key] = (int(base[0]), int(base[1]), time.monotonic())
    return entry


def _save_scope_entry_to_disk(memo_key: tuple[str, ...], entry: tuple[Any, ...]) -> None:
    if len(memo_key) != 5 or len(entry) <= 5 or entry[5] is None:
        return
    db_path = _admitted_memo_disk_path(memo_key[0])
    if db_path is None:
        return
    base = entry[5][2]
    hold_a, hold_e = int(base[0]), int(base[1])
    now_mono = time.monotonic()
    prev = _DISK_MEMO_SAVED_STATE.get(memo_key)
    if prev is not None:
        prev_a, prev_e, prev_t = prev
        if (
            abs(hold_a - prev_a) < _DISK_MEMO_SAVE_MIN_ROW_DELTA
            and abs(hold_e - prev_e) < _DISK_MEMO_SAVE_MIN_ROW_DELTA
            and (now_mono - prev_t) < _DISK_MEMO_SAVE_MIN_INTERVAL_SEC
        ):
            return
    blob = _encode_scope_entry(entry)
    with _DISK_MEMO_LOCK:
        try:
            conn = _open_disk_memo_db(db_path, read_only=False)
            try:
                conn.execute(
                    "INSERT INTO admitted_scope_memo("
                    "db_file,station_id,season_bin,lead_bucket,"
                    "settlement_definition,schema_version,updated_at_utc,payload_zlib"
                    ") VALUES(?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(db_file,station_id,season_bin,lead_bucket,settlement_definition) "
                    "DO UPDATE SET schema_version=excluded.schema_version,"
                    "updated_at_utc=excluded.updated_at_utc,payload_zlib=excluded.payload_zlib",
                    memo_key + (
                        _DISK_MEMO_SCHEMA_VERSION,
                        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        sqlite3.Binary(blob),
                    ),
                )
                conn.commit()
                _DISK_MEMO_SAVED_STATE[memo_key] = (hold_a, hold_e, now_mono)
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            pass


def _scope_entry_at(entry: tuple[Any, ...]) -> str:
    """The instant a kept scope entry answers for ("" if it cannot say)."""
    if len(entry) > 5 and entry[5] is not None:
        return str(entry[5][0])
    if entry[4] is not None:
        return str(entry[4][0])
    return ""


def _scope_entry_for(
    memo_key: tuple[str, ...], decision_at_utc: str
) -> tuple[Any, ...] | None:
    """The latest kept entry at or before the instant; else the latest."""
    latest = _ADMITTED_SCOPE_MEMO.get(memo_key)
    if latest is None and memo_key not in _DISK_MEMO_PROBED:
        _DISK_MEMO_PROBED.add(memo_key)
        loaded = _load_scope_entry_from_disk(memo_key)
        if loaded is not None:
            _ADMITTED_SCOPE_HISTORY[memo_key] = [loaded]
            _ADMITTED_SCOPE_MEMO[memo_key] = loaded
            latest = loaded
    candidates = list(_ADMITTED_SCOPE_HISTORY.get(memo_key) or ())
    if latest is not None and latest not in candidates:
        candidates.append(latest)
    prior = _ADMITTED_SCOPE_PRIOR.get(memo_key)
    if prior is not None and prior not in candidates:
        candidates.append(prior)
    usable = [
        entry for entry in candidates
        if entry is not None and _scope_entry_at(entry) <= decision_at_utc
    ]
    if usable:
        return max(usable, key=_scope_entry_at)
    return latest


def _keep_scope_entry(
    memo_key: tuple[str, ...], entry: tuple[Any, ...]
) -> None:
    """Keep up to ``_ADMITTED_SCOPE_HISTORY_MAX`` distinct recent instants for
    ``memo_key``; on a tie of instants the newly produced entry replaces the
    old one rather than occupying two slots and evicting an earlier instant."""
    by_at: dict[str, tuple[Any, ...]] = {}
    for kept in _ADMITTED_SCOPE_HISTORY.get(memo_key) or ():
        by_at[_scope_entry_at(kept)] = kept
    for kept in (
        _ADMITTED_SCOPE_PRIOR.get(memo_key),
        _ADMITTED_SCOPE_MEMO.get(memo_key),
    ):
        if kept is not None:
            by_at.setdefault(_scope_entry_at(kept), kept)
    by_at[_scope_entry_at(entry)] = entry
    ordered = [by_at[at] for at in sorted(by_at)][-_ADMITTED_SCOPE_HISTORY_MAX:]
    _ADMITTED_SCOPE_HISTORY[memo_key] = ordered
    _ADMITTED_SCOPE_MEMO[memo_key] = ordered[-1]
    if len(ordered) > 1:
        _ADMITTED_SCOPE_PRIOR[memo_key] = ordered[-2]
    else:
        _ADMITTED_SCOPE_PRIOR.pop(memo_key, None)
    _save_scope_entry_to_disk(memo_key, ordered[-1])
_MEMO_TEXT: dict[str, str] = {}
# (database file, selection evidence sha) -> its certified seat weights.  The
# evidence table is append-only and addressed by content, so a sha found once
# reads the same for good; a sha not found is asked again.
_SELECTION_WEIGHTS_MEMO: dict[tuple[str, str], dict[str, float]] = {}
_NO_HORIZON = "\uffff"  # sorts after every timestamp
_SCHEMA_OK_DB_FILES: set[str] = set()
_APPENDED_RANGE_CACHE_MAX = 4
_APPENDED_RANGE_LOCK = threading.Lock()
# database_file -> list[(low, high, {(station, season, lead): [row, ...]})]
_APPENDED_EVAL_RANGE_CACHE: dict[
    str, list[tuple[int, int, dict[tuple[str, str, str], list[tuple[Any, ...]]]]]
] = {}
_APPENDED_ACT_RANGE_CACHE: dict[
    str, list[tuple[int, int, dict[tuple[str, str, str], list[tuple[Any, ...]]]]]
] = {}


def _read_appended_eval_rows_for_scope(
    conn: sqlite3.Connection,
    database_file: str,
    low: int,
    high: int,
    scope_part: tuple[str, str, str],
) -> list[tuple[Any, ...]]:
    """Read appended OOS evaluation rows in (low, high] once per fleet range."""

    if high <= low:
        return []
    if database_file:
        with _APPENDED_RANGE_LOCK:
            for c_low, c_high, by_scope in _APPENDED_EVAL_RANGE_CACHE.get(database_file, ()):
                if c_low <= low and high <= c_high:
                    rows = by_scope.get(scope_part, ())
                    return [r for r in rows if low < int(r[0]) <= high]
    by_scope: dict[tuple[str, str, str], list[tuple[Any, ...]]] = {}
    for row in conn.execute(
        "SELECT rowid,run_cycle,run_cycle_by_system_json,"
        "run_cycle_by_system_sha256,settlement_definition,"
        "ensemble_system_ids_json,available_system_set_hash,"
        "evaluated_at_utc,station_id,season_bin,lead_bucket "
        "FROM calibration_cross_native_ensemble_oos_evaluation "
        "WHERE rowid>? AND rowid<=?",
        (low, high),
    ):
        key = (str(row[8]), str(row[9]), str(row[10]))
        by_scope.setdefault(key, []).append(row[:8])
    if database_file:
        with _APPENDED_RANGE_LOCK:
            entries = _APPENDED_EVAL_RANGE_CACHE.setdefault(database_file, [])
            entries.append((low, high, by_scope))
            if len(entries) > _APPENDED_RANGE_CACHE_MAX:
                del entries[:-_APPENDED_RANGE_CACHE_MAX]
    return by_scope.get(scope_part, [])


def _read_appended_act_rows_for_scope(
    conn: sqlite3.Connection,
    database_file: str,
    low: int,
    high: int,
    scope_part: tuple[str, str, str],
    *,
    artifact_join_sql: str,
) -> list[tuple[Any, ...]]:
    """Read appended CROSS activations in (low, high] once per fleet range."""

    if high <= low:
        return []
    if database_file:
        with _APPENDED_RANGE_LOCK:
            for c_low, c_high, by_scope in _APPENDED_ACT_RANGE_CACHE.get(database_file, ()):
                if c_low <= low and high <= c_high:
                    rows = by_scope.get(scope_part, ())
                    return [r for r in rows if low < int(r[0]) <= high]
    by_scope: dict[tuple[str, str, str], list[tuple[Any, ...]]] = {}
    for row in conn.execute(
        "SELECT a.rowid,a.activation_id,a.valid_from_utc,"
        "a.valid_until_utc,r.cross_ensemble_artifact_id,"
        "r.selection_evidence_sha256,r.run_cycle,"
        "a.run_cycle_by_system_json,a.run_cycle_by_system_sha256,"
        "a.available_system_set_hash_or_star,"
        "r.ensemble_system_ids_json,"
        "a.station_id,a.season_bin,a.lead_bucket "
        "FROM calibration_native_ensemble_activation a LEFT JOIN "
        + artifact_join_sql
        + "WHERE a.rowid>? AND a.rowid<=? "
        "AND +a.artifact_kind='CROSS_NATIVE_ENSEMBLE' "
        "AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY'",
        (low, high),
    ):
        key = (str(row[11]), str(row[12]), str(row[13]))
        by_scope.setdefault(key, []).append(row[:11])
    if database_file:
        with _APPENDED_RANGE_LOCK:
            entries = _APPENDED_ACT_RANGE_CACHE.setdefault(database_file, [])
            entries.append((low, high, by_scope))
            if len(entries) > _APPENDED_RANGE_CACHE_MAX:
                del entries[:-_APPENDED_RANGE_CACHE_MAX]
    return by_scope.get(scope_part, [])


def forget_admitted_scopes() -> None:
    """Drop everything kept between compiles (tests)."""
    _ADMITTED_SCOPE_MEMO.clear()
    _ADMITTED_SCOPE_PRIOR.clear()
    _ADMITTED_SCOPE_HISTORY.clear()
    _MEMO_TEXT.clear()
    _SELECTION_WEIGHTS_MEMO.clear()
    _LEAD_BUCKET_MEMO.clear()
    _WINDOW_DIGEST_MEMO.clear()
    _SYSTEM_ACTIVATION_MEMO.clear()
    _DISK_MEMO_PROBED.clear()
    _DISK_MEMO_SAVED_STATE.clear()
    _SCHEMA_OK_DB_FILES.clear()
    with _APPENDED_KEYS_LOCK:
        _APPENDED_KEYS.clear()
    with _APPENDED_RANGE_LOCK:
        _APPENDED_EVAL_RANGE_CACHE.clear()
        _APPENDED_ACT_RANGE_CACHE.clear()


def _main_database_file(conn: sqlite3.Connection) -> str:
    for row in conn.execute("PRAGMA database_list"):
        if str(row[1]) == "main":
            return str(row[2] or "")
    return ""


def _append_marks(conn: sqlite3.Connection) -> tuple[int, int, int] | None:
    """The largest rowid of the activation, the evaluation and the cross
    artifact table: a seek each.  None where a store has no rowid to read
    (nothing is then given without a walk)."""

    try:
        return (
            int(conn.execute(
                "SELECT COALESCE(MAX(rowid),0) "
                "FROM calibration_native_ensemble_activation"
            ).fetchone()[0]),
            int(conn.execute(
                "SELECT COALESCE(MAX(rowid),0) "
                "FROM calibration_cross_native_ensemble_oos_evaluation"
            ).fetchone()[0]),
            int(conn.execute(
                "SELECT COALESCE(MAX(rowid),0) "
                "FROM calibration_cross_native_ensemble_artifact"
            ).fetchone()[0]),
        )
    except sqlite3.OperationalError:
        return None


def _window_digest_horizon(
    windows: Any, decision_at_utc: str
) -> tuple[bytes, str]:
    """``_window_horizon`` over ``(activation_id, valid_from, valid_until)``
    rows, with a digest of the ids valid at the decision instant."""

    hasher = hashlib.sha256()
    rows: list[tuple[str, str]] = []
    for row in windows:
        if str(row[1]) <= decision_at_utc:
            hasher.update(str(row[0]).encode("utf-8"))
            hasher.update(b"\n")
        rows.append((str(row[1]), str(row[2])))
    return hasher.digest(), _window_horizon(rows, decision_at_utc)


def _window_horizon(windows: Any, decision_at_utc: str) -> str:
    """The earliest later instant at which the rows valid at the decision
    instant stop being exactly those, given every ``(valid_from,
    valid_until)`` with ``valid_until`` past the instant and no row added:
    the first valid row to close, or the first minted-ahead row to open."""

    horizon = _NO_HORIZON
    for row in windows:
        valid_from = str(row[0])
        horizon = min(
            horizon, str(row[1]) if valid_from <= decision_at_utc else valid_from
        )
    return horizon


# Which scopes the appended rows touched, per database file, read once.
#
# The OOS rotation re-mints a batch of scopes about every 20 minutes, and
# every batch moves the tables' marks for the whole fleet; checking each kept
# answer by listing its scope's valid ids again cost 6-13 s a cycle on
# 2026-10-03 16:35-16:46Z, nearly every cycle.  The rows a batch appended are
# few and lie past the last mark read, so they are read once, by rowid, and
# each scope key keeps the newest rowid appended for it.  A kept answer whose
# keys have nothing past its own mark -- and whose clock is still inside its
# horizon -- reads the same rows it was computed from: the tables only grow,
# and a new row takes a rowid above every old one.
#
# file -> [activation base, evaluation base, activation read to,
#          evaluation read to, {activation key: newest rowid},
#          {evaluation key: newest rowid}]
_APPENDED_KEYS: dict[str, list[Any]] = {}
_APPENDED_KEYS_LOCK = threading.Lock()
_APPENDED_KEYS_MAX = 200_000
_APPENDED_ROWS_MAX = 100_000


def _activation_key(kind: str, station_id: str, system_or_star: str,
                    season_bin: str, lead_bucket: str) -> tuple[str, ...]:
    return (str(kind), str(station_id), str(system_or_star), str(season_bin), str(lead_bucket))


def _appended_since(
    conn: sqlite3.Connection,
    database_file: str,
    marks: tuple[int, int, int],
    *,
    kept_marks: tuple[int, int],
    activation_keys: Sequence[tuple[str, ...]] = (),
    evaluation_keys: Sequence[tuple[str, ...]] = (),
) -> bool | None:
    """Whether a row was appended for any of the keys past ``kept_marks``
    (activation, evaluation) up to ``marks``; None when that is too many
    rows to read and the caller has to look for itself.

    The record covers the rows between its two bases and what it has read
    to; it is extended forward to ``marks`` and back to ``kept_marks`` as
    asked, reading only the rows it does not hold yet.
    """

    def _read_activations(low: int, high: int, keys: dict) -> None:
        for row in conn.execute(
            "SELECT rowid,artifact_kind,station_id,ensemble_system_id_or_star,"
            "season_bin,lead_bucket FROM calibration_native_ensemble_activation "
            "WHERE rowid>? AND rowid<=?",
            (low, high),
        ):
            # A cross activation's key carries "*" whatever the row says:
            # the readers ask for the scope, not for a system.
            key = _activation_key(
                row[1], row[2],
                "*" if str(row[1]) == "CROSS_NATIVE_ENSEMBLE" else row[3],
                row[4], row[5],
            )
            keys[key] = max(int(row[0]), keys.get(key, 0))

    def _read_evaluations(low: int, high: int, keys: dict) -> None:
        for row in conn.execute(
            "SELECT rowid,station_id,season_bin,lead_bucket "
            "FROM calibration_cross_native_ensemble_oos_evaluation "
            "WHERE rowid>? AND rowid<=?",
            (low, high),
        ):
            key = (str(row[1]), str(row[2]), str(row[3]))
            keys[key] = max(int(row[0]), keys.get(key, 0))

    kept_a, kept_e = int(kept_marks[0]), int(kept_marks[1])
    if (
        marks[0] - kept_a > _APPENDED_ROWS_MAX
        or marks[1] - kept_e > _APPENDED_ROWS_MAX
        or kept_a > marks[0]
        or kept_e > marks[1]
    ):
        return None
    with _APPENDED_KEYS_LOCK:
        state = _APPENDED_KEYS.get(database_file)
        if state is None or state[2] > marks[0] or state[3] > marks[1]:
            state = [kept_a, kept_e, kept_a, kept_e, {}, {}]
            _APPENDED_KEYS[database_file] = state
        need_a: list[tuple[int, int]] = []
        need_e: list[tuple[int, int]] = []
        if kept_a < state[0]:
            need_a.append((kept_a, state[0]))
        if kept_e < state[1]:
            need_e.append((kept_e, state[1]))
        if marks[0] > state[2]:
            need_a.append((state[2], marks[0]))
        if marks[1] > state[3]:
            need_e.append((state[3], marks[1]))
    # Perform SQLite range scans OUTSIDE _APPENDED_KEYS_LOCK so concurrent
    # worker_1 and forecast-prefetch_0 threads never block each other.
    delta_a: dict[tuple[str, ...], int] = {}
    delta_e: dict[tuple[str, ...], int] = {}
    for low, high in need_a:
        _read_activations(low, high, delta_a)
    for low, high in need_e:
        _read_evaluations(low, high, delta_e)
    with _APPENDED_KEYS_LOCK:
        state = _APPENDED_KEYS.get(database_file)
        if state is None or state[2] > marks[0] or state[3] > marks[1]:
            state = [kept_a, kept_e, marks[0], marks[1], dict(delta_a), dict(delta_e)]
            _APPENDED_KEYS[database_file] = state
        else:
            if need_a:
                for k, v in delta_a.items():
                    if v > state[4].get(k, 0):
                        state[4][k] = v
                state[0] = min(state[0], kept_a)
                state[2] = max(state[2], marks[0])
            if need_e:
                for k, v in delta_e.items():
                    if v > state[5].get(k, 0):
                        state[5][k] = v
                state[1] = min(state[1], kept_e)
                state[3] = max(state[3], marks[1])
        if len(state[4]) + len(state[5]) > _APPENDED_KEYS_MAX:
            _APPENDED_KEYS.pop(database_file, None)
            return None
        return any(
            state[4].get(tuple(key), 0) > kept_a for key in activation_keys
        ) or any(
            state[5].get(tuple(key), 0) > kept_e for key in evaluation_keys
        )


# The two activation reads the compile makes besides the evidence test, kept
# the same way (2026-10-03: 137 and 740 statements a cycle, 12.6 s of 111).
# Both are functions of the activation rows valid at the instant -- the lead
# bucket's also of each row's artifact, which is why its marks carry the
# artifact table -- so while the tables have no new row and the clock has
# reached no window's edge among the rows the read could see, the answer is
# the one kept.  Past either, the read is made again.
LEAD_BUCKET_MEMO_MAX = 4096
WINDOW_DIGEST_MEMO_MAX = 65536
SYSTEM_ACTIVATION_MEMO_MAX = 16384
# packet shape -> (kept at, horizon, lead bucket, (activation, artifact) marks,
#                  per-candidate digest of the activation ids valid then)
_LEAD_BUCKET_MEMO: dict[tuple[Any, ...], tuple[Any, ...]] = {}
# (database file, station_id, season_bin, lead_bucket) ->
#   (kept at, horizon, digest, activation mark)
_WINDOW_DIGEST_MEMO: dict[tuple[str, str, str, str], tuple[str, str, bytes, int]] = {}
# exact per-system key -> (kept at, horizon, rows, activation mark,
#                         digest of the key's activation ids valid then)
_SYSTEM_ACTIVATION_MEMO: dict[tuple[str, ...], tuple[Any, ...]] = {}


def _system_activation_rows(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    system_id: str,
    season_bin: str,
    calibration_lead: str,
    system_run_cycle: str,
    decision_at_utc: str,
) -> list[Any]:
    """A system's own calibration activations at its exact key, valid at the
    instant, newest generation first, two at most."""

    cycle_json = _json({system_id: system_run_cycle})
    cycle_sha = content_sha256({system_id: system_run_cycle})
    identity = (
        station_id, system_id, season_bin, calibration_lead,
        system_run_cycle, cycle_json, cycle_sha,
    )
    database_file = (
        _main_database_file(conn) if ADMITTED_SCOPE_MEMO_ENABLED else ""
    )
    marks = _append_marks(conn) if database_file else None
    memo_key = (
        database_file, station_id, system_id, season_bin, calibration_lead,
        system_run_cycle,
    )
    kept = _SYSTEM_ACTIVATION_MEMO.get(memo_key) if marks is not None else None
    if (
        kept is not None
        and kept[0] <= decision_at_utc < kept[1]
        and (
            kept[3] == marks[0]
            or _appended_since(
                conn, database_file, marks,
                kept_marks=(kept[3], marks[1]),
                activation_keys=[_activation_key(
                    "NATIVE_ENSEMBLE_SYSTEM_CALIBRATION", station_id,
                    system_id, season_bin, calibration_lead,
                )],
            ) is False
        )
    ):
        return list(kept[2])
    # The activation table has grown (any re-mint anywhere moves its mark) or
    # the clock has reached an edge: list this key's rows off the index --
    # the read the horizon needs anyway -- and when the ids valid now are the
    # ones the kept answer was read from, it is still the answer.
    digest, horizon = (b"", _NO_HORIZON)
    if marks is not None:
        digest, horizon = _window_digest_horizon(conn.execute(
            "SELECT activation_id,valid_from_utc,valid_until_utc "
            "FROM calibration_native_ensemble_activation "
            "WHERE artifact_kind="
            "'NATIVE_ENSEMBLE_SYSTEM_CALIBRATION' "
            "AND station_id=? AND ensemble_system_id_or_star=? "
            "AND season_bin=? AND lead_bucket=? AND run_cycle=? "
            "AND available_system_set_hash_or_star='*' "
            "AND run_cycle_by_system_json=? "
            "AND run_cycle_by_system_sha256=? "
            "AND authority_scope='PRODUCTION_NO_LIVE_ONLY' "
            "AND valid_until_utc>?",
            identity + (decision_at_utc,),
        ), decision_at_utc)
    if kept is not None and kept[4] == digest:
        rows = [tuple(row) for row in kept[2]]
    else:
        rows = conn.execute(
            "SELECT activation_id,artifact_id,content_sha256,generation,"
            "run_cycle_by_system_json,run_cycle_by_system_sha256 "
            "FROM calibration_native_ensemble_activation "
            "WHERE artifact_kind="
            "'NATIVE_ENSEMBLE_SYSTEM_CALIBRATION' "
            "AND station_id=? AND ensemble_system_id_or_star=? "
            "AND season_bin=? AND lead_bucket=? AND run_cycle=? "
            "AND available_system_set_hash_or_star='*' "
            "AND run_cycle_by_system_json=? "
            "AND run_cycle_by_system_sha256=? "
            "AND authority_scope='PRODUCTION_NO_LIVE_ONLY' "
            "AND valid_from_utc<=? AND valid_until_utc>? "
            "ORDER BY generation DESC LIMIT 2",
            identity + (decision_at_utc, decision_at_utc),
        ).fetchall()
    if marks is not None:
        after = _append_marks(conn)
        if after is not None and after[0] == marks[0]:
            if len(_SYSTEM_ACTIVATION_MEMO) >= SYSTEM_ACTIVATION_MEMO_MAX:
                _SYSTEM_ACTIVATION_MEMO.clear()
            _SYSTEM_ACTIVATION_MEMO[memo_key] = (
                decision_at_utc, horizon,
                tuple(tuple(row) for row in rows), marks[0], digest,
            )
    return rows


def _admitted_scope_digest(
    conn: sqlite3.Connection,
    *,
    activation_parameters: tuple[Any, ...],
    decision_at_utc: str,
    rowid_marks: tuple[int, int] | None = None,
) -> tuple[bytes, int, str, str, int, tuple[int, int] | None]:
    """Digest of the two id lists the evidence test reads, how many
    activations are valid, the earliest later instant at which either list
    would read differently with no row added, the earliest of those that is
    a row coming into view (a minted-ahead activation opening, an evaluation
    stamped ahead) which the increment cannot read for itself, how many of
    the valid activations lie at or below the increment's base, and that
    base.

    With ``rowid_marks``, a row not yet in view that lies past the marks is
    left to the increment, which reads every row past its base; one at or
    below them but within ``ADMITTED_INCREMENT_ROWS_MAX // 2`` rows of them
    lowers the base below itself instead (2026-10-16: the rotation stamps
    evaluations by its own clock and commits them mid-cycle, so the walk saw
    evaluations stamped after the compile's instant, and the next compile
    past that stamp walked the scope again).  Only an older one -- a window
    minted far ahead -- is the rows-ahead instant.

    The lists are the evidence test's own: activations with
    ``valid_from <= instant < valid_until``, evaluations with
    ``evaluated_at <= instant``.  The comparisons are made here on the same
    text the SQL would compare (SQLite compares TEXT bytewise, which for
    UTF-8 is Python's own string order), so that the rows the instant has
    not reached can be read in the same walk.
    """

    hasher = hashlib.sha256()
    valid = 0
    valid_rowids: list[int] = []
    horizon = _NO_HORIZON
    ahead = _NO_HORIZON
    mark_a, mark_e = rowid_marks or (None, None)
    hold_a, hold_e = mark_a, mark_e
    reach = ADMITTED_INCREMENT_ROWS_MAX // 2

    def _not_in_view(rowid: int, mark: int | None, at: str) -> int | None:
        """The lowered base for a row not yet in view, or None."""
        nonlocal ahead, horizon
        horizon = min(horizon, at)
        if mark is None:
            ahead = min(ahead, at)
            return None
        if rowid > mark:
            return None
        if rowid > mark - reach:
            return rowid - 1
        ahead = min(ahead, at)
        return None

    for row in conn.execute(
        "SELECT a.activation_id,a.valid_from_utc,a.valid_until_utc,a.rowid "
        "FROM calibration_native_ensemble_activation a "
        "WHERE a.artifact_kind='CROSS_NATIVE_ENSEMBLE' "
        "AND a.station_id=? AND a.season_bin=? AND a.lead_bucket=? "
        "AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY' "
        "AND a.valid_until_utc>?",
        tuple(activation_parameters[:3]) + (decision_at_utc,),
    ):
        valid_from = str(row[1])
        if valid_from <= decision_at_utc:
            hasher.update(str(row[0]).encode("utf-8"))
            hasher.update(b"\n")
            valid += 1
            valid_rowids.append(int(row[3]))
            horizon = min(horizon, str(row[2]))
        else:
            held = _not_in_view(int(row[3]), mark_a, valid_from)
            if held is not None:
                hold_a = min(hold_a, held)
    hasher.update(b"|")
    for row in conn.execute(
        "SELECT evaluation_id,evaluated_at_utc,rowid "
        "FROM calibration_cross_native_ensemble_oos_evaluation "
        "WHERE station_id=? AND season_bin=? AND lead_bucket=?",
        tuple(activation_parameters[:3]),
    ):
        evaluated_at = str(row[1])
        if evaluated_at <= decision_at_utc:
            hasher.update(str(row[0]).encode("utf-8"))
            hasher.update(b"\n")
        else:
            held = _not_in_view(int(row[2]), mark_e, evaluated_at)
            if held is not None:
                hold_e = min(hold_e, held)
    base = (
        (int(hold_a), int(hold_e))
        if hold_a is not None and hold_e is not None else None
    )
    valid_at_base = (
        sum(rowid <= base[0] for rowid in valid_rowids)
        if base is not None else 0
    )
    return hasher.digest(), valid, horizon, ahead, valid_at_base, base


def compile_native_ensemble_p0(
    conn: sqlite3.Connection,
    *,
    forward_packet: Mapping[str, Any],
    decision_at_utc: str,
    fresh_seconds: int = DEFAULT_FRESH_SECONDS,
    native_oos_snapshot: NativeOosSnapshot | Mapping[str, Any] | None = None,
    artifact_parameter_override: (
        Mapping[str, Mapping[str, Any]] | None
    ) = None,
) -> dict[str, Any]:
    """Compile one station-day, or fail closed with ``NO_P0``.

    ``artifact_parameter_override`` exists for one purpose: scoring an
    upstream constant on the book.  Everything the trainer decides -- the
    bias, the spread factor, the climatology blend -- is baked into a stored
    artifact by the time this runs, so a replay that varies such a constant
    cannot reach it by setting the constant; it has to hand in the numbers
    the constant would have produced.

    Deliberately narrow.  It is keyed by ``ensemble_system_id`` and replaces
    only the three fitted parameter maps, *after* the activation has been
    resolved and its run cycle checked.  Every gate the compile normally
    passes still runs and still fails closed; what this can change is the
    numbers, never whether a system was entitled to be seated.  An override
    naming a system this station is not serving is ignored rather than
    seated, for the same reason.

    Production never passes it.  ``None`` leaves this function
    byte-identical.
    """

    _schema_db = _main_database_file(conn)
    if not (_schema_db and _schema_db in _SCHEMA_OK_DB_FILES):
        if native_ensemble_foundation_schema_status(conn)["ok"] is not True:
            raise ContractError(
                "FAIL_CLOSED_NO_P0:native_ensemble_foundation_schema_missing"
            )
        if _schema_db:
            _SCHEMA_OK_DB_FILES.add(_schema_db)
    packet_schema = str(forward_packet.get("schema") or "")
    if packet_schema not in {
        FORWARD_PACKET_SCHEMA,
        OFFICIAL_FORWARD_PACKET_SCHEMA,
    }:
        raise ContractError("native_ensemble_p0_forward_schema_invalid")
    if fresh_seconds < 60 or fresh_seconds > 24 * 60 * 60:
        raise ContractError("native_ensemble_p0_freshness_invalid")
    try:
        decision = datetime.fromisoformat(
            decision_at_utc.replace("Z", "+00:00")
        )
    except (TypeError, ValueError) as exc:
        raise ContractError(
            "native_ensemble_p0_decision_timestamp_invalid"
        ) from exc
    if decision.tzinfo is None:
        raise ContractError("native_ensemble_p0_decision_timestamp_invalid")
    decision = decision.astimezone(timezone.utc)
    official_snapshot = packet_schema == OFFICIAL_FORWARD_PACKET_SCHEMA
    native_pointer_snapshot: NativeOosSnapshot | None = None
    station_attested = False
    if official_snapshot:
        official_identity = {
            key: value
            for key, value in forward_packet.items()
            if key != "snapshot_content_sha256"
        }
        if (
            forward_packet.get("snapshot_content_sha256")
            != content_sha256(official_identity)
        ):
            raise ContractError(
                "native_ensemble_p0_official_snapshot_invalid"
            )
    else:
        _require_aggregator_fallback_authority(forward_packet)
    captured_at = str(
        forward_packet.get(
            (
                "received_at_utc"
                if official_snapshot
                else "aggregator_snapshot_at_utc"
            )
        )
        or ""
    )
    try:
        captured = datetime.fromisoformat(
            captured_at.replace("Z", "+00:00")
        )
    except (TypeError, ValueError) as exc:
        raise ContractError(
            "native_ensemble_p0_capture_timestamp_invalid"
        ) from exc
    if captured.tzinfo is None:
        raise ContractError("native_ensemble_p0_capture_timestamp_invalid")
    captured = captured.astimezone(timezone.utc)
    if captured > decision:
        raise ContractError("native_ensemble_p0_future_capture_forbidden")
    # A compile-time refresh must not revive an old native packet.  Besides
    # preserving the P0 TTL, this is the decisive ``native late`` boundary:
    # the production worker can then try an independently governed
    # Open-Meteo republisher packet for the same station/day.  The fallback
    # still has to pass its own historical-OOS activation checks below; this
    # branch only prevents a stale native receipt from suppressing it.
    # ``ProbabilityEnvelope`` requires a strictly positive freshness window,
    # so an age exactly equal to the TTL is already stale as well.
    #
    # Strictly positive is not the same as usable, and on 2026-08-27 the
    # difference cost a lane.  A compile landed 44 milliseconds inside a
    # six-hour TTL: the age test passed, and forty stations were handed a P0
    # that expired 44ms after it was born.  Sixteen P0-M checkpoints then
    # inherited that window through ``_shift_window`` and the regime lane
    # fail-closed on every cycle afterwards.  What this boundary is for --
    # see the note above -- is deciding when the native receipt should stop
    # suppressing the independently governed fallback, and a receipt with
    # milliseconds left suppresses it just as completely as a fresh one
    # while producing nothing anybody can act on.  So the test is remaining
    # life, not age.
    remaining_seconds = fresh_seconds - (decision - captured).total_seconds()
    if remaining_seconds < MIN_USABLE_FRESHNESS_SECONDS:
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_ensemble_snapshot_stale"
        )
    station_id = str(
        forward_packet.get("station_id") or ""
    ).strip().upper()
    event_date = str(forward_packet.get("event_date") or "")
    timezone_name = str(
        forward_packet.get("settlement_timezone") or ""
    )
    try:
        settlement_end = (
            datetime.fromisoformat(event_date)
            .replace(tzinfo=ZoneInfo(timezone_name))
            + timedelta(days=1)
        )
    except (ValueError, TypeError) as exc:
        raise ContractError(
            "native_ensemble_p0_settlement_window_invalid"
        ) from exc
    if decision >= settlement_end:
        raise ContractError(
            "FAIL_CLOSED_NO_P0:settlement_day_already_closed"
        )
    station_row = conn.execute(
        "SELECT settlement_definition "
        "FROM calibration_station_registry WHERE station_id=?",
        (station_id,),
    ).fetchone()
    timezone_rows = conn.execute(
        "SELECT DISTINCT settlement_timezone "
        "FROM basket_target_market_registry "
        "WHERE station_id=? AND event_date=? "
        "AND settlement_timezone<>''",
        (station_id, event_date),
    ).fetchall()
    if station_row is None or len(timezone_rows) != 1:
        raise ContractError(
            "native_ensemble_p0_station_scope_invalid"
        )
    if str(timezone_rows[0][0]) != timezone_name:
        raise ContractError(
            "native_ensemble_p0_market_timezone_mismatch"
        )
    binding_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND "
        "name='calibration_station_market_timezone_binding'"
    ).fetchone()
    if binding_table is not None:
        binding = conn.execute(
            "SELECT settlement_timezone,market_registry_timezone_count "
            "FROM calibration_station_market_timezone_binding "
            "WHERE station_id=?",
            (station_id,),
        ).fetchone()
        if (
            binding is not None
            and (
                str(binding[0]) != timezone_name
                or int(binding[1]) != 1
            )
        ):
            raise ContractError(
                "native_ensemble_p0_market_timezone_binding_mismatch"
            )
    settlement_definition = str(station_row[0])
    # Charter 62: the station-local vocabulary, shared byte-for-byte with
    # the trainer's emission labels.  The trainer pre-warms every label its
    # validity window serves, so a season boundary date finds its scopes
    # already certified -- the calendar vocabulary this replaces would have
    # fail-closed all 45 stations at once on September 1.
    season_bin = station_season_bin(station_id, event_date)
    if official_snapshot:
        lead_bucket = str(
            forward_packet.get("lead_bucket") or ""
        )
        # P0 follows the freshest run available, so its lead shortens as the
        # event day approaches: d2 two days out, then d1, then d0.  Pinning the
        # official path to d2 meant the event day itself was still priced off a
        # forecast issued two days earlier, with every later model update
        # discarded -- P0-M and P1 correct from observations and cannot recover
        # what the model itself has since learned.
        #
        # Admitting the lead here is not the same as trusting it.  Skill at d0
        # is far higher than at d2, so the weights are not interchangeable, and
        # the OOS snapshot is keyed by lead further down: a lead with no trained
        # weights fails closed there rather than silently borrowing d2's.
        if lead_bucket not in SUPPORTED_P0_LEAD_BUCKETS:
            raise ContractError(
                "native_ensemble_p0_official_scope_invalid"
            )
    else:
        lead_bucket = _lead_bucket(
            event_date=event_date,
            timezone_name=timezone_name,
            captured_at_utc=captured_at,
        )
        run_cycle = "AGGREGATOR_UNKNOWN_NATIVE_CYCLE"
    if official_snapshot and native_oos_snapshot is not None:
        try:
            snapshot = (
                native_oos_snapshot
                if isinstance(native_oos_snapshot, NativeOosSnapshot)
                else validate_native_oos_snapshot_manifest(native_oos_snapshot)
            )
            # The scope is not known yet -- it depends on the run this packet
            # carries -- so only establish here that the station is attested at
            # all.  The binding for the scope in hand is resolved per candidate
            # activation below, once the lead is settled.
            native_pointer_snapshot = snapshot
            station_attested = station_has_pointer(snapshot, station_id)
        except ContractError as exc:
            raise ContractError(
                "FAIL_CLOSED_NO_P0:native_oos_snapshot_manifest_invalid"
            ) from exc
        if not station_attested:
            raise ContractError(
                "FAIL_CLOSED_NO_P0:native_current_pointer_binding_missing"
            )
    systems_raw = forward_packet.get("systems")
    intervals_raw = forward_packet.get("bucket_intervals")
    if (
        not isinstance(systems_raw, list)
        or len(systems_raw) < 2
        or not isinstance(intervals_raw, Mapping)
    ):
        raise ContractError(
            "native_ensemble_p0_forward_members_missing"
        )
    observed_systems = {
        str(system["ensemble_system_id"]): system
        for system in systems_raw
        if isinstance(system, Mapping)
    }
    if len(observed_systems) != len(systems_raw):
        raise ContractError("native_ensemble_p0_system_identity_invalid")
    observed_system_ids = sorted(observed_systems)
    official_lineage = (
        _official_forward_lineage(
            forward_packet,
            observed_system_ids=observed_system_ids,
            captured=captured,
        )
        if official_snapshot
        else {
            "mixed": False,
            "run_cycle": "AGGREGATOR_UNKNOWN_NATIVE_CYCLE",
            "run_cycle_scope": "AGGREGATOR_NATIVE_CYCLE_UNKNOWN",
            "run_cycle_by_system": {
                system_id: "AGGREGATOR_UNKNOWN_NATIVE_CYCLE"
                for system_id in observed_system_ids
            },
            "run_init_utc_by_system": {},
            "archive_query_at_utc_by_system": {},
            "availability_evidence": None,
        }
    )
    run_cycle = str(official_lineage["run_cycle"])
    # Two different questions share the name "lead", and conflating them is
    # what stranded the retrained weights.
    #
    # ``lead_bucket`` is the calendar label: how far from the event day this
    # decision is being made.  Station policy, the TAF fingerprint identity and
    # the operator-facing scope are all keyed by it, and it stays exactly as the
    # capture stated it.
    #
    # ``training_lead_bucket`` is the group the weights were fitted in.  OOS
    # switched that to lead measured in hours to the station's own local day,
    # because the calendar groups overlap: d1 and d2 both contain runs issued
    # 18-31h ahead, and d2 alone spans 37h.  Asking for weights under the
    # calendar label after that switch finds nothing -- no calendar-keyed
    # artifact is written any more -- so P0 has to ask under the key the fit
    # used.
    hour_bucket_candidates, hour_bucket_by_system = _hour_lead_buckets(
        event_date=event_date,
        timezone_name=timezone_name,
        run_init_utc_by_system=official_lineage["run_init_utc_by_system"],
        observed_system_ids=observed_system_ids,
    )
    hour_lead_bucket = (
        hour_bucket_candidates[0] if hour_bucket_candidates else None
    )
    # The calendar labels d0/d1/d2 are retired vocabulary for the official
    # native lane: no native artifact is written under them any more and the
    # historical ones are being backfilled to hour buckets, so falling back
    # is asking for weights under a key that by decree holds nothing.  The
    # republisher fallback is the one legitimate exception -- an aggregator
    # packet states no native run initialisation at all, its cycle is
    # AGGREGATOR_UNKNOWN_NATIVE_CYCLE, and its separately governed artifacts
    # are calendar-keyed by construction.
    if hour_lead_bucket is None and official_snapshot:
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_lead_hour_bucket_unresolved"
        )
    if hour_bucket_candidates:
        # Every bucket the packet touches, freshest first, each followed by
        # its cold-start chain.  A split packet's second bucket is a real
        # trained grouping, not a guess; a virgin bucket's chain borrows the
        # nearest shorter trained one.  First admissible activation wins.
        seen: list[str] = []
        for bucket in hour_bucket_candidates:
            for candidate in HOUR_LEAD_FALLBACK_CHAIN.get(
                bucket, (bucket,)
            ):
                if candidate not in seen:
                    seen.append(candidate)
        lead_candidates: tuple[str, ...] = tuple(seen)
    else:
        lead_candidates = (lead_bucket,)
    # The systems carrying the packet's freshest run, by hour bucket; charter
    # 88's borrow and tie-break are about seating these at their own cycle.
    freshest_bucket_system_ids = sorted(
        system_id
        for system_id, bucket in hour_bucket_by_system.items()
        if hour_lead_bucket is not None and bucket == hour_lead_bucket
    )
    training_lead_bucket = _activated_lead_bucket(
        conn,
        station_id=station_id,
        season_bin=season_bin,
        decision_at_utc=decision_at_utc,
        observed_system_ids=observed_system_ids,
        candidates=lead_candidates,
        packet_cycle_by_system={
            str(k): str(v or "")
            for k, v in official_lineage["run_cycle_by_system"].items()
        },
        freshest_bucket_system_ids=freshest_bucket_system_ids,
    )
    provisional_lead_fallback = bool(
        hour_bucket_candidates
        and training_lead_bucket not in hour_bucket_candidates
    )
    hour_bucket_split_riders = sorted(
        system_id
        for system_id, bucket in hour_bucket_by_system.items()
        if bucket != training_lead_bucket
    ) if hour_bucket_candidates else []
    activation_sql = (
        "SELECT a.activation_id,a.artifact_id,a.content_sha256,"
        "a.generation,a.valid_from_utc,"
        "a.available_system_set_hash_or_star,"
        "r.ensemble_system_ids_json,r.ensemble_system_count,"
        "r.run_cycle,a.run_cycle_by_system_json,"
        "a.run_cycle_by_system_sha256,"
        "r.run_cycle_by_system_json,"
        "r.run_cycle_by_system_sha256,"
        "r.selection_evidence_sha256,"
        "r.content_sha256,"
        "r.combination_method "
        "FROM calibration_native_ensemble_activation a "
        "JOIN calibration_cross_native_ensemble_artifact r "
        "ON r.cross_ensemble_artifact_id=a.artifact_id "
        "WHERE a.artifact_kind='CROSS_NATIVE_ENSEMBLE' "
        "AND a.station_id=? AND a.season_bin=? AND a.lead_bucket=? "
        "AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY' "
        "AND a.valid_from_utc<=? AND a.valid_until_utc>? "
        "ORDER BY a.generation DESC,a.activation_id"
    )
    # Charter 198: every valid activation of the scope, not the 256 highest
    # generations.  Generation counts re-mints of one pairing, not time, so
    # a pool seat minted this morning for a new cycle map can carry
    # generation 7 beside a week-old pairing's 29; with the stable pool
    # minting every missing-member view per cycle map and serve label, a
    # scope holds up to 753 valid activations, and the cut hid seats the rank
    # below would have chosen -- 180 of 2,475 compiles since 2026-09-20 sat
    # on another seat (a bucket moved by 0.026 at the median, 0.34 at most).
    # The plan is unchanged: the window index seeks the valid rows and a
    # temporary B-tree sorts them, so the cut never saved a read; the rows it
    # used to drop cost only the loop below, and repeat the pairings above
    # them, so their parse and hashes are computed once per distinct text.
    activation_parameters: tuple[Any, ...] = (
        station_id,
        season_bin,
        training_lead_bucket,
    )
    activation_parameters += (decision_at_utc, decision_at_utc)
    # Charter 191: the generations of one pairing share one evaluation key,
    # so the same lookup at the same instant was asked once per generation
    # -- 22,249 lookups for 132 packets, 20,246 of them repeats (2026-09-21).
    # Asked once per key; the answer is the one the first ask got.
    evaluation_rows_by_key: dict[tuple[Any, ...], list[Any]] = {}

    def _evaluation_rows(evaluation_key: tuple[Any, ...]) -> list[Any]:
        rows = evaluation_rows_by_key.get(evaluation_key)
        if rows is None:
            rows = conn.execute(
                "SELECT oos_state,selection_evidence_sha256,evaluated_at_utc "
                "FROM calibration_cross_native_ensemble_oos_evaluation "
                "WHERE station_id=? AND season_bin=? AND lead_bucket=? "
                "AND run_cycle=? AND run_cycle_by_system_json=? "
                "AND run_cycle_by_system_sha256=? "
                "AND settlement_definition=? "
                "AND ensemble_system_ids_json=? "
                "AND available_system_set_hash=? AND evaluated_at_utc<=? "
                "ORDER BY evaluated_at_utc DESC,evaluation_id DESC LIMIT 2",
                evaluation_key,
            ).fetchall()
            evaluation_rows_by_key[evaluation_key] = rows
        return rows

    def _evaluation_admits(rows: list[Any], selection_sha: str) -> bool:
        return bool(
            rows
            and not (len(rows) > 1 and str(rows[0][2]) == str(rows[1][2]))
            and str(rows[0][0]) == "PRODUCTION_NO_LIVE_OOS_PASS"
            and str(rows[0][1]) == selection_sha
        )

    # The scope holds every re-mint of every pairing, all still valid
    # (RCSS DESCENT h12_24: 2,667 rows of 200 pairings on 2026-10-02, 3.4 MB
    # a call, 0.4-1.3 s cold, 65 s of every cycle), and the loop below
    # admits only the rows whose selection evidence is the one the pairing's
    # latest evaluation passed.  So that test is asked first, off the two
    # covering indexes (calibration_native_activation_evidence_idx,
    # calibration_cross_native_artifact_evidence_idx), and only the rows it
    # admits are read whole.  The loop is unchanged and runs on them: a row
    # it would have admitted passes this test with the same key, and every
    # row this drops the loop drops too.  A scope that comes out with
    # nothing runs the loop again on every row, so which fail-closed reason
    # it gives is the one it always gave.
    def _admitted_rows_whole(admitted_ids: list[str]) -> list[Any]:
        rows: list[Any] = []
        for start in range(0, len(admitted_ids), 400):
            chunk = admitted_ids[start:start + 400]
            rows.extend(conn.execute(
                # Unary + on the station: the same predicate, but no longer
                # one the window index can seek on, so the planner takes the
                # primary key for the ids.  Without it the window index won
                # and walked every valid row of the scope again to filter the
                # ids (2026-10-02, 0.13 s a call on the live store).
                _ADMITTED_ROWS_SQL(activation_sql).replace(
                    "ORDER BY",
                    "AND a.activation_id IN (" + ",".join("?" * len(chunk))
                    + ") ORDER BY",
                ),
                activation_parameters + tuple(chunk),
            ).fetchall())
        rows.sort(key=lambda row: (-int(row[3]), str(row[0])))
        return rows

    # Named, because the artifact's primary key is a unique equality the
    # planner otherwise prefers, and that reads the table row.  Named only
    # once it exists: until the index migration has run, the same read goes
    # through the primary key, slower and identical.
    evidence_index_present: list[bool] = []

    def _artifact_join() -> str:
        if not evidence_index_present:
            evidence_index_present.append(conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' "
                "AND name='calibration_cross_native_artifact_evidence_idx'"
            ).fetchone() is not None)
        return (
            "calibration_cross_native_ensemble_artifact r"
            + (
                " INDEXED BY calibration_cross_native_artifact_evidence_idx "
                if evidence_index_present[0] else " "
            )
            + "ON r.cross_ensemble_artifact_id=a.artifact_id "
        )

    def _evidence_test_sql() -> str:
        return (
            "SELECT a.activation_id,r.selection_evidence_sha256,r.run_cycle,"
            "a.run_cycle_by_system_json,a.run_cycle_by_system_sha256,"
            "a.available_system_set_hash_or_star,r.ensemble_system_ids_json,"
            "a.valid_until_utc,a.rowid "
            "FROM calibration_native_ensemble_activation a JOIN "
            + _artifact_join()
            + "WHERE a.artifact_kind='CROSS_NATIVE_ENSEMBLE' "
            "AND a.station_id=? AND a.season_bin=? AND a.lead_bucket=? "
            "AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY' "
            "AND a.valid_from_utc<=? AND a.valid_until_utc>?"
        )

    def _evidence_test_rows() -> list[tuple[Any, ...]]:
        """Read the scope's valid activations and join their artifacts in
        sorted ``artifact_id`` order.

        A cold-start scope holds ~17,000 valid activations whose artifact ids
        are random hashes across the multi-GB artifact index; probing that
        index in sorted id order turns random B-tree page faults into
        sequential leaf scans while preserving exact inner-JOIN semantics.
        """

        act_rows = conn.execute(
            "SELECT a.activation_id,a.artifact_id,a.run_cycle_by_system_json,"
            "a.run_cycle_by_system_sha256,a.available_system_set_hash_or_star,"
            "a.valid_until_utc,a.rowid "
            "FROM calibration_native_ensemble_activation a "
            "WHERE a.artifact_kind='CROSS_NATIVE_ENSEMBLE' "
            "AND a.station_id=? AND a.season_bin=? AND a.lead_bucket=? "
            "AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY' "
            "AND a.valid_from_utc<=? AND a.valid_until_utc>?",
            activation_parameters,
        ).fetchall()
        if not act_rows:
            return []
        if not evidence_index_present:
            _artifact_join()
        art_index_clause = (
            " INDEXED BY calibration_cross_native_artifact_evidence_idx "
            if evidence_index_present[0] else " "
        )
        distinct_arts = sorted({str(row[1]) for row in act_rows})
        art_by_id: dict[str, tuple[Any, Any, Any]] = {}
        for start in range(0, len(distinct_arts), 900):
            chunk = distinct_arts[start:start + 900]
            for art_row in conn.execute(
                "SELECT cross_ensemble_artifact_id,selection_evidence_sha256,"
                "run_cycle,ensemble_system_ids_json "
                "FROM calibration_cross_native_ensemble_artifact"
                + art_index_clause
                + "WHERE cross_ensemble_artifact_id IN ("
                + ",".join("?" * len(chunk)) + ")",
                tuple(chunk),
            ):
                art_by_id[str(art_row[0])] = (
                    art_row[1], art_row[2], art_row[3]
                )
        joined: list[tuple[Any, ...]] = []
        for act in act_rows:
            art = art_by_id.get(str(act[1]))
            if art is None:
                continue
            joined.append((
                act[0], art[0], art[1], act[2], act[3], act[4], art[2],
                act[5], act[6],
            ))
        return joined

    def _prefetch_scope_evaluations(scope_part: tuple[str, str, str]) -> None:
        """Load the latest two evaluations per pairing for one scope in a
        single pass instead of issuing 1,300-2,000 per-pairing queries."""

        top2_by_key: dict[
            tuple[Any, ...], list[tuple[tuple[str, str], tuple[Any, ...]]]
        ] = {}
        for ev_row in conn.execute(
            "SELECT run_cycle,run_cycle_by_system_json,"
            "run_cycle_by_system_sha256,settlement_definition,"
            "ensemble_system_ids_json,available_system_set_hash,"
            "oos_state,selection_evidence_sha256,evaluated_at_utc,"
            "evaluation_id "
            "FROM calibration_cross_native_ensemble_oos_evaluation "
            "WHERE station_id=? AND season_bin=? AND lead_bucket=? "
            "AND settlement_definition=? AND evaluated_at_utc<=?",
            scope_part + (settlement_definition, decision_at_utc),
        ):
            ev_key = scope_part + (
                ev_row[0], ev_row[1], ev_row[2], ev_row[3],
                ev_row[4], ev_row[5], decision_at_utc,
            )
            order_key = (str(ev_row[8]), str(ev_row[9]))
            entry = (order_key, (ev_row[6], ev_row[7], ev_row[8]))
            cur = top2_by_key.get(ev_key)
            if cur is None:
                top2_by_key[ev_key] = [entry]
            elif len(cur) == 1:
                if order_key > cur[0][0]:
                    cur.insert(0, entry)
                else:
                    cur.append(entry)
            else:
                if order_key > cur[0][0]:
                    cur[1] = cur[0]
                    cur[0] = entry
                elif order_key > cur[1][0]:
                    cur[1] = entry
        for ev_key, entries in top2_by_key.items():
            evaluation_rows_by_key.setdefault(
                ev_key, [item[1] for item in entries]
            )

    def _pairing_key_part(
        run_cycle: Any, cycle_json: Any, cycle_sha: Any, ids_text: Any,
        set_hash: Any,
    ) -> tuple[str, ...] | None:
        """The evaluation key of an activation past the scope: the part the
        evaluation lookup matches, None where its system list does not
        parse (the loop decides those)."""

        try:
            ids = _json(sorted(str(v) for v in json.loads(str(ids_text))))
        except (TypeError, ValueError):
            return None
        return (
            str(run_cycle or ""), str(cycle_json or ""), str(cycle_sha or ""),
            settlement_definition, ids, str(set_hash),
        )

    def _kept_key(key_part: tuple[str, ...]) -> tuple[str, ...]:
        # The same few cycle maps, system sets and states recur across every
        # scope; one copy of each is kept.
        return tuple(_MEMO_TEXT.setdefault(v, v) for v in key_part)

    def _kept_evaluations(rows: list[Any]) -> tuple[tuple[Any, ...], ...]:
        return tuple(
            (_MEMO_TEXT.setdefault(str(row[0]), str(row[0])),)
            + tuple(row)[1:]
            for row in rows
        )

    # The increment (2026-10-15).  The OOS rotation re-mints 10-18 scopes
    # every ten minutes, and an h00_12 scope now holds ~6,000 valid
    # activations (30-day windows, ~800 re-mints a day), each of which
    # closes on its own; every re-mint and every close changed the scope's
    # id lists, and the evidence test was walked whole again -- 10-25 s a
    # scope on the live store, 100-620 s in the cycles it bunched in.  The
    # test is per row: an activation is admitted on its own artifact and the
    # latest evaluations of its own pairing as of the instant.  So from a
    # kept answer, with the instant no earlier than the one kept and short of
    # every minted-ahead row the walk saw:
    #   - an admitted row whose window has closed leaves; a closed row that
    #     was not admitted changes nothing;
    #   - the rows appended since (read by rowid, past the base marks) are
    #     tested -- new activations valid now, and every valid activation of
    #     a pairing that has a new evaluation visible now, whether it was
    #     admitted or not;
    #   - an appended row not yet in view (a window not open, an evaluation
    #     stamped ahead) holds the base back below it, so the next compile
    #     reads it again.
    # Anything else -- too many rows appended, an activation whose artifact
    # has not arrived, an earlier instant -- is the walk.
    def _admitted_increment(
        kept: tuple[Any, ...],
        marks: tuple[int, int, int],
        *,
        memo_key: tuple[str, ...],
        database_file: str,
        kept_answer: Callable[[tuple[Any, ...]], list[Any]],
        declined: list[str],
    ) -> list[Any] | None:
        scope_part = (station_id, season_bin, training_lead_bucket)
        state = kept[5] if len(kept) > 5 else None
        if state is None:
            declined.append("no_base")
            return None
        kept_at, ahead_at, base, valid_until_by_id = state
        if decision_at_utc < kept_at:
            declined.append("earlier_instant")
            return None
        if decision_at_utc >= ahead_at:
            declined.append("row_ahead_in_view")
            return None
        # Keep this guard aligned with _appended_since's bounded row window.
        # ADMITTED_INCREMENT_ROWS_MAX is only the near-mark reach used while
        # establishing a safe base; using it here made a small, relevant
        # update fall back to walking every historical activation whenever
        # fleet-wide appends crossed 20,000 rows.
        if (
            base[0] > marks[0]
            or base[1] > marks[1]
            or marks[0] - base[0] > _APPENDED_ROWS_MAX
            or marks[1] - base[1] > _APPENDED_ROWS_MAX
        ):
            declined.append("too_many_appended")
            return None
        touched = (marks[0], marks[1]) != tuple(base) and _appended_since(
            conn, database_file, marks,
            kept_marks=(base[0], base[1]),
            activation_keys=[_activation_key(
                "CROSS_NATIVE_ENSEMBLE", station_id, "*",
                season_bin, training_lead_bucket,
            )],
            evaluation_keys=[(station_id, season_bin, training_lead_bucket)],
        ) is not False
        hold_a, hold_e = marks[0], marks[1]
        affected: set[tuple[str, ...]] = set()
        fresh: dict[str, tuple[Any, ...]] = {}
        if touched:
            # By rowid, shared across all scopes in the fleet for this range:
            # scanning the same (base, marks] range once and bucketing by scope
            # avoids 147x redundant full-range scans per cycle.
            for row in _read_appended_eval_rows_for_scope(
                conn, database_file, base[1], marks[1], scope_part
            ):
                if str(row[4]) != settlement_definition:
                    continue  # no activation's lookup can match it
                if str(row[7]) > decision_at_utc:
                    hold_e = min(hold_e, int(row[0]) - 1)
                    continue
                affected.add((
                    str(row[1] or ""), str(row[2] or ""), str(row[3] or ""),
                    str(row[4]), str(row[5]), str(row[6]),
                ))
            for row in _read_appended_act_rows_for_scope(
                conn,
                database_file,
                base[0],
                marks[0],
                scope_part,
                artifact_join_sql=_artifact_join(),
            ):
                if str(row[2]) > decision_at_utc:
                    hold_a = min(hold_a, int(row[0]) - 1)
                    continue
                if str(row[3]) <= decision_at_utc:
                    continue
                if row[4] is None:
                    # Its artifact has not arrived: the walk.
                    declined.append("artifact_missing")
                    return None
                fresh[str(row[1])] = (
                    row[1], row[5], row[6], row[7], row[8], row[9], row[10],
                    row[3],
                )
            if affected:
                cycle_shas = sorted({part[2] for part in affected})
                set_hashes = sorted({part[5] for part in affected})
                for pre in conn.execute(
                    _evidence_test_sql()
                    + " AND a.run_cycle_by_system_sha256 IN ("
                    + ",".join("?" * len(cycle_shas))
                    + ") AND a.available_system_set_hash_or_star IN ("
                    + ",".join("?" * len(set_hashes)) + ")",
                    activation_parameters + tuple(cycle_shas)
                    + tuple(set_hashes),
                ):
                    if _pairing_key_part(
                        pre[2], pre[3], pre[4], pre[6], pre[5]
                    ) in affected:
                        fresh[str(pre[0])] = tuple(pre)
        kept_rows = {str(row[0]): row for row in kept[3]}
        admitted: dict[str, tuple[str, tuple[str, ...] | None]] = {}
        for activation_id, row in kept_rows.items():
            valid_until = valid_until_by_id.get(activation_id)
            if valid_until is None:
                declined.append("kept_row_unbased")
                return None
            if valid_until <= decision_at_utc or activation_id in fresh:
                continue
            key_part = _pairing_key_part(row[8], row[9], row[10], row[6], row[5])
            if key_part is not None and key_part in affected:
                continue  # not valid now: the scan found every valid one
            admitted[activation_id] = (valid_until, key_part)
        evaluations: dict[tuple[str, ...], tuple[tuple[Any, ...], ...]] = {}
        for activation_id, pre in fresh.items():
            key_part = _pairing_key_part(pre[2], pre[3], pre[4], pre[6], pre[5])
            if key_part is None:
                admitted[activation_id] = (str(pre[7]), None)
                continue
            pre_key = scope_part + key_part + (decision_at_utc,)
            if key_part not in affected and key_part in kept[2]:
                # No evaluation of this pairing has come into view.
                evaluation_rows_by_key.setdefault(
                    pre_key, list(kept[2][key_part])
                )
            pre_rows = _evaluation_rows(pre_key)
            if _evaluation_admits(pre_rows, str(pre[1])):
                admitted[activation_id] = (str(pre[7]), key_part)
                evaluations[_kept_key(key_part)] = _kept_evaluations(pre_rows)
        missing = [i for i in admitted if i not in kept_rows]
        whole = {str(row[0]): row for row in _admitted_rows_whole(missing)}
        if len(whole) != len(missing):
            declined.append("admitted_row_unread")
            return None
        rows = [kept_rows.get(i) or whole[i] for i in admitted]
        rows.sort(key=lambda row: (-int(row[3]), str(row[0])))
        for _valid_until, key_part in admitted.values():
            if key_part is not None and key_part not in evaluations:
                kept_evaluations = kept[2].get(key_part)
                if kept_evaluations is None:
                    declined.append("evaluation_unkept")
                    return None
                evaluations[_kept_key(key_part)] = kept_evaluations
        shared = (4, 5, 6, 8, 9, 10, 11, 12, 15)
        stepped = (
            b"",  # the lists are no longer the ones a digest was taken of
            tuple(str(row[0]) for row in rows),
            evaluations,
            tuple(
                tuple(
                    _MEMO_TEXT.setdefault(value, value)
                    if index in shared and isinstance(value, str)
                    else value
                    for index, value in enumerate(tuple(row))
                )
                for row in rows
            ),
            None,
            (
                decision_at_utc, ahead_at, (hold_a, hold_e),
                {i: admitted[i][0] for i in admitted},
            ),
        )
        _keep_scope_entry(memo_key, stepped)
        return kept_answer(stepped)

    def _evidence_admitted_rows() -> list[Any]:
        admitted_ids: list[str] = []
        # ``_ADMITTED_SCOPE_MEMO``: the scope's answer, while both id lists
        # read as they did when it was kept.
        scope_part = (station_id, season_bin, training_lead_bucket)
        memo_key: tuple[str, ...] | None = None
        digest = b""
        valid_activations = -1
        valid_at_base = -1
        walk_base: tuple[int, int] | None = None
        walk_reason = ""
        walk_started = 0.0
        horizon = _NO_HORIZON
        ahead = _NO_HORIZON
        marks: tuple[int, int, int] | None = None
        database_file = (
            _main_database_file(conn) if ADMITTED_SCOPE_MEMO_ENABLED else ""
        )

        def _kept_answer(kept: tuple[Any, ...]) -> list[Any]:
            for key_part, kept_rows in kept[2].items():
                evaluation_rows_by_key.setdefault(
                    scope_part + key_part + (decision_at_utc,),
                    list(kept_rows),
                )
            return list(kept[3])

        if database_file:
            memo_key = (database_file,) + scope_part + (settlement_definition,)
            kept = _scope_entry_for(memo_key, decision_at_utc)
            marks = _append_marks(conn)
            if (
                kept is not None
                and kept[4] is not None
                and marks is not None
                and kept[4][0] <= decision_at_utc < kept[4][1]
                and (
                    kept[4][2] == marks
                    # Rows were appended, none of them for this scope.
                    or _appended_since(
                        conn, database_file, marks,
                        kept_marks=(kept[4][2][0], kept[4][2][1]),
                        activation_keys=[_activation_key(
                            "CROSS_NATIVE_ENSEMBLE", station_id, "*",
                            season_bin, training_lead_bucket,
                        )],
                        evaluation_keys=[
                            (station_id, season_bin, training_lead_bucket)
                        ],
                    ) is False
                )
            ):
                # Neither table has a new row for this scope and the clock
                # has reached no row's edge: the two lists are the ones kept.
                return _kept_answer(kept)
            if kept is None:
                walk_reason = "cold"
            elif marks is None:
                walk_reason = "no_marks"
            else:
                declined: list[str] = []
                step_started = time.perf_counter()
                stepped = _admitted_increment(
                    kept, marks, memo_key=memo_key,
                    database_file=database_file, kept_answer=_kept_answer,
                    declined=declined,
                )
                if stepped is not None:
                    note_ledger_span(
                        "p0_evidence_step",
                        (time.perf_counter() - step_started) * 1000.0,
                    )
                    return stepped
                walk_reason = declined[0] if declined else "declined"
            walk_started = time.perf_counter()
            (
                digest, valid_activations, horizon, ahead, valid_at_base,
                walk_base,
            ) = _admitted_scope_digest(
                conn,
                activation_parameters=activation_parameters,
                decision_at_utc=decision_at_utc,
                rowid_marks=(marks[0], marks[1]) if marks is not None else None,
            )
            if kept is not None and kept[0] == digest:
                # The same two lists, read now.  With no row added while
                # they were walked, the walk's horizon holds from this
                # instant, and the next compile need not walk.
                _keep_scope_entry(memo_key, kept[:4] + ((
                    (decision_at_utc, horizon, marks)
                    if marks is not None and _append_marks(conn) == marks
                    else None
                ),) + kept[5:])
                note_ledger_span(
                    "p0_evidence_same_lists",
                    (time.perf_counter() - walk_started) * 1000.0,
                )
                return _kept_answer(kept)
        tested = 0
        tested_rowids: list[int] = []
        admitted_evaluations: dict[
            tuple[str, ...], tuple[tuple[Any, ...], ...]
        ] = {}
        valid_until_by_id: dict[str, str] = {}
        evidence_rows = _evidence_test_rows()
        if evidence_rows:
            _prefetch_scope_evaluations(scope_part)
        for pre in evidence_rows:
            tested += 1
            tested_rowids.append(int(pre[8]))
            key_part = _pairing_key_part(pre[2], pre[3], pre[4], pre[6], pre[5])
            if key_part is None:
                admitted_ids.append(str(pre[0]))  # the loop decides
                valid_until_by_id[str(pre[0])] = str(pre[7])
                continue
            pre_key = scope_part + key_part + (decision_at_utc,)
            pre_rows = evaluation_rows_by_key.setdefault(pre_key, [])
            if _evaluation_admits(pre_rows, str(pre[1])):
                admitted_ids.append(str(pre[0]))
                valid_until_by_id[str(pre[0])] = str(pre[7])
                # The same few cycle maps, system sets and states recur
                # across every scope; one copy of each is kept.
                admitted_evaluations[_kept_key(key_part)] = _kept_evaluations(
                    pre_rows
                )
        rows = _admitted_rows_whole(admitted_ids)
        # The digest and the no-walk horizon are kept only when the answer
        # provably belongs to the digest: every valid activation had its
        # artifact (one arriving later would change the answer under the
        # same two lists), and the lists read the same after the test as
        # before it -- the store only grows, so whatever the test read in
        # between lay between two equal sets.  With both rowid marks unmoved
        # across the test nothing was added at all, the second walk is not
        # needed, and the horizon holds from this instant.
        #
        # The increment's base is kept whenever every activation at or below
        # the marks read before the walk had its artifact, rows added during
        # the walk or not (2026-10-15: the rotation writes while the walks
        # run, and a walk that kept nothing was walked again the next cycle).
        # Whatever the walk read past the marks is read again by the next
        # increment -- each activation past them, and every activation of a
        # pairing with an evaluation past them -- and tested afresh.
        if memo_key is not None:
            consistent = False
            unmoved = False
            if tested == valid_activations:
                unmoved = marks is not None and _append_marks(conn) == marks
                consistent = unmoved or _admitted_scope_digest(
                    conn,
                    activation_parameters=activation_parameters,
                    decision_at_utc=decision_at_utc,
                )[:2] == (digest, valid_activations)
            based = walk_base is not None and sum(
                rowid <= walk_base[0] for rowid in tested_rowids
            ) == valid_at_base
            if consistent or based:
                if len(_ADMITTED_SCOPE_MEMO) >= ADMITTED_SCOPE_MEMO_MAX_SCOPES:
                    _ADMITTED_SCOPE_MEMO.clear()
                    _ADMITTED_SCOPE_PRIOR.clear()
                    _ADMITTED_SCOPE_HISTORY.clear()
                    _MEMO_TEXT.clear()
                shared = (4, 5, 6, 8, 9, 10, 11, 12, 15)
                _keep_scope_entry(memo_key, (
                    digest if consistent else b"",
                    tuple(admitted_ids),
                    admitted_evaluations,
                    tuple(
                        tuple(
                            _MEMO_TEXT.setdefault(value, value)
                            if index in shared and isinstance(value, str)
                            else value
                            for index, value in enumerate(tuple(row))
                        )
                        for row in rows
                    ),
                    (decision_at_utc, horizon, marks)
                    if consistent and unmoved else None,
                    (
                        decision_at_utc, ahead, walk_base,
                        valid_until_by_id,
                    ) if based and walk_base is not None else None,
                ))
        if walk_reason:
            # Which way the kept answer was declined, per cycle: the cycle
            # history's span report says what still sends scopes to the walk.
            note_ledger_span(
                "p0_evidence_walk_" + walk_reason,
                (time.perf_counter() - walk_started) * 1000.0,
            )
        return rows

    def _all_rows() -> list[Any]:
        return conn.execute(activation_sql, activation_parameters).fetchall()
    observed_set = set(observed_system_ids)
    # Charter 193 (三): members on a secondary sampling grid with no fit on
    # that grid; activations seating them are passed over below.
    off_grid_system_ids = (
        _off_grid_systems(
            conn,
            station_id=station_id,
            season_bin=season_bin,
            packet_cycle_by_system={
                system_id: str(cycle)
                for system_id, cycle in official_lineage[
                    "run_cycle_by_system"
                ].items()
                if cycle
            },
            leads_by_system={
                system_id: (
                    hour_bucket_by_system.get(system_id)
                    or training_lead_bucket,
                    training_lead_bucket,
                )
                for system_id in observed_system_ids
            },
            decision_at_utc=decision_at_utc,
        )
        if official_snapshot
        else set()
    )
    for activation_rows_of in (_evidence_admitted_rows, _all_rows):
        activation_rows = activation_rows_of()
        compatible_activations: list[
            tuple[Any, list[str]]
        ] = []
        rejected_or_unproven_activation_seen = False
        parsed_ids_by_text: dict[str, tuple[list[str], str]] = {}
        parsed_fit_by_text: dict[
            str, tuple[dict[str, str], str, str, str] | None
        ] = {}
        for row in activation_rows:
            if station_attested:
                # Resolve the attestation for this activation's own scope.  The
                # pointer names one activation by id and content hash, so it can
                # only speak for the scope that activation was fitted in; a
                # station attested at another lead has nothing to say about this
                # one, and treating its pointer as authoritative here rejected
                # every correctly calibrated candidate.
                native_pointer_binding = pointer_for_scope(
                    native_pointer_snapshot,
                    station_id,
                    season_bin=season_bin,
                    lead_bucket=training_lead_bucket,
                    run_cycle=str(row[8] or ""),
                )
                if native_pointer_binding is None:
                    continue
                pointer_mismatches = pointer_activation_mismatch_reasons(
                    native_pointer_binding,
                    activation_id=str(row[0]),
                    artifact_id=str(row[1]),
                    activation_sha256=str(row[2]),
                    artifact_sha256=str(row[14] or ""),
                    selection_evidence_sha256=str(row[13]),
                    generation=int(row[3]),
                    season_bin=season_bin,
                    lead_bucket=training_lead_bucket,
                    run_cycle=str(row[8] or ""),
                    run_cycle_by_system_json=str(row[9] or ""),
                    authority_scope="PRODUCTION_NO_LIVE_ONLY",
                )
                if pointer_mismatches:
                    continue
            ids_text = str(row[6])
            parsed_ids = parsed_ids_by_text.get(ids_text)
            if parsed_ids is None:
                parsed_selected = sorted(
                    str(value) for value in json.loads(ids_text)
                )
                parsed_ids = (parsed_selected, content_sha256(parsed_selected))
                parsed_ids_by_text[ids_text] = parsed_ids
            selected_ids = list(parsed_ids[0])
            packet_cycle_mapping = {
                system_id: str(
                    official_lineage["run_cycle_by_system"].get(system_id)
                    or ""
                )
                for system_id in selected_ids
            }
            # The activation's identity is the pairing it was fitted and
            # evaluated under -- its own recorded cycle map -- not whatever runs
            # today's capture happens to carry.  Requiring the packet's cycles to
            # equal the fitted map re-imposed same-cycle capture on a lane that
            # reads each family at its own newest published run, so every daytime
            # packet (ECMWF/GEFS on 06Z beside ICON/ECCC on 00Z) failed closed.
            # The fitted identity keeps guarding the certificate below; a system
            # whose packet run differs from the fitted pairing serves as a named
            # cycle rider, and activations whose fitted map matches the packet
            # outrank those that need riders.
            fit_text = str(row[9] or "{}")
            if fit_text in parsed_fit_by_text:
                parsed_fit = parsed_fit_by_text[fit_text]
            else:
                try:
                    parsed_mapping = {
                        str(key): str(value)
                        for key, value in json.loads(fit_text).items()
                    }
                except ValueError:
                    parsed_fit = None
                else:
                    parsed_cycles = set(parsed_mapping.values())
                    parsed_fit = (
                        parsed_mapping,
                        _json(parsed_mapping),
                        content_sha256(parsed_mapping),
                        next(iter(parsed_cycles))
                        if len(parsed_cycles) == 1
                        else MIXED_NATIVE_CYCLES,
                    )
                parsed_fit_by_text[fit_text] = parsed_fit
            if parsed_fit is None:
                continue
            fitted_cycle_mapping = dict(parsed_fit[0])
            fitted_cycle_mapping_json = parsed_fit[1]
            fitted_cycle_mapping_sha = parsed_fit[2]
            fitted_run_cycle = parsed_fit[3]
            if (
                len(selected_ids) != int(row[7])
                or len(set(selected_ids)) != len(selected_ids)
                or str(row[5]) != parsed_ids[1]
                or not set(selected_ids).issubset(observed_set)
                or not all(packet_cycle_mapping.values())
                or sorted(fitted_cycle_mapping) != selected_ids
                or not all(fitted_cycle_mapping.values())
                or str(row[8] or "") != fitted_run_cycle
                or str(row[9] or "") != fitted_cycle_mapping_json
                or str(row[10] or "") != fitted_cycle_mapping_sha
                or str(row[11] or "") != fitted_cycle_mapping_json
                or str(row[12] or "") != fitted_cycle_mapping_sha
            ):
                continue
            # A selected system may legitimately be absent from the packet's
            # cycle mapping, and indexing it raised a bare KeyError instead of
            # deciding anything (measured 2026-08-15: ZUUU died on
            # KeyError:'OFFICIAL_AIRPORT_TAF_TX' every drain).  Two ways it
            # happens, and neither is an error:
            #
            # * a forecast bystander -- TAF and the METAR physical path carry an
            #   issue time rather than a run init, so clause 47 keeps them out of
            #   cycle voting by construction; a legacy selection row that still
            #   names one is demoted under clause 42, not matched against a cycle
            #   it structurally cannot have;
            # * a system the packet does not carry this round, which the rider
            #   mechanism exists to name.
            #
            # Comparing only what both sides actually hold keeps the rider list
            # meaning "fitted and packet disagree", which is what downstream
            # activation reads it as.
            activation_cycle_riders = sorted(
                system_id
                for system_id in selected_ids
                if system_id not in NON_RUN_LEAD_BYSTANDER_SYSTEMS
                and system_id in packet_cycle_mapping
                and system_id in fitted_cycle_mapping
                and packet_cycle_mapping[system_id]
                != fitted_cycle_mapping[system_id]
            )
            # Charter 193 (三): weights fitted with a system on another sampling
            # grid are not borrowed (a rider across grids), and a member with no
            # fit on its own grid is not seated by any activation.
            if any(
                _cycle_step_hours(system_id, packet_cycle_mapping[system_id])
                != _cycle_step_hours(system_id, fitted_cycle_mapping[system_id])
                for system_id in activation_cycle_riders
            ) or not off_grid_system_ids.isdisjoint(selected_ids):
                continue
            evaluation_key = (
                station_id,
                season_bin,
                training_lead_bucket,
                fitted_run_cycle,
                fitted_cycle_mapping_json,
                fitted_cycle_mapping_sha,
                settlement_definition,
                _json(selected_ids),
                str(row[5]),
                decision_at_utc,
            )
            if not _evaluation_admits(
                _evaluation_rows(evaluation_key), str(row[13])
            ):
                rejected_or_unproven_activation_seen = True
                continue
            compatible_activations.append(
                (
                    row,
                    selected_ids,
                    activation_cycle_riders,
                    _same_run_fresh_count(
                        selected_ids,
                        fitted_cycle_mapping,
                        packet_cycle_mapping,
                        freshest_bucket_system_ids,
                    ),
                )
            )
        if compatible_activations:
            break
    # Exact packet match, then least tolerated mismatch, then freshest fit,
    # and only then breadth.
    #
    # Breadth used to rank second, and that inverted what a cycle rider
    # means.  A rider is a mismatch the activation tolerates -- the packet's
    # run differs from the pairing the calibration was fitted under -- so
    # ranking a blend above another *because* it seats more systems, when
    # those extra seats are exactly the ones needing riders, prefers the
    # mismatch.  ZUUU 2026-08-16 is the specimen: a train_end 08-09 row
    # seating ICON, ECMWF and GEFS on two riders outranked the train_end
    # 08-10 row seating ECCC and ECMWF on one, permanently.  The stale row
    # was fitted before the 2026-08-15 membership ruling, so it still
    # carried the retired equal-family graft, and ICON was serving 33.3% of
    # the blend on a quota that no longer exists and a seat it cannot win
    # today (it has no exact shared holdout at this station, hence no
    # calibration of its own and no candidacy).  Breadth can never age out
    # on its own: a row that seated a system before that system was
    # eliminated will always seat more of them.
    # Charter 88 (2026-09-06): after the rider count and before the fit's
    # freshness, prefer the fit that seats the packet's freshest-run systems
    # at their own cycle -- the day's last ECMWF/GEFS run over yesterday's
    # split riders when both are zero-rider fits.
    # Charter 134: under the stable pool, a pool seat outranks every contest
    # artifact.  Contest rows stay valid for up to thirty days after the
    # switch, and without this key an older pair that happens to match the
    # packet would keep winning the scopes the OOS rotation has not reached
    # yet -- or has reached, and minted the pool for.  Where no pool seat is
    # compatible yet, the contest rows still serve rather than failing closed.
    # Charter 236: among pool seats, breadth then the pool weight a seat keeps
    # rank ahead of the activation instant (see ``_activation_rank``); the
    # weights are the pool views' own certified ones, read once per compile.
    # Charter 243: for pool seats breadth also ranks ahead of the rider count
    # and the fresh count above -- the ZUUU 08-16 specimen was a stale
    # contest row, which the pool cannot produce; measured, the rider key
    # left certified families out of P0 for hours at a cost of 0.065 nat.
    pool_first = P0_MEMBERSHIP_MODE == P0_MEMBERSHIP_MODE_STABLE_POOL

    def _seats_usable(member_ids: Sequence[str]) -> bool:
        # The same reading the freshness check below makes of the seat the
        # compile finally serves, asked of every candidate before choosing.
        seated_at = seated_evidence_received_at(
            official_lineage["archive_query_at_utc_by_system"],
            seated_system_ids=list(member_ids),
        ) if official_snapshot else None
        received = min(seated_at, captured) if seated_at is not None else captured
        return (
            fresh_seconds - (decision - received).total_seconds()
            >= MIN_USABLE_FRESHNESS_SECONDS
        )

    pool_items = [
        item for item in compatible_activations
        if pool_first and STABLE_POOL_WEIGHT_RULE in str(item[0][15] or "")
    ]
    retained_weight: dict[str, float] = {}
    if len(pool_items) > 1:
        if len(pool_items) <= 64:
            retained_weight = pool_retained_weights(
                pool_items,
                _selection_weights_by_sha(
                    conn, [str(item[0][13] or "") for item in pool_items]
                ),
            )
        else:
            # ``retained_weight`` only ranks ``pool_seat`` rows after
            # ``(usable, pool_seat, exact, breadth, -len(riders), fresh_count)``
            # and is a pure function of ``frozenset(member_ids)`` within one
            # breadth.  So it can only affect the winning seat when the top
            # prefix group is pool seats spanning >=2 distinct member sets --
            # and even then ``pool_retained_weights`` only reads pool rows of
            # that exact breadth.
            _usable_cache: dict[tuple[str, ...], bool] = {}

            def _usable_cached(member_ids: Sequence[str]) -> bool:
                key = tuple(member_ids)
                val = _usable_cache.get(key)
                if val is None:
                    val = _seats_usable(member_ids)
                    _usable_cache[key] = val
                return val

            def _pre_weight_key(
                item: tuple[Any, Sequence[str], Sequence[str], int],
            ) -> tuple[Any, ...]:
                row, member_ids, riders, fresh_count = item
                usable = _usable_cached(member_ids)
                pool_seat = STABLE_POOL_WEIGHT_RULE in str(row[15] or "")
                exact = set(member_ids) == observed_set
                if pool_seat:
                    return (
                        usable,
                        True,
                        exact,
                        len(member_ids),
                        -len(riders),
                        int(fresh_count),
                    )
                return (usable, False, exact, -len(riders), int(fresh_count))

            top_key = max(
                _pre_weight_key(item) for item in compatible_activations
            )
            if top_key[1]:
                top_group = [
                    item for item in compatible_activations
                    if _pre_weight_key(item) == top_key
                ]
                if len({frozenset(item[1]) for item in top_group}) > 1:
                    top_breadth = int(top_key[3])
                    same_size_pool = [
                        item for item in pool_items
                        if len(item[1]) == top_breadth
                    ]
                    retained_weight = pool_retained_weights(
                        same_size_pool,
                        _selection_weights_by_sha(
                            conn,
                            [str(item[0][13] or "") for item in same_size_pool],
                        ),
                    )

    compatible_activations.sort(
        key=lambda item: _activation_rank(
            item,
            observed_set=observed_set,
            pool_first=pool_first,
            seats_usable=_seats_usable,
            retained_weight=retained_weight,
        ),
        reverse=True,
    )
    activations = compatible_activations[:2]
    if not activations:
        if station_attested:
            raise ContractError(
                "FAIL_CLOSED_NO_P0:native_current_pointer_not_bound"
            )
        if rejected_or_unproven_activation_seen:
            raise ContractError(
                "FAIL_CLOSED_NO_P0:"
                "native_cross_oos_evaluation_not_passing"
            )
        raise ContractError(
            "FAIL_CLOSED_NO_P0:"
            "native_cross_ensemble_activation_not_exact"
        )
    # Ambiguous means the sort above could not separate them -- not merely
    # that they seat the same systems at the same generation.  The guard
    # exists so a tie never falls through to ``activation_id``, which is
    # arbitrary; testing fewer keys than the sort uses turns a decided
    # ranking back into a refusal.
    #
    # MPMG 2026-08-17 is the specimen: two generation-3 activations, both
    # seating ECMWF and GEFS, one fitted at 00Z and one at mixed cycles.
    # The packet is 00Z, so the sort ranked the exactly-fitted row first on
    # zero riders and the mixed one second on one -- exactly the preference
    # the rider ordering was added for -- and then this guard declared them
    # indistinguishable on membership and generation alone.  The station had
    # no forward P0 at all for as long as both rows stayed in window, which
    # is permanent: activations are append-only and the pair was minted in
    # the same generation.
    # Charter 134 (2026-09-14, the first station rotated after the deploy):
    # one build mints the same pool set in its exact and its shared-window
    # cohort, with the same activation instant and generation, so for a
    # packet both fitted maps serve with the same riders the two tie on every
    # key and this guard failed WMKK closed.  Both are certified seats of the
    # same systems under the pool rule, so the rank's last key (the content
    # addressed activation id) picks one deterministically -- the same one
    # every cycle -- instead of refusing P0.  The guard also reads the
    # same-run fresh count now: charter 88 added that key to the rank and not
    # here, so a pair the rank had separated on it could still be refused.
    if _activations_ambiguous(activations, pool_first=pool_first):
        raise ContractError(
            "FAIL_CLOSED_NO_P0:"
            "native_cross_ensemble_activation_not_exact"
        )
    (
        selected_activation,
        activation_member_ids,
        activation_cycle_riders,
        _selected_same_run_fresh_count,
    ) = activations[0]
    # Charter 88: name the borrow.  Set only when the packet is served under
    # a bucket other than its freshest one *and* the fit seats freshest-run
    # systems at their own cycle -- a split packet served under its older
    # bucket for its older systems is the pre-ruling grouping, not a borrow.
    try:
        _selected_fitted_cycles = {
            str(key): str(value)
            for key, value in json.loads(
                str(selected_activation[9] or "{}")
            ).items()
        }
    except (TypeError, ValueError, AttributeError):
        _selected_fitted_cycles = {}
    _borrowed_system_ids = sorted(
        system_id
        for system_id in activation_member_ids
        if system_id in set(freshest_bucket_system_ids)
        and str(_selected_fitted_cycles.get(system_id) or "")
        and str(_selected_fitted_cycles.get(system_id) or "")
        == str(official_lineage["run_cycle_by_system"].get(system_id) or "")
    )
    same_run_lead_borrow = (
        {
            "packet_freshest_bucket": hour_lead_bucket,
            "served_bucket": training_lead_bucket,
            "borrowed_system_ids": _borrowed_system_ids,
            "rule": SAME_RUN_LEAD_BORROW_RULE,
        }
        if hour_lead_bucket is not None
        and training_lead_bucket != hour_lead_bucket
        and _borrowed_system_ids
        else None
    )
    # Clause 42 (2026-08-15): point forecasts are never P0 members.  Legacy
    # activations fitted before the ruling still name them in the membership
    # set, and a packet that does not carry the point-forecast lane (a stale
    # TAF is ordinary) died on a raw KeyError right below, before the weight
    # demotion further down could speak.  Two vocabularies from here on:
    # ``activation_member_ids`` is the membership the artifact, evaluation
    # and selection evidence were fitted under and is what every identity
    # check must keep holding them to; ``system_ids`` is the numerical-model
    # set that actually serves, and is what every packet index, calibration
    # loop and served lineage uses.  The demoted weight is still named by
    # the demotion block below.
    system_ids = [
        system_id
        for system_id in activation_member_ids
        # Charter 95: only the TAF and the METAR path are stripped; a
        # regional deterministic model the activation seats is served.
        if not is_fusion_excluded_point_system(system_id)
    ]
    if len(system_ids) < 2:
        raise ContractError(
            "FAIL_CLOSED_NO_P0:"
            "p0_membership_below_two_after_point_forecast_demotion"
        )
    systems = {
        system_id: observed_systems[system_id]
        for system_id in system_ids
    }
    if official_snapshot:
        source_archives = forward_packet.get("source_archives")
        if not isinstance(source_archives, list):
            raise ContractError(
                "FAIL_CLOSED_NO_P0:native_official_transport_lineage_missing"
            )
        transport_provider_by_system: dict[str, str] = {}
        for source_archive in source_archives:
            if not isinstance(source_archive, Mapping):
                raise ContractError(
                    "FAIL_CLOSED_NO_P0:native_official_transport_lineage_missing"
                )
            source_system_id = str(
                source_archive.get("ensemble_system_id") or ""
            ).strip()
            if source_system_id not in systems:
                continue
            transport_provider_id = str(
                source_archive.get("transport_provider_id") or ""
            ).strip()
            if (
                source_system_id in transport_provider_by_system
                and transport_provider_by_system[source_system_id]
                != transport_provider_id
            ):
                raise ContractError(
                    "FAIL_CLOSED_NO_P0:native_official_transport_lineage_ambiguous"
                )
            transport_provider_by_system[source_system_id] = (
                transport_provider_id
            )
        systems_by_id: dict[str, dict[str, Any]] = {}
        for system_id in system_ids:
            system_registry = conn.execute(
                "SELECT independence_family_id,provider_id,"
                "expected_member_count FROM calibration_native_ensemble_system "
                "WHERE ensemble_system_id=?",
                (system_id,),
            ).fetchone()
            if system_registry is None:
                raise ContractError(
                    "native_ensemble_p0_system_unregistered"
                )
            systems_by_id[system_id] = {
                "ensemble_system_id": system_id,
                "independence_family_id": str(system_registry[0]),
                "provider_id": str(system_registry[1]),
                "expected_member_count": int(system_registry[2]),
                "source_class": "NATIVE_ENSEMBLE_PROVIDER",
                "aggregator_or_republisher": 0,
            }
        try:
            validate_native_ensemble_transport_gate(
                selected_system_ids=system_ids,
                systems_by_id=systems_by_id,
                transport_provider_by_system=transport_provider_by_system,
            )
        except ContractError as exc:
            raise ContractError(
                "FAIL_CLOSED_NO_P0:" + str(exc)
            ) from exc
    excluded_observed_system_ids = sorted(
        observed_set - set(system_ids)
    )
    available_set_hash = content_sha256(activation_member_ids)
    activation_id = str(selected_activation[0])
    artifact_id = str(selected_activation[1])
    activation_sha = str(selected_activation[2])
    cross_artifact_run_cycle = str(selected_activation[8] or "")
    if not cross_artifact_run_cycle:
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_cross_ensemble_cycle_missing"
        )
    selected_run_cycle = cross_artifact_run_cycle
    run_cycle = selected_run_cycle
    artifact = conn.execute(
        "SELECT ensemble_system_ids_json,ensemble_system_count,"
        "independent_family_count,selection_evidence_sha256,"
        "family_weight_caps_json,content_sha256,"
        "run_cycle_by_system_json,run_cycle_by_system_sha256,"
        "combination_method "
        "FROM calibration_cross_native_ensemble_artifact "
        "WHERE cross_ensemble_artifact_id=? "
        "AND probability_pathway=? AND valid_from_utc<=? "
        "AND valid_until_utc>?",
        (
            artifact_id,
            P0_PROBABILITY_PATHWAY,
            decision_at_utc,
            decision_at_utc,
        ),
    ).fetchone()
    if artifact is None:
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_cross_ensemble_artifact_missing"
        )
    selected_system_ids = json.loads(str(artifact[0]))
    # Charter 273: under an artifact whose holdout scored the spread-adjusted
    # pool, every system below is dressed with its spread factor times this
    # horizon's ``c`` and no table layer follows the pool.  Resolved here,
    # before any system is dressed; one horizon for the whole compile.
    slp_active = SLP_METHOD_TAG in str(artifact[8] or "")
    if slp_active and (
        CENTER_WIDTH_METHOD_TAG in str(artifact[8] or "")
        or STATION_WIDTH_METHOD_TAG in str(artifact[8] or "")
    ):
        # The spread-adjusted pool replaces the table layer; an artifact
        # naming both was not scored on either arithmetic alone.
        raise ContractError(
            "FAIL_CLOSED_NO_P0:spread_adjusted_pool_with_width_table"
        )
    slp_hours_to_settlement = hours_to_settlement_if_known(
        event_date, as_of_utc=decision_at_utc, settlement_timezone=timezone_name,
    )
    slp_shrink = (
        slp_shrink_for(slp_hours_to_settlement) if slp_active else 1.0
    )

    def _slp_spread(spread_parameters: Mapping[str, Any]) -> dict[str, Any]:
        if not slp_active:
            return dict(spread_parameters)
        narrowed = dict(spread_parameters)
        narrowed["spread_factor"] = slp_spread_factor(
            float(spread_parameters["spread_factor"]), slp_shrink
        )
        return narrowed

    # The identity to hold the artifact, evaluation and selection evidence to
    # is the pairing the activation was fitted under -- its own recorded
    # cycle map -- not the runs today's capture carries.  Rebuilding the
    # expectation from the packet re-imposed same-cycle capture here after
    # the activation match had already tolerated named cycle riders, so the
    # same daytime split that passed one gate died at the next.
    expected_cycle_mapping_json = str(selected_activation[11] or "")
    expected_cycle_mapping_sha = str(selected_activation[12] or "")
    if (
        selected_system_ids != activation_member_ids
        or int(artifact[1]) != len(activation_member_ids)
        or int(artifact[2]) < 2
        or str(artifact[6] or "") != expected_cycle_mapping_json
        or str(artifact[7] or "") != expected_cycle_mapping_sha
    ):
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_cross_ensemble_mask_mismatch"
        )
    selection_sha = str(artifact[3])
    cross_artifact_sha = str(artifact[5])
    latest_oos_evaluations = conn.execute(
        "SELECT oos_state,selection_evidence_sha256,evaluated_at_utc "
        "FROM calibration_cross_native_ensemble_oos_evaluation "
        "WHERE station_id=? AND season_bin=? AND lead_bucket=? "
        "AND run_cycle=? AND run_cycle_by_system_json=? "
        "AND run_cycle_by_system_sha256=? "
        "AND settlement_definition=? AND ensemble_system_ids_json=? "
        "AND available_system_set_hash=? AND evaluated_at_utc<=? "
        "ORDER BY evaluated_at_utc DESC,evaluation_id DESC LIMIT 2",
        (
            station_id,
            season_bin,
            training_lead_bucket,
            selected_run_cycle,
            expected_cycle_mapping_json,
            expected_cycle_mapping_sha,
            settlement_definition,
            _json(activation_member_ids),
            available_set_hash,
            decision_at_utc,
        ),
    ).fetchall()
    if (
        not latest_oos_evaluations
        or (
            len(latest_oos_evaluations) > 1
            and str(latest_oos_evaluations[0][2])
            == str(latest_oos_evaluations[1][2])
        )
    ):
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_cross_oos_evaluation_not_exact"
        )
    latest_oos_evaluation = latest_oos_evaluations[0]
    if (
        str(latest_oos_evaluation[0])
        != "PRODUCTION_NO_LIVE_OOS_PASS"
        or str(latest_oos_evaluation[1]) != selection_sha
    ):
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_cross_oos_evaluation_not_passing"
        )
    selection = conn.execute(
        "SELECT selected_weights_json,family_weights_json,"
        "family_weight_caps_json,"
        "cross_system_residual_correlation_json,content_sha256,"
        "train_end_date,run_cycle_by_system_json,"
        "run_cycle_by_system_sha256 "
        "FROM calibration_cross_native_ensemble_selection_evidence "
        "WHERE content_sha256=?",
        (selection_sha,),
    ).fetchone()
    if selection is None:
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_selection_evidence_missing"
        )
    if (
        str(selection[6] or "") != expected_cycle_mapping_json
        or str(selection[7] or "") != expected_cycle_mapping_sha
    ):
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_selection_cycle_mapping_mismatch"
        )
    system_weights = {
        str(key): float(value)
        for key, value in json.loads(str(selection[0])).items()
    }
    # Stage ruling, 2026-08-15: the P0 combination is numerical models only.
    # The forecaster's TX acts at P0-M and as envelope evidence (the witness
    # union below is untouched), never as a P0 member.  Selection rows fitted
    # before the ruling can still carry a point-forecast weight -- ZUUU's
    # bound row served TAF at 0.216 -- so the weight is demoted to a rider
    # here and the remainder renormalised, with the demotion named in the
    # lineage rather than inferred.  New fits exclude point forecasts from
    # candidacy, so this path decays to a no-op as rows regenerate.
    p0_membership_demotions: dict[str, float] = {}
    for demoted_id in sorted(
        system_id for system_id in POINT_FORECAST_SYSTEMS
        if is_fusion_excluded_point_system(system_id)
    ):
        if demoted_id not in system_weights:
            continue
        # Popped, not zeroed: membership was already stripped from
        # ``system_ids`` at activation unpack, so a lingering key here would
        # fail the selection-mask subset check below for exactly the rows
        # this demotion exists to serve.
        weight = float(system_weights.pop(demoted_id) or 0.0)
        if weight > EPS:
            p0_membership_demotions[demoted_id] = weight
    if p0_membership_demotions:
        remaining = sum(system_weights.values())
        if remaining <= EPS:
            raise ContractError(
                "FAIL_CLOSED_NO_P0:p0_membership_all_demoted"
            )
        system_weights = {
            system_id: (
                value / remaining if value > EPS else 0.0
            )
            for system_id, value in system_weights.items()
        }
    family_caps = {
        str(key): float(value)
        for key, value in json.loads(str(selection[2])).items()
    }
    # A provisional rider is selected into the combination to accumulate a
    # forward record but certifies at zero weight until its own OOS window
    # fills (the ruling: enter P0 now, samples keep accruing, OOS follows).
    # It therefore contributes nothing to the served distribution and is
    # exempt from the per-system calibration demanded of weighted members.
    # Every *weighted* member must still be among the packet's systems.
    provisional_rider_ids = {
        system_id
        for system_id in systems
        if float(system_weights.get(system_id) or 0.0) <= EPS
    }
    weighted_ids = set(systems) - provisional_rider_ids
    if not set(system_weights).issubset(systems.keys()):
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_selection_mask_mismatch"
        )
    if len(weighted_ids) < 2:
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_selection_mask_mismatch"
        )
    system_probabilities: dict[str, dict[str, float]] = {}
    system_artifact_shas: dict[str, str] = {}
    system_activation_shas: dict[str, str] = {}
    aggregator_strict_oos_proof_by_system: dict[str, dict[str, Any]] = {}
    calibrated_system_centers_c: dict[str, float] = {}
    system_bias_c: dict[str, float] = {}
    system_s3b_shift_c: dict[str, float] = {}
    family_by_system: dict[str, str] = {}
    provisional_uncalibrated_system_ids: list[str] = []
    provisional_parameter_sources: dict[str, dict[str, Any]] = {}
    # Charter 149: the hour lead each system's calibration was read under
    # (None for a member served on its peers' parameters).
    system_calibration_lead_by_system: dict[str, str | None] = {}
    system_spread_factor: dict[str, float] = {}
    deferred_provisional: list[tuple[str, Any, str]] = []
    # P0 v16 cutover: load active NGR fit once so surgical S3b half-bucket
    # soft-cap and full-day ensemble run guard (native_run_init_utc <= local
    # 00:00) engage atomically when FIT_SCHEMA_V16 is active while keeping
    # legacy v14/v15 artifacts 100% bit-for-bit untouched.
    active_p0_ngr_fit = p0_ngr.load_fit_artifact()
    v16_active = bool(
        isinstance(active_p0_ngr_fit, Mapping)
        and active_p0_ngr_fit.get("schema") in (p0_ngr.FIT_SCHEMA_V16, p0_ngr.FIT_SCHEMA_V17)
    )
    v16_llshift_soft_cap_c: float | None = (
        float(
            active_p0_ngr_fit.get("half_bucket_llshift_soft_cap_c")
            or p0_ngr.HALF_BUCKET_LLSHIFT_SOFT_CAP_C
        )
        if v16_active and isinstance(active_p0_ngr_fit, Mapping)
        else None
    )
    effective_run_init_by_system: dict[str, Any] = dict(
        official_lineage.get("run_init_utc_by_system") or {}
    )
    full_day_replaced_systems: dict[str, dict[str, str]] = {}
    for system_id in system_ids:
        if system_id in provisional_rider_ids:
            # Zero certified weight: no calibration demanded, no probability
            # contributed; the member rides for the forward record only.
            continue
        system_config = conn.execute(
            (
                "SELECT independence_family_id,expected_member_count "
                "FROM calibration_native_ensemble_system "
                "WHERE ensemble_system_id=?"
                if official_snapshot
                else
                "SELECT independence_family_id,expected_member_count "
                "FROM calibration_republisher_ensemble_product "
                "WHERE ensemble_system_id=? "
                "AND transport_provider_id='OPEN_METEO' "
                "AND source_role='aggregator_republisher' "
                "AND native_arrival_index_eligible=0 "
                "AND formal_p0_eligible=0"
            ),
            (system_id,),
        ).fetchone()
        if system_config is None and official_snapshot:
            # Point forecasts are registered in code, next to their packet
            # schema; the table's plural-member CHECK stays for ensembles.
            point = POINT_FORECAST_SYSTEMS.get(system_id)
            if point is not None:
                system_config = (
                    str(point["independence_family_id"]),
                    int(point["expected_member_count"]),
                )
        if system_config is None:
            raise ContractError(
                (
                    "native_ensemble_p0_system_unregistered"
                    if official_snapshot
                    else "republisher_p0_product_unregistered"
                )
            )
        family_by_system[system_id] = str(system_config[0])
        members = systems[system_id].get("members")
        if (
            not isinstance(members, list)
            or len(members) != int(system_config[1])
        ):
            raise ContractError(
                "native_ensemble_p0_member_set_incomplete"
            )
        if (
            v16_active
            and official_snapshot
            and system_id in effective_run_init_by_system
            and not p0_ngr.is_full_day_ensemble_run(
                effective_run_init_by_system[system_id],
                event_date,
                timezone_name,
            )
        ):
            fd_hit = _latest_full_day_member_values(
                conn,
                station_id=station_id,
                event_date=event_date,
                system_id=system_id,
                timezone_name=timezone_name,
                decision_at_utc=decision_at_utc,
            )
            if fd_hit is not None:
                fd_vals, fd_init_utc = fd_hit
                orig_init_utc = str(effective_run_init_by_system[system_id])
                members = [{"raw_tmax_c": v} for v in fd_vals]
                effective_run_init_by_system[system_id] = fd_init_utc
                full_day_replaced_systems[system_id] = {
                    "from_init_utc": orig_init_utc,
                    "to_init_utc": fd_init_utc,
                }
        system_run_cycle = str(
            official_lineage["run_cycle_by_system"].get(system_id)
            or ""
        )
        if not system_run_cycle:
            raise ContractError(
                "FAIL_CLOSED_NO_P0:native_system_cycle_lineage_missing"
            )
        # Charter 149 (user ruling 2026-09-18, "应该从根上修正，再修下游"):
        # a member is calibrated by the fit of its OWN run -- its own cycle
        # at its own hour lead -- not by the packet's.  The packet has one
        # ``training_lead_bucket`` because the cross weights are fitted per
        # lead, but a system riding another lead (``hour_bucket_split_riders``)
        # was fitted by the trainer under its own lead: OOS keys every system
        # artifact by (system, season, the run's own hour bucket, cycle), and
        # the cross cohorts group systems by that same bucket.  Asking under
        # the packet's lead instead handed a member the fit of a different
        # run.  ZUUU is the specimen: a 12Z run is 4h or 28h from Chengdu's
        # midnight and never 12-24h, so in every h12_24 packet ICON and ECCC
        # (12Z, h24_48) found nothing under (h12_24, 12Z) and borrowed their
        # 00Z h12_24 fit (+1.32C / +0.76C) while their own 12Z h24_48 fit
        # (+0.86C / +1.14C) sat unread.  Measured 09-12..09-18 over 9,817 P0
        # envelopes: 989 system-serves took that borrow and 4,603 were
        # silently certified under the wrong lead's same-cycle fit, 30% of
        # the fleet's envelopes between them.
        #
        # Order, each step tried only when the one before finds nothing: the
        # own lead's exact fit (certified); the own lead's fit at another
        # cycle (charter 101's borrow, now at the lead the member actually
        # has); the packet lead's exact fit (the old key, kept as the last
        # certified fallback because 147 serves have no own-lead fit at all
        # and the peer path below zeroes bias under three peers); the packet
        # lead's other-cycle borrow; the peers.  A system on the packet's
        # lead asks one lead, exactly as before.
        system_lead_bucket = (
            hour_bucket_by_system.get(system_id) or training_lead_bucket
        )
        calibration_leads = (
            (system_lead_bucket, training_lead_bucket)
            if system_lead_bucket != training_lead_bucket
            else (training_lead_bucket,)
        )
        system_activation: list[Any] = []
        borrowed_own: dict[str, Any] | None = None
        for calibration_lead in calibration_leads:
            exact_rows = _system_activation_rows(
                conn,
                station_id=station_id,
                system_id=system_id,
                season_bin=season_bin,
                calibration_lead=calibration_lead,
                system_run_cycle=system_run_cycle,
                decision_at_utc=decision_at_utc,
            )
            if exact_rows and not (
                len(exact_rows) > 1
                and int(exact_rows[0][3]) == int(exact_rows[1][3])
            ):
                system_activation = exact_rows
                system_calibration_lead_by_system[system_id] = (
                    calibration_lead
                )
                break
            if not official_snapshot:
                # Republisher packets keep the hard failure below: their
                # members only enter with a strict proof.
                break
            # Provisional member: certified into the combination before its
            # own per-system calibration exists (the ruling: enter P0 now at
            # the certified weight, keep accumulating samples, calibration
            # follows when the OOS window fills).  Serving is deferred to a
            # second pass below because the parameters it borrows are the
            # station's certified peers', and those are only complete once
            # every certified system has loaded its own.
            # Charter 101: ask this system for its own fit at another run
            # cycle before asking its peers for theirs.  Same station, same
            # season, same lead bucket -- only the cycle differs, and that
            # difference was measured at 0.198C median against the 0.7-1.2C
            # the peer path's zero costs.  Highest generation, valid at this
            # decision, and it borrows parameters only: the member stays
            # uncertified, keeps its provisional weight, and its own cycle's
            # fit replaces this the moment the training lane produces one.
            if CROSS_CYCLE_PARAMETER_BORROW == "on":
                # Charter 193 (三): only a cycle read on the same sampling
                # grid lends (ICON 00Z<->12Z, 06Z<->18Z); single-grid systems
                # ask exactly as before.
                same_grid = _same_step_cycles(system_id, system_run_cycle)
                grid_clause = (
                    "   AND a.run_cycle IN ("
                    + ",".join("?" * len(same_grid))
                    + ")"
                    if same_grid is not None
                    else ""
                )
                own_row = conn.execute(
                    "SELECT a.run_cycle, f.bias_parameters_json,"
                    " f.spread_parameters_json, f.content_sha256"
                    " FROM calibration_native_ensemble_activation a"
                    " JOIN calibration_native_ensemble_system_artifact f"
                    "   ON f.system_artifact_id = a.artifact_id"
                    "  AND f.ensemble_system_id = a.ensemble_system_id_or_star"
                    " WHERE a.artifact_kind="
                    "'NATIVE_ENSEMBLE_SYSTEM_CALIBRATION'"
                    "   AND a.station_id=? AND a.ensemble_system_id_or_star=?"
                    "   AND a.season_bin=? AND a.lead_bucket=?"
                    "   AND a.run_cycle<>?"
                    + grid_clause
                    + "   AND a.available_system_set_hash_or_star='*'"
                    "   AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY'"
                    "   AND a.valid_from_utc<=? AND a.valid_until_utc>?"
                    "   AND f.valid_from_utc<=? AND f.valid_until_utc>?"
                    " ORDER BY a.generation DESC, a.valid_from_utc DESC"
                    " LIMIT 1",
                    (
                        station_id,
                        system_id,
                        season_bin,
                        calibration_lead,
                        system_run_cycle,
                        *(same_grid or ()),
                        decision_at_utc,
                        decision_at_utc,
                        decision_at_utc,
                        decision_at_utc,
                    ),
                ).fetchone()
                if own_row is not None:
                    try:
                        borrowed_own = {
                            "from_run_cycle": str(own_row[0]),
                            "from_lead_bucket": calibration_lead,
                            "bias_parameters": json.loads(str(own_row[1])),
                            "spread_parameters": json.loads(
                                str(own_row[2])
                            ),
                            "artifact_sha256": str(own_row[3]),
                        }
                    except (ValueError, TypeError):
                        borrowed_own = None
                    if borrowed_own is not None:
                        break
        if not system_activation:
            if official_snapshot:
                system_calibration_lead_by_system[system_id] = (
                    borrowed_own["from_lead_bucket"]
                    if borrowed_own is not None
                    else None
                )
                deferred_provisional.append(
                    (system_id, members, system_run_cycle, borrowed_own)
                )
                continue
            raise ContractError(
                "FAIL_CLOSED_NO_P0:"
                "native_system_activation_not_exact"
            )
        system_artifact = conn.execute(
            "SELECT bias_parameters_json,spread_parameters_json,"
            "reliability_parameters_json,content_sha256,run_cycle "
            "FROM calibration_native_ensemble_system_artifact "
            "WHERE system_artifact_id=? AND ensemble_system_id=? "
            "AND valid_from_utc<=? AND valid_until_utc>?",
            (
                str(system_activation[0][1]),
                system_id,
                decision_at_utc,
                decision_at_utc,
            ),
        ).fetchone()
        if (
            system_artifact is None
            or str(system_artifact[4]) != system_run_cycle
        ):
            raise ContractError(
                "FAIL_CLOSED_NO_P0:native_system_artifact_cycle_mismatch"
            )
        # The replay override, applied after the activation and its cycle
        # check above have both passed -- it substitutes fitted numbers, it
        # does not seat anything.
        override = (artifact_parameter_override or {}).get(system_id)
        if override is not None:
            system_artifact = (
                json.dumps(
                    override.get("bias_parameters")
                    or json.loads(str(system_artifact[0])),
                    sort_keys=True,
                ),
                json.dumps(
                    override.get("spread_parameters")
                    or json.loads(str(system_artifact[1])),
                    sort_keys=True,
                ),
                json.dumps(
                    override.get("reliability_parameters")
                    or json.loads(str(system_artifact[2])),
                    sort_keys=True,
                ),
                system_artifact[3],
                system_artifact[4],
            )
        reliability_parameters = json.loads(str(system_artifact[2]))
        if not official_snapshot:
            source_scopes = reliability_parameters.get(
                "source_authority_scopes"
            )
            if not isinstance(source_scopes, list):
                raise ContractError(
                    "FAIL_CLOSED_NO_P0:"
                    "aggregator_fallback_strict_oos_proof_missing"
                )
            aggregator_proof = {
                "transport_provider_id": reliability_parameters.get(
                    "transport_provider_id"
                ),
                "holdout_source_class": reliability_parameters.get(
                    "holdout_source_class"
                ),
                "oos_event_temporal_scope": reliability_parameters.get(
                    "oos_event_temporal_scope"
                ),
                "future_event_count": reliability_parameters.get(
                    "future_event_count", 0
                ),
                "oos_min_train_days": reliability_parameters.get(
                    "oos_min_train_days"
                ),
                "oos_min_holdout_days": reliability_parameters.get(
                    "oos_min_holdout_days"
                ),
                "source_authority_scopes": sorted(
                    str(value) for value in source_scopes
                ),
            }
            if (
                aggregator_proof["transport_provider_id"] != "OPEN_METEO"
                or aggregator_proof["holdout_source_class"]
                != "HISTORICAL_ASOF_REPUBLISHER_RECEIPT"
                or aggregator_proof["oos_event_temporal_scope"]
                != "CLOSED_HISTORICAL_AWC_TRUTH"
                or aggregator_proof["future_event_count"] != 0
                or not isinstance(
                    aggregator_proof["oos_min_train_days"], int
                )
                or not isinstance(
                    aggregator_proof["oos_min_holdout_days"], int
                )
                or aggregator_proof["oos_min_train_days"] < 1
                or aggregator_proof["oos_min_holdout_days"] < 1
            ):
                raise ContractError(
                    "FAIL_CLOSED_NO_P0:"
                    "aggregator_fallback_strict_oos_proof_missing"
                )
            aggregator_strict_oos_proof_by_system[system_id] = (
                aggregator_proof
            )
        bias_parameters = json.loads(str(system_artifact[0]))
        system_probabilities[system_id] = (
            _calibrated_system_probability(
                values=[
                    float(member["raw_tmax_c"])
                    for member in members
                ],
                intervals=intervals_raw,
                bias_parameters=bias_parameters,
                spread_parameters=_slp_spread(
                    json.loads(str(system_artifact[1]))
                ),
                reliability_parameters=reliability_parameters,
                soft_cap_llshift_c=v16_llshift_soft_cap_c,
            )
        )
        raw_center = (
            sum(float(member["raw_tmax_c"]) for member in members)
            / len(members)
        )
        # Same resolver as the histogram above, which has already refused
        # any artifact naming a form it cannot run.  Under the binned form
        # the bias a peer can see -- and borrow -- is the shift this run's
        # own level selects: the number actually moving today's centre, not
        # a bin nobody is standing in.
        resolved_bias_c = _resolved_bias_c(
            raw_center,
            bias_parameters,
            soft_cap_llshift_c=v16_llshift_soft_cap_c,
        )
        calibrated_system_centers_c[system_id] = (
            raw_center + resolved_bias_c
        )
        system_bias_c[system_id] = resolved_bias_c
        system_s3b_shift_c[system_id] = _resolved_s3b_shift_c(
            bias_parameters,
            soft_cap_llshift_c=v16_llshift_soft_cap_c,
        )
        system_spread_factor[system_id] = float(
            json.loads(str(system_artifact[1]))["spread_factor"]
        )
        system_artifact_shas[system_id] = str(system_artifact[3])
        system_activation_shas[system_id] = str(
            system_activation[0][2]
        )
    # Peers are the CERTIFIED systems only, frozen before any borrowing
    # happens.  Reading the live maps inside the loop let the second
    # provisional member count the first member's borrowed values as peers
    # -- inflating the peer count past the three-peer gate and feeding a
    # borrowed number back into the median it was borrowed from.
    certified_peer_biases = sorted(system_bias_c.values())
    certified_peer_spreads = sorted(system_spread_factor.values())
    # Charter 62 (user ruling, 2026-08-25): the borrow cap is station-local
    # evidence, not a fleet constant.  The 2.0C constant was sized from the
    # largest fleet-wide offset then measured (+1.94C); the certified fits
    # have since measured +3.56C (WMKK NOAA) and +5.84C (RCSS DWD), so at
    # exactly the stations that need correction most, a capped borrow
    # dragged every provisional member 1.5-3.8C cold.  The station's own
    # certified peers bound what a borrow may claim; the fleet constant
    # stays as the floor so a station with small peers keeps the old bound.
    provisional_bias_cap_c = max(
        PROVISIONAL_BIAS_ABS_CAP_C,
        max(
            (abs(bias) for bias in certified_peer_biases),
            default=0.0,
        ),
    )
    for (
        system_id, members, system_run_cycle, borrowed_own,
    ) in deferred_provisional:
        # An uncalibrated member served with identity parameters is not
        # neutral, it is confidently wrong.  Measured 2026-08-14: ICON served
        # that way ran z-sd 2.88 with its 95% interval covering 61% of
        # outcomes and a +0.85 sigma cold bias while carrying a third of
        # ZUUU's weight.  Every system in this fleet needs 2.5x-4.7x spread
        # inflation and runs cold by 0.3-1.9C; identity parameters assert the
        # opposite of both.  The station's own certified peers in this same
        # combination have already measured both quantities here, so the
        # provisional member borrows their median -- station-local (the
        # weights ruling), bounded, and never narrower than the raw member
        # cloud.  Borrowed parameters are not a certificate: the member stays
        # named as provisional and its own fit replaces them the moment its
        # OOS window fills.
        raw_values = [float(member["raw_tmax_c"]) for member in members]
        peer_biases = certified_peer_biases
        peer_spreads = certified_peer_spreads
        # The two borrows are not symmetric and must not be governed alike.
        #
        # Borrowing spread is conservative: it widens a distribution that is
        # measured too narrow, and a wider uncertified member simply claims
        # less.  Borrow it whenever any peer has one.
        #
        # Borrowing bias moves the centre, which moves seats directly, and a
        # median over two peers is just their midpoint -- no breakdown point
        # at all.  ZUUU 2026-08-14 is the specimen: two peers whose own
        # fitted offsets are large handed ICON +3.09C when ICON's own
        # measured offset at that station is +1.29C, and the served
        # distribution's 39C+ bucket jumped from 14.7% to 30.8% on borrowed
        # arithmetic rather than evidence.  So bias needs three peers before
        # a median means anything, and is capped at the largest offset any
        # system in this fleet has actually been measured to need (+1.94C,
        # rounded to 2.0).  Under-correcting an uncertified member is the
        # safe error: it stays near its raw centre while its borrowed spread
        # covers the difference.  Over-correcting is not.
        borrow_notes: list[str] = []
        # Charter 101: the system's own fit at another cycle outranks the
        # peer median, and outranks it for the reason the ZUUU 2026-08-14
        # specimen above gives -- two peers handed ICON +3.09C where ICON's
        # own measurement was +1.29C.  A borrow from oneself cannot make
        # that error.  Uncapped: it is this system's own number.
        raw_mean_prov = sum(raw_values) / len(raw_values)
        provisional_s3b_c = 0.0
        if borrowed_own is not None:
            own_bp = borrowed_own["bias_parameters"]
            if isinstance(own_bp, Mapping) and ("bias_c" in own_bp or own_bp.get("correction_form")):
                provisional_bias_c = _resolved_bias_c(
                    raw_mean_prov,
                    own_bp,
                    soft_cap_llshift_c=v16_llshift_soft_cap_c,
                )
                provisional_s3b_c = _resolved_s3b_shift_c(
                    own_bp,
                    soft_cap_llshift_c=v16_llshift_soft_cap_c,
                )
            else:
                provisional_bias_c = float(
                    (own_bp.get("bias_c") if isinstance(own_bp, Mapping) else 0.0) or 0.0
                )
            provisional_spread_factor = max(
                1.0,
                float(
                    borrowed_own["spread_parameters"].get("spread_factor")
                    or 1.0
                ),
            )
            borrow_notes.append(
                f"own_fit_from_run_{borrowed_own['from_run_cycle']}"
            )
        elif len(peer_biases) >= PROVISIONAL_BIAS_MIN_PEERS:
            median_bias = peer_biases[len(peer_biases) // 2]
            provisional_bias_c = max(
                -provisional_bias_cap_c,
                min(provisional_bias_cap_c, median_bias),
            )
            if provisional_bias_c != median_bias:
                borrow_notes.append(
                    f"bias_capped_from_{median_bias:.2f}C"
                )
        else:
            provisional_bias_c = 0.0
            borrow_notes.append(
                f"bias_refused_peer_count_{len(peer_biases)}"
            )
        if borrowed_own is None:
            provisional_spread_factor = max(
                1.0,
                peer_spreads[len(peer_spreads) // 2] if peer_spreads else 1.0,
            )
        # reliability 1.0 zeroes the climate blend term, but the kernel still
        # demands sample shape; the members themselves satisfy it without
        # contributing anything.
        # Charter 247: a member without a certificate is served under the
        # build's own kernel rule -- it borrows a width, not an artifact.
        system_probabilities[system_id] = _calibrated_system_probability(
            values=raw_values,
            intervals=intervals_raw,
            bias_parameters={"bias_c": provisional_bias_c},
            spread_parameters=_slp_spread({
                "spread_factor": provisional_spread_factor,
                "kernel_rule": SINGLE_SYSTEM_KERNEL_RULE,
            }),
            reliability_parameters={
                "reliability_weight": 1.0,
                "climate_samples_c": raw_values,
            },
        )
        calibrated_system_centers_c[system_id] = (
            raw_mean_prov + provisional_bias_c
        )
        system_bias_c[system_id] = provisional_bias_c
        system_s3b_shift_c[system_id] = provisional_s3b_c
        system_spread_factor[system_id] = provisional_spread_factor
        marker_identity: dict[str, Any] = {
            "provisional_uncalibrated_system": system_id,
            "station_id": station_id,
            "lead_bucket": training_lead_bucket,
            "run_cycle": system_run_cycle,
            "borrowed_bias_c": provisional_bias_c,
            "borrowed_spread_factor": provisional_spread_factor,
            "kernel_rule": SINGLE_SYSTEM_KERNEL_RULE,
        }
        borrowed_lead = (
            borrowed_own.get("from_lead_bucket") if borrowed_own else None
        )
        if borrowed_lead and borrowed_lead != training_lead_bucket:
            # Charter 149: a borrow read under the member's own lead names
            # it; a borrow under the packet lead keeps its old identity.
            marker_identity["calibration_lead_bucket"] = borrowed_lead
        provisional_marker = content_sha256(marker_identity)
        system_artifact_shas[system_id] = provisional_marker
        system_activation_shas[system_id] = provisional_marker
        provisional_uncalibrated_system_ids.append(system_id)
        provisional_parameter_sources[system_id] = {
            "source": (
                "OWN_FIT_OTHER_RUN_CYCLE" if borrowed_own is not None
                else "PEER_MEDIAN_STATION_LOCAL"
            ),
            "borrowed_from_run_cycle": (
                borrowed_own["from_run_cycle"] if borrowed_own else None
            ),
            "borrowed_from_lead_bucket": borrowed_lead,
            "borrowed_artifact_sha256": (
                borrowed_own["artifact_sha256"] if borrowed_own else None
            ),
            "bias_c": provisional_bias_c,
            "spread_factor": provisional_spread_factor,
            "peer_count": len(peer_spreads),
            "bias_peer_count": len(peer_biases),
            "notes": borrow_notes,
        }
    # Charter 217: the families this P0 is weighed, capped and recorded
    # under are the ones its artifact was certified under.
    family_by_system = served_family_map(
        conn,
        station_id=station_id,
        cross_artifact_id=artifact_id,
        selection_sha=selection_sha,
        registry_family_by_system=family_by_system,
        family_caps=family_caps,
    )
    # Charter 199, rule of charter 242: the seat's weights re-weighted for
    # this station -- the station's log-score-optimal mixture of the seated
    # systems, each system shrunk to its seat weight by its own station-days
    # (``fusion_blend``; parameters fitted daily, read as of this decision,
    # with a forward veto).  The seat still decides who sits.  In SHADOW the
    # weights are computed and recorded while the seat's are served; every
    # path that cannot apply them serves the seat's, and the receipt says why.
    system_weights, fusion_blend_receipt = overlay_system_weights(
        station_id=station_id,
        event_date=event_date,
        decision_at_utc=decision_at_utc,
        timezone_name=timezone_name,
        system_weights=system_weights,
        family_by_system=family_by_system,
        family_caps=family_caps,
        lead_by_system=hour_bucket_by_system,
    )
    weight_receipt = validate_cross_native_ensemble_weights(
        system_weights=system_weights,
        systems_by_id={
            system: {
                "independence_family_id": family_by_system[system],
            }
            for system in system_ids
        },
        family_weight_caps=family_caps,
    )
    ordered = _ordered_buckets(intervals_raw)
    artifact_combination_method = str(artifact[8] or "")
    lower_center_c = min(calibrated_system_centers_c.values())
    upper_center_c = max(calibrated_system_centers_c.values())
    taf_witness = _taf_envelope_witness(
        conn,
        station_id=station_id,
        event_date=event_date,
        decision_at_utc=decision_at_utc,
    )
    compiled_stage = "P0"
    taf_stage_witness = taf_witness
    if taf_stage_witness is not None:
        taf_tx_c = float(taf_stage_witness["tx_c"])
        envelope_lower_c = min(lower_center_c, taf_tx_c)
        envelope_upper_c = max(upper_center_c, taf_tx_c)
    else:
        envelope_lower_c = lower_center_c
        envelope_upper_c = upper_center_c

    # Clearness-index radiation standardisation feature reader (Charter 160 / 222):
    # produces ``standardised`` (radZ) for ``p0_ngr`` and records the artifact's
    # pinned radiation audit without shifting any retired old-chain histogram.
    synoptic_cooling_receipt = None
    radiation_latitude: float | None = None
    try:
        radiation_latitude = float(station_coordinates(station_id)["latitude"])
    except Exception:  # noqa: BLE001 -- no latitude falls back below
        radiation_latitude = None
    cloudcover_mean_pct = _forecast_cloudcover_mean(
        conn, station_id=station_id, event_date=event_date, as_of_utc=decision_at_utc
    )
    windspeed_10m_max_kmh = _forecast_windspeed_10m_max(
        conn, station_id=station_id, event_date=event_date, as_of_utc=decision_at_utc
    )
    if SYNOPTIC_COOLING_METHOD_TAG in artifact_combination_method:
        radiation_sum = _forecast_radiation_sum(
            conn, station_id=station_id, event_date=event_date, as_of_utc=decision_at_utc
        )
        pinned_warm, pinned_cold = pinned_radiation_shift_sigmas(
            artifact_combination_method
        )
        legacy_shift_sigma, legacy_receipt = forecast_radiation_shift_sigma(
            shift_sigma_per_unit=pinned_warm,
            cold_shift_sigma_per_unit=pinned_cold,
            radiation_sum=radiation_sum,
            station_history=_forecast_radiation_history(
                conn, station_id=station_id, event_date=event_date
            ),
        )
        served_warm, served_cold = served_radiation_shift_sigmas(
            artifact_combination_method
        )
        shift_sigma, synoptic_cooling_receipt = forecast_clearness_shift_sigma(
            radiation_sum=radiation_sum,
            event_date=event_date,
            latitude_deg=radiation_latitude,
            station_history=_forecast_radiation_history_dated(
                conn, station_id=station_id, event_date=event_date
            ),
            shift_sigma_per_unit=served_warm,
            cold_shift_sigma_per_unit=served_cold,
        )
        if shift_sigma is None and legacy_shift_sigma is not None:
            clearness_state = synoptic_cooling_receipt.get("state")
            shift_sigma, synoptic_cooling_receipt = forecast_radiation_shift_sigma(
                shift_sigma_per_unit=served_warm,
                cold_shift_sigma_per_unit=served_cold,
                radiation_sum=radiation_sum,
                station_history=_forecast_radiation_history(
                    conn, station_id=station_id, event_date=event_date
                ),
            )
            synoptic_cooling_receipt["clearness_state"] = clearness_state
        synoptic_cooling_receipt["artifact_pinned_sigmas"] = {
            "warm": pinned_warm, "cold": pinned_cold,
        }
        if cloudcover_mean_pct is not None:
            synoptic_cooling_receipt["cloudcover_mean_pct"] = round(float(cloudcover_mean_pct), 2)
        synoptic_cooling_receipt["legacy_v1"] = {
            "state": legacy_receipt.get("state"),
            "standardised": legacy_receipt.get("standardised"),
            "shift_sigma": legacy_shift_sigma,
            "shift_sigma_per_unit": legacy_receipt.get("shift_sigma_per_unit"),
            "side_centre_sigma": legacy_receipt.get("side_centre_sigma"),
            "sample_count": legacy_receipt.get("sample_count"),
        }

    hours_to_settlement = hours_to_settlement_if_known(
        event_date, as_of_utc=decision_at_utc, settlement_timezone=timezone_name,
    )
    # Charter 281 + 2026-12-09 zero-fallback decoupling: P0 is exclusively
    # ``p0_ngr.serve``; missing evidence or a refused gate fails closed.
    probability, p0_ngr_receipt = p0_ngr.serve(
        ordered=ordered,
        intervals=intervals_raw,
        system_probabilities=system_probabilities,
        family_by_system=family_by_system,
        deterministic=p0_ngr.read_deterministic(
            conn,
            station_id=station_id,
            event_date=event_date,
            as_of_utc=decision_at_utc,
            settlement_timezone=timezone_name,
        ),
        hours_to_settlement=hours_to_settlement,
        radiation_standardised=(synoptic_cooling_receipt or {}).get("standardised"),
        fit=active_p0_ngr_fit,
        station_id=station_id,
        system_weights=system_weights,
        inversion_fog_readonly=p0_ngr.read_pre_event_inversion_fog(
            conn,
            station_id=station_id,
            event_date=event_date,
            as_of_utc=decision_at_utc,
        ),
        cloudcover_mean_pct=cloudcover_mean_pct,
        latitude_deg=radiation_latitude,
        windspeed_10m_max_kmh=windspeed_10m_max_kmh,
        icon_eps_cycle=(official_lineage.get("run_cycle_by_system") or {}).get(
            "DWD_ICON_GLOBAL_EPS"
        ),
        run_init_utc_by_system=(
            effective_run_init_by_system if v16_active else None
        ),
        event_date=event_date if v16_active else None,
        settlement_timezone=timezone_name if v16_active else None,
        full_day_replaced_systems=(
            full_day_replaced_systems if (v16_active and full_day_replaced_systems) else None
        ),
        decision_at_utc=decision_at_utc,
        s3b_bias_by_system=(system_s3b_shift_c if v16_active else None),
        ssot_conn=(conn if v16_active else None),
    )
    model_center_c = float(p0_ngr_receipt["mu_c"])
    model_center_bucket = _bucket_for_value(model_center_c, intervals_raw)
    model_envelope_lower_bucket = _bucket_for_value(
        envelope_lower_c,
        intervals_raw,
    )
    model_envelope_upper_bucket = _bucket_for_value(
        envelope_upper_c,
        intervals_raw,
    )
    # ``run_cycle`` above is the *calibration* scope -- the cycle the chosen
    # activation was fitted under (line ``run_cycle = selected_run_cycle``).
    # The native-forward block describes something else entirely: the runs
    # today's capture actually carries.  Once the activation match started
    # tolerating named cycle riders, those two stopped being the same value,
    # and stamping the fitted cycle here published a packet that swore every
    # system shared one cycle while its own per-system map said otherwise.
    # Materialization checks exactly that pair, so P1 fail-closed on every
    # such root: 30 of 43 scopes on 2026-08-16, and 86% of that day's P0
    # envelopes carried the contradiction.  Describe the packet from the
    # packet.
    # Per-bucket model reliability: how much of the ensemble's weight points
    # at each bucket, by the calibrated centre of every system that took part
    # (the same definition ``calibration.materialize_p0`` publishes for its
    # own lane).  The support kernel's peripheral gate reads this key and
    # admits a bucket only above ``peripheral_model_reliability_min``; until
    # 2026-09-02 no native envelope published it, so every peripheral
    # candidate read 0.0 and the disagreement-expansion layer never once ran
    # on production.  Keys are the full probability support, zeros where no
    # system centres, so a later stage's support check sees the same set.
    peripheral_model_reliability_by_bucket: dict[str, float] = {
        str(bucket): 0.0 for bucket in ordered
    }
    for system_id in system_ids:
        reliability_bucket = _bucket_for_value(
            calibrated_system_centers_c[system_id], intervals_raw
        )
        peripheral_model_reliability_by_bucket[str(reliability_bucket)] = min(
            1.0,
            peripheral_model_reliability_by_bucket.get(
                str(reliability_bucket), 0.0
            )
            + float(system_weights[system_id]),
        )
    native_forward_cycle_by_system = {
        system_id: official_lineage["run_cycle_by_system"][system_id]
        for system_id in system_ids
    }
    packet_cycles = {
        str(cycle or "").strip()
        for cycle in native_forward_cycle_by_system.values()
    }
    native_forward_same_cycle = official_snapshot and len(packet_cycles) == 1
    active_run_cycle_scope = (
        (
            "SAME_NATIVE_CYCLE"
            if native_forward_same_cycle
            else "PER_SYSTEM_NATIVE_CYCLE"
        )
        if official_snapshot
        else official_lineage["run_cycle_scope"]
    )
    native_forward_run_cycle = (
        (
            next(iter(packet_cycles))
            if native_forward_same_cycle
            else MIXED_NATIVE_CYCLES
        )
        if official_snapshot
        else run_cycle
    )
    native_forward_lineage = {
        "run_cycle_scope": active_run_cycle_scope,
        "run_cycle": native_forward_run_cycle,
        "run_cycle_by_system": native_forward_cycle_by_system,
        "run_init_utc_by_system": {
            system_id: official_lineage["run_init_utc_by_system"][system_id]
            for system_id in system_ids
            if system_id in official_lineage["run_init_utc_by_system"]
        },
        "archive_query_at_utc_by_system": {
            system_id: official_lineage[
                "archive_query_at_utc_by_system"
            ][system_id]
            for system_id in system_ids
            if system_id in official_lineage[
                "archive_query_at_utc_by_system"
            ]
        },
        "availability_evidence": official_lineage[
            "availability_evidence"
        ],
        "source_class": forward_packet.get("source_class"),
        "source_archive_set_sha256": forward_packet.get(
            "source_archive_set_sha256"
        ),
        "source_archives": forward_packet.get("source_archives", []),
        "transport_lineage_class": (
            "official_native"
            if official_snapshot
            else "aggregator_republisher"
        ),
        "native_arrival_index_eligible": official_snapshot,
    }
    # Open-Meteo is never allowed to claim native publication/arrival.  When
    # its packet is backed by an activated strict-OOS cross-ensemble artifact
    # with at least two independent families, however, it may serve as the
    # explicit no-live fallback if no official packet is available.  Keep this
    # decision separate from the native transport label so downstream inbox
    # selection can prefer official evidence without silently discarding a
    # governed fallback candidate.
    aggregator_fallback_p0_eligible = bool(
        not official_snapshot
        and len(system_ids) >= 2
        and len(set(family_by_system.values())) >= 2
        and int(artifact[2]) >= 2
        and bool(selection_sha)
        and bool(activation_sha)
    )
    native_forward_lineage[
        "aggregator_fallback_p0_eligible"
    ] = aggregator_fallback_p0_eligible
    native_forward_lineage[
        "republisher_fallback_p0_eligible"
    ] = aggregator_fallback_p0_eligible
    if not official_snapshot:
        native_forward_lineage[
            "aggregator_strict_oos_proof_by_system"
        ] = aggregator_strict_oos_proof_by_system
    native_forward_lineage_sha = content_sha256(
        native_forward_lineage
    )
    evidence_identity = {
        "forward_snapshot_content_sha256": forward_packet[
            "snapshot_content_sha256"
        ],
        "native_forward_lineage": native_forward_lineage,
        "native_forward_lineage_sha256": native_forward_lineage_sha,
        "cross_calibration_scope_run_cycle": cross_artifact_run_cycle,
        "cross_artifact_sha256": cross_artifact_sha,
        "selection_evidence_sha256": selection_sha,
        "cross_activation_sha256": activation_sha,
        "system_artifact_shas": system_artifact_shas,
        "system_activation_shas": system_activation_shas,
        "system_probabilities": system_probabilities,
        "calibrated_system_centers_c": calibrated_system_centers_c,
        "system_weights": system_weights,
        "provisional_uncalibrated_system_ids": sorted(
            provisional_uncalibrated_system_ids
        ),
        "system_calibration_lead_by_system": dict(
            system_calibration_lead_by_system
        ),
        "family_weights": weight_receipt["family_weights"],
        "observed_ensemble_system_ids": observed_system_ids,
        "excluded_observed_system_ids": excluded_observed_system_ids,
        "excluded_observed_system_reason": (
            "NO_EXACT_OOS_ACTIVATION"
        ),
        "probabilities": probability,
    }
    evidence_sha = content_sha256(evidence_identity)
    bridge_sha = content_sha256({
        "bucket_intervals": dict(intervals_raw),
        "settlement_definition": settlement_definition,
        "settlement_timezone": timezone_name,
    })
    taf_compatibility_identity = {
        "schema": TAF_NATIVE_ENSEMBLE_LIVE_FINGERPRINT_SCHEMA,
        "probability_pathway": P0_PROBABILITY_PATHWAY,
        "station_id": station_id,
        "season_bin": season_bin,
        "lead_bucket": lead_bucket,
        # Both leads, for the same reason the lineage carries both: the
        # calendar label identifies the decision to an operator, while a TAF
        # artifact is scoped by the grouping its evidence was fitted in.  A
        # fingerprint naming only the calendar label could never bind an
        # artifact trained under the hour buckets.
        "training_lead_bucket": training_lead_bucket,
        "run_cycle": run_cycle,
        "run_cycle_scope": active_run_cycle_scope,
        "run_cycle_by_system": native_forward_lineage[
            "run_cycle_by_system"
        ],
        "run_init_utc_by_system": native_forward_lineage[
            "run_init_utc_by_system"
        ],
        "archive_query_at_utc_by_system": native_forward_lineage[
            "archive_query_at_utc_by_system"
        ],
        "availability_evidence": official_lineage[
            "availability_evidence"
        ],
        "source_archive_set_sha256": forward_packet.get(
            "source_archive_set_sha256"
        ),
        "settlement_definition": settlement_definition,
        "available_ensemble_system_set_hash": available_set_hash,
        "ensemble_system_ids": system_ids,
        "independence_family_ids": sorted(
            set(family_by_system.values())
        ),
        "system_family_ids": family_by_system,
        "resolved_system_weights": system_weights,
        "resolved_family_weights": weight_receipt["family_weights"],
        "family_weight_caps": family_caps,
        "cross_ensemble_artifact_sha256": cross_artifact_sha,
        "cross_calibration_scope_run_cycle": cross_artifact_run_cycle,
        "cross_selection_evidence_sha256": selection_sha,
        "cross_activation_sha256": activation_sha,
        "system_calibration_artifacts": {
            system_id: {
                "artifact_content_sha256": system_artifact_shas[
                    system_id
                ],
                "activation_content_sha256": system_activation_shas[
                    system_id
                ],
                "run_cycle": native_forward_lineage[
                    "run_cycle_by_system"
                ][system_id],
                "run_init_utc": native_forward_lineage[
                    "run_init_utc_by_system"
                ].get(system_id),
            }
            for system_id in system_ids
        },
        "native_forward_lineage": native_forward_lineage,
        "native_forward_lineage_sha256": native_forward_lineage_sha,
    }
    taf_compatibility = {
        **taf_compatibility_identity,
        "fingerprint_sha256": content_sha256(
            taf_compatibility_identity
        ),
    }
    posterior_sha = content_sha256({
        "station_id": station_id,
        "event_date": event_date,
        "decision_at_utc": decision_at_utc,
        "probabilities": probability,
        "native_probability_evidence_sha256": evidence_sha,
    })
    checkpoint_identity = {
        "station_id": station_id,
        "event_date": event_date,
        "decision_at_utc": decision_at_utc,
        "posterior_sha256": posterior_sha,
    }
    checkpoint_id = "p0-native-" + content_sha256(checkpoint_identity)[:32]
    root_future_curve = None
    # Charter 204: a seated system registered as curveless (AIFS ENS) neither
    # vetoes the root curve nor coarsens it; the curve is formed from the
    # systems that carry one, their weights renormalised among themselves.
    # With every seated system carrying a curve, this is byte for byte the
    # path it always was.
    curve_system_ids = [
        system_id
        for system_id in system_ids
        if isinstance(systems[system_id].get("family_temperature_curve"), Mapping)
    ]
    curveless_system_ids = [
        system_id
        for system_id in system_ids
        if system_id not in curve_system_ids
        and system_id in CURVELESS_SYSTEM_IDS
    ]
    if (
        official_snapshot
        and curve_system_ids
        and len(curve_system_ids) + len(curveless_system_ids) == len(system_ids)
    ):
        family_curves: dict[str, dict[str, Any]] = {}
        for system_id in curve_system_ids:
            raw_curve = dict(systems[system_id]["family_temperature_curve"])
            # Re-sealing accepts the same-day floor: only the collector knew
            # the lead it captured at, and a same-day run at an easternmost
            # station legitimately seals three 3-hourly points (RKPK, UTC+9,
            # 06Z rung).  Holding the reseal to the pre-day floor of four
            # rejected at compile what capture was allowed to keep.
            sealed_curve = build_native_family_temperature_curve(
                raw_curve, min_points=MIN_SAME_DAY_CURVE_POINTS
            )
            if (
                raw_curve.get("content_sha256")
                != sealed_curve["content_sha256"]
                or sealed_curve["ensemble_system_id"] != system_id
                or sealed_curve["independence_family_id"]
                != family_by_system[system_id]
                or sealed_curve["station_id"] != station_id
                or sealed_curve["event_date"] != event_date
                or sealed_curve["settlement_timezone"] != timezone_name
                or datetime.fromisoformat(
                    sealed_curve["available_at_utc"].replace("Z", "+00:00")
                ) > decision
            ):
                raise ContractError(
                    "native_ensemble_p0_family_temperature_curve_invalid"
                )
            family_curves[system_id] = sealed_curve
        common_times = set.intersection(*(
            {point["valid_time_utc"] for point in curve["points"]}
            for curve in family_curves.values()
        ))
        if len(common_times) >= 4:
            values_by_system = {
                system_id: {
                    point["valid_time_utc"]: float(point["temperature_c"])
                    for point in curve["points"]
                }
                for system_id, curve in family_curves.items()
            }
            if curveless_system_ids:
                curve_weight_total = sum(
                    float(system_weights[system_id])
                    for system_id in curve_system_ids
                )
                curve_weights = {
                    system_id: float(system_weights[system_id]) / curve_weight_total
                    for system_id in curve_system_ids
                }
            else:
                curve_weights = {
                    system_id: system_weights[system_id]
                    for system_id in curve_system_ids
                }
            curve_source_identity = {
                "family_curve_sha256_by_system": {
                    system_id: family_curves[system_id]["content_sha256"]
                    for system_id in curve_system_ids
                },
                "system_weights": system_weights,
                "system_bias_c": system_bias_c,
                **(
                    {
                        "curveless_system_ids": list(curveless_system_ids),
                        "curve_weights": curve_weights,
                    }
                    if curveless_system_ids
                    else {}
                ),
            }
            root_future_curve = build_root_future_temperature_curve({
                "station_id": station_id,
                "event_date": event_date,
                "settlement_timezone": timezone_name,
                "root_checkpoint_id": checkpoint_id,
                "root_probability_sha256": posterior_sha,
                "available_at_utc": max(
                    curve["available_at_utc"]
                    for curve in family_curves.values()
                ),
                "source_snapshot_sha256": content_sha256(
                    curve_source_identity
                ),
                "independence_family_ids": sorted(set(
                    family_by_system.values()
                )),
                "points": [
                    {
                        "valid_time_utc": valid_time,
                        "temperature_c": sum(
                            curve_weights[system_id]
                            * (
                                values_by_system[system_id][valid_time]
                                + system_bias_c[system_id]
                            )
                            for system_id in curve_system_ids
                        ),
                    }
                    for valid_time in sorted(common_times)
                ],
            })
    lineage = {
        "probability_pathway": P0_PROBABILITY_PATHWAY,
        "p0_probability_pathway": P0_PROBABILITY_PATHWAY,
        "native_authority_scope": "PRODUCTION_NO_LIVE_ONLY",
        "settlement_timezone": timezone_name,
        "settlement_definition": settlement_definition,
        "season_bin": season_bin,
        "lead_bucket": lead_bucket,
        # The grouping the weights came from, recorded separately because it no
        # longer equals the calendar label above.  Without it a plan cannot be
        # traced back to the fit that priced it.
        "training_lead_bucket": training_lead_bucket,
        # Calibration scope, not capture.  The resident TAF lane matches an
        # artifact on this exact value (``root.lineage["run_cycle"]`` vs
        # ``artifact.run_cycle``), so it has to keep naming the cycle the fit
        # was scoped to -- no TAF artifact is ever fitted at MIXED.
        "run_cycle": run_cycle,
        # ...and the capture, recorded beside it, because they diverge the
        # moment a cycle rider is tolerated.  Materialization reads this pair
        # to decide whether the packet may claim one shared cycle.
        "native_forward_run_cycle": native_forward_run_cycle,
        "run_cycle_scope": active_run_cycle_scope,
        "run_cycle_by_system_json": _json(
            native_forward_lineage["run_cycle_by_system"]
        ),
        "run_cycle_by_system_sha256": content_sha256(
            native_forward_lineage["run_cycle_by_system"]
        ),
        "run_init_utc_by_system_json": _json(
            native_forward_lineage["run_init_utc_by_system"]
        ),
        "archive_query_at_utc_by_system_json": _json(
            native_forward_lineage["archive_query_at_utc_by_system"]
        ),
        "native_forward_availability_evidence_json": _json(
            official_lineage["availability_evidence"]
        ),
        "native_forward_source_archive_set_sha256": str(
            forward_packet.get("source_archive_set_sha256")
            or "NOT_PROVIDED_BY_FORWARD_TRANSPORT"
        ),
        "native_forward_lineage_sha256": native_forward_lineage_sha,
        "cross_calibration_scope_run_cycle": cross_artifact_run_cycle,
        "bucket_intervals_c_json": _json(dict(intervals_raw)),
        "ensemble_system_ids_json": _json(system_ids),
        "observed_ensemble_system_ids_json": _json(
            observed_system_ids
        ),
        "excluded_observed_system_ids_json": _json(
            excluded_observed_system_ids
        ),
        "excluded_observed_system_reason": (
            "NO_EXACT_OOS_ACTIVATION"
        ),
        "independence_family_ids_json": _json(sorted(
            set(family_by_system.values())
        )),
        "system_family_ids_json": _json(family_by_system),
        "system_weights_json": _json(system_weights),
        "fusion_blend_json": _json(fusion_blend_receipt),
        p0_ngr.LINEAGE_KEY: _json(p0_ngr_receipt),
        "provisional_uncalibrated_system_ids_json": _json(sorted(provisional_uncalibrated_system_ids)),
        "provisional_parameter_sources_json": _json(provisional_parameter_sources),
        "p0_membership_demotions_json": _json(p0_membership_demotions),
        "training_lead_bucket": training_lead_bucket,
        "provisional_lead_fallback_json": _json(
            {"packet_hour_bucket": hour_lead_bucket, "served_bucket": training_lead_bucket}
            if provisional_lead_fallback else None
        ),
        "same_run_lead_borrow_json": _json(same_run_lead_borrow),
        "synoptic_cooling_json": _json(synoptic_cooling_receipt),
        "hour_lead_bucket_by_system_json": _json(hour_bucket_by_system),
        "hour_bucket_split_riders_json": _json(hour_bucket_split_riders),
        "system_calibration_lead_by_system_json": _json(
            system_calibration_lead_by_system
        ),
        "activation_cycle_riders_json": _json(activation_cycle_riders),
        "family_weight_caps_json": _json(family_caps),
        "family_weights_json": _json(
            weight_receipt["family_weights"]
        ),
        "system_artifact_shas_json": _json(system_artifact_shas),
        "system_activation_shas_json": _json(
            system_activation_shas
        ),
        "native_cross_ensemble_artifact_sha256":
            cross_artifact_sha,
        "native_selection_evidence_sha256": selection_sha,
        "native_cross_activation_sha256": activation_sha,
        "native_probability_evidence_sha256": evidence_sha,
        "native_forward_snapshot_sha256": str(
            forward_packet["snapshot_content_sha256"]
        ),
        "native_transport_provider": (
            (
                "OFFICIAL_NATIVE_MIXED_CYCLE_SNAPSHOT"
                if official_lineage["mixed"]
                else "OFFICIAL_NATIVE_SAME_CYCLE_SNAPSHOT"
            )
            if official_snapshot
            else "OPEN_METEO"
        ),
        "aggregator_fallback_p0_eligible": (
            "true" if aggregator_fallback_p0_eligible else "false"
        ),
        "republisher_fallback_p0_eligible": (
            "true" if aggregator_fallback_p0_eligible else "false"
        ),
        "transport_lineage_class": (
            "official_native"
            if official_snapshot
            else "aggregator_republisher"
        ),
        "native_arrival_index_eligible": (
            "true" if official_snapshot else "false"
        ),
        "native_formal_p0_eligible": "false",
        "model_envelope_lower_bucket": model_envelope_lower_bucket,
        "model_envelope_upper_bucket": model_envelope_upper_bucket,
        # The basket keys the envelope boundary on ordinals and treats a
        # missing pair as "this stage publishes no envelope" rather than as an
        # error, so emitting only the bucket names silently collapses the
        # candidate boundary onto the probability core and the dispersion
        # widening never runs.  Both keys are required together.
        "model_envelope_lower_ordinal": str(
            ordered.index(model_envelope_lower_bucket)
        ),
        "model_envelope_upper_ordinal": str(
            ordered.index(model_envelope_upper_bucket)
        ),
        "model_envelope_span_c": (
            f"{envelope_upper_c - envelope_lower_c:.12g}"
        ),
        "model_center_bucket": model_center_bucket,
        "model_center_c": f"{model_center_c:.12g}",
        # The TAF witness that took part in the envelope min/max above, or an
        # explicit statement that none was available.  Recording the capture's
        # content hash keeps the widened envelope reproducible from evidence.
        **(
            {
                "taf_envelope_witness_json": _json(taf_witness),
                "taf_envelope_extended": (
                    "lower"
                    if float(taf_witness["tx_c"]) < lower_center_c
                    else "upper"
                    if float(taf_witness["tx_c"]) > upper_center_c
                    else "none"
                ),
            }
            if taf_witness is not None
            else {
                # "Unavailable" conflated two unlike things.  Only 17 of the 45
                # stations issue a TAF carrying a TX temperature group at all;
                # for the other 28 there is no forecaster revision to wait for,
                # so P0-M is not a layer that is missing, it is a layer that
                # does not apply.  Reporting both as one state made a permanent
                # property of the airport look like a recurring capture fault.
                "taf_envelope_extended": (
                    "station_has_no_taf_tx"
                    if not _station_issues_taf_tx(
                        conn, station_id=station_id
                    )
                    else "unavailable"
                )
            }
        ),
        # Charter 273: the spread-adjusted pool, when this artifact's holdout
        # scored it -- the horizon, its bin and the c every system's spread
        # factor was multiplied by.  Absent otherwise, so an envelope served
        # under the table layer keeps its content hash.
        **({"spread_adjusted_pool_json": json.dumps({
            "schema": SLP_METHOD_TAG,
            "hours_to_settlement": (
                None if slp_hours_to_settlement is None
                else float(slp_hours_to_settlement)
            ),
            "bin": slp_bin_for(slp_hours_to_settlement),
            "shrink": slp_shrink,
        }, sort_keys=True)} if slp_active else {}),
        "native_calibrated_system_centers_c_json": _json(
            calibrated_system_centers_c
        ),
        # Each system's calibrated distribution, keyed like
        # ``bucket_intervals_c_json`` -- the vectors the pooling above weighted
        # by ``system_weights_json``.  They were only ever hashed into
        # ``native_probability_evidence_sha256`` and dropped, so which member
        # put mass where could be answered only by recompiling a retained
        # packet at the decision instant.  A record: no stage reads it.
        # Read it as what went INTO the pool, not as each system's opinion:
        # these are single-system distributions before pooling and before
        # the width layer, and a single system's width is the scope's fitted
        # spread factor times that day's member spread -- a day-to-day
        # proportion measured too strong (P0 downstream audit 2026-09-22,
        # finding 4: realised error scales with member spread to about the
        # 0.3-0.47 power, so member-tight days serve too narrow and
        # member-loose days too wide).  The linear pool absorbs it in the
        # served P0; these vectors do not, so they are not the system's
        # real coverage.
        "native_system_probabilities_json": _json(system_probabilities),
        "peripheral_model_reliability_by_bucket_json": _json(
            peripheral_model_reliability_by_bucket
        ),
        "taf_nwp_live_compatibility_fingerprint_sha256": (
            taf_compatibility["fingerprint_sha256"]
        ),
        "taf_nwp_live_compatibility_json": _json(
            taf_compatibility
        ),
    }
    # TTL belongs to the evidence receipt, not to the moment a caller happens
    # to compile it.  Otherwise a nearly expired packet could be recompiled
    # repeatedly and made arbitrarily fresh without a new model arrival.
    #
    # And to the evidence the distribution is built on, not to every archive
    # the snapshot carried: a system excluded from the blend, or seated as a
    # zero-weight provisional rider, contributes no probability and so cannot
    # renew any.  The packet-level guard near the top still runs first -- the
    # packet clock is never earlier than this one -- and this is the one that
    # decides.
    seated_received = seated_evidence_received_at(
        official_lineage["archive_query_at_utc_by_system"],
        seated_system_ids=[
            system_id
            for system_id in system_ids
            if float(system_weights.get(system_id) or 0.0) > EPS
        ],
    ) if official_snapshot else None
    evidence_received = (
        min(seated_received, captured)
        if seated_received is not None
        else captured
    )
    if (
        fresh_seconds - (decision - evidence_received).total_seconds()
        < MIN_USABLE_FRESHNESS_SECONDS
    ):
        raise ContractError(
            "FAIL_CLOSED_NO_P0:native_ensemble_seated_evidence_stale"
        )
    fresh_until = (
        evidence_received + timedelta(seconds=fresh_seconds)
    ).isoformat().replace("+00:00", "Z")
    # The remaining-life guard above already makes this unreachable; it is
    # here because the two stamps are produced by different code with
    # different fractional precision, and the SSOT compares them as bytes
    # while everything else compares them as instants.  Whatever changes
    # upstream, the pair that leaves this function has to satisfy both.
    assert_mintable_freshness_window(
        decision_at_utc, fresh_until, name="native_ensemble_p0"
    )
    if root_future_curve is not None:
        lineage.update({
            "conditional_future_temperature_curve_json": _json(
                root_future_curve.to_dict()
            ),
            "conditional_future_temperature_curve_sha256": (
                root_future_curve.content_sha256
            ),
            "conditional_future_temperature_curve_root_stage": compiled_stage,
            "conditional_future_temperature_curve_root_checkpoint_id": (
                checkpoint_id
            ),
            "conditional_future_temperature_curve_root_probability_sha256": (
                posterior_sha
            ),
        })
    envelope = ProbabilityEnvelope.from_mapping({
        "stage": compiled_stage,
        "checkpoint_id": checkpoint_id,
        "station_id": station_id,
        "event_date": event_date,
        "settlement_timezone": timezone_name,
        "decision_at_utc": decision_at_utc,
        "fresh_until_utc": fresh_until,
        "bucket_ordinals": {
            bucket: index for index, bucket in enumerate(ordered)
        },
        "probabilities": probability,
        "posterior_version": POSTERIOR_VERSION,
        "posterior_sha256": posterior_sha,
        "bridge_sha256": bridge_sha,
        "lineage": lineage,
    })
    packet = {
        "stage": compiled_stage,
        "station_id": station_id,
        "event_date": event_date,
        "settlement_timezone": timezone_name,
        "decision_at_utc": decision_at_utc,
        "fresh_until_utc": fresh_until,
        "probability_pathway": P0_PROBABILITY_PATHWAY,
        "native_probability_envelope": envelope.to_dict(),
    }
    bucket_centers_c = {}
    for bucket, bounds in intervals_raw.items():
        lower, upper = bounds
        if lower is None:
            bucket_centers_c[str(bucket)] = float(upper) - 0.5
        elif upper is None:
            bucket_centers_c[str(bucket)] = float(lower) + 0.5
        else:
            bucket_centers_c[str(bucket)] = (
                float(lower) + float(upper)
            ) / 2.0
    trained_through_event_date = str(selection[5])
    if trained_through_event_date >= event_date:
        raise ContractError(
            "native_ensemble_forward_prediction_training_leakage"
        )
    forward_prediction_identity = {
        "cross_ensemble_artifact_id": artifact_id,
        "selection_evidence_sha256": selection_sha,
        "station_id": station_id,
        "event_date": event_date,
        "settlement_timezone": timezone_name,
        "season_bin": season_bin,
        "lead_bucket": lead_bucket,
        "run_cycle": run_cycle,
        "run_cycle_scope": active_run_cycle_scope,
        "run_cycle_by_system_json": _json(
            native_forward_lineage["run_cycle_by_system"]
        ),
        "run_cycle_by_system_sha256": content_sha256(
            native_forward_lineage["run_cycle_by_system"]
        ),
        "run_init_utc_by_system_json": _json(
            native_forward_lineage["run_init_utc_by_system"]
        ),
        "archive_query_at_utc_by_system_json": _json(
            native_forward_lineage["archive_query_at_utc_by_system"]
        ),
        "native_forward_lineage_sha256": native_forward_lineage_sha,
        "settlement_definition": settlement_definition,
        "trained_through_event_date": trained_through_event_date,
        "decision_at_utc": decision_at_utc,
        "ensemble_system_ids_json": _json(system_ids),
        "independence_family_ids_json": _json(sorted(
            set(family_by_system.values())
        )),
        "system_family_ids_json": _json(family_by_system),
        "system_weights_json": _json(system_weights),
        "provisional_uncalibrated_system_ids_json": _json(sorted(provisional_uncalibrated_system_ids)),
        "provisional_parameter_sources_json": _json(provisional_parameter_sources),
        "p0_membership_demotions_json": _json(p0_membership_demotions),
        "training_lead_bucket": training_lead_bucket,
        "provisional_lead_fallback_json": _json(
            {"packet_hour_bucket": hour_lead_bucket, "served_bucket": training_lead_bucket}
            if provisional_lead_fallback else None
        ),
        "same_run_lead_borrow_json": _json(same_run_lead_borrow),
        "synoptic_cooling_json": _json(synoptic_cooling_receipt),
        "hour_lead_bucket_by_system_json": _json(hour_bucket_by_system),
        "hour_bucket_split_riders_json": _json(hour_bucket_split_riders),
        "system_calibration_lead_by_system_json": _json(
            system_calibration_lead_by_system
        ),
        "activation_cycle_riders_json": _json(activation_cycle_riders),
        "family_weight_caps_json": _json(family_caps),
        "system_member_set_shas_json": _json({
            system_id: str(
                systems[system_id].get("member_set_sha256")
                or content_sha256([
                    {
                        "member_id": str(member["member_id"]),
                        "member_role": str(member["member_role"]),
                        "raw_tmax_c": float(member["raw_tmax_c"]),
                    }
                    for member in systems[system_id]["members"]
                ])
            )
            for system_id in system_ids
        }),
        "probabilities_json": _json(probability),
        "bucket_centers_c_json": _json(bucket_centers_c),
        "prediction_oos": 1,
        "authority_scope": "PRODUCTION_NO_LIVE_ONLY",
    }
    forward_prediction_sha = content_sha256(
        forward_prediction_identity
    )
    forward_prediction = {
        "prediction_id": (
            "native-forward-prediction-"
            + forward_prediction_sha[:24]
        ),
        **forward_prediction_identity,
        "content_sha256": forward_prediction_sha,
    }
    return {
        "schema": SCHEMA,
        "packet": packet,
        "packet_content_sha256": content_sha256(packet),
        "source_class": "calibrated_native_cross_ensemble",
        "activation_id": activation_id,
        "cross_ensemble_artifact_id": artifact_id,
        "selection_evidence_sha256": selection_sha,
        "forward_prediction": forward_prediction,
        "calls_order_gateway": False,
        "orders_submitted": 0,
        "live_submit_authorized": False,
    }


def persist_native_ensemble_forward_prediction(
    conn: sqlite3.Connection,
    compiled: Mapping[str, Any],
) -> dict[str, Any]:
    """Append the first strict-forward P0 fact for one artifact/day."""

    if native_ensemble_foundation_schema_status(conn)["ok"] is not True:
        raise ContractError(
            "native_ensemble_forward_prediction_schema_missing"
        )
    raw = compiled.get("forward_prediction")
    if not isinstance(raw, Mapping):
        raise ContractError(
            "native_ensemble_forward_prediction_missing"
        )
    row = dict(raw)
    identity = {
        key: value
        for key, value in row.items()
        if key not in {"prediction_id", "content_sha256"}
    }
    expected_sha = content_sha256(identity)
    if (
        row.get("content_sha256") != expected_sha
        or row.get("prediction_id")
        != "native-forward-prediction-" + expected_sha[:24]
        or row.get("prediction_oos") != 1
        or row.get("authority_scope") != "PRODUCTION_NO_LIVE_ONLY"
    ):
        raise ContractError(
            "native_ensemble_forward_prediction_invalid"
        )
    existing = conn.execute(
        "SELECT prediction_id,content_sha256,decision_at_utc "
        "FROM calibration_cross_native_ensemble_oos_prediction "
        "WHERE cross_ensemble_artifact_id=? AND station_id=? "
        "AND event_date=? "
        "ORDER BY decision_at_utc,prediction_id LIMIT 1",
        (
            row["cross_ensemble_artifact_id"],
            row["station_id"],
            row["event_date"],
        ),
    ).fetchone()
    if existing is not None:
        return {
            "state": "EXISTING_FIRST_FORWARD_PREDICTION",
            "prediction_id": str(existing[0]),
            "content_sha256": str(existing[1]),
            "decision_at_utc": str(existing[2]),
            "wrote_count": 0,
        }
    table_columns = {
        str(info[1])
        for info in conn.execute(
            "PRAGMA table_info(calibration_cross_native_ensemble_oos_prediction)"
        ).fetchall()
    }
    if not table_columns:
        raise ContractError(
            "native_ensemble_forward_prediction_table_missing"
        )
    columns = tuple(
        column for column in row if column in table_columns
    )
    conn.execute(
        "INSERT INTO calibration_cross_native_ensemble_oos_prediction("
        + ",".join(columns)
        + ") VALUES("
        + ",".join("?" for _ in columns)
        + ")",
        tuple(row[column] for column in columns),
    )
    return {
        "state": "COMMITTED",
        "prediction_id": str(row["prediction_id"]),
        "content_sha256": expected_sha,
        "decision_at_utc": str(row["decision_at_utc"]),
        "wrote_count": 1,
    }


__all__ = [
    "DEFAULT_FRESH_SECONDS",
    "POSTERIOR_VERSION",
    "SCHEMA",
    "compile_native_ensemble_p0",
    "persist_native_ensemble_forward_prediction",
]
