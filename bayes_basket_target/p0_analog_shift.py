"""P0 v17.4 (V17_4_DID_TARGET_4D) causal multi-season x multi-weather coarse-model analog shift.

Upgrades P0 v16 with zero modifications to L-BFGS-B theta, station_sd_mult, copula_calibrator,
sflux_stations, or Arm-04 24h diurnal curve closure:
  1) Target-day endogenous 4D weather state ``TARGET_4D = (fc_tmax(d), DTR_fc(d), dT_adv(d), sigma_ens_fc(d))``
     for all 15 coarse models (9 >8km global det keys + 6 canonical global ensembles; <=5km high-res
     ``WN3_0P05 / HRRR / NBM / ICON_EU / MSM`` and ``GOOGLE_WN3`` 100% untouched).
  2) Dual-Anchor Adaptive Synoptic Scale + Physical Floor standardization (unifies 4-season temperate,
     2-3 season monsoon/subtropical, and 1-season equatorial stations with zero station-specific params):
       ``sigma_tilde_{s,k}(d) = sqrt(sigma_wx_45d_{s,k}^2(<d) + sigma_floor_k^2)``
  3) Empirical-Bayes Signal-to-Noise Ratio (EB SNR) soft shrinkage replacing any u_dead dead zone
     (full-time 99.9% active across sunny, overcast/fog, frontal, cold-wave, and calm regimes).
  4) Version-Invariant Diff-in-Diff (DiD) Tier-1 2yr ECMWF pre-midnight anchor:
       ``Delta_anc_DiD(d) = b_anc_2yr(x_cur) - b_anc_2yr(x_bar_40d)``
     eliminating 2025-vs-2026 secular model drift at equatorial stations while preserving cross-season jumps.
  5) Cross-day-safe METAR moisture/pressure/2D-wind (``u_wind``, ``v_wind``) adapter for Tier-1 DiD;
     fail-closed guarantee: missing METAR or ledger degrades cleanly to ``delta == 0.0`` (P0 v16 parity).
"""
from __future__ import annotations

import bisect
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import numpy as np

FIT_SCHEMA_V17 = "bayes_basket_target_p0_ngr_fit_v17"
RULE_VERSION_V17 = "p0_ngr_v17_4"
RULE_VERSION_V17_5 = "p0_ngr_v17_5"
RULE_VERSION_V17_6 = "p0_ngr_v17_6"
RULE_VERSION_V17_7 = "p0_ngr_v17_7"
RULE_VERSION_V17_8 = "p0_ngr_v17_8"
VARIANT_V17_4 = "V17_4_DID_TARGET_4D"
VARIANT_V17_5 = "V17_5_DID_TARGET_4D_B3A_FN"
VARIANT_V17_6 = "V17_6_DID_TARGET_4D_B3A_ORTHO3"
VARIANT_V17_7 = "V17_7_DID_TARGET_4D_B3A_ORTHO4_FC"
VARIANT_V17_8 = "V17_8_UNIFIED_49ST_DET_ENS_SKEWT"
STATIC_BASE_SCHEMA_V1 = "p0_v17_4_tier1_static_base_v1"
LEDGER_SCHEMA_V1 = "p0_v17_4_analog_ledger_v1"

# Target scope: >8 km global coarse deterministic keys (9) + 6 canonical global ensembles (exact p0_ngr names).
COARSE_GLOBAL_DET: tuple[str, ...] = (
    "AIFS",
    "IFS_HRES",
    "GFS",
    "GFS_SFLUX",
    "AIGFS",
    "GDPS",
    "ICON_GLOBAL",
    "UKMO_GLOBAL",
    "AURO_IFS",
)
CANONICAL_6_FAMS: tuple[str, ...] = (
    "ECMWF",
    "ECMWF_AIFS",
    "DWD_ICON_EPS",
    "NOAA_GEFS",
    "ECCC_GEM",
    "NOAA_AIGEFS",
)
# P0 v17.5 B3a truth-anchored station x lead-band (`far`/`near` only, `lt12` untouched)
# EB-SNR residual calibration model scopes (strictly excludes <=36h regionals HRRR/NBM/ICON_EU/MSM).
B3A_BAND_RESID_ACTIVE_BANDS: tuple[str, ...] = ("far", "near")
B3A_DET_MODELS: tuple[str, ...] = ("WN3_0P05",) + COARSE_GLOBAL_DET
B3A_ENS_MODELS: tuple[str, ...] = CANONICAL_6_FAMS + ("GOOGLE_WN3",)
TIER1_ANCHOR_FAM = "ECMWF"
TIER1_ANCHOR_SYSTEM_ID = "ECMWF_IFS_ENS_OPEN_PF50"

# Fixed physical synoptic-scale floors:
# TARGET_4D = [fc_tmax(C), DTR_fc(C), dT_adv(C), sigma_ens_fc(C)]
# TIER1_6D  = [fc_tmax(C), dT_adv(C), DD_safe(C), SLP(hPa), u_wind(m/s), v_wind(m/s)]
TARGET4_PHYS_FLOORS: tuple[float, float, float, float] = (2.5, 1.5, 2.0, 0.40)
TIER1_6D_PHYS_FLOORS: tuple[float, float, float, float, float, float] = (2.5, 2.0, 2.5, 4.0, 2.0, 2.0)

# Strictly Pre-Dec (<2026-12-01, >=3d synoptic buffer) frozen global hyperparameters (zero per-station free params)
DEFAULT_V17_4_HYPERPARAMS: dict[str, Any] = {
    "space": "TARGET_4D",
    "tier1_mode": "VERSION_INVARIANT_DID_6D",
    "huber_delta_c": 1.0,
    "l_rms": 0.75,
    "tau_syn_days": 3.0,
    "tau_short_days": 365.0,
    "tau_tier1_days": 730.0,
    "bg_half_life_days": 40.0,
    "rolling_scale_days": 45,
    "n0_ep": 6.0,
    "n0_anc": 3.0,
    "c_snr": 0.5,
    "lam_ridge_short": 1.0,
    "lam_ridge_anc": 2.0,
    "gamma_xfer": 0.75,
    "s3b_soft_cap_c": 0.40,
    "s3b_mode": "overlap_deduct",
    "min_short_hist": 5,
    "min_anc_hist": 10,
    "metar_min_lag_sec": 60.0,
    "metar_lookback_hours": 18.0,
}

# P0 v17.5 B3a truth-anchored far/near EB-SNR hyperparameters (flat plateau champion ALL_SEP_hl45_n18_c1:
# 82d dLS=-0.00149 [ex-WMKK -0.00097], Dec OOS=-0.00261 [ex-WMKK -0.00136], maxC5=+0.00029 <= +0.0010, 30/48 wins).
DEFAULT_V17_5_B3A_HYPERPARAMS: dict[str, Any] = {
    "active_bands": ["far", "near"],
    "hl_days": 45.0,
    "n0": 18.0,
    "c_snr": 1.0,
    "tau_syn_days": 3.0,
    "huber_delta_c": 1.0,
    "lam_ridge": 1.0,
    "min_hist": 4,
    "history_days": 140,
}

# P0 v17.6 (V17_6_DID_TARGET_4D_B3A_ORTHO3) strictly Pre-Dec locked orthogonal post-calibration plateau center C3:
#   - M1 (gamma_adv_m1=0.08): Zero-mean day-over-day warm-surge advective lag compensation using live hot-SSOT
#     committed P0 mu0(d-1, decision_at_utc <= as_of_utc) (active across lt12, near, AND unsettled far!).
#   - M2_EB (gamma_hr_m2_eb=0.25): Continuous precision-dominance gated (g_hr in [0, 1]) zero-mean 5km GOOGLE_WN3
#     vs 25km canonical 6Ens sub-grid boundary-layer divergence.
#   - M3 (k_eta_m3=0.030): Zero-mean frontal phase-timing |dT_adv| log-scale volatility modulation.
DEFAULT_V17_6_ORTHO_HYPERPARAMS: dict[str, Any] = {
    "gamma_adv_m1": 0.08,
    "gamma_hr_m2_eb": 0.25,
    "k_eta_m3": 0.030,
    "adv_scale_c": 3.0,
    "hr_scale_c": 2.0,
    "adv_eta_floor_c": 2.0,
    "eta_clip": 0.35,
    "bg_window_days": 60,
    "min_bg_days": 8,
    "default_uw_bg": 0.14,
    "default_abs_adv_mean_c": 1.50,
    "skill_hl_days": 30.0,
    "skill_n0": 8.0,
    "skill_prior_dom": 0.25,
    "skill_mse_floor_c2": 0.16,
    "skill_sq_cap_c2": 9.0,
    "skill_min_settled_days": 6,
    "tau_syn_days": 3.0,
}

# P0 v17.7 (V17_7_DID_TARGET_4D_B3A_ORTHO4_FC) strictly Pre-Dec locked M4 false-consensus / double-counted
# sub-grid split log-scale calibration on top of P0 v17.6 C3:
#   - M4_ANOM_SD (k_eta_m4_fc=0.025): Zero-mean dimensionless dynamic consensus scale adjustment
#       r_anom = |(m_WN3 - m_6Ens) - hr_bg| / sd_v17.6,  u_m4 = tanh((bg_ranom_45d - r_anom) / 0.80),
#     lifting narrow-tail false consensus (r_anom << bg_ranom_45d) and trimming triple-counted WN3-vs-6Ens
#     split inflation (100% forecast-only trailing statistics -> zero unsettled-day degeneration).
DEFAULT_V17_7_ORTHO_HYPERPARAMS: dict[str, Any] = {
    **DEFAULT_V17_6_ORTHO_HYPERPARAMS,
    "k_eta_m4_fc": 0.025,
    "fc_anom_scale": 0.80,
    "fc_window_days": 45,
    "fc_min_bg_days": 8,
}

_PREV_P0_MU0_CACHE: dict[tuple[str, str, str, str], tuple[float | None, float | None, str | None]] = {}
_PREV_P0_MU0_CACHE_MAX = 2048

_KT_TO_MPS = 0.514444
_INHG_TO_HPA = 33.8638866667
_SLP_MIN_HPA = 870.0
_SLP_MAX_HPA = 1085.0
_CALM_WIND_MPS = 0.1
_MAD_TO_STD = 1.4826
_VAR_FLOOR_C2 = 0.0625   # (0.25 C)^2 residual variance floor
_VAR_CAP_C2 = 6.25       # (2.5 C)^2 robust capped squared residual
_XFER_DENOM_FLOOR_C = 0.5
_NUMERIC_EPS = 1e-12

_RE_WIND = re.compile(r"\b(\d{3}|VRB)(\d{2,3})(?:G\d{2,3})?(KT|MPS)\b")
_RE_TD = re.compile(r"\b(M?\d{2})/(M?\d{2})\b")
_RE_QNH = re.compile(r"\bQ(\d{4})\b")
_RE_ALT = re.compile(r"\bA(\d{4})\b")
_RE_RMK_T = re.compile(r"\bT([01])(\d{3})([01])(\d{3})\b")
_RE_RMK_SPLIT = re.compile(r"\bRMK\b")
_RE_TREND_SPLIT = re.compile(r"\b(?:BECMG|TEMPO|PROB\d{2}|FM\d{6}|NOSIG)\b")


def parse_iso_utc_ts(iso_str: str) -> float:
    text = str(iso_str).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text).astimezone(timezone.utc).timestamp()


def parse_metar_airmass_4(raw_text: str) -> tuple[float | None, float | None, float | None, float | None]:
    """Extract ``(td_c, slp_hpa, u_wind_mps, v_wind_mps)`` from raw ICAO METAR bulletin.

    Strips ``BECMG``/``TEMPO``/``PROB``/``FM`` forecast trend sections and ``RMK`` trailer before scanning
    observed body groups so forecast trend winds or remarks never masquerade as observed surface state.
    """
    if not raw_text:
        return None, None, None, None
    rmk_split = _RE_RMK_SPLIT.split(raw_text, maxsplit=1)
    pre_rmk = rmk_split[0]
    rmk_part = rmk_split[1] if len(rmk_split) > 1 else ""
    body_obs = _RE_TREND_SPLIT.split(pre_rmk, maxsplit=1)[0]

    td_c: float | None = None
    rmk = _RE_RMK_T.search(rmk_part) if rmk_part else _RE_RMK_T.search(raw_text)
    if rmk:
        td_c = (-1.0 if rmk.group(3) == "1" else 1.0) * (int(rmk.group(4)) / 10.0)
    else:
        mt = _RE_TD.search(body_obs)
        if mt:
            ds = mt.group(2)
            td_c = -float(ds[1:]) if ds.startswith("M") else float(ds)

    slp_hpa: float | None = None
    mq = _RE_QNH.search(body_obs)
    if mq:
        val = float(mq.group(1))
        if _SLP_MIN_HPA <= val <= _SLP_MAX_HPA:
            slp_hpa = val
    else:
        ma = _RE_ALT.search(body_obs)
        if ma:
            val = (float(ma.group(1)) / 100.0) * _INHG_TO_HPA
            if _SLP_MIN_HPA <= val <= _SLP_MAX_HPA:
                slp_hpa = val

    u_w: float | None = None
    v_w: float | None = None
    mw = _RE_WIND.search(body_obs)
    if mw:
        dstr, sstr, unit = mw.group(1), mw.group(2), mw.group(3)
        spd = float(sstr) * (_KT_TO_MPS if unit == "KT" else 1.0)
        if dstr == "VRB" or spd <= _CALM_WIND_MPS:
            u_w, v_w = 0.0, 0.0
        else:
            rad = math.radians(float(dstr))
            u_w = -spd * math.sin(rad)
            v_w = -spd * math.cos(rad)
    return td_c, slp_hpa, u_w, v_w


def read_latest_metar_airmass_ro(
    archive_db_path: Path | str,
    station_id: str,
    as_of_utc: str,
    *,
    min_lag_sec: float = 60.0,
    lookback_hours: float = 18.0,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any] | None:
    """Strictly read-only indexed fetch of latest AWC METAR ``(Td, SLP, u_wind, v_wind) < as_of_utc - 60s``."""
    try:
        dec_ts = parse_iso_utc_ts(as_of_utc)
        cut_hi = datetime.fromtimestamp(dec_ts - float(min_lag_sec), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.999Z")
        cut_lo = datetime.fromtimestamp(dec_ts - float(lookback_hours) * 3600.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        st_u = str(station_id).upper()
        own_conn = conn is None
        if own_conn:
            p = Path(archive_db_path)
            if not p.is_file():
                return None
            conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=3.0)
            conn.execute("PRAGMA query_only=ON")
        try:
            rows = conn.execute(
                """
                SELECT valid_at, raw_text
                FROM reported_trajectory_observations
                WHERE station_id = ?
                  AND valid_at <= ?
                  AND valid_at >= ?
                  AND source_lane = 'awc'
                  AND raw_text IS NOT NULL AND raw_text != ''
                ORDER BY valid_at DESC
                LIMIT 12
                """,
                (st_u, cut_hi, cut_lo),
            ).fetchall()
        finally:
            if own_conn and conn is not None:
                conn.close()

        td_o = slp_o = u_o = v_o = None
        valid_o: str | None = None
        for vat, rtxt in rows:
            if parse_iso_utc_ts(str(vat)) > dec_ts - float(min_lag_sec):
                continue
            td, slp, uw, vw = parse_metar_airmass_4(str(rtxt))
            if valid_o is None and any(x is not None for x in (td, slp, uw, vw)):
                valid_o = str(vat)
            if td_o is None and td is not None:
                td_o = td
            if slp_o is None and slp is not None:
                slp_o = slp
            if u_o is None and uw is not None:
                u_o = uw
            if v_o is None and vw is not None:
                v_o = vw
            if None not in (td_o, slp_o, u_o, v_o):
                break

        if None in (td_o, slp_o, u_o, v_o):
            return None
        return {
            "td_c": float(td_o),
            "slp_hpa": float(slp_o),
            "u_wind_mps": float(u_o),
            "v_wind_mps": float(v_o),
            "valid_at_utc": valid_o,
        }
    except Exception:  # noqa: BLE001
        return None


def neff_episode_exact(ords: np.ndarray, weights: np.ndarray, tau_syn: float = 3.0) -> float:
    """Exact O(N) synoptic-episode effective sample size."""
    n = int(len(weights))
    if n == 0:
        return 0.0
    sw = float(weights.sum())
    if sw <= _NUMERIC_EPS:
        return 0.0
    denom = float((weights * weights).sum())
    pref = 0.0
    for i in range(1, n):
        dt = float(ords[i] - ords[i - 1])
        dec = math.exp(-dt / tau_syn)
        pref = dec * (pref + float(weights[i - 1]))
        denom += 2.0 * float(weights[i]) * pref
    return float((sw * sw) / max(denom, _NUMERIC_EPS))


def huber_m_estimate(residuals: np.ndarray, weights: np.ndarray, ridge: float, delta: float = 1.0, n_iter: int = 5) -> float:
    """IRLS ridge-regularized Huber-M location estimator."""
    sw = float(weights.sum())
    if sw <= _NUMERIC_EPS:
        return 0.0
    est = float((weights * residuals).sum() / (sw + ridge))
    for _ in range(n_iter):
        diff = np.abs(residuals - est)
        psi_w = np.where(diff <= delta, 1.0, delta / np.maximum(diff, _NUMERIC_EPS))
        eff_w = weights * psi_w
        est_new = float((eff_w * residuals).sum() / (float(eff_w.sum()) + ridge))
        if abs(est_new - est) < 1e-6:
            return est_new
        est = est_new
    return est


def eb_snr_shrink(est: float, resid: np.ndarray, weights: np.ndarray, neff: float, n0: float, c_snr: float) -> float:
    """Empirical-Bayes SNR soft shrinkage (zero u_dead dead zone!)."""
    if neff <= 1e-9 or abs(est) <= 1e-9:
        return 0.0
    ws = float(weights.sum())
    if ws <= _NUMERIC_EPS:
        return 0.0
    sq = np.minimum((resid - est) ** 2, _VAR_CAP_C2)
    sig2 = max(float((weights * sq).sum()) / ws, _VAR_FLOOR_C2)
    se2 = sig2 / max(neff, 1e-6)
    e2 = est * est
    return float((neff / (neff + n0)) * (e2 / (e2 + c_snr * se2)) * est)


def apply_s3b_overlap_deduct(
    raw_mean: float,
    b_cal: float,
    delta_b: float,
    orig_mu: float,
    soft_cap_c: float = 0.40,
) -> float:
    """Apply coarse ensemble analog shift without double-counting P0 v16 S3b soft-cap.

    Guarantees C^0 continuity at ``delta_b == 0`` and strict non-inverting monotonicity
    ``0 <= (mu_shifted - orig_mu) / delta_b <= 1`` (never double-compresses ``orig_mu``
    through a second ``tanh`` and bounds ``s3b_v16`` inside ``[-soft_cap_c, +soft_cap_c]``).
    """
    db_f = float(delta_b)
    orig_f = float(orig_mu)
    if abs(db_f) <= _NUMERIC_EPS:
        return orig_f
    base_cal = float(raw_mean) + float(b_cal)
    cap = max(float(soft_cap_c), 0.0) if math.isfinite(float(soft_cap_c)) else 0.40
    s3b_v16 = max(-cap, min(cap, orig_f - base_cal))
    if s3b_v16 * db_f > 0.0:
        net_db = math.copysign(max(0.0, abs(db_f) - abs(s3b_v16)), db_f)
        return float(orig_f + net_db)
    return float(orig_f + db_f)


def sha256_canonical_json(payload: Mapping[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "content_sha256"}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_static_base_artifact(payload: Mapping[str, Any]) -> bool:
    if not isinstance(payload, Mapping) or payload.get("schema") != STATIC_BASE_SCHEMA_V1:
        return False
    expected = str(payload.get("content_sha256") or "")
    return bool(expected) and sha256_canonical_json(payload) == expected


def verify_analog_ledger_artifact(payload: Mapping[str, Any]) -> bool:
    if not isinstance(payload, Mapping) or payload.get("schema") != LEDGER_SCHEMA_V1:
        return False
    expected = str(payload.get("content_sha256") or "")
    return bool(expected) and sha256_canonical_json(payload) == expected


def parse_hourly_dtr_c(hourly_c_json: str | Mapping[str, Any] | Sequence[Any]) -> float | None:
    """Extract target-day diurnal temperature range ``max(c24) - min(c24[:10])`` from ``hourly_c_json``.

    Supports both ``{iso_utc: temp_c}`` dicts (production ``calibration_regional_point_run`` schema)
    and chronological 24h lists.
    """
    try:
        obj = json.loads(hourly_c_json) if isinstance(hourly_c_json, str) else hourly_c_json
        if isinstance(obj, Mapping):
            sorted_items = sorted(obj.items())
            if len(sorted_items) < 16:
                return None
            # Reject post-midnight truncated curves (e.g. 16 points 08:00..23:00 spanning 15h)
            # where slicing `f[:10]` would mistake afternoon temperatures for the morning minimum.
            try:
                t0 = datetime.fromisoformat(str(sorted_items[0][0]).replace("Z", "+00:00"))
                t1 = datetime.fromisoformat(str(sorted_items[-1][0]).replace("Z", "+00:00"))
                if (t1 - t0).total_seconds() < 18.0 * 3600.0 - 1.0:
                    return None
            except (TypeError, ValueError):
                pass
            raw_vals = [v for _k, v in sorted_items]
        elif isinstance(obj, (list, tuple)):
            raw_vals = list(obj)
        else:
            return None
        if len(raw_vals) < 16:
            return None
        f = [float(x) for x in raw_vals[:24] if x is not None and math.isfinite(float(x))]
        if len(f) < 12:
            return None
        return float(max(f) - min(f[: min(10, len(f))]))
    except Exception:  # noqa: BLE001
        return None


def read_station_dtr_fc_ro(
    regional_db_path: Path | str,
    station_id: str,
    target_day: str,
    decision_at_utc: str,
    *,
    conn: sqlite3.Connection | None = None,
) -> float | None:
    """Strictly read-only & strict-as-of target-day DTR_fc = max(c24) - min(c24[:10]).

    Enforces ``run_init_utc <= decision_at_utc`` and ``(knowable_at_utc IS NULL OR knowable_at_utc <= decision_at_utc)``
    with ``?mode=ro`` + ``PRAGMA query_only=ON``. Returns ``None`` cleanly on any missing row/error.
    """
    own = conn is None
    if own:
        p = Path(regional_db_path)
        if not p.is_file():
            return None
        try:
            conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=3.0)
            conn.execute("PRAGMA query_only=ON")
        except sqlite3.Error:
            return None
    assert conn is not None
    try:
        dec_s = str(decision_at_utc).strip()
        rows = conn.execute(
            """
            SELECT hourly_c_json FROM calibration_regional_point_run
            WHERE station_id = ? AND target_local_date = ?
              AND remaining_peak_complete = 1
              AND run_init_utc <= ?
              AND (knowable_at_utc IS NULL OR knowable_at_utc <= ?)
              AND hourly_c_json IS NOT NULL AND hourly_c_json != ''
            """,
            (str(station_id).upper(), str(target_day), dec_s, dec_s),
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        if own:
            conn.close()
    vals_dtr: list[float] = []
    for (hj,) in rows:
        dtr_v = parse_hourly_dtr_c(hj)
        if dtr_v is not None:
            vals_dtr.append(dtr_v)
    return float(np.median(vals_dtr)) if vals_dtr else None


def compute_dual_anchor_scale(values_mat: np.ndarray, floors: Sequence[float]) -> np.ndarray:
    """Compute strictly causal Dual-Anchor scale sqrt((1.4826 * MAD)^2 + floor^2) per dimension."""
    fl = np.asarray(floors, dtype=np.float64)
    d = len(fl)
    if values_mat.ndim != 2 or values_mat.shape[0] < 8 or values_mat.shape[1] != d:
        return fl.copy()
    sig_wx = np.zeros(d, dtype=np.float64)
    for k in range(d):
        col = values_mat[:, k]
        fin = col[np.isfinite(col)]
        if len(fin) >= 8:
            med = float(np.median(fin))
            sig_wx[k] = _MAD_TO_STD * float(np.median(np.abs(fin - med)))
    return np.sqrt(sig_wx * sig_wx + fl * fl)


def compute_causal_bcal_asof(
    *,
    ledger: Mapping[str, Any] | None,
    station_id: str,
    target_day: str,
    decision_at_utc: str,
    fleet_bias_map: Mapping[str, float] | None = None,
    station_bias_map: Mapping[str, Mapping[str, Sequence[float]]] | None = None,
) -> dict[str, float]:
    """Compute strictly causal (`ords < d_o` and `eods <= dec_ts`) per-model baseline bias `b_cal`.

    Eliminates future bias leakage when replaying historical dates against a newer `analog_ledger`
    whose top-level `b_cal_settled` was summarized at `ledger["ref_day"] > target_day`.
    """
    if not isinstance(ledger, Mapping) or ledger.get("schema") != LEDGER_SCHEMA_V1:
        return {}
    st_u = str(station_id or "").strip().upper()
    st_blk = (ledger.get("stations") or {}).get(st_u)
    if not isinstance(st_blk, Mapping):
        return {}
    d_o = date.fromisoformat(str(target_day)).toordinal()
    dec_ts = parse_iso_utc_ts(str(decision_at_utc))
    hp = {**DEFAULT_V17_4_HYPERPARAMS, **(ledger.get("hyperparams") or {})}
    bg_hl = max(float(hp["bg_half_life_days"]), 5.0)
    pools = st_blk.get("model_pools_t4") or {}
    fb_map = fleet_bias_map or {}
    sb_map = station_bias_map or {}
    out: dict[str, float] = {}
    for mk in COARSE_GLOBAL_DET + CANONICAL_6_FAMS:
        sb_e = (sb_map.get(mk) or {}).get(st_u) if isinstance(sb_map, Mapping) else None
        bf = float(fb_map.get(mk, 0.0)) if mk in fb_map else 0.0
        if isinstance(sb_e, (list, tuple)) and len(sb_e) >= 2:
            out[mk] = round(bf + float(sb_e[1]) * (float(sb_e[0]) - bf), 4)
            continue
        mp = pools.get(mk)
        if isinstance(mp, Mapping):
            m_ords = np.asarray(mp.get("ords") or (), dtype=np.int64)
            m_eods = np.asarray(mp.get("eods") or (), dtype=np.float64)
            m_errs = np.asarray(mp.get("errs") or (), dtype=np.float64)
            if len(m_ords) >= 3 and len(m_eods) == len(m_ords) and len(m_errs) == len(m_ords):
                sel = (m_ords < d_o) & (m_eods <= dec_ts) & np.isfinite(m_errs)
                if int(sel.sum()) >= 3:
                    om = m_ords[sel].astype(np.float64)
                    em = m_errs[sel]
                    w_bg = 0.5 ** (np.maximum(0.0, float(d_o) - om) / bg_hl)
                    out[mk] = round(huber_m_estimate(em, w_bg, 1.5, 1.0), 4)
                    continue
        if mk in fb_map:
            out[mk] = round(bf, 4)
        else:
            out[mk] = 0.0
    return out


def align_static_tier1_x6_causal(
    ords_raw: Sequence[int],
    eods_raw: Sequence[float],
    errs_raw: Sequence[float],
    x6_raw: Sequence[Sequence[float]],
) -> tuple[list[int], list[float], list[float], list[list[float]]]:
    """Causally align pre-cutoff raw static-base ``x6[:, (0, 2)]`` (``fc_tmax`` and ``DD_safe``)
    using strictly prior ``j < i`` expanding stationary Huber LSM offset while preserving 100%
    of raw seasonal/synoptic ``errs`` amplitude for Within-Regime DiD.
    """
    n = len(ords_raw)
    if n == 0:
        return [], [], [], []
    idx_s = sorted(range(n), key=lambda k: int(ords_raw[k]))
    ords = np.asarray([int(ords_raw[k]) for k in idx_s], dtype=np.int64)
    eods = [float(eods_raw[k]) for k in idx_s]
    errs = np.asarray([float(errs_raw[k]) for k in idx_s], dtype=np.float64)
    x6 = np.asarray([x6_raw[k] for k in idx_s], dtype=np.float64)
    b_est = np.zeros(n, dtype=np.float64)
    for i in range(1, n):
        w = np.ones(i, dtype=np.float64)
        mu_p = huber_m_estimate(errs[:i], w, 0.0, 2.0)
        b_est[i] = mu_p * (float(i) / (float(i) + 10.0))
    x6_c = x6.copy()
    if x6_c.ndim == 2 and x6_c.shape[1] == 6:
        x6_c[:, 0] += b_est
        x6_c[:, 2] += b_est
    return (
        [int(o) for o in ords],
        eods,
        [float(errs[i]) for i in range(n)],
        [[round(float(v), 4) for v in x6_c[i]] for i in range(n)],
    )


def _extract_causal_anchor_residuals_by_ord(
    pools: Mapping[str, Any],
    *,
    d_o: int,
    dec_ts: float,
    b_cal_anc: float,
) -> dict[int, float]:
    anc_res: dict[int, float] = {}
    ap = pools.get(TIER1_ANCHOR_FAM)
    if isinstance(ap, Mapping):
        ao = np.asarray(ap.get("ords") or (), dtype=np.int64)
        aeo = np.asarray(ap.get("eods") or (), dtype=np.float64)
        aer = np.asarray(ap.get("errs") or (), dtype=np.float64)
        if len(ao) and len(aeo) == len(ao) and len(aer) == len(ao):
            ak_hi = int(np.searchsorted(ao, d_o, side="left"))
            while ak_hi > 0 and float(aeo[ak_hi - 1]) > dec_ts:
                ak_hi -= 1
            for ii in range(ak_hi):
                ev = float(aer[ii])
                if math.isfinite(ev):
                    anc_res[int(ao[ii])] = ev - float(b_cal_anc)
    return anc_res


def _compute_eb_synoptic_xfer_beta(
    *,
    m_ords: np.ndarray,
    m_errs: np.ndarray,
    k_hi: int,
    b_cal_m: float,
    anc_res_by_o: Mapping[int, float],
    d_o: int,
    bg_hl: float,
    n0_ep: float,
    gamma_xfer: float,
    is_dedicated_basin: bool,
) -> float:
    """Zero-prior Empirical-Bayes causal daily residual co-movement transfer slope in ``[0, gamma_xfer]``."""
    if is_dedicated_basin or gamma_xfer <= 0.0 or k_hi <= 0 or not anc_res_by_o:
        return 0.0
    num_c = 0.0
    den_c = max(float(n0_ep), _NUMERIC_EPS)
    for ii in range(k_hi):
        oi = int(m_ords[ii])
        if oi in anc_res_by_o:
            ev_m = float(m_errs[ii])
            if not math.isfinite(ev_m):
                continue
            u_v = max(-2.5, min(2.5, float(anc_res_by_o[oi])))
            v_v = max(-2.5, min(2.5, ev_m - float(b_cal_m)))
            wt = 0.5 ** (max(0.0, float(d_o - oi)) / max(float(bg_hl), 1.0))
            num_c += wt * (u_v * v_v)
            den_c += wt * (u_v * u_v)
    return max(0.0, min(float(gamma_xfer), float(gamma_xfer) * (num_c / max(den_c, _NUMERIC_EPS))))


def compute_station_coarse_shifts_v17_4(
    *,
    ledger: Mapping[str, Any] | None,
    station_id: str,
    target_day: str,
    decision_at_utc: str,
    fc_tmax_c: float | None,
    dtr_fc_c: float | None,
    sigma_ens_fc_c: float | None,
    airmass_obs: Mapping[str, Any] | None,
    ens_fams: Sequence[str],
    det_prods: Sequence[str],
    b_cal_by_model: Mapping[str, float] | None = None,
    strict_as_of: bool = False,
    prev_fc_tmax_c: float | None = None,
    dec_loc_fc_tmax_c: float | None = None,
    prev_fc_source: str | None = None,
    is_dedicated_basin: bool | None = None,
) -> dict[str, Any]:
    """Compute P0 v17.4 TARGET_4D + Version-Invariant DiD Tier-1 coarse shifts (ZERO u_dead dead zone!).

    Fail-closed guarantee:
      - Missing ledger / station / fc_tmax -> returns ``shifts = {}`` (100% P0 v16 parity).
      - Missing live METAR -> Tier-1 DiD anchor gracefully degrades to ``db_anc_did = 0.0`` while
        target-day endogenous ``TARGET_4D`` short-history shifts still execute cleanly!
      - Prefers strictly causal ``prev_fc_tmax_c`` (e.g. from hot SSOT committed P0 envelopes with
        ``decision_at_utc <= as_of_utc``) over static closed-day ``recent_fc_tmax_by_ord`` so unsettled
        ``near`` / ``far`` and cross-timezone ``lt12`` station-days never degenerate ``dT_adv`` to ``0.0``.
      - When ``strict_as_of=True``, rejects using a future ``ledger["ref_day"] > target_day`` unless
        explicitly accompanied by a causal ``< target_day`` ``b_cal_by_model`` override, and blocks
        reading static end-of-day ``recent_fc_tmax_by_ord[o]`` before ``eod(o) <= dec_ts``.
    """
    empty: dict[str, Any] = {"applied": False, "reason": "missing_ledger_or_fc_tmax", "anc_did_c": 0.0, "shifts": {}}
    if not isinstance(ledger, Mapping) or ledger.get("schema") != LEDGER_SCHEMA_V1:
        return empty
    if strict_as_of:
        led_ref = str(ledger.get("ref_day") or "").strip()
        if led_ref and str(target_day) and led_ref > str(target_day) and b_cal_by_model is None:
            raise ValueError(
                f"FAIL_CLOSED_FUTURE_LEDGER_BCAL_LEAK:ledger_ref_day={led_ref}>target_day={target_day}"
            )
    if fc_tmax_c is None or not math.isfinite(float(fc_tmax_c)):
        return empty
    st_u = str(station_id).upper()
    st_blk = (ledger.get("stations") or {}).get(st_u)
    if not isinstance(st_blk, Mapping):
        empty["reason"] = "station_absent_in_ledger_fail_closed_v16"
        return empty

    hp = {**DEFAULT_V17_4_HYPERPARAMS, **(ledger.get("hyperparams") or {})}
    l_rms = float(hp["l_rms"])
    inv_2l2 = 1.0 / (2.0 * l_rms * l_rms)
    tau_syn = float(hp["tau_syn_days"])
    tau_short = float(hp["tau_short_days"])
    tau_t1 = float(hp["tau_tier1_days"])
    bg_hl = float(hp["bg_half_life_days"])
    n0_ep = float(hp["n0_ep"])
    n0_anc = float(hp["n0_anc"])
    c_snr = float(hp["c_snr"])
    lam_short = float(hp["lam_ridge_short"])
    lam_anc = float(hp["lam_ridge_anc"])
    gamma_xfer = float(hp["gamma_xfer"])
    delta_h = float(hp["huber_delta_c"])
    min_short = int(hp["min_short_hist"])
    min_anc = int(hp["min_anc_hist"])

    d_o = date.fromisoformat(str(target_day)).toordinal()
    dec_ts = parse_iso_utc_ts(str(decision_at_utc))
    tz_s = str(st_blk.get("tz") or "UTC")
    tz_obj = ZoneInfo(tz_s)
    dec_loc_o = datetime.fromtimestamp(dec_ts, tz=timezone.utc).astimezone(tz_obj).date().toordinal()

    def _ledger_ord_fc_asof(ord_q: int) -> float | None:
        raw_fc = (st_blk.get("recent_fc_tmax_by_ord") or {}).get(str(ord_q))
        if raw_fc is None or not math.isfinite(float(raw_fc)):
            return None
        if strict_as_of:
            d_q = date.fromordinal(int(ord_q))
            eod_q_ts = datetime(d_q.year, d_q.month, d_q.day, 23, 59, 59, tzinfo=tz_obj).astimezone(timezone.utc).timestamp()
            if eod_q_ts > dec_ts:
                return None
        return float(raw_fc)

    # Target-day dT_adv(d) = fc_tmax(d) - fc_tmax(d-1)
    if prev_fc_tmax_c is not None and math.isfinite(float(prev_fc_tmax_c)):
        fc_prev: float | None = float(prev_fc_tmax_c)
        eff_prev_fc_src = str(prev_fc_source or "caller_or_ssot")
    else:
        fc_prev = _ledger_ord_fc_asof(d_o - 1)
        eff_prev_fc_src = "ledger_closed_day" if fc_prev is not None else "missing"
    dt_adv = (float(fc_tmax_c) - float(fc_prev)) if (fc_prev is not None and math.isfinite(float(fc_prev))) else 0.0
    dtr_val = float(dtr_fc_c) if (dtr_fc_c is not None and math.isfinite(float(dtr_fc_c))) else float(st_blk.get("median_dtr_fc_c", 6.0))
    sig_val = float(sigma_ens_fc_c) if (sigma_ens_fc_c is not None and math.isfinite(float(sigma_ens_fc_c))) else 0.8

    x_t4 = np.array([float(fc_tmax_c), dtr_val, dt_adv, sig_val], dtype=np.float64)
    sc_t4 = np.asarray(st_blk.get("scale_target4") or TARGET4_PHYS_FLOORS, dtype=np.float64)
    sc_t1 = np.asarray(st_blk.get("scale_tier1_6d") or TIER1_6D_PHYS_FLOORS, dtype=np.float64)

    bcal_in = {str(k): float(v) for k, v in (b_cal_by_model or {}).items() if v is not None and math.isfinite(float(v))}
    bcal_led = st_blk.get("b_cal_settled") or {}

    def _bcal(mk: str) -> float:
        if mk in bcal_in:
            return bcal_in[mk]
        v = bcal_led.get(mk)
        return float(v) if (v is not None and math.isfinite(float(v))) else 0.0

    # Tier-1 2yr ECMWF Version-Invariant Diff-in-Diff anchor (cross-day-safe DD_safe + 2D wind!)
    db_anc_did = 0.0
    tier1_detail: dict[str, Any] | None = None
    b_cal_anc = _bcal(TIER1_ANCHOR_FAM)
    t1_blk = st_blk.get("tier1_ecmwf_2yr_6d")
    metar_ok = (
        isinstance(airmass_obs, Mapping)
        and all(isinstance(airmass_obs.get(k), (int, float)) and math.isfinite(float(airmass_obs[k])) for k in ("td_c", "slp_hpa", "u_wind_mps", "v_wind_mps"))
    )
    if isinstance(t1_blk, Mapping) and metar_ok:
        td_o = float(airmass_obs["td_c"])
        slp_o = float(airmass_obs["slp_hpa"])
        uw_o = float(airmass_obs["u_wind_mps"])
        vw_o = float(airmass_obs["v_wind_mps"])
        # Cross-day-safe DD_safe: forbid fc_tmax(d) - Td_obs(d-1) on far/near pre-day serves!
        if dec_loc_o < d_o:
            if dec_loc_fc_tmax_c is not None and math.isfinite(float(dec_loc_fc_tmax_c)):
                ref_t: float | None = float(dec_loc_fc_tmax_c)
            elif dec_loc_o == (d_o - 1) and fc_prev is not None:
                ref_t = fc_prev
            else:
                ref_t = _ledger_ord_fc_asof(dec_loc_o)
                if ref_t is None:
                    ref_t = fc_prev
            ref_tf = float(ref_t) if (ref_t is not None and math.isfinite(float(ref_t))) else float(fc_tmax_c)
            dd_safe = ref_tf - td_o
        else:
            dd_safe = float(fc_tmax_c) - td_o
        x_t1 = np.array([float(fc_tmax_c), dt_adv, dd_safe, slp_o, uw_o, vw_o], dtype=np.float64)

        a_ords = np.asarray(t1_blk.get("ords") or (), dtype=np.int64)
        a_eods = np.asarray(t1_blk.get("eods") or (), dtype=np.float64)
        a_errs = np.asarray(t1_blk.get("errs") or (), dtype=np.float64)
        a_x6 = np.asarray(t1_blk.get("x6") or (), dtype=np.float64)
        raw_flags_in = t1_blk.get("is_raw")
        has_dual_regime = isinstance(raw_flags_in, Sequence) and len(raw_flags_in) == len(a_ords)
        a_iraw = np.asarray(raw_flags_in, dtype=bool) if has_dual_regime else None
        if len(a_ords) >= min_anc and a_x6.ndim == 2 and a_x6.shape[1] == 6:
            k_hi = int(np.searchsorted(a_ords, d_o, side="left"))
            while k_hi > 0 and float(a_eods[k_hi - 1]) > dec_ts:
                k_hi -= 1
            if k_hi >= min_anc:
                oa = a_ords[:k_hi]
                ea = a_errs[:k_hi]
                x6 = a_x6[:k_hi]
                iraw = a_iraw[:k_hi] if a_iraw is not None else None
                ages = np.maximum(0.0, float(d_o) - oa.astype(np.float64))
                w_time = np.exp(-ages / tau_t1)
                w_bg40 = 0.5 ** (ages / bg_hl)
                if float(w_bg40.sum()) >= 3.0:
                    x_bar_40 = (w_bg40[:, None] * x6).sum(axis=0) / float(w_bg40.sum())
                else:
                    x_bar_40 = (w_time[:, None] * x6).sum(axis=0) / max(float(w_time.sum()), _NUMERIC_EPS)

                d_cur = (x6 - x_t1[None, :]) / sc_t1[None, :]
                w_cur = np.exp(-(np.sum(d_cur * d_cur, axis=1) / 6.0) * inv_2l2) * w_time
                d_bg = (x6 - x_bar_40[None, :]) / sc_t1[None, :]
                w_bgk = np.exp(-(np.sum(d_bg * d_bg, axis=1) / 6.0) * inv_2l2) * w_time

                neff_did = min(neff_episode_exact(oa, w_cur, tau_syn), neff_episode_exact(oa, w_bgk, tau_syn))
                if neff_did > 1e-6:
                    if iraw is not None and np.any(iraw) and np.any(~iraw):
                        # Within-Regime DiD: translation-equivariant (lam=0) Huber background centering per
                        # calibration regime so any constant raw-vs-L1 step cliff +C_s cancels to < 1e-12,
                        # while est_did retains full lam_anc ridge + EB-SNR shrinkage toward 0!
                        r_did = np.empty_like(ea)
                        w_bg_raw = w_bgk[iraw] if float(w_bgk[iraw].sum()) > 0.25 else w_time[iraw]
                        w_bg_cal = w_bgk[~iraw] if float(w_bgk[~iraw].sum()) > 0.25 else w_time[~iraw]
                        b_bg_raw = (
                            huber_m_estimate(ea[iraw], w_bg_raw, 0.0, delta_h)
                            if float(w_bg_raw.sum()) > 1e-9
                            else float(np.median(ea[iraw]))
                        )
                        b_bg_cal = (
                            huber_m_estimate(ea[~iraw], w_bg_cal, 0.0, delta_h)
                            if float(w_bg_cal.sum()) > 1e-9
                            else float(np.median(ea[~iraw]))
                        )
                        r_did[iraw] = ea[iraw] - b_bg_raw
                        r_did[~iraw] = ea[~iraw] - b_bg_cal
                        w_tot_bg = max(float(w_bgk.sum()), _NUMERIC_EPS)
                        b_2yr_bg = (float(w_bgk[iraw].sum()) * b_bg_raw + float(w_bgk[~iraw].sum()) * b_bg_cal) / w_tot_bg
                    else:
                        b_2yr_bg = huber_m_estimate(ea, w_bgk, lam_anc, delta_h)
                        r_did = ea - b_2yr_bg
                    est_did = huber_m_estimate(r_did, w_cur, lam_anc, delta_h)
                    db_anc_did = eb_snr_shrink(est_did, r_did, w_cur, neff_did, n0_anc, c_snr)
                    tier1_detail = {
                        "b_2yr_cur_c": round(float(b_2yr_bg + est_did), 4),
                        "b_2yr_bg40_c": round(float(b_2yr_bg), 4),
                        "est_did_raw_c": round(float(est_did), 4),
                        "anc_did_c": round(float(db_anc_did), 4),
                        "neff_did": round(float(neff_did), 2),
                        "n_pool_days": int(k_hi),
                        "dd_safe_c": round(float(dd_safe), 2),
                        "td_c": round(float(td_o), 2),
                        "slp_hpa": round(float(slp_o), 1),
                        "u_wind_mps": round(float(uw_o), 2),
                        "v_wind_mps": round(float(vw_o), 2),
                        "valid_at_utc": str(airmass_obs.get("valid_at_utc") or "") or None,
                    }

    # Short-history TARGET_4D full-time adaptation for all 6 global ensembles + 9 coarse det keys
    shifts: dict[str, float] = {}
    pools = st_blk.get("model_pools_t4") or {}
    eff_is_ded = bool(is_dedicated_basin) if is_dedicated_basin is not None else bool(st_blk.get("is_dedicated_basin", False))
    anc_res_by_o = (
        _extract_causal_anchor_residuals_by_ord(pools, d_o=d_o, dec_ts=dec_ts, b_cal_anc=b_cal_anc)
        if (gamma_xfer > 0.0 and db_anc_did != 0.0 and not eff_is_ded)
        else {}
    )
    targets = [m for m in ens_fams if m in CANONICAL_6_FAMS] + [p for p in det_prods if p in COARSE_GLOBAL_DET]
    for mk in targets:
        b_cal_m = _bcal(mk)
        mp = pools.get(mk)
        m_ords = np.asarray(mp.get("ords") or (), dtype=np.int64) if isinstance(mp, Mapping) else np.empty(0, dtype=np.int64)
        m_eods = np.asarray(mp.get("eods") or (), dtype=np.float64) if isinstance(mp, Mapping) else np.empty(0, dtype=np.float64)
        m_errs = np.asarray(mp.get("errs") or (), dtype=np.float64) if isinstance(mp, Mapping) else np.empty(0, dtype=np.float64)
        m_x4 = np.asarray(mp.get("x4") or (), dtype=np.float64) if isinstance(mp, Mapping) else np.empty((0, 4), dtype=np.float64)
        k_hi = int(np.searchsorted(m_ords, d_o, side="left")) if len(m_ords) else 0
        while k_hi > 0 and float(m_eods[k_hi - 1]) > dec_ts:
            k_hi -= 1

        if mk == TIER1_ANCHOR_FAM:
            dxfer = db_anc_did
        elif gamma_xfer > 0.0 and db_anc_did != 0.0:
            beta_xfer = _compute_eb_synoptic_xfer_beta(
                m_ords=m_ords,
                m_errs=m_errs,
                k_hi=k_hi,
                b_cal_m=b_cal_m,
                anc_res_by_o=anc_res_by_o,
                d_o=d_o,
                bg_hl=bg_hl,
                n0_ep=n0_ep,
                gamma_xfer=gamma_xfer,
                is_dedicated_basin=eff_is_ded,
            )
            dxfer = beta_xfer * db_anc_did
        else:
            dxfer = 0.0
        b_prior = b_cal_m + dxfer

        d_self = 0.0
        if len(m_ords) >= min_short and m_x4.ndim == 2 and m_x4.shape[1] == 4:
            k_lo = int(np.searchsorted(m_ords, d_o - 120, side="left"))
            if k_hi - k_lo >= min_short:
                om = m_ords[k_lo:k_hi]
                em = m_errs[k_lo:k_hi]
                xm = m_x4[k_lo:k_hi]
                diff = (xm - x_t4[None, :]) / sc_t4[None, :]
                vm = np.isfinite(diff)
                cnt_v = np.maximum(vm.sum(axis=1), 1.0)
                d2_rms = np.sum(np.where(vm, diff, 0.0) ** 2, axis=1) / cnt_v
                wm = np.exp(-d2_rms * inv_2l2 - np.maximum(0.0, float(d_o) - om.astype(np.float64)) / tau_short)
                neff_m = neff_episode_exact(om, wm, tau_syn)
                if neff_m > 1e-6:
                    r_m = em - b_prior
                    est_m = huber_m_estimate(r_m, wm, lam_short, delta_h)
                    d_self = eb_snr_shrink(est_m, r_m, wm, neff_m, n0_ep, c_snr)

        db = dxfer + d_self
        if abs(db) > 1e-6:
            shifts[mk] = round(float(db), 5)

    return {
        "applied": True,
        "reason": "v17_4_target4d_did_eb_snr" if metar_ok else "v17_4_target4d_only_no_metar",
        "anc_did_c": round(float(db_anc_did), 4),
        "target4_vec": [round(float(x), 3) for x in x_t4],
        "fc_tmax_c": round(float(fc_tmax_c), 4),
        "prev_fc_tmax_c": round(float(fc_prev), 4) if fc_prev is not None else None,
        "prev_fc_source": eff_prev_fc_src,
        "shifts": shifts,
        "tier1_detail": tier1_detail,
    }


def compute_station_band_resid_shifts_b3a(
    *,
    ledger: Mapping[str, Any] | None,
    station_id: str,
    target_day: str,
    decision_at_utc: str,
    band: str | None,
    ens_fams: Sequence[str],
    det_prods: Sequence[str],
) -> dict[str, Any]:
    """Compute P0 v17.5 B3a truth-anchored station x lead-band (`far`/`near`) EB-SNR shifts.

    Strictly causal (`eod_utc <= decision_at_utc`) and fail-closed:
      - Inactive band (e.g. ``lt12`` or ``None``) -> returns empty shifts (zero interference with 6.5d ``station_bias``).
      - Legacy v17.4 ledger lacking ``band_resid_fn`` -> returns empty shifts (100% bit-exact v17.4 parity).
      - Separates ``GOOGLE_WN3`` (ensemble) and ``WN3_0P05`` (deterministic) residual tracks cleanly.
    """
    b_nm = str(band or "").strip()
    empty: dict[str, Any] = {
        "applied": False,
        "reason": "missing_ledger",
        "band": b_nm,
        "det_shifts": {},
        "ens_shifts": {},
    }
    if not isinstance(ledger, Mapping) or ledger.get("schema") != LEDGER_SCHEMA_V1:
        return empty
    hp = {**DEFAULT_V17_5_B3A_HYPERPARAMS, **(ledger.get("b3a_hyperparams") or {})}
    active_bands = tuple(str(x) for x in (hp.get("active_bands") or B3A_BAND_RESID_ACTIVE_BANDS))
    if b_nm not in active_bands:
        empty["reason"] = "band_inactive_b3a"
        return empty

    st_u = str(station_id).upper()
    st_blk = (ledger.get("stations") or {}).get(st_u)
    if not isinstance(st_blk, Mapping):
        empty["reason"] = "station_absent_b3a"
        return empty
    br_blk = st_blk.get("band_resid_fn")
    if not isinstance(br_blk, Mapping):
        empty["reason"] = "legacy_v17_4_ledger_no_b3a_pool"
        return empty

    hl_days = float(hp["hl_days"])
    n0 = float(hp["n0"])
    c_snr = float(hp["c_snr"])
    tau_syn = float(hp["tau_syn_days"])
    delta_h = float(hp["huber_delta_c"])
    lam_ridge = float(hp["lam_ridge"])
    min_hist = int(hp["min_hist"])
    hist_days = int(hp["history_days"])
    decay_base = 0.5 ** (1.0 / hl_days)

    d_o = date.fromisoformat(str(target_day)).toordinal()
    dec_ts = parse_iso_utc_ts(str(decision_at_utc))

    def _eval_pool(mp: Mapping[str, Any] | None) -> float:
        if not isinstance(mp, Mapping):
            return 0.0
        ords = np.asarray(mp.get("ords") or (), dtype=np.int64)
        eods = np.asarray(mp.get("eods") or (), dtype=np.float64)
        resids = np.asarray(mp.get("resids") or (), dtype=np.float64)
        if len(ords) < min_hist or len(eods) != len(ords) or len(resids) != len(ords):
            return 0.0
        i1 = int(np.searchsorted(ords, d_o, side="left"))
        while i1 > 0 and float(eods[i1 - 1]) > dec_ts:
            i1 -= 1
        i0 = int(np.searchsorted(ords, d_o - hist_days, side="left"))
        if i1 - i0 < min_hist:
            return 0.0
        o_sl = ords[i0:i1]
        r_sl = resids[i0:i1]
        ws = decay_base ** np.maximum(0.0, float(d_o) - o_sl.astype(np.float64))
        if float(ws.sum()) <= _NUMERIC_EPS:
            return 0.0
        neff = neff_episode_exact(o_sl, ws, tau_syn)
        if neff <= 1e-6:
            return 0.0
        est = huber_m_estimate(r_sl, ws, lam_ridge, delta_h)
        return eb_snr_shrink(est, r_sl, ws, neff, n0, c_snr)

    det_pools = ((br_blk.get("det") or {}).get(b_nm)) or {}
    ens_pools = ((br_blk.get("ens") or {}).get(b_nm)) or {}

    det_shifts: dict[str, float] = {}
    for p in det_prods:
        if p in B3A_DET_MODELS and p in det_pools:
            dv = _eval_pool(det_pools.get(p))
            if abs(dv) > 1e-6:
                det_shifts[str(p)] = round(float(dv), 5)

    ens_shifts: dict[str, float] = {}
    for fam in ens_fams:
        if fam in B3A_ENS_MODELS and fam in ens_pools:
            dv = _eval_pool(ens_pools.get(fam))
            if abs(dv) > 1e-6:
                ens_shifts[str(fam)] = round(float(dv), 5)

    return {
        "applied": True,
        "reason": "v17_5_b3a_truth_anchored_eb_snr",
        "band": b_nm,
        "det_shifts": det_shifts,
        "ens_shifts": ens_shifts,
    }


def _extract_nonrecursive_fc_tmax_from_p0_receipt(rc: Mapping[str, Any]) -> float | None:
    """Extract strictly non-recursive raw pre-shift ``fc_tmax`` median from a committed P0 receipt.

    Priority:
      1) Exact raw ``deterministic`` + ``family_moments`` 64-bit median (bit-identical ``< 1e-12`` to
         ``p0_ngr.serve``'s pre-shift ``fc_pool`` before any ``v17_shifts`` or ``b3a`` offsets are applied).
      2) Pre-shift ``v17_analog_shift.fc_tmax_c`` or ``v17_analog_shift.target4_vec[0]``.
      3) Returns ``None`` on minimal synthetic stubs lacking NWP forecast inputs (never substitutes post-shift ``mu_c``).
    """
    det_map = rc.get("deterministic")
    mom_map = rc.get("family_moments")
    if isinstance(det_map, Mapping) and det_map and isinstance(mom_map, Mapping) and mom_map:
        sys_map = det_map.get("systems") if isinstance(det_map.get("systems"), Mapping) else det_map
        pool: list[float] = []
        for dk, dv in sys_map.items():
            if str(dk) in ("peak_local_hour", "systems"):
                continue
            raw_v = dv.get("day_max_c") if isinstance(dv, Mapping) else dv
            if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool) and math.isfinite(float(raw_v)):
                pool.append(float(raw_v))
        for mv in mom_map.values():
            if isinstance(mv, (list, tuple)) and mv and isinstance(mv[0], (int, float)) and not isinstance(mv[0], bool) and math.isfinite(float(mv[0])):
                pool.append(float(mv[0]))
        if pool:
            return float(np.median(pool))
    v17_obj = rc.get("v17_analog_shift")
    if isinstance(v17_obj, Mapping):
        fc_raw = v17_obj.get("fc_tmax_c")
        if isinstance(fc_raw, (int, float)) and not isinstance(fc_raw, bool) and math.isfinite(float(fc_raw)):
            return float(fc_raw)
        t4_v = v17_obj.get("target4_vec")
        if isinstance(t4_v, (list, tuple)) and t4_v:
            v0 = t4_v[0]
            if isinstance(v0, (int, float)) and not isinstance(v0, bool) and math.isfinite(float(v0)):
                return float(v0)
    return None


_TRANSIENT_CYCLE_P0_SUMMARY: dict[tuple[str, str], tuple[str, float | None, float | None]] = {}


def register_transient_cycle_p0_summary(
    station_id: str,
    event_date: str,
    decision_at_utc: str,
    p0_ngr_receipt: Mapping[str, Any] | None,
) -> None:
    """Record freshly compiled same-cycle `(D0 / D+1)` P0 summary before SQLite materialization so `D+2` sees fresh `D+1`."""
    if not isinstance(p0_ngr_receipt, Mapping):
        return
    st_u = str(station_id or "").strip().upper()
    q_day = str(event_date or "").strip()
    dec_s = str(decision_at_utc or "").strip()
    if not st_u or not q_day or not dec_s:
        return
    mv = p0_ngr_receipt.get("mu_base_v17_5_c")
    if mv is None:
        mv = p0_ngr_receipt.get("mu_c")
    mu_v = float(mv) if (isinstance(mv, (int, float)) and not isinstance(mv, bool) and math.isfinite(float(mv))) else None
    fc_v = _extract_nonrecursive_fc_tmax_from_p0_receipt(p0_ngr_receipt)
    if mu_v is not None or fc_v is not None:
        _TRANSIENT_CYCLE_P0_SUMMARY[(st_u, q_day)] = (dec_s, mu_v, fc_v)


def clear_transient_cycle_p0_summaries() -> None:
    _TRANSIENT_CYCLE_P0_SUMMARY.clear()


def read_committed_day_p0_summary_ro(
    station_id: str,
    query_day: str,
    as_of_utc: str,
    *,
    ssot_conn: Any = None,
    ssot_db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Read strictly causal ``(mu0_c, fc_tmax_c)`` for ``query_day`` with ``decision_at_utc <= as_of_utc``
    from live hot SSOT ``basket_probability_envelope`` in a single indexed lookup.
    """
    empty: dict[str, Any] = {
        "hit": False,
        "query_day": None,
        "mu0_c": None,
        "fc_tmax_c": None,
        "decision_at_utc": None,
        "source": "none",
    }
    try:
        st_u = str(station_id or "").strip().upper()
        q_day = date.fromisoformat(str(query_day)).isoformat()
        dec_s = str(as_of_utc or "").strip()
        if not st_u or not q_day or not dec_s:
            return empty
    except Exception:  # noqa: BLE001
        return empty
    empty["query_day"] = q_day

    transient_hit = _TRANSIENT_CYCLE_P0_SUMMARY.get((st_u, q_day))
    if transient_hit is not None:
        t_dec, t_mu, t_fc = transient_hit
        if t_dec <= dec_s and (t_mu is not None or t_fc is not None):
            if t_mu is not None and t_fc is not None:
                return {
                    "hit": True,
                    "query_day": q_day,
                    "mu0_c": round(float(t_mu), 5),
                    "fc_tmax_c": round(float(t_fc), 5),
                    "decision_at_utc": t_dec,
                    "source": "same_cycle_compiled_p0",
                }

    sql = (
        "SELECT decision_at_utc, json_extract(lineage_json, '$.p0_ngr_json')"
        " FROM basket_probability_envelope INDEXED BY basket_probability_envelope_asof_idx"
        " WHERE station_id = ? AND event_date = ? AND state = 'COMMITTED' AND +stage = 'P0'"
        "   AND decision_at_utc <= ?"
        " ORDER BY decision_at_utc DESC LIMIT 3"
    )
    sql_fallback = (
        "SELECT decision_at_utc, json_extract(lineage_json, '$.p0_ngr_json')"
        " FROM basket_probability_envelope"
        " WHERE station_id = ? AND event_date = ? AND state = 'COMMITTED' AND +stage = 'P0'"
        "   AND decision_at_utc <= ?"
        " ORDER BY decision_at_utc DESC LIMIT 3"
    )

    def _extract_from_conn(conn_use: Any) -> tuple[float | None, float | None, str | None]:
        try:
            rows = conn_use.execute(sql, (st_u, q_day, dec_s)).fetchall()
        except sqlite3.Error:
            rows = conn_use.execute(sql_fallback, (st_u, q_day, dec_s)).fetchall()
        mu_found: float | None = None
        fc_found: float | None = None
        dec_found: str | None = None
        for p_dec, p0_raw in rows:
            if not p0_raw:
                continue
            rc = json.loads(p0_raw) if isinstance(p0_raw, str) else p0_raw
            if not isinstance(rc, Mapping):
                continue
            if mu_found is None:
                mv = rc.get("mu_base_v17_5_c")
                if mv is None:
                    mv = rc.get("mu_c")
                if isinstance(mv, (int, float)) and not isinstance(mv, bool) and math.isfinite(float(mv)):
                    mu_found = float(mv)
                    if dec_found is None:
                        dec_found = str(p_dec)
            if fc_found is None:
                fv = _extract_nonrecursive_fc_tmax_from_p0_receipt(rc)
                if fv is not None:
                    fc_found = float(fv)
                    if dec_found is None:
                        dec_found = str(p_dec)
            if mu_found is not None and fc_found is not None:
                return mu_found, fc_found, dec_found
        return mu_found, fc_found, dec_found

    if ssot_conn is not None:
        try:
            mu_v, fc_v, p_dec_u = _extract_from_conn(ssot_conn)
            if mu_v is not None or fc_v is not None:
                return {
                    "hit": True,
                    "query_day": q_day,
                    "mu0_c": round(float(mu_v), 5) if mu_v is not None else None,
                    "fc_tmax_c": round(float(fc_v), 5) if fc_v is not None else None,
                    "decision_at_utc": p_dec_u,
                    "source": "ssot_live_conn",
                }
        except Exception:  # noqa: BLE001
            pass
        return empty

    if ssot_db_path is None:
        return empty
    p = Path(ssot_db_path)
    if not p.is_file():
        return empty
    ck = (str(p), st_u, q_day, dec_s)
    if ck in _PREV_P0_MU0_CACHE:
        mu_c_hit, fc_c_hit, p_dec_hit = _PREV_P0_MU0_CACHE[ck]
        if mu_c_hit is None and fc_c_hit is None:
            return empty
        return {
            "hit": True,
            "query_day": q_day,
            "mu0_c": round(float(mu_c_hit), 5) if mu_c_hit is not None else None,
            "fc_tmax_c": round(float(fc_c_hit), 5) if fc_c_hit is not None else None,
            "decision_at_utc": p_dec_hit,
            "source": "ssot_ro_cache",
        }
    try:
        con_ro = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2.0)
        con_ro.execute("PRAGMA query_only=ON")
        try:
            mu_v, fc_v, p_dec_u = _extract_from_conn(con_ro)
        finally:
            con_ro.close()
        if len(_PREV_P0_MU0_CACHE) >= _PREV_P0_MU0_CACHE_MAX:
            _PREV_P0_MU0_CACHE.pop(next(iter(_PREV_P0_MU0_CACHE)))
        _PREV_P0_MU0_CACHE[ck] = (mu_v, fc_v, p_dec_u)
        if mu_v is not None or fc_v is not None:
            return {
                "hit": True,
                "query_day": q_day,
                "mu0_c": round(float(mu_v), 5) if mu_v is not None else None,
                "fc_tmax_c": round(float(fc_v), 5) if fc_v is not None else None,
                "decision_at_utc": p_dec_u,
                "source": "ssot_ro",
            }
    except Exception:  # noqa: BLE001
        return empty
    return empty


def read_committed_prev_day_p0_mu0_ro(
    station_id: str,
    target_day: str,
    as_of_utc: str,
    *,
    ssot_conn: Any = None,
    ssot_db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Read strictly causal ``(mu0_c, fc_tmax_c)`` for ``d - 1`` (``decision_at_utc <= as_of_utc``)
    from live hot SSOT ``basket_probability_envelope``.

    Anti-pitfall guarantee:
      - Queries committed ``+stage='P0'`` envelopes directly via covering index ``basket_probability_envelope_asof_idx``
        with ZERO settlement-truth filter (``< ref_day``), so tomorrow (`near`) and day-after-tomorrow (`far`) serves
        read unsettled today/tomorrow's latest committed P0 ``mu_base_v17_5_c`` and non-recursive pre-shift
        ``fc_tmax_c`` with ~100% live activation and zero recursive feedback.
      - Never touches ``analog_ledger`` or ``records_cache`` for ``mu0(d - 1)``.
    """
    empty: dict[str, Any] = {
        "hit": False,
        "prev_day": None,
        "mu0_c": None,
        "fc_tmax_c": None,
        "prev_decision_at_utc": None,
        "source": "none",
    }
    try:
        if not target_day:
            return empty
        prev_day = (date.fromisoformat(str(target_day)) - timedelta(days=1)).isoformat()
    except Exception:  # noqa: BLE001
        return empty
    empty["prev_day"] = prev_day
    res = read_committed_day_p0_summary_ro(
        station_id,
        prev_day,
        as_of_utc,
        ssot_conn=ssot_conn,
        ssot_db_path=ssot_db_path,
    )
    if not res.get("hit"):
        return empty
    return {
        "hit": bool(res.get("mu0_c") is not None or res.get("fc_tmax_c") is not None),
        "prev_day": prev_day,
        "mu0_c": res.get("mu0_c"),
        "fc_tmax_c": res.get("fc_tmax_c"),
        "prev_decision_at_utc": res.get("decision_at_utc"),
        "source": str(res.get("source") or "none"),
    }


def compute_station_ortho_post_shifts_v17_6(
    *,
    ledger: Mapping[str, Any] | None,
    station_id: str,
    target_day: str,
    decision_at_utc: str,
    mu0_cur_c: float | None,
    prev_day_mu0_c: float | None,
    m_wn3_c: float | None,
    m_6ens_c: float | None,
    is_dedicated_basin: bool = False,
    prev_day_source: str | None = None,
    sd0_cur_c: float | None = None,
    band: str | None = None,
) -> dict[str, Any]:
    """Compute P0 v17.6 / v17.7 orthogonal post-calibration shifts (M1 warm-surge lag, M2_EB 5km-vs-25km
    skill-gated divergence, M3 frontal phase-timing volatility scale, and v17.7 M4 false-consensus scale).

    Backward-compatibility & safety invariants:
      - Legacy v17.4 / v17.5 ledgers without ``ortho_hyperparams`` or ``ortho_state`` return ``applied=False, 0.0``
        (bit-for-bit v17.4 / v17.5 parity).
      - Legacy v17.6 ledgers without ``k_eta_m4_fc`` or ``ranom_by_band`` evaluate ``d_eta_m4_fc == 0.0``
        (bit-for-bit v17.6 parity).
      - Dedicated sided-radiation basin stations (e.g. ``ZUUU``) are protected (``0.0``).
      - ``g_hr`` skill dominance valve strictly filters settled days by ``(ords < d_o) & (eods <= dec_ts)``.
    """
    empty: dict[str, Any] = {
        "applied": False,
        "reason": "missing_ledger",
        "d_mu_c": 0.0,
        "d_mu_adv_c": 0.0,
        "d_mu_hr_c": 0.0,
        "d_eta": 0.0,
        "d_eta_m3": 0.0,
        "d_eta_m4_fc": 0.0,
        "dt_adv_c": None,
        "prev_day_mu0_c": None,
        "prev_day_source": prev_day_source or "none",
        "d_hr_c": None,
        "g_hr_dom": None,
        "ranom_fc": None,
        "ranom_bg_fc": None,
    }
    if not isinstance(ledger, Mapping) or ledger.get("schema") != LEDGER_SCHEMA_V1:
        return empty
    if not isinstance(ledger.get("ortho_hyperparams"), Mapping):
        empty["reason"] = "legacy_pre_v17_6_ledger_no_ortho_hyperparams"
        return empty
    st_u = str(station_id or "").strip().upper()
    st_blk = (ledger.get("stations") or {}).get(st_u)
    if not isinstance(st_blk, Mapping):
        empty["reason"] = "station_absent_v17_6"
        return empty
    ost = st_blk.get("ortho_state")
    if not isinstance(ost, Mapping):
        empty["reason"] = "legacy_pre_v17_6_ledger_no_ortho_state"
        return empty
    if is_dedicated_basin:
        empty["reason"] = "dedicated_sided_rad_station_protected"
        return empty
    if mu0_cur_c is None or not math.isfinite(float(mu0_cur_c)):
        empty["reason"] = "missing_mu0_cur_c"
        return empty

    hp = {**DEFAULT_V17_6_ORTHO_HYPERPARAMS, **(ledger.get("ortho_hyperparams") or {})}
    g1 = float(hp["gamma_adv_m1"])
    g2 = float(hp["gamma_hr_m2_eb"])
    k_eta = float(hp["k_eta_m3"])
    k_m4 = float(hp.get("k_eta_m4_fc") or 0.0)
    fc_sc = max(float(hp.get("fc_anom_scale") or 0.80), 0.10)
    fc_win = int(hp.get("fc_window_days") or 45)
    fc_min_bg = int(hp.get("fc_min_bg_days") or 8)
    adv_sc = max(float(hp["adv_scale_c"]), 0.5)
    hr_sc = max(float(hp["hr_scale_c"]), 0.5)
    eta_fl = max(float(hp["adv_eta_floor_c"]), 0.5)
    eta_clip = max(float(hp["eta_clip"]), 0.05)
    bg_win = int(hp["bg_window_days"])
    min_bg = int(hp["min_bg_days"])
    def_uw_bg = float(hp["default_uw_bg"])
    def_aa_mean = float(hp["default_abs_adv_mean_c"])
    sk_hl = max(float(hp["skill_hl_days"]), 3.0)
    sk_n0 = max(float(hp["skill_n0"]), 1.0)
    sk_prior = float(np.clip(float(hp["skill_prior_dom"]), 0.0, 1.0))
    sk_fl = max(float(hp["skill_mse_floor_c2"]), 0.04)
    sk_min_n = int(hp["skill_min_settled_days"])
    tau_syn = max(float(hp["tau_syn_days"]), 1.0)

    d_o = date.fromisoformat(str(target_day)).toordinal()
    dec_ts = parse_iso_utc_ts(str(decision_at_utc))

    ords = np.asarray(ost.get("ords") or (), dtype=np.int64)
    eods = np.asarray(ost.get("eods") or (), dtype=np.float64)

    def _to_float_arr(seq_raw: Any) -> np.ndarray:
        vals = seq_raw if isinstance(seq_raw, (list, tuple)) else ()
        return np.asarray(
            [float(x) if (isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))) else float("nan") for x in vals],
            dtype=np.float64,
        )

    sq_w_arr = _to_float_arr(ost.get("sq_wn3"))
    sq_6_arr = _to_float_arr(ost.get("sq_6ens"))
    d_hr_arr = _to_float_arr(ost.get("d_hr"))
    dt_adv_arr = _to_float_arr(ost.get("dt_adv"))

    # --- M1 (warm-surge thermal-inertia lag) & M3 (frontal phase-timing volatility) ---
    d_mu_adv = 0.0
    d_eta_m3 = 0.0
    dt_adv_val: float | None = None
    if prev_day_mu0_c is not None and math.isfinite(float(prev_day_mu0_c)):
        dt_adv_val = float(mu0_cur_c) - float(prev_day_mu0_c)
        uw_bg = def_uw_bg
        aa_mean = def_aa_mean
        aa_sc = eta_fl
        if len(ords) == len(dt_adv_arr) and len(ords) > 0:
            m_bg = (ords < d_o) & (ords >= (d_o - bg_win)) & np.isfinite(dt_adv_arr)
            if int(m_bg.sum()) >= min_bg:
                past_dt = dt_adv_arr[m_bg]
                uw_bg = float(np.mean(np.tanh(np.maximum(0.0, past_dt) / adv_sc)))
                abs_dt = np.abs(past_dt)
                aa_mean = float(np.mean(abs_dt))
                aa_sc = math.sqrt(float(np.std(abs_dt)) ** 2 + eta_fl * eta_fl)
        u_m1 = math.tanh(max(0.0, dt_adv_val) / adv_sc) - uw_bg
        d_mu_adv = g1 * u_m1
        u_m3 = math.tanh((abs(dt_adv_val) - aa_mean) / aa_sc)
        d_eta_m3 = float(np.clip(k_eta * u_m3, -eta_clip, eta_clip))

    # --- M2_EB (skill-dominance gated 5km WN3 vs 25km 6Ens sub-grid divergence) & M4_ANOM_SD (false-consensus scale) ---
    d_mu_hr = 0.0
    d_eta_m4 = 0.0
    d_hr_val: float | None = None
    g_hr_val: float | None = None
    ranom_val: float | None = None
    ranom_bg_val: float | None = None
    rb_map = ost.get("ranom_by_band")
    has_m4_ledger = bool(k_m4 > 0.0 and isinstance(rb_map, Mapping))
    if (
        m_wn3_c is not None and math.isfinite(float(m_wn3_c))
        and m_6ens_c is not None and math.isfinite(float(m_6ens_c))
    ):
        d_hr_val = float(m_wn3_c) - float(m_6ens_c)
        hr_bg = 0.0
        if len(ords) == len(d_hr_arr) and len(ords) > 0:
            m_hr_bg = (ords < d_o) & (ords >= (d_o - bg_win)) & np.isfinite(d_hr_arr)
            if int(m_hr_bg.sum()) >= min_bg:
                hr_bg = float(np.mean(d_hr_arr[m_hr_bg]))
        u_hr = math.tanh((d_hr_val - hr_bg) / hr_sc)

        g_hr = sk_prior
        if len(ords) > 0 and len(eods) == len(ords) and len(sq_w_arr) == len(ords) and len(sq_6_arr) == len(ords):
            m_set = (ords < d_o) & (eods <= dec_ts) & np.isfinite(sq_w_arr) & np.isfinite(sq_6_arr)
            if int(m_set.sum()) >= sk_min_n:
                o_s = ords[m_set]
                qw_s = sq_w_arr[m_set]
                q6_s = sq_6_arr[m_set]
                ww = (0.5 ** (1.0 / sk_hl)) ** np.maximum(0.0, float(d_o) - o_s.astype(np.float64))
                w_sum = float(ww.sum())
                if w_sum > _NUMERIC_EPS:
                    neff = neff_episode_exact(o_s, ww, tau_syn)
                    mw_mse = max(float((ww * qw_s).sum() / w_sum), sk_fl)
                    m6_mse = max(float((ww * q6_s).sum() / w_sum), sk_fl)
                    raw_dom = max(0.0, (m6_mse - mw_mse) / (m6_mse + mw_mse))
                    sh = neff / (neff + sk_n0)
                    g_hr = (1.0 - sh) * sk_prior + sh * raw_dom
        g_hr_val = float(g_hr)
        d_mu_hr = g2 * g_hr * u_hr

        if has_m4_ledger and sd0_cur_c is not None and math.isfinite(float(sd0_cur_c)):
            assert isinstance(rb_map, Mapping)
            sd_v17_6 = max(float(sd0_cur_c) * math.exp(d_eta_m3), 0.25)
            ranom_val = abs(d_hr_val - hr_bg) / sd_v17_6
            bd_key = str(band or "lt12").strip()
            ra_arr = _to_float_arr(rb_map.get(bd_key))
            m_fc = (ords < d_o) & (ords >= (d_o - fc_win))
            if len(ra_arr) == len(ords) and len(ords) > 0:
                m_b = m_fc & np.isfinite(ra_arr)
                if int(m_b.sum()) >= fc_min_bg:
                    ranom_bg_val = float(np.mean(ra_arr[m_b]))
            if ranom_bg_val is None and len(ords) > 0:
                band_rows: list[np.ndarray] = []
                for _bk in ("far", "near", "lt12"):
                    arr_k = _to_float_arr(rb_map.get(_bk))
                    if len(arr_k) == len(ords):
                        band_rows.append(arr_k)
                if band_rows:
                    mat_b = np.vstack(band_rows)
                    fin_cnt = np.sum(np.isfinite(mat_b), axis=0)
                    valid_day_mask = m_fc & (fin_cnt > 0)
                    if int(valid_day_mask.sum()) >= fc_min_bg:
                        day_avg = np.sum(np.where(np.isfinite(mat_b[:, valid_day_mask]), mat_b[:, valid_day_mask], 0.0), axis=0) / fin_cnt[valid_day_mask]
                        ranom_bg_val = float(np.mean(day_avg))
            if ranom_bg_val is not None:
                u_m4 = math.tanh((ranom_bg_val - ranom_val) / fc_sc)
                d_eta_m4 = k_m4 * u_m4

    d_mu_tot = d_mu_adv + d_mu_hr
    d_eta_tot = float(np.clip(d_eta_m3 + d_eta_m4, -eta_clip, eta_clip))
    return {
        "applied": True,
        "reason": "v17_7_ortho4_warm_hrdom_frontsd_fc" if has_m4_ledger else "v17_6_ortho3_warm_hrdom_frontsd",
        "d_mu_c": round(float(d_mu_tot), 5),
        "d_mu_adv_c": round(float(d_mu_adv), 5),
        "d_mu_hr_c": round(float(d_mu_hr), 5),
        "d_eta": round(float(d_eta_tot), 5),
        "d_eta_m3": round(float(d_eta_m3), 5),
        "d_eta_m4_fc": round(float(d_eta_m4), 5),
        "dt_adv_c": None if dt_adv_val is None else round(float(dt_adv_val), 4),
        "prev_day_mu0_c": None if (prev_day_mu0_c is None or not math.isfinite(float(prev_day_mu0_c))) else round(float(prev_day_mu0_c), 4),
        "prev_day_source": prev_day_source or ("caller_or_ssot" if dt_adv_val is not None else "missing_prev_day_p0"),
        "d_hr_c": None if d_hr_val is None else round(float(d_hr_val), 4),
        "g_hr_dom": None if g_hr_val is None else round(float(g_hr_val), 4),
        "ranom_fc": None if ranom_val is None else round(float(ranom_val), 4),
        "ranom_bg_fc": None if ranom_bg_val is None else round(float(ranom_bg_val), 4),
    }


def build_daily_analog_ledger_v17_4_ro(
    *,
    static_base_path: Path | str,
    archive_db_path: Path | str,
    regional_db_path: Path | str,
    records_cache_path: Path | str,
    fit_v16_payload: Mapping[str, Any],
    ref_day: str,
    tz_by_station: Mapping[str, str],
    terrain_table: Mapping[str, Any] | None = None,
    ssot_db_path: Path | str | None = None,
    preloaded_station_days: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build daily ``analog_ledger_v17`` (v17.4 TARGET_4D + v17.5 B3a ``far/near`` truth-anchored residuals).

    Purely from frozen static base + live production DBs/caches (ZERO dependency on offline research SQLites).
    """
    from . import p0_ngr as _ngr  # noqa: PLC0415
    from . import listing_forecast_f_terrain as _terrain  # noqa: PLC0415

    sb = json.loads(Path(static_base_path).read_text(encoding="utf-8"))
    if not verify_static_base_artifact(sb):
        raise ValueError("FAIL_CLOSED_P0_V17_4:static_base_sha256_or_schema_invalid")

    ref_ord = date.fromisoformat(str(ref_day)).toordinal()
    if isinstance(preloaded_station_days, Mapping):
        rc_sdays: Mapping[str, Any] = preloaded_station_days
    else:
        rc_doc = json.loads(Path(records_cache_path).read_text(encoding="utf-8"))
        rc_sdays = rc_doc.get("station_days") or {}
    all_sts = sorted(set(sb["stations"].keys()) | set(tz_by_station.keys()))
    st_set = set(all_sts)

    t_table = terrain_table if terrain_table is not None else _ngr.load_terrain_table()
    sb_bias_map = fit_v16_payload.get("station_bias") or {}
    fleet_bias_map = fit_v16_payload.get("bias") or {}
    det_bo_map = fit_v16_payload.get("det_band_offset") or {}
    ens_bo_map = fit_v16_payload.get("ens_band_offset") or {}
    ens_sk_map = fit_v16_payload.get("ens_skill_mult") or {}
    st_mae_map = fit_v16_payload.get("station_mae") or {}
    fl_mae_map = fit_v16_payload.get("fleet_mae") or {}
    sflux_sts = fit_v16_payload.get("sflux_stations") or ()
    inv_mae_pwr = float(fit_v16_payload.get("inv_mae_power") or _ngr.DET_INV_MAE_POWER)
    ded_map = fit_v16_payload.get("station_dedicated") or {}
    icon_cyc_off = fit_v16_payload.get("icon_eps_cycle_offsets_c") or {}
    th_fit = _ngr.theta_in_current_layout(
        fit_v16_payload.get("theta") or _ngr.initial_theta(),
        _ngr.fit_families(fit_v16_payload),
    )
    beta_by_fam = {fam: float(th_fit[idx_f]) for idx_f, fam in enumerate(_ngr.FAMILIES) if idx_f < len(th_fit)}
    w0_fit = float(th_fit[len(_ngr.FAMILIES) + 1]) if len(th_fit) > len(_ngr.FAMILIES) + 1 else 0.40
    sq_cap_v17_6 = float(DEFAULT_V17_6_ORTHO_HYPERPARAMS["skill_sq_cap_c2"])

    # 1) Live daily fc_tmax, sigma_ens_fc, coarse residuals, B3a far/near residuals & v17.6 ortho histories (< ref_day)
    st_fc: dict[str, dict[int, float]] = {}
    st_sig: dict[str, dict[int, float]] = {}
    st_dec: dict[str, dict[int, float]] = {}
    st_errs: dict[str, dict[str, dict[int, float]]] = {}
    # B3a truth-anchored calibrated residuals: [st_u][band][model][d_ord] -> float
    b3a_det_res: dict[str, dict[str, dict[str, dict[int, float]]]] = {}
    b3a_ens_res: dict[str, dict[str, dict[str, dict[int, float]]]] = {}
    # v17.6 / v17.7 orthogonal histories (< ref_day): 140d d_hr & mu0 so every day in 75d window has 60d causal bg
    ortho_sq_w: dict[str, dict[int, list[float]]] = {}
    ortho_sq_6: dict[str, dict[int, list[float]]] = {}
    ortho_d_hr: dict[str, dict[int, list[float]]] = {}
    ortho_mu0_day: dict[str, dict[int, float]] = {}
    ortho_fc_rows: dict[str, list[tuple[Any, ...]]] = {}
    st_sd_mult_map = fit_v16_payload.get("station_sd_mult") or {}
    rp_fit_map = fit_v16_payload.get("station_rad_prior") or {}

    for sd_key, sd_val in rc_sdays.items():
        if isinstance(sd_val, Mapping):
            recs = sd_val.get("records")
            sd_yc = sd_val.get("y_c")
        else:
            recs = sd_val
            sd_yc = None
        if not isinstance(recs, list) or not recs:
            continue
        if "|" in str(sd_key):
            st_raw, day_raw = str(sd_key).split("|", 1)
        elif ":" in str(sd_key):
            st_raw, day_raw = str(sd_key).split(":", 1)
        else:
            r0 = recs[0]
            st_raw, day_raw = str(r0.get("station") or ""), str(r0.get("day") or "")
        st_u = st_raw.upper()
        if st_u not in st_set or not day_raw:
            continue
        try:
            d_o = date.fromisoformat(day_raw).toordinal()
        except ValueError:
            continue
        if d_o >= ref_ord or d_o < ref_ord - 140:
            continue

        # 1a) B3a truth-anchored calibrated residuals across all active lead bands (`far`, `near`)
        for rec in recs:
            if not isinstance(rec, Mapping):
                continue
            b_nm = str(rec.get("band") or "").strip()
            if b_nm not in B3A_BAND_RESID_ACTIVE_BANDS:
                continue
            ry = rec.get("y_c")
            if ry is None:
                ry = sd_yc
            if ry is None or not math.isfinite(float(ry)):
                continue
            ry_f = float(ry)

            # Calibrated deterministic residuals (exact parity with p0_ngr.det_features)
            rec_det = rec.get("det") or {}
            for p in B3A_DET_MODELS:
                raw_v = rec_det.get(p)
                if not isinstance(raw_v, (int, float)) or isinstance(raw_v, bool) or not math.isfinite(float(raw_v)):
                    continue
                if _ngr._product_retired_for_station(p, st_u):
                    continue
                if _ngr.det_lsm_weight(p, st_u, t_table) <= 0.0:
                    continue
                val_l1 = float(raw_v)
                if t_table is not None:
                    sid_p = _ngr.SYSTEM_IDS.get(p)
                    if sid_p:
                        off_c = _terrain.offset_c(t_table, system_id=sid_p, station_id=st_u)
                        if off_c is not None:
                            val_l1 += float(off_c)
                bf = float(fleet_bias_map.get(p, 0.0))
                sb_e = (sb_bias_map.get(p) or {}).get(st_u)
                b_eff = (bf + float(sb_e[1]) * (float(sb_e[0]) - bf)) if (isinstance(sb_e, (list, tuple)) and len(sb_e) >= 2) else bf
                bo_p = float((det_bo_map.get(p) or {}).get(b_nm, 0.0))
                b3a_det_res.setdefault(st_u, {}).setdefault(b_nm, {}).setdefault(p, {})[d_o] = round(ry_f - (val_l1 + bo_p + b_eff), 4)

                # Separate GOOGLE_WN3 ensemble-family track (exact parity with p0_ngr.wn3_calibrated_mean + ens_band_offset)
                if p == _ngr.WN3_PRODUCT:
                    bf_w = float(fleet_bias_map.get(p, 0.0))
                    sb_w = (sb_bias_map.get(p) or {}).get(st_u)
                    m_cal_w = _ngr.wn3_calibrated_mean(
                        float(raw_v),
                        band=b_nm,
                        bias_fleet=bf_w,
                        det_band_offset_wn3=det_bo_map.get(p),
                        station_bias_entry=sb_w if (isinstance(sb_w, (list, tuple)) and len(sb_w) >= 2) else None,
                    )
                    eb_w = float((ens_bo_map.get(_ngr.WN3_FAMILY) or {}).get(b_nm, 0.0))
                    b3a_ens_res.setdefault(st_u, {}).setdefault(b_nm, {}).setdefault(_ngr.WN3_FAMILY, {})[d_o] = round(ry_f - (m_cal_w + eb_w), 4)

            # Calibrated canonical ensemble residuals (exact parity with p0_ngr.adjust_ensemble_inputs)
            rec_mom = rec.get("moments") or {}
            ic_flag = rec.get("icon_eps_is_6h_cycle")
            for fam in CANONICAL_6_FAMS:
                mv = rec_mom.get(fam)
                if not (isinstance(mv, (list, tuple)) and len(mv) >= 1 and isinstance(mv[0], (int, float)) and math.isfinite(float(mv[0]))):
                    continue
                mu_f = float(mv[0])
                if fam == "DWD_ICON_EPS" and isinstance(icon_cyc_off, Mapping):
                    if ic_flag == 1:
                        mu_f += float(icon_cyc_off.get("delta_6h_c", 0.0))
                    elif ic_flag == 0:
                        mu_f += float(icon_cyc_off.get("delta_3h_c", 0.0))
                eb_f = float((ens_bo_map.get(fam) or {}).get(b_nm, 0.0))
                b3a_ens_res.setdefault(st_u, {}).setdefault(b_nm, {}).setdefault(fam, {})[d_o] = round(ry_f - (mu_f + eb_f), 4)

        # 1b) v17.6 / v17.7 140d NGR-weighted WN3 vs 6Ens divergence + 75d capped MSEs & exact raw_sd inputs (< ref_day)
        if d_o >= ref_ord - 140:
            for rec in recs:
                if not isinstance(rec, Mapping):
                    continue
                b_nm_o = str(rec.get("band") or _ngr.lead_band(rec.get("hours")) or "lt12").strip()
                ry_o = rec.get("y_c")
                if ry_o is None:
                    ry_o = sd_yc
                ry_ok = ry_o is not None and math.isfinite(float(ry_o))
                ry_fv = float(ry_o) if ry_ok else 0.0

                rec_det_o = rec.get("det") or {}
                mw_o: float | None = None
                m_cal_wo: float | None = None
                raw_w_o = rec_det_o.get(_ngr.WN3_PRODUCT)
                if isinstance(raw_w_o, (int, float)) and not isinstance(raw_w_o, bool) and math.isfinite(float(raw_w_o)):
                    bf_w = float(fleet_bias_map.get(_ngr.WN3_PRODUCT, 0.0))
                    sb_w = (sb_bias_map.get(_ngr.WN3_PRODUCT) or {}).get(st_u)
                    m_cal_wo = _ngr.wn3_calibrated_mean(
                        float(raw_w_o),
                        band=b_nm_o,
                        bias_fleet=bf_w,
                        det_band_offset_wn3=det_bo_map.get(_ngr.WN3_PRODUCT),
                        station_bias_entry=sb_w if (isinstance(sb_w, (list, tuple)) and len(sb_w) >= 2) else None,
                    )
                    eb_wo = float((ens_bo_map.get(_ngr.WN3_FAMILY) or {}).get(b_nm_o, 0.0))
                    mw_o = m_cal_wo + eb_wo

                rec_mom_o = rec.get("moments") or {}
                ic_fl_o = rec.get("icon_eps_is_6h_cycle")
                raw_mom6_o = {
                    fam_m: [float(mv_m[0]), max(float(mv_m[1]) if len(mv_m) >= 2 and math.isfinite(float(mv_m[1])) else 1.0, 0.1)]
                    for fam_m, mv_m in rec_mom_o.items()
                    if fam_m in CANONICAL_6_FAMS and isinstance(mv_m, (list, tuple)) and len(mv_m) >= 1 and isinstance(mv_m[0], (int, float)) and math.isfinite(float(mv_m[0]))
                }
                pri6_list_o = _ngr.family_priors(
                    raw_mom6_o,
                    system_weights=rec.get("system_weights"),
                    family_by_system=rec.get("family_by_system"),
                ) if raw_mom6_o else []
                pri6_o = dict(zip(_ngr.FAMILIES, pri6_list_o))
                num_6 = 0.0
                den_6 = 0.0
                for fam in CANONICAL_6_FAMS:
                    mv_o = raw_mom6_o.get(fam)
                    if mv_o is None:
                        continue
                    mu_fo = float(mv_o[0])
                    if fam == "DWD_ICON_EPS" and isinstance(icon_cyc_off, Mapping):
                        if ic_fl_o == 1:
                            mu_fo += float(icon_cyc_off.get("delta_6h_c", 0.0))
                        elif ic_fl_o == 0:
                            mu_fo += float(icon_cyc_off.get("delta_3h_c", 0.0))
                    eb_fo = float((ens_bo_map.get(fam) or {}).get(b_nm_o, 0.0))
                    mu_fo += eb_fo
                    sk_fo = float((ens_sk_map.get(fam) or {}).get(st_u, 1.0))
                    p_base_fo = float(pri6_o.get(fam, 0.0))
                    if p_base_fo <= 0.0:
                        continue
                    pi_fo = p_base_fo * max(sk_fo, 1e-4) * math.exp(max(-8.0, min(8.0, beta_by_fam.get(fam, 0.0))))
                    num_6 += pi_fo * mu_fo
                    den_6 += pi_fo

                m6_o = (num_6 / den_6) if den_6 > _NUMERIC_EPS else None
                if mw_o is not None and m6_o is not None:
                    ortho_d_hr.setdefault(st_u, {}).setdefault(d_o, []).append(mw_o - m6_o)
                    if d_o >= ref_ord - 80:
                        if ry_ok:
                            ortho_sq_w.setdefault(st_u, {}).setdefault(d_o, []).append(min((ry_fv - mw_o) ** 2, sq_cap_v17_6))
                            ortho_sq_6.setdefault(st_u, {}).setdefault(d_o, []).append(min((ry_fv - m6_o) ** 2, sq_cap_v17_6))
                        if b_nm_o in ("far", "near", "lt12") and m_cal_wo is not None:
                            hrs_o = rec.get("hours")
                            L_o = float(_ngr.lead_covariate(hrs_o if hrs_o is not None else 12.0))
                            pk_o = rec.get("peak_local_hour")
                            rad_mult_o = (
                                _ngr.MIDNIGHT_PEAK_RAD_MULT
                                if (isinstance(pk_o, (int, float)) and not isinstance(pk_o, bool) and math.isfinite(float(pk_o)) and float(pk_o) < _ngr.MIDNIGHT_PEAK_HOUR_CUTOFF)
                                else 1.0
                            )
                            rad_raw_o = rec.get("rad")
                            rad_o = (float(rad_raw_o) * rad_mult_o) if (isinstance(rad_raw_o, (int, float)) and not isinstance(rad_raw_o, bool) and math.isfinite(float(rad_raw_o))) else 0.0
                            lw_o = _ngr.log_wind_feature(rec.get("windspeed_10m_max_kmh"))
                            det_clean_o = {
                                str(pk_d): float(pv_d)
                                for pk_d, pv_d in rec_det_o.items()
                                if isinstance(pv_d, (int, float)) and not isinstance(pv_d, bool) and math.isfinite(float(pv_d))
                            }
                            df_o = _ngr.det_features(
                                det_clean_o,
                                fleet_bias_map,
                                station_id=st_u,
                                station_bias=sb_bias_map,
                                hours_to_settlement=hrs_o,
                                terrain_table=t_table,
                                station_mae=st_mae_map,
                                fleet_mae=fl_mae_map,
                                det_band_offset=det_bo_map,
                                sflux_stations=sflux_sts,
                                inv_mae_power=inv_mae_pwr,
                            )
                            F_o = float(df_o[0]) if df_o is not None else float(mw_o)
                            Z_o = float(df_o[1]) if df_o is not None else 0.0
                            sdd_o = float(df_o[2]) if (df_o is not None and len(df_o) >= 3) else 0.5
                            wsig_raw = rec.get("wn3_sigma")
                            wsig_o = max(float(wsig_raw), _ngr.WN3_SIGMA_FLOOR_C) if (isinstance(wsig_raw, (int, float)) and not isinstance(wsig_raw, bool) and math.isfinite(float(wsig_raw))) else 0.65
                            raw_mom_o = {
                                fam_m: [float(mv_m[0]), max(float(mv_m[1]), 0.1)]
                                for fam_m, mv_m in rec_mom_o.items()
                                if fam_m in CANONICAL_6_FAMS and isinstance(mv_m, (list, tuple)) and len(mv_m) >= 2 and math.isfinite(float(mv_m[0])) and math.isfinite(float(mv_m[1]))
                            }
                            nm_o, sw_o, fb_o = _ngr.wn3_family_inputs(
                                raw_mom_o,
                                rec.get("system_weights"),
                                rec.get("family_by_system"),
                                m_cal=m_cal_wo,
                                sigma=wsig_o,
                            )
                            pri_o = _ngr.family_priors(
                                nm_o,
                                system_weights=sw_o,
                                family_by_system=fb_o,
                            )
                            adj_m_o, adj_p_o = _ngr.adjust_ensemble_inputs(
                                nm_o,
                                pri_o,
                                station_id=st_u,
                                hours_to_settlement=hrs_o,
                                ens_band_offset=ens_bo_map,
                                ens_skill_mult=ens_sk_map,
                                all_band_skill=True,
                                icon_eps_cycle=("06Z" if ic_fl_o == 1 else ("00Z" if ic_fl_o == 0 else None)),
                                icon_eps_cycle_offsets_c=icon_cyc_off,
                            )
                            m_row_o = [adj_m_o.get(f_k, (0.0, 1.0))[0] for f_k in _ngr.FAMILIES]
                            s_row_o = [adj_m_o.get(f_k, (0.0, 1.0))[1] for f_k in _ngr.FAMILIES]
                            h_row_o = [f_k in adj_m_o for f_k in _ngr.FAMILIES]
                            ortho_fc_rows.setdefault(st_u, []).append(
                                (d_o, b_nm_o, mw_o - m6_o, m_row_o, s_row_o, h_row_o, adj_p_o, F_o, Z_o, sdd_o, L_o, rad_o, lw_o)
                            )

        # 1c) Daily v17.4 TARGET_4D & Tier-1 features (+ daily v17.6/v17.7 mu0 baseline) from latest record of the station-day
        best_r = sorted(recs, key=lambda x: str(x.get("decision_at_utc") or ""))[-1]
        if d_o >= ref_ord - 140:
            b_best = str(best_r.get("band") or _ngr.lead_band(best_r.get("hours")) or "lt12").strip()
            det_b = {
                str(pk): float(pv)
                for pk, pv in (best_r.get("det") or {}).items()
                if isinstance(pv, (int, float)) and not isinstance(pv, bool) and math.isfinite(float(pv))
            }
            df_best = _ngr.det_features(
                det_b,
                fleet_bias_map,
                station_id=st_u,
                station_bias=sb_bias_map,
                hours_to_settlement=best_r.get("hours"),
                terrain_table=t_table,
                station_mae=st_mae_map,
                fleet_mae=fl_mae_map,
                det_band_offset=det_bo_map,
                sflux_stations=sflux_sts,
                inv_mae_power=inv_mae_pwr,
            )
            num_e_b, den_e_b = 0.0, 0.0
            for fam, mv_b in (best_r.get("moments") or {}).items():
                if fam in CANONICAL_6_FAMS and isinstance(mv_b, (list, tuple)) and mv_b and math.isfinite(float(mv_b[0])):
                    eb_fb = float((ens_bo_map.get(fam) or {}).get(b_best, 0.0))
                    sk_fb = float((ens_sk_map.get(fam) or {}).get(st_u, 1.0))
                    pi_fb = max(sk_fb, 1e-4) * math.exp(max(-8.0, min(8.0, beta_by_fam.get(fam, 0.0))))
                    num_e_b += pi_fb * (float(mv_b[0]) + eb_fb)
                    den_e_b += pi_fb
            if _ngr.WN3_PRODUCT in det_b:
                bf_wb = float(fleet_bias_map.get(_ngr.WN3_PRODUCT, 0.0))
                sb_wb = (sb_bias_map.get(_ngr.WN3_PRODUCT) or {}).get(st_u)
                mw_b = _ngr.wn3_calibrated_mean(
                    float(det_b[_ngr.WN3_PRODUCT]),
                    band=b_best,
                    bias_fleet=bf_wb,
                    det_band_offset_wn3=det_bo_map.get(_ngr.WN3_PRODUCT),
                    station_bias_entry=sb_wb if (isinstance(sb_wb, (list, tuple)) and len(sb_wb) >= 2) else None,
                ) + float((ens_bo_map.get(_ngr.WN3_FAMILY) or {}).get(b_best, 0.0))
                sk_wb = float((ens_sk_map.get(_ngr.WN3_FAMILY) or {}).get(st_u, 1.0))
                pi_wb = max(sk_wb, 1e-4) * math.exp(max(-8.0, min(8.0, beta_by_fam.get(_ngr.WN3_FAMILY, 0.0))))
                num_e_b += pi_wb * mw_b
                den_e_b += pi_wb
            if den_e_b > _NUMERIC_EPS:
                mu_e_b = num_e_b / den_e_b
                f_b = float(df_best[0]) if df_best is not None else mu_e_b
                fw_b = min(max(w0_fit, 0.05), 0.95)
                ortho_mu0_day.setdefault(st_u, {})[d_o] = (1.0 - fw_b) * mu_e_b + fw_b * f_b
        y_c = best_r.get("y_c")
        if y_c is None:
            y_c = sd_yc
        y_ok = y_c is not None and math.isfinite(float(y_c))
        y_f = float(y_c) if y_ok else 0.0
        vals_fc: list[float] = []
        for p, v in (best_r.get("det") or {}).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                vals_fc.append(float(v))
                if y_ok and p in COARSE_GLOBAL_DET:
                    if _ngr._product_retired_for_station(p, st_u) or _ngr.det_lsm_weight(p, st_u, t_table) <= 0.0:
                        continue
                    val_l1_p = float(v)
                    if t_table is not None:
                        sid_p = _ngr.SYSTEM_IDS.get(p)
                        if sid_p:
                            off_p = _terrain.offset_c(t_table, system_id=sid_p, station_id=st_u)
                            if off_p is not None:
                                val_l1_p += float(off_p)
                    st_errs.setdefault(st_u, {}).setdefault(p, {})[d_o] = y_f - val_l1_p
        for fam, mv in (best_r.get("moments") or {}).items():
            if isinstance(mv, (list, tuple)) and len(mv) >= 1 and isinstance(mv[0], (int, float)) and math.isfinite(float(mv[0])):
                vals_fc.append(float(mv[0]))
                if y_ok and fam in CANONICAL_6_FAMS:
                    st_errs.setdefault(st_u, {}).setdefault(fam, {})[d_o] = y_f - float(mv[0])
        if vals_fc:
            st_fc.setdefault(st_u, {})[d_o] = float(np.median(vals_fc))
            st_sig.setdefault(st_u, {})[d_o] = float(np.std(vals_fc)) if len(vals_fc) >= 3 else 0.8
            st_dec.setdefault(st_u, {})[d_o] = parse_iso_utc_ts(str(best_r.get("decision_at_utc") or f"{day_raw}T00:00:00Z"))

    # Deterministic cutoff anchored to `ref_day` (keep `built_at_utc` solely as audit metadata stamp)
    built_at_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ref_cutoff_utc = f"{ref_day}T03:36:00Z"
    if ssot_db_path is not None and Path(ssot_db_path).is_file():
        for st_u in all_sts:
            st_fc_map = st_fc.setdefault(st_u, {})
            for o_gap in range(ref_ord - 7, ref_ord):
                if o_gap in st_fc_map:
                    continue
                info_gap = read_committed_day_p0_summary_ro(
                    st_u,
                    date.fromordinal(o_gap).isoformat(),
                    ref_cutoff_utc,
                    ssot_db_path=ssot_db_path,
                )
                fc_gap = info_gap.get("fc_tmax_c")
                if fc_gap is not None and math.isfinite(float(fc_gap)):
                    st_fc_map[o_gap] = float(fc_gap)

    # 2) Live daily DTR_fc (< ref_day) from regional_point_runs.sqlite (strictly ?mode=ro and causal knowable_at_utc)
    dtr_by_sd: dict[tuple[str, int], float] = {}
    if Path(regional_db_path).is_file():
        con_r = sqlite3.connect(f"file:{Path(regional_db_path)}?mode=ro", uri=True, timeout=10.0)
        con_r.execute("PRAGMA query_only=ON")
        d_lo = date.fromordinal(ref_ord - 140).isoformat()
        d_hi = date.fromordinal(ref_ord - 1).isoformat()
        tmp_dtr: dict[tuple[str, int], list[float]] = {}
        try:
            try:
                cur_dtr = con_r.execute(
                    """
                    SELECT station_id, target_local_date, COALESCE(run_init_utc, ''), COALESCE(knowable_at_utc, ''), hourly_c_json
                    FROM calibration_regional_point_run
                    WHERE target_local_date >= ? AND target_local_date <= ?
                      AND remaining_peak_complete = 1
                      AND COALESCE(active_for_serving, 1) = 1
                      AND COALESCE(cell_evidence_held, 0) = 0
                      AND hourly_c_json IS NOT NULL AND hourly_c_json != ''
                    """,
                    (d_lo, d_hi),
                )
            except sqlite3.OperationalError:
                cur_dtr = con_r.execute(
                    """
                    SELECT station_id, target_local_date, COALESCE(run_init_utc, ''), COALESCE(knowable_at_utc, ''), hourly_c_json
                    FROM calibration_regional_point_run
                    WHERE target_local_date >= ? AND target_local_date <= ?
                      AND remaining_peak_complete = 1
                      AND hourly_c_json IS NOT NULL AND hourly_c_json != ''
                    """,
                    (d_lo, d_hi),
                )
            for st_raw, d_s, r_init, k_at, hj in cur_dtr:
                st_u_r = str(st_raw).upper()
                if st_u_r not in st_set:
                    continue
                d_o = date.fromisoformat(str(d_s)).toordinal()
                eff_u = max(str(r_init), str(k_at)) if k_at else str(r_init)
                dec_cut_ts = (st_dec.get(st_u_r) or {}).get(d_o)
                if eff_u:
                    if dec_cut_ts is not None:
                        try:
                            if parse_iso_utc_ts(eff_u) > float(dec_cut_ts):
                                continue
                        except Exception:  # noqa: BLE001
                            pass
                    elif eff_u > ref_cutoff_utc:
                        continue
                dtr_v = parse_hourly_dtr_c(hj)
                if dtr_v is not None:
                    tmp_dtr.setdefault((st_u_r, d_o), []).append(dtr_v)
        finally:
            con_r.close()
        for k_sd, vs in tmp_dtr.items():
            dtr_by_sd[k_sd] = float(np.median(vs))

    # 3) Live archive.db METARs (< ref_day) for recent Tier-1 ECMWF 6D & dual-anchor scales (strictly ?mode=ro)
    con_a = sqlite3.connect(f"file:{Path(archive_db_path)}?mode=ro", uri=True, timeout=10.0)
    con_a.execute("PRAGMA query_only=ON")
    live_lo = date.fromordinal(ref_ord - 145).isoformat() + "T00:00:00.000Z"
    live_hi = str(ref_day) + "T23:59:59.999Z"
    sb_bias_map = fit_v16_payload.get("station_bias") or {}
    fleet_bias_map = fit_v16_payload.get("bias") or {}

    stations_out: dict[str, Any] = {}
    try:
        for st_u in all_sts:
            sb_st = sb["stations"].get(st_u) or {}
            tz_s = tz_by_station.get(st_u) or sb_st.get("tz") or "UTC"
            tz_obj = ZoneInfo(tz_s)

            rows = con_a.execute(
                """
                SELECT valid_at, raw_text FROM reported_trajectory_observations
                WHERE station_id = ? AND valid_at >= ? AND valid_at <= ?
                  AND source_lane = 'awc' AND raw_text IS NOT NULL AND raw_text != ''
                ORDER BY valid_at ASC
                """,
                (st_u, live_lo, live_hi),
            ).fetchall()
            ts_l: list[float] = []
            air_l: list[tuple[float | None, float | None, float | None, float | None]] = []
            for vat, rtxt in rows:
                t4 = parse_metar_airmass_4(str(rtxt))
                if any(x is not None for x in t4):
                    ts_l.append(parse_iso_utc_ts(str(vat)))
                    air_l.append(t4)

            def _air_before(cut_ts: float) -> tuple[float | None, float | None, float | None, float | None]:
                idx = bisect.bisect_right(ts_l, cut_ts - 60.0) - 1
                td_v = slp_v = uw_v = vw_v = None
                while idx >= 0 and (cut_ts - ts_l[idx]) <= 18.0 * 3600.0:
                    a0, a1, a2, a3 = air_l[idx]
                    if td_v is None and a0 is not None: td_v = a0
                    if slp_v is None and a1 is not None: slp_v = a1
                    if uw_v is None and a2 is not None: uw_v = a2
                    if vw_v is None and a3 is not None: vw_v = a3
                    if None not in (td_v, slp_v, uw_v, vw_v):
                        break
                    idx -= 1
                return td_v, slp_v, uw_v, vw_v

            fc_days = st_fc.get(st_u) or {}
            sig_days = st_sig.get(st_u) or {}
            dec_days = st_dec.get(st_u) or {}
            live_t4_by_o: dict[int, tuple[float, list[float]]] = {}
            live_t1_by_o: dict[int, tuple[float, list[float]]] = {}
            t4_win45: list[list[float]] = []
            t1_win45: list[list[float]] = []
            dtr_vals_all: list[float] = []

            for d_o in sorted(fc_days):
                if d_o >= ref_ord:
                    continue
                d_iso = date.fromordinal(d_o)
                eod_ts = datetime(d_iso.year, d_iso.month, d_iso.day, 23, 59, 59, tzinfo=tz_obj).astimezone(timezone.utc).timestamp()
                fc_v = float(fc_days[d_o])
                fc_p = fc_days.get(d_o - 1)
                dt_adv = (fc_v - float(fc_p)) if fc_p is not None else 0.0
                dtr_v = dtr_by_sd.get((st_u, d_o))
                if dtr_v is not None and math.isfinite(dtr_v):
                    dtr_vals_all.append(dtr_v)
                sig_v = float(sig_days.get(d_o, 0.8))
                vec4 = [round(fc_v, 4), round(float(dtr_v), 4) if dtr_v is not None else float("nan"), round(dt_adv, 4), round(sig_v, 4)]
                live_t4_by_o[d_o] = (eod_ts, vec4)
                if d_o >= ref_ord - 45:
                    t4_win45.append(vec4)

                cut_ts = min(dec_days.get(d_o, eod_ts), datetime(d_iso.year, d_iso.month, d_iso.day, 6, 0, tzinfo=tz_obj).astimezone(timezone.utc).timestamp())
                td_v, slp_v, uw_v, vw_v = _air_before(cut_ts)
                if None not in (td_v, slp_v, uw_v, vw_v):
                    vec6 = [round(fc_v, 4), round(dt_adv, 4), round(fc_v - float(td_v), 4), round(float(slp_v), 4), round(float(uw_v), 4), round(float(vw_v), 4)]
                    live_t1_by_o[d_o] = (eod_ts, vec6)
                    if d_o >= ref_ord - 45:
                        t1_win45.append(vec6)

            med_dtr = float(np.median(dtr_vals_all)) if dtr_vals_all else 6.0
            sc_t4 = compute_dual_anchor_scale(np.asarray(t4_win45, dtype=np.float64), TARGET4_PHYS_FLOORS) if t4_win45 else np.asarray(TARGET4_PHYS_FLOORS)
            sc_t1 = compute_dual_anchor_scale(np.asarray(t1_win45, dtype=np.float64), TIER1_6D_PHYS_FLOORS) if t1_win45 else np.asarray(TIER1_6D_PHYS_FLOORS)

            # Tier-1 2yr ECMWF 6D anchor = frozen static base (<=2026-10-01, causally x6-aligned) + live incremental (>2026-10-01)
            a_ords, a_eods, a_errs, a_x6 = align_static_tier1_x6_causal(
                list(sb_st.get("ecmwf_2yr_ords") or []),
                list(sb_st.get("ecmwf_2yr_eods") or []),
                list(sb_st.get("ecmwf_2yr_errs") or []),
                list(sb_st.get("ecmwf_2yr_x6") or []),
            )
            a_iraw = [True] * len(a_ords)
            seen_a = set(a_ords)
            for d_o, err_v in sorted(((st_errs.get(st_u) or {}).get(TIER1_ANCHOR_FAM) or {}).items()):
                if d_o not in seen_a and d_o in live_t1_by_o:
                    et, v6 = live_t1_by_o[d_o]
                    a_ords.append(int(d_o))
                    a_eods.append(float(et))
                    a_errs.append(round(float(err_v), 4))
                    a_x6.append(v6)
                    a_iraw.append(False)
            ord_idx = sorted(range(len(a_ords)), key=lambda i: a_ords[i])
            tier1_block = (
                {
                    "ords": [int(a_ords[i]) for i in ord_idx],
                    "eods": [float(a_eods[i]) for i in ord_idx],
                    "errs": [float(a_errs[i]) for i in ord_idx],
                    "x6": [a_x6[i] for i in ord_idx],
                    "is_raw": [bool(a_iraw[i]) for i in ord_idx],
                }
                if ord_idx else None
            )

            # Short-history TARGET_4D per-model pools (recent 125d)
            model_pools_t4: dict[str, Any] = {}
            for mk, emap in (st_errs.get(st_u) or {}).items():
                if mk not in COARSE_GLOBAL_DET and mk not in CANONICAL_6_FAMS:
                    continue
                mo, meo, mer, mx4 = [], [], [], []
                for d_o in sorted(emap):
                    if d_o >= ref_ord - 125 and d_o in live_t4_by_o:
                        et, v4 = live_t4_by_o[d_o]
                        v4_clean = [v4[0], (med_dtr if not math.isfinite(v4[1]) else v4[1]), v4[2], v4[3]]
                        mo.append(int(d_o))
                        meo.append(float(et))
                        mer.append(round(float(emap[d_o]), 4))
                        mx4.append(v4_clean)
                if mo:
                    model_pools_t4[mk] = {"ords": mo, "eods": meo, "errs": mer, "x4": mx4}

            b_cal_settled: dict[str, float] = {}
            bg_hl = float(DEFAULT_V17_4_HYPERPARAMS["bg_half_life_days"])
            for mk in COARSE_GLOBAL_DET + CANONICAL_6_FAMS:
                sb_m = (sb_bias_map.get(mk) or {}).get(st_u)
                bf = float(fleet_bias_map.get(mk, 0.0))
                if isinstance(sb_m, (list, tuple)) and len(sb_m) >= 2:
                    b_cal_settled[mk] = round(bf + float(sb_m[1]) * (float(sb_m[0]) - bf), 4)
                elif mk in model_pools_t4 and len(model_pools_t4[mk]["ords"]) >= 3:
                    mp_o = np.asarray(model_pools_t4[mk]["ords"], dtype=np.float64)
                    mp_e = np.asarray(model_pools_t4[mk]["errs"], dtype=np.float64)
                    w_bg = 0.5 ** (np.maximum(0.0, float(ref_ord) - mp_o) / bg_hl)
                    b_cal_settled[mk] = round(huber_m_estimate(mp_e, w_bg, 1.5, 1.0), 4)
                elif mk in fleet_bias_map:
                    b_cal_settled[mk] = round(bf, 4)

            recent_fc_map = {str(o): round(float(v), 3) for o, v in sorted(fc_days.items()) if o >= ref_ord - 7}

            # B3a truth-anchored far/near calibrated residual pools (strictly settled EOD timestamps)
            def _pack_band_pools(src_by_band: Mapping[str, Mapping[str, Mapping[int, float]]]) -> dict[str, Any]:
                out_b: dict[str, Any] = {}
                for b_nm in B3A_BAND_RESID_ACTIVE_BANDS:
                    m_map = src_by_band.get(b_nm) or {}
                    packed_m: dict[str, Any] = {}
                    for mk, dmap in m_map.items():
                        ords_m = sorted(dmap)
                        if not ords_m:
                            continue
                        eods_m = [
                            datetime(
                                date.fromordinal(o).year,
                                date.fromordinal(o).month,
                                date.fromordinal(o).day,
                                23, 59, 59,
                                tzinfo=tz_obj,
                            ).astimezone(timezone.utc).timestamp()
                            for o in ords_m
                        ]
                        packed_m[mk] = {
                            "ords": [int(o) for o in ords_m],
                            "eods": [float(e) for e in eods_m],
                            "resids": [float(dmap[o]) for o in ords_m],
                        }
                    if packed_m:
                        out_b[b_nm] = packed_m
                return out_b

            band_resid_fn = {
                "det": _pack_band_pools(b3a_det_res.get(st_u) or {}),
                "ens": _pack_band_pools(b3a_ens_res.get(st_u) or {}),
            }

            mu0_st_map = ortho_mu0_day.get(st_u) or {}
            sqw_st_map = ortho_sq_w.get(st_u) or {}
            sq6_st_map = ortho_sq_6.get(st_u) or {}
            dhr_st_map = ortho_d_hr.get(st_u) or {}
            o_days_75 = sorted(
                o for o in (set(mu0_st_map) | set(dhr_st_map))
                if (ref_ord - 75) <= o < ref_ord
            )

            # Vectorized per-station M4 false-consensus ranom_by_band history using shared p0_ngr.raw_sd_batch
            dhr_day_mean = {o_k: float(np.mean(vs_k)) for o_k, vs_k in dhr_st_map.items() if vs_k}
            dt_day_all = {
                o_k: float(mu0_st_map[o_k] - mu0_st_map[o_k - 1])
                for o_k in sorted(mu0_st_map)
                if (o_k - 1) in mu0_st_map
            }
            bg_win_hp = int(DEFAULT_V17_7_ORTHO_HYPERPARAMS["bg_window_days"])
            min_bg_hp = int(DEFAULT_V17_7_ORTHO_HYPERPARAMS["min_bg_days"])
            k_m3_hp = float(DEFAULT_V17_7_ORTHO_HYPERPARAMS["k_eta_m3"])
            eta_fl_hp = float(DEFAULT_V17_7_ORTHO_HYPERPARAMS["adv_eta_floor_c"])
            def_aa_hp = float(DEFAULT_V17_7_ORTHO_HYPERPARAMS["default_abs_adv_mean_c"])
            eta_clip_hp = float(DEFAULT_V17_7_ORTHO_HYPERPARAMS["eta_clip"])

            ranom_st_band: dict[str, dict[int, list[float]]] = {"far": {}, "near": {}, "lt12": {}}
            fc_rows_st = ortho_fc_rows.get(st_u) or []
            ded_cfg_st = ded_map.get(st_u)
            is_ded_sided_st = bool(isinstance(ded_cfg_st, Mapping) and "bw" in ded_cfg_st)
            if fc_rows_st and not is_ded_sided_st:
                n_fc = len(fc_rows_st)
                m_mat = np.asarray([r_i[3] for r_i in fc_rows_st], dtype=np.float64)
                s_mat = np.asarray([r_i[4] for r_i in fc_rows_st], dtype=np.float64)
                h_mat = np.asarray([r_i[5] for r_i in fc_rows_st], dtype=bool)
                wp_mat = np.asarray([r_i[6] for r_i in fc_rows_st], dtype=np.float64)
                F_vec = np.asarray([r_i[7] for r_i in fc_rows_st], dtype=np.float64)
                Z_vec = np.asarray([r_i[8] for r_i in fc_rows_st], dtype=np.float64)
                sdd_vec = np.asarray([r_i[9] for r_i in fc_rows_st], dtype=np.float64)
                L_vec = np.asarray([r_i[10] for r_i in fc_rows_st], dtype=np.float64)
                rad_vec = np.asarray([r_i[11] for r_i in fc_rows_st], dtype=np.float64)
                lw_vec = np.asarray([r_i[12] for r_i in fc_rows_st], dtype=np.float64)
                isf_vec = np.full(n_fc, 1.0 if st_u in _ngr.F_UNIT_STATIONS else 0.0, dtype=np.float64)
                rp_vec = np.full(n_fc, float(rp_fit_map.get(st_u, 0.0)), dtype=np.float64)
                sdm_vec = np.full(n_fc, float(st_sd_mult_map.get(st_u, 1.0)), dtype=np.float64)
                t_fc = _ngr.centre_terms(
                    th_fit,
                    m=m_mat,
                    has=h_mat,
                    F=F_vec,
                    L=L_vec,
                    rad=rad_vec,
                    w_prior=wp_mat,
                    rad_prior=rp_vec,
                    s=s_mat,
                    Z=Z_vec,
                    sd_det=sdd_vec,
                    is_f=isf_vec,
                )
                sd0_vec, _ = _ngr.raw_sd_batch(
                    th_fit,
                    m=m_mat,
                    s=s_mat,
                    F=F_vec,
                    Z=Z_vec,
                    L=L_vec,
                    rad=rad_vec,
                    pi=t_fc["pi"],
                    tot=t_fc["tot"],
                    mu_e=t_fc["mu_e"],
                    fw=t_fc["f_weight"],
                    is_f=isf_vec,
                    station_sd_mult=sdm_vec,
                    log_wind=lw_vec,
                )
                hr_bg_by_o: dict[int, float] = {}
                eta_m3_by_o: dict[int, float] = {}
                for o_day in o_days_75:
                    past_hr_vals = [v_h for o_h, v_h in dhr_day_mean.items() if (o_day - bg_win_hp) <= o_h < o_day]
                    hr_bg_by_o[o_day] = float(np.mean(past_hr_vals)) if len(past_hr_vals) >= min_bg_hp else 0.0
                    if o_day in dt_day_all:
                        past_dt_vals = [abs(v_d) for o_d, v_d in dt_day_all.items() if (o_day - bg_win_hp) <= o_d < o_day]
                        aa_m = float(np.mean(past_dt_vals)) if len(past_dt_vals) >= min_bg_hp else def_aa_hp
                        aa_s = math.sqrt((float(np.std(past_dt_vals)) ** 2 if len(past_dt_vals) >= min_bg_hp else 0.0) + eta_fl_hp * eta_fl_hp)
                        eta_m3_by_o[o_day] = float(np.clip(k_m3_hp * math.tanh((abs(dt_day_all[o_day]) - aa_m) / aa_s), -eta_clip_hp, eta_clip_hp))
                    else:
                        eta_m3_by_o[o_day] = 0.0

                o_set_75 = set(o_days_75)
                for idx_fc, r_i in enumerate(fc_rows_st):
                    o_fc, b_fc, dhr_fc = int(r_i[0]), str(r_i[1]), float(r_i[2])
                    if o_fc not in o_set_75 or b_fc not in ranom_st_band:
                        continue
                    sd176_fc = max(float(sd0_vec[idx_fc]) * math.exp(eta_m3_by_o.get(o_fc, 0.0)), 0.25)
                    ra_fc = abs(dhr_fc - hr_bg_by_o.get(o_fc, 0.0)) / sd176_fc
                    ranom_st_band[b_fc].setdefault(o_fc, []).append(ra_fc)

            ortho_state = {
                "ords": [int(o) for o in o_days_75],
                "eods": [
                    float(
                        datetime(
                            date.fromordinal(o).year,
                            date.fromordinal(o).month,
                            date.fromordinal(o).day,
                            23, 59, 59,
                            tzinfo=tz_obj,
                        ).astimezone(timezone.utc).timestamp()
                    )
                    for o in o_days_75
                ],
                "sq_wn3": [
                    round(float(np.mean(sqw_st_map[o])), 4) if sqw_st_map.get(o) else None
                    for o in o_days_75
                ],
                "sq_6ens": [
                    round(float(np.mean(sq6_st_map[o])), 4) if sq6_st_map.get(o) else None
                    for o in o_days_75
                ],
                "d_hr": [
                    round(float(np.mean(dhr_st_map[o])), 4) if dhr_st_map.get(o) else None
                    for o in o_days_75
                ],
                "dt_adv": [
                    round(float(mu0_st_map[o] - mu0_st_map[o - 1]), 4)
                    if (o in mu0_st_map and (o - 1) in mu0_st_map) else None
                    for o in o_days_75
                ],
                "ranom_by_band": {
                    b_k: [
                        round(float(np.mean(ranom_st_band[b_k][o])), 4) if ranom_st_band[b_k].get(o) else None
                        for o in o_days_75
                    ]
                    for b_k in ("far", "near", "lt12")
                },
            }

            ded_cfg_st = ded_map.get(st_u)
            is_ded_sided_st = bool(isinstance(ded_cfg_st, Mapping) and "bw" in ded_cfg_st)
            stations_out[st_u] = {
                "tz": tz_s,
                "is_dedicated_basin": is_ded_sided_st,
                "median_dtr_fc_c": round(med_dtr, 3),
                "scale_target4": [round(float(x), 4) for x in sc_t4],
                "scale_tier1_6d": [round(float(x), 4) for x in sc_t1],
                "recent_fc_tmax_by_ord": recent_fc_map,
                "tier1_ecmwf_2yr_6d": tier1_block,
                "model_pools_t4": model_pools_t4,
                "b_cal_settled": b_cal_settled,
                "band_resid_fn": band_resid_fn,
                "ortho_state": ortho_state,
            }
    finally:
        con_a.close()

    ledger: dict[str, Any] = {
        "schema": LEDGER_SCHEMA_V1,
        "variant": VARIANT_V17_8,
        "built_at_utc": built_at_utc,
        "ref_day": str(ref_day),
        "static_base_sha256": str(sb["content_sha256"]),
        "hyperparams": dict(DEFAULT_V17_4_HYPERPARAMS),
        "b3a_hyperparams": dict(DEFAULT_V17_5_B3A_HYPERPARAMS),
        "ortho_hyperparams": dict(DEFAULT_V17_7_ORTHO_HYPERPARAMS),
        "station_count": len(stations_out),
        "stations": stations_out,
    }
    ledger["content_sha256"] = sha256_canonical_json(ledger)
    return ledger


def explain_station_analog_whitebox(
    *,
    ledger: Mapping[str, Any] | None,
    station_id: str,
    target_day: str,
    decision_at_utc: str,
    target4_vec: Sequence[float] | None,
    airmass_obs: Mapping[str, Any] | None,
    band: str | None,
    ens_fams: Sequence[str],
    det_prods: Sequence[str],
    focus_models: Sequence[str] | None = None,
    known_anc_did_c: float | None = None,
    prev_fc_tmax_c: float | None = None,
    dec_loc_fc_tmax_c: float | None = None,
    prev_fc_source: str | None = None,
    top_k: int = 5,
) -> dict[str, Any] | None:
    """Pure in-memory read-only whitebox breakdown for dashboard display (zero DB writes / zero hotpath impact).

    Reconstructs per-model v17.4 coarse shifts, v17.5 B3a truth-anchored lead-band shifts,
    Tier-1 2yr ECMWF DiD anchor decomposition, and side-by-side ``recent_calendar_5d`` vs
    ``top_analog_5d`` historical matches with episode-deduplicated ``N_eff`` and EB-SNR shrinkage funnels.
    """
    if not isinstance(ledger, Mapping) or ledger.get("schema") != LEDGER_SCHEMA_V1:
        return None
    if not target4_vec or len(target4_vec) < 4:
        return None
    try:
        x_t4 = np.asarray([float(v) for v in target4_vec[:4]], dtype=np.float64)
        if not np.all(np.isfinite(x_t4)):
            return None
        d_o = date.fromisoformat(str(target_day)).toordinal()
        dec_ts = parse_iso_utc_ts(str(decision_at_utc))
    except Exception:  # noqa: BLE001
        return None

    st_u = str(station_id).upper()
    st_blk = (ledger.get("stations") or {}).get(st_u)
    if not isinstance(st_blk, Mapping):
        return None

    hp = {**DEFAULT_V17_4_HYPERPARAMS, **(ledger.get("hyperparams") or {})}
    l_rms = float(hp["l_rms"])
    inv_2l2 = 1.0 / (2.0 * l_rms * l_rms)
    tau_syn = float(hp["tau_syn_days"])
    tau_short = float(hp["tau_short_days"])
    n0_ep = float(hp["n0_ep"])
    c_snr = float(hp["c_snr"])
    lam_short = float(hp["lam_ridge_short"])
    gamma_xfer = float(hp["gamma_xfer"])
    delta_h = float(hp["huber_delta_c"])
    min_short = int(hp["min_short_hist"])

    sc_t4 = np.asarray(st_blk.get("scale_target4") or TARGET4_PHYS_FLOORS, dtype=np.float64)
    sc_t1 = np.asarray(st_blk.get("scale_tier1_6d") or TIER1_6D_PHYS_FLOORS, dtype=np.float64)
    bcal_led = st_blk.get("b_cal_settled") or {}

    def _bcal(mk: str) -> float:
        v = bcal_led.get(mk)
        return float(v) if (v is not None and math.isfinite(float(v))) else 0.0

    eff_prev_fc = prev_fc_tmax_c
    if eff_prev_fc is None and abs(float(x_t4[2])) > 1e-9:
        eff_prev_fc = float(x_t4[0] - x_t4[2])
    has_known_anc = known_anc_did_c is not None and math.isfinite(float(known_anc_did_c))
    if airmass_obs is not None:
        coarse_res = compute_station_coarse_shifts_v17_4(
            ledger=ledger,
            station_id=st_u,
            target_day=str(target_day),
            decision_at_utc=str(decision_at_utc),
            fc_tmax_c=float(x_t4[0]),
            dtr_fc_c=float(x_t4[1]),
            sigma_ens_fc_c=float(x_t4[3]),
            airmass_obs=airmass_obs,
            ens_fams=ens_fams,
            det_prods=det_prods,
            prev_fc_tmax_c=eff_prev_fc,
            dec_loc_fc_tmax_c=dec_loc_fc_tmax_c,
            prev_fc_source=prev_fc_source,
        )
        db_anc_did = float(known_anc_did_c) if has_known_anc else float(coarse_res.get("anc_did_c", 0.0))
        tier1_det_out = coarse_res.get("tier1_detail")
    else:
        db_anc_did = float(known_anc_did_c) if has_known_anc else 0.0
        tier1_det_out = None
    b_cal_anc = _bcal(TIER1_ANCHOR_FAM)

    pools = st_blk.get("model_pools_t4") or {}
    bg_hl = float(hp["bg_half_life_days"])
    eff_is_ded_wb = bool(st_blk.get("is_dedicated_basin", False))
    anc_res_wb = (
        _extract_causal_anchor_residuals_by_ord(pools, d_o=d_o, dec_ts=dec_ts, b_cal_anc=b_cal_anc)
        if (gamma_xfer > 0.0 and db_anc_did != 0.0 and not eff_is_ded_wb)
        else {}
    )
    targets = list(dict.fromkeys([m for m in ens_fams if m in CANONICAL_6_FAMS] + [p for p in det_prods if p in COARSE_GLOBAL_DET]))

    coarse_models: dict[str, dict[str, Any]] = {}
    duel_candidates: list[str] = list(dict.fromkeys(focus_models or ()))
    for d_default in ("GFS_SFLUX", "GFS", "IFS_HRES", "ECMWF", "AIFS", "ICON_GLOBAL"):
        if d_default in targets and d_default not in duel_candidates:
            duel_candidates.append(d_default)
    duel_set = set(duel_candidates[:4])
    model_duels: dict[str, dict[str, Any]] = {}

    for mk in targets:
        b_cal_m = _bcal(mk)
        mp = pools.get(mk)
        m_ords_wb = np.asarray(mp.get("ords") or (), dtype=np.int64) if isinstance(mp, Mapping) else np.empty(0, dtype=np.int64)
        m_eods_wb = np.asarray(mp.get("eods") or (), dtype=np.float64) if isinstance(mp, Mapping) else np.empty(0, dtype=np.float64)
        m_errs_wb = np.asarray(mp.get("errs") or (), dtype=np.float64) if isinstance(mp, Mapping) else np.empty(0, dtype=np.float64)
        k_hi_wb = int(np.searchsorted(m_ords_wb, d_o, side="left")) if len(m_ords_wb) else 0
        while k_hi_wb > 0 and float(m_eods_wb[k_hi_wb - 1]) > dec_ts:
            k_hi_wb -= 1
        if mk == TIER1_ANCHOR_FAM:
            dxfer = db_anc_did
        elif gamma_xfer > 0.0 and db_anc_did != 0.0:
            dxfer = _compute_eb_synoptic_xfer_beta(
                m_ords=m_ords_wb,
                m_errs=m_errs_wb,
                k_hi=k_hi_wb,
                b_cal_m=b_cal_m,
                anc_res_by_o=anc_res_wb,
                d_o=d_o,
                bg_hl=bg_hl,
                n0_ep=n0_ep,
                gamma_xfer=gamma_xfer,
                is_dedicated_basin=eff_is_ded_wb,
            ) * db_anc_did
        else:
            dxfer = 0.0
        b_prior = b_cal_m + dxfer

        mp = pools.get(mk)
        d_self = 0.0
        est_m = 0.0
        neff_m = 0.0
        n_days_m = 0
        shrink_mult = 0.0
        recent_5: list[dict[str, Any]] = []
        analog_5: list[dict[str, Any]] = []

        if isinstance(mp, Mapping):
            m_ords = np.asarray(mp.get("ords") or (), dtype=np.int64)
            m_eods = np.asarray(mp.get("eods") or (), dtype=np.float64)
            m_errs = np.asarray(mp.get("errs") or (), dtype=np.float64)
            m_x4 = np.asarray(mp.get("x4") or (), dtype=np.float64)
            if len(m_ords) >= min_short and m_x4.ndim == 2 and m_x4.shape[1] == 4:
                k_hi = int(np.searchsorted(m_ords, d_o, side="left"))
                while k_hi > 0 and float(m_eods[k_hi - 1]) > dec_ts:
                    k_hi -= 1
                k_lo = int(np.searchsorted(m_ords, d_o - 120, side="left"))
                if k_hi - k_lo >= min_short:
                    om = m_ords[k_lo:k_hi]
                    em = m_errs[k_lo:k_hi]
                    xm = m_x4[k_lo:k_hi]
                    n_days_m = int(len(om))
                    diff = (xm - x_t4[None, :]) / sc_t4[None, :]
                    vm = np.isfinite(diff)
                    cnt_v = np.maximum(vm.sum(axis=1), 1.0)
                    d2_rms = np.sum(np.where(vm, diff, 0.0) ** 2, axis=1) / cnt_v
                    wm = np.exp(-d2_rms * inv_2l2 - np.maximum(0.0, float(d_o) - om.astype(np.float64)) / tau_short)
                    neff_m = neff_episode_exact(om, wm, tau_syn)
                    if neff_m > 1e-6:
                        r_m = em - b_prior
                        est_m = huber_m_estimate(r_m, wm, lam_short, delta_h)
                        d_self = eb_snr_shrink(est_m, r_m, wm, neff_m, n0_ep, c_snr)
                        shrink_mult = (d_self / est_m) if abs(est_m) > 1e-6 else 0.0

                    if mk in duel_set:
                        k_lim = max(1, min(int(top_k), n_days_m))
                        for idx in range(n_days_m - k_lim, n_days_m):
                            recent_5.append({
                                "date": date.fromordinal(int(om[idx])).isoformat(),
                                "x4": [round(float(v), 2) if math.isfinite(float(v)) else None for v in xm[idx]],
                                "err_c": round(float(em[idx]), 2),
                                "resid_vs_bcal_c": round(float(em[idx] - b_cal_m), 2),
                                "w_analog": round(float(wm[idx]), 3),
                            })
                        for idx in np.argsort(-wm)[:k_lim]:
                            i_int = int(idx)
                            analog_5.append({
                                "date": date.fromordinal(int(om[i_int])).isoformat(),
                                "x4": [round(float(v), 2) if math.isfinite(float(v)) else None for v in xm[i_int]],
                                "err_c": round(float(em[i_int]), 2),
                                "resid_vs_bcal_c": round(float(em[i_int] - b_cal_m), 2),
                                "w_analog": round(float(wm[i_int]), 3),
                            })

        db = dxfer + d_self
        m_summary = {
            "b_cal_c": round(float(b_cal_m), 4),
            "dxfer_c": round(float(dxfer), 4),
            "raw_est_c": round(float(est_m), 4),
            "neff": round(float(neff_m), 2),
            "n_days": int(n_days_m),
            "shrink_mult": round(float(shrink_mult), 3),
            "d_self_c": round(float(d_self), 4),
            "shift_c": round(float(db), 5) if abs(db) > 1e-6 else 0.0,
        }
        coarse_models[mk] = m_summary
        if mk in duel_set and (recent_5 or analog_5):
            model_duels[mk] = {
                "funnel": m_summary,
                "recent_calendar_5d": list(reversed(recent_5)),
                "top_analog_5d": analog_5,
            }

    b3a_res = compute_station_band_resid_shifts_b3a(
        ledger=ledger,
        station_id=st_u,
        target_day=str(target_day),
        decision_at_utc=str(decision_at_utc),
        band=band,
        ens_fams=ens_fams,
        det_prods=det_prods,
    )

    return {
        "station_id": st_u,
        "target_day": str(target_day),
        "ledger_ref_day": str(ledger.get("ref_day") or ""),
        "target4_vec": [round(float(v), 3) for v in x_t4],
        "scale_target4": [round(float(v), 3) for v in sc_t4],
        "phys_floors_target4": list(TARGET4_PHYS_FLOORS),
        "scale_tier1_6d": [round(float(v), 3) for v in sc_t1],
        "phys_floors_tier1_6d": list(TIER1_6D_PHYS_FLOORS),
        "anc_did_c": round(float(db_anc_did), 4),
        "tier1_detail": tier1_det_out,
        "coarse_shifts_c": {k: float(v["shift_c"]) for k, v in coarse_models.items() if abs(float(v["shift_c"])) > 1e-6},
        "coarse_models": coarse_models,
        "b3a": b3a_res,
        "duel_order": [m for m in duel_candidates[:4] if m in model_duels],
        "model_duels": model_duels,
    }
