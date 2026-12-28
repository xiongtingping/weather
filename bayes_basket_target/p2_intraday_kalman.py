"""Production Arm-P2 (`p2_intraday_kalman`): Irregular-dt 2D Continuous-Time OU Kalman + NIS.

Pure first-principles zero-magic temporal state-space filter (`<= 6 DOF` total):
  - Along each (station, day) ordered strictly causally by report timestamp (`<= obs_ts`),
    runs an exact 2D continuous-time mean-reverting Ornstein-Uhlenbeck Kalman filter tracking:
        d delta(t) = (-lam * delta(t) + beta(t)) dt
        d beta(t)  = -kap * beta(t) dt + s_bet * dW(t)
        y_k        = T_obs(t_k) - c_now(t_k) = delta(t_k) + eps_k,   Var(eps_k) = r_obs^2
  - Exact analytical matrix exponential F(dt) = exp(A * dt) and exact continuous-time process noise
    Q(dt) = int_0^dt F(s) Q_c F(s)^T ds for arbitrary irregular intervals dt_k (hourly + :30 + SPECI).
  - Exact analytical Lyapunov stationary prior covariance P_inf at k = 0; Joseph-form PSD update.
  - Exact causal Conjugate Inverse-Gamma Normalized Innovation Squared (NIS) posterior variance ratio:
        NIS_k = e_k^2 / S_k,   N_k = N_{k-1} + 1,   V_k = V_{k-1} + NIS_k
        v_hat_k = (nu_0 + V_k) / (nu_0 + N_k),   nu_0 = 2.0
  - Stateless, deterministic, `obs_ts`-deduplicated single-trajectory replay guarantees:
      1. Exact `0.0` drift across repeated 35s live polls at the same `obs_ts`.
      2. Exact `< 1e-12` (`0.0`) cold-start self-healing at any hour `H` from intraday report history.
  - Zero unregistered magic literals and zero hand-tuned clips (enforced by AST whitelist test).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
import math
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import numpy as np

from .awc_meteorology import extract_canonical_report_temperature

EPS: float = 1e-12
DT_MIN: float = 1e-6
DEGEN_TOL: float = 1e-4
SIG_FLOOR: float = 1e-4
PRIOR_NIS_DF: float = 2.0
HOURS_PER_DAY: float = 24.0
SECONDS_PER_HOUR: float = 3600.0


def exact_ou2d_transition(
    dt: np.ndarray,
    lam: float,
    kap: float,
    s_bet: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Exact closed-form F(dt) = exp(A*dt) and Q(dt) = int_0^dt F(s) diag(0, s_bet^2) F(s)^T ds.

    Returns (eL, phi_k, eK, q00, q01, q11) matching F = [[eL, phi_k], [0, eK]], Q = [[q00, q01], [q01, q11]].
    """
    dta = np.maximum(np.asarray(dt, dtype=np.float64), 0.0)
    q_b = float(s_bet) * float(s_bet)
    eL = np.exp(-float(lam) * dta)
    eK = np.exp(-float(kap) * dta)
    e2L = eL * eL
    e2K = eK * eK
    eLK = eL * eK
    dk = float(lam) - float(kap)
    if abs(dk) > DEGEN_TOL:
        phi_k = (eK - eL) / dk
        t_k = (1.0 - e2K) / (2.0 * float(kap))
        t_lk = (1.0 - eLK) / (float(lam) + float(kap))
        t_l = (1.0 - e2L) / (2.0 * float(lam))
        i_phi2 = (t_k - 2.0 * t_lk + t_l) / (dk * dk)
        i_phie = (t_k - t_lk) / dk
    else:
        phi_k = dta * eK
        tk = 2.0 * float(kap)
        tkd = tk * dta
        i_phie = (1.0 - e2K * (1.0 + tkd)) / (tk * tk)
        i_phi2 = (2.0 - e2K * (2.0 + 2.0 * tkd + tkd * tkd)) / (tk * tk * tk)
    q00 = np.maximum(q_b * i_phi2, 0.0)
    q01 = q_b * i_phie
    q11 = np.maximum(q_b * (1.0 - e2K) / (2.0 * float(kap)), 0.0)
    return eL, phi_k, eK, q00, q01, q11


def exact_ou2d_transition_scalar(
    dt: float,
    lam: float,
    kap: float,
    s_bet: float,
) -> tuple[float, float, float, float, float, float]:
    """Scalar counterpart of `exact_ou2d_transition` with exact float64 parity."""
    dta = max(float(dt), 0.0)
    q_b = float(s_bet) * float(s_bet)
    eL = math.exp(-float(lam) * dta)
    eK = math.exp(-float(kap) * dta)
    e2L = eL * eL
    e2K = eK * eK
    eLK = eL * eK
    dk = float(lam) - float(kap)
    if abs(dk) > DEGEN_TOL:
        phi_k = (eK - eL) / dk
        t_k = (1.0 - e2K) / (2.0 * float(kap))
        t_lk = (1.0 - eLK) / (float(lam) + float(kap))
        t_l = (1.0 - e2L) / (2.0 * float(lam))
        i_phi2 = (t_k - 2.0 * t_lk + t_l) / (dk * dk)
        i_phie = (t_k - t_lk) / dk
    else:
        phi_k = dta * eK
        tk = 2.0 * float(kap)
        tkd = tk * dta
        i_phie = (1.0 - e2K * (1.0 + tkd)) / (tk * tk)
        i_phi2 = (2.0 - e2K * (2.0 + 2.0 * tkd + tkd * tkd)) / (tk * tk * tk)
    q00 = max(q_b * i_phi2, 0.0)
    q01 = q_b * i_phie
    q11 = max(q_b * (1.0 - e2K) / (2.0 * float(kap)), 0.0)
    return eL, phi_k, eK, q00, q01, q11


def interp_c24_linear(c_nat_24h: Sequence[float] | np.ndarray, h_float: float) -> float:
    """Piecewise-linear interpolation of 24-hour forecast curve at continuous local hour."""
    n = len(c_nat_24h)
    if n == 0:
        return 0.0
    hf = max(0.0, min(float(n - 1), float(h_float)))
    i0 = int(math.floor(hf))
    i1 = min(n - 1, i0 + 1)
    frac = hf - float(i0)
    return (1.0 - frac) * float(c_nat_24h[i0]) + frac * float(c_nat_24h[i1])


def pack_causal_trajectories(
    st_keys: np.ndarray,
    day_keys: np.ndarray,
    h_arr: np.ndarray,
    eff_h: np.ndarray,
    t_obs: np.ndarray,
    c_now: np.ndarray,
) -> dict[str, Any]:
    """Group rows by (station, day) ordered strictly by (H, eff_h) into dense vectorized panels."""
    n_tot = len(h_arr)
    groups: dict[tuple[Any, Any], list[int]] = defaultdict(list)
    for i in range(n_tot):
        groups[(st_keys[i], day_keys[i])].append(i)

    n_sd = len(groups)
    max_len = max((len(v) for v in groups.values()), default=0)
    idx_mat = np.full((n_sd, max_len), -1, dtype=np.int32)
    t_mat = np.zeros((n_sd, max_len), dtype=np.float64)
    y_mat = np.zeros((n_sd, max_len), dtype=np.float64)
    valid_mat = np.zeros((n_sd, max_len), dtype=bool)
    obs_dev = np.asarray(t_obs, dtype=np.float64) - np.asarray(c_now, dtype=np.float64)

    for gi, idxs in enumerate(groups.values()):
        idxs.sort(key=lambda j: (int(h_arr[j]), float(eff_h[j])))
        seq_len = len(idxs)
        idx_mat[gi, :seq_len] = idxs
        t_mat[gi, :seq_len] = eff_h[idxs]
        y_mat[gi, :seq_len] = obs_dev[idxs]
        valid_mat[gi, :seq_len] = True

    return {
        "n_tot": n_tot,
        "n_sd": n_sd,
        "max_len": max_len,
        "idx_mat": idx_mat,
        "t_mat": t_mat,
        "y_mat": y_mat,
        "valid_mat": valid_mat,
        "obs_dev": obs_dev,
    }


def run_causal_ou2d_kalman(
    packed: Mapping[str, Any],
    lam: float,
    kap: float,
    s_bet: float,
    r_obs: float,
    *,
    prior_nis_df: float = PRIOR_NIS_DF,
) -> dict[str, Any]:
    """Run strictly causal 2D continuous-time OU Kalman filter + Conjugate Inverse-Gamma NIS update."""
    n_tot = int(packed["n_tot"])
    n_sd = int(packed["n_sd"])
    max_len = int(packed["max_len"])
    idx_mat = packed["idx_mat"]
    t_mat = packed["t_mat"]
    y_mat = packed["y_mat"]
    valid_mat = packed["valid_mat"]
    nu_0 = float(prior_nis_df)

    if n_sd == 0 or max_len == 0:
        return {
            "kf_nll": 0.0,
            "n_updates": 0,
            "d_hat": np.zeros(n_tot, dtype=np.float64),
            "b_hat": np.zeros(n_tot, dtype=np.float64),
            "nis": np.ones(n_tot, dtype=np.float64),
            "v_hat": np.ones(n_tot, dtype=np.float64),
        }

    q_b = float(s_bet) * float(s_bet)
    r_var = float(r_obs) * float(r_obs)

    # Exact stationary Lyapunov prior covariance A P + P A^T + Q_c = 0
    p11_s = q_b / (2.0 * float(kap))
    p01_s = p11_s / (float(lam) + float(kap))
    p00_s = p01_s / float(lam)

    # Exact causal Bayesian update on first observation k = 0
    s0 = p00_s + r_var
    k0_0 = p00_s / s0
    k1_0 = p01_s / s0
    y0 = y_mat[:, 0]
    d_hat = k0_0 * y0
    b_hat = k1_0 * y0
    om0 = 1.0 - k0_0
    p00 = np.full(n_sd, om0 * om0 * p00_s + r_var * k0_0 * k0_0, dtype=np.float64)
    p01 = np.full(n_sd, om0 * (p01_s - k1_0 * p00_s) + r_var * k0_0 * k1_0, dtype=np.float64)
    p11 = np.full(
        n_sd,
        p11_s - 2.0 * k1_0 * p01_s + k1_0 * k1_0 * p00_s + r_var * k1_0 * k1_0,
        dtype=np.float64,
    )

    out_d = np.zeros((n_sd, max_len), dtype=np.float64)
    out_b = np.zeros((n_sd, max_len), dtype=np.float64)
    out_nis = np.ones((n_sd, max_len), dtype=np.float64)
    out_vhat = np.ones((n_sd, max_len), dtype=np.float64)
    out_d[:, 0] = d_hat
    out_b[:, 0] = b_hat

    n_acc = np.zeros(n_sd, dtype=np.float64)
    v_acc = np.zeros(n_sd, dtype=np.float64)
    nll_sum = 0.0
    n_up = 0

    for k in range(1, max_len):
        v = valid_mat[:, k]
        dt = np.maximum(0.0, t_mat[:, k] - t_mat[:, k - 1])
        act = v & (dt > DT_MIN)
        if np.any(act):
            eL, phi_k, eK, q00, q01, q11 = exact_ou2d_transition(dt[act], lam, kap, s_bet)
            e2L = eL * eL
            e2K = eK * eK
            eLK = eL * eK

            dp = eL * d_hat[act] + phi_k * b_hat[act]
            bp = eK * b_hat[act]

            a00, a01, a11 = p00[act], p01[act], p11[act]
            pp00 = e2L * a00 + 2.0 * eL * phi_k * a01 + phi_k * phi_k * a11 + q00
            pp01 = eLK * a01 + eK * phi_k * a11 + q01
            pp11 = e2K * a11 + q11

            innov = y_mat[act, k] - dp
            s_innov = pp00 + r_var
            nis = (innov * innov) / s_innov
            nll_sum += float(np.sum(0.5 * (np.log(s_innov) + nis)))
            n_up += int(np.sum(act))

            k0 = pp00 / s_innov
            k1 = pp01 / s_innov
            d_hat[act] = dp + k0 * innov
            b_hat[act] = bp + k1 * innov
            omk0 = 1.0 - k0
            p00[act] = omk0 * omk0 * pp00 + r_var * k0 * k0
            p01[act] = omk0 * (pp01 - k1 * pp00) + r_var * k0 * k1
            p11[act] = pp11 - 2.0 * k1 * pp01 + k1 * k1 * pp00 + r_var * k1 * k1

            n_acc[act] += 1.0
            v_acc[act] += nis
            out_nis[act, k] = nis

        out_d[:, k] = d_hat
        out_b[:, k] = b_hat
        out_vhat[:, k] = (nu_0 + v_acc) / (nu_0 + n_acc)

    d_flat = np.zeros(n_tot, dtype=np.float64)
    b_flat = np.zeros(n_tot, dtype=np.float64)
    nis_flat = np.ones(n_tot, dtype=np.float64)
    vhat_flat = np.ones(n_tot, dtype=np.float64)
    sel_idx = idx_mat[valid_mat]
    d_flat[sel_idx] = out_d[valid_mat]
    b_flat[sel_idx] = out_b[valid_mat]
    nis_flat[sel_idx] = out_nis[valid_mat]
    vhat_flat[sel_idx] = out_vhat[valid_mat]

    return {
        "kf_nll": nll_sum / float(max(n_up, 1)),
        "n_updates": n_up,
        "d_hat": d_flat,
        "b_hat": b_flat,
        "nis": nis_flat,
        "v_hat": vhat_flat,
    }


def apply_p2_kalman_to_stage_a(
    sa_arr: Mapping[str, Any],
    kf_out: Mapping[str, Any],
    p2_params: Mapping[str, Any],
) -> dict[str, Any]:
    """Return shallow-copied Stage-A arrays modulated causally by P2 Kalman drift & NIS variance."""
    out = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in sa_arr.items()}
    tv = np.asarray(out["tv"], dtype=np.float64)
    rem = np.clip(1.0 - tv, 0.0, 1.0)
    w_beta = float(p2_params["w_beta"])
    c_nis = max(0.0, float(p2_params["c_nis"]))
    c_nis_fast = max(0.0, float(p2_params.get("c_nis_fast", 0.0)))

    b_hat = np.asarray(kf_out["b_hat"], dtype=np.float64)
    v_hat = np.maximum(np.asarray(kf_out["v_hat"], dtype=np.float64), EPS)
    log_scale = 0.5 * c_nis * np.log(v_hat)
    if c_nis_fast > 0.0:
        nis_arr = np.asarray(kf_out["nis"], dtype=np.float64)
        log_scale = log_scale + 0.5 * c_nis_fast * np.log1p(np.maximum(0.0, nis_arr - 1.0))

    out["mu_lk"] = np.asarray(out["mu_lk"], dtype=np.float64) + w_beta * b_hat * rem
    out["sb_2yr"] = np.maximum(
        np.asarray(out["sb_2yr"], dtype=np.float64) * np.exp(log_scale),
        SIG_FLOOR,
    )
    return out


def _coerce_obs_timestamp(raw_ts: Any) -> tuple[float | None, str | None]:
    """Convert a datetime or ISO string into (utc_epoch_seconds, canonical_iso_utc)."""
    if isinstance(raw_ts, datetime):
        dt = raw_ts if raw_ts.tzinfo is not None else raw_ts.replace(tzinfo=timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        return float(dt_utc.timestamp()), dt_utc.isoformat()
    if isinstance(raw_ts, str) and raw_ts.strip():
        txt = raw_ts.strip()
        if txt.endswith("Z"):
            txt = txt[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(txt)
            dt = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
            dt_utc = dt.astimezone(timezone.utc)
            return float(dt_utc.timestamp()), dt_utc.isoformat()
        except ValueError:
            return None, None
    return None, None


def build_dedup_intraday_obs_series(
    *,
    matched_reports: Mapping[int, Mapping[str, Any]] | None,
    all_settling_reports: Sequence[Mapping[str, Any]] | None,
    latest_report: Mapping[str, Any] | None,
    c_nat_24h: Sequence[float] | np.ndarray,
    event_date: str,
    tz_name: str,
    hour: int,
    max_eff_h: float | None = None,
    max_obs_ts: datetime | str | None = None,
) -> list[dict[str, Any]]:
    """Reconstruct strictly causal, `obs_ts`-deduplicated, chronologically sorted intraday series.

    Each returned item has exact keys `{"eff_h", "t_obs_c", "c_now_c", "obs_ts"}` ordered
    strictly by `(eff_h, obs_ts)` with `dt_h > DT_MIN` between consecutive entries.
    """
    tz_obj = ZoneInfo(str(tz_name))
    d_ev = date.fromisoformat(str(event_date))
    day_start = datetime(d_ev.year, d_ev.month, d_ev.day, 0, 0, tzinfo=tz_obj)
    h_lim = max(0, min(int(HOURS_PER_DAY) - 1, int(hour)))
    cap_epoch, _ = _coerce_obs_timestamp(max_obs_ts)
    eff_cap = float(max_eff_h) if (max_eff_h is not None and math.isfinite(float(max_eff_h))) else None

    # Gather candidates with priority (latest_report > all_settling_reports > matched_reports)
    # so identical obs_ts across sources deduplicate deterministically.
    by_key: dict[tuple[str, Any], tuple[int, int, float, float, float, str | None]] = {}

    def _ingest(rec: Mapping[str, Any] | None, fallback_h: int | None, source_rank: int) -> None:
        if not isinstance(rec, Mapping):
            return
        t_obs_v, is_sub = extract_canonical_report_temperature(rec)
        if t_obs_v is None or not math.isfinite(float(t_obs_v)):
            return
        t_obs = float(t_obs_v)
        epoch, iso_ts = _coerce_obs_timestamp(rec.get("valid_at"))
        if epoch is not None:
            if cap_epoch is not None and epoch > cap_epoch + EPS:
                return
            dt_utc = datetime.fromtimestamp(epoch, tz=timezone.utc)
            eff_h = (dt_utc.astimezone(tz_obj) - day_start).total_seconds() / SECONDS_PER_HOUR
            if eff_h < -EPS or eff_h >= HOURS_PER_DAY:
                return
            eff_h = max(0.0, eff_h)
            if eff_cap is not None and eff_h > eff_cap + EPS:
                return
            dedup_key: tuple[str, Any] = ("ts", int(round(epoch)))
        else:
            if fallback_h is None:
                return
            if int(fallback_h) < 0 or int(fallback_h) > h_lim:
                return
            eff_h = float(fallback_h)
            if eff_cap is not None and eff_h > eff_cap + EPS:
                return
            dedup_key = ("hr", int(fallback_h))

        c_now = interp_c24_linear(c_nat_24h, eff_h)
        cand = (source_rank, 1 if is_sub else 0, eff_h, t_obs, c_now, iso_ts)
        prev = by_key.get(dedup_key)
        if prev is None or (cand[0], cand[1]) >= (prev[0], prev[1]):
            by_key[dedup_key] = cand

    if isinstance(matched_reports, Mapping):
        for hh in sorted(matched_reports.keys()):
            try:
                hh_i = int(hh)
            except (TypeError, ValueError):
                continue
            if 0 <= hh_i <= h_lim:
                _ingest(matched_reports.get(hh), hh_i, 0)
    if all_settling_reports is not None:
        for rec in all_settling_reports:
            _ingest(rec, None, 1)
    if latest_report is not None:
        _ingest(latest_report, h_lim, 2)

    ordered = sorted(
        by_key.values(),
        key=lambda item: (item[2], item[5] or ""),
    )

    series: list[dict[str, Any]] = []
    last_eff_h: float | None = None
    for _, _, eff_h, t_obs, c_now, iso_ts in ordered:
        if last_eff_h is not None and (eff_h - last_eff_h) <= DT_MIN:
            continue
        series.append(
            {
                "eff_h": float(eff_h),
                "t_obs_c": float(t_obs),
                "c_now_c": float(c_now),
                "obs_ts": iso_ts,
            }
        )
        last_eff_h = float(eff_h)
    return series


def _normalize_precomputed_series(
    series: Sequence[Mapping[str, Any]],
    c_nat_24h: Sequence[float] | np.ndarray | None,
) -> list[dict[str, Any]]:
    """Idempotently deduplicate and chronologically sort a pre-extracted observation series."""
    by_key: dict[tuple[str, Any], tuple[float, float, float, str | None]] = {}
    for row in series:
        if not isinstance(row, Mapping):
            continue
        eff_raw = row.get("eff_h")
        t_raw = row.get("t_obs_c")
        if eff_raw is None or t_raw is None:
            continue
        eff_h = float(eff_raw)
        t_obs = float(t_raw)
        if not (math.isfinite(eff_h) and math.isfinite(t_obs)):
            continue
        c_raw = row.get("c_now_c")
        if c_raw is not None and math.isfinite(float(c_raw)):
            c_now = float(c_raw)
        elif c_nat_24h is not None and len(c_nat_24h) > 0:
            c_now = interp_c24_linear(c_nat_24h, eff_h)
        else:
            continue
        epoch, iso_ts = _coerce_obs_timestamp(row.get("obs_ts"))
        if epoch is not None:
            dedup_key: tuple[str, Any] = ("ts", int(round(epoch)))
        else:
            dedup_key = ("eh", round(eff_h, 6))
        by_key[dedup_key] = (eff_h, t_obs, c_now, iso_ts)

    ordered = sorted(by_key.values(), key=lambda item: (item[0], item[3] or ""))
    out: list[dict[str, Any]] = []
    last_eff_h: float | None = None
    for eff_h, t_obs, c_now, iso_ts in ordered:
        if last_eff_h is not None and (eff_h - last_eff_h) <= DT_MIN:
            continue
        out.append(
            {
                "eff_h": float(eff_h),
                "t_obs_c": float(t_obs),
                "c_now_c": float(c_now),
                "obs_ts": iso_ts,
            }
        )
        last_eff_h = float(eff_h)
    return out


def compute_live_intraday_kalman_state(
    reports: Sequence[Mapping[str, Any]] | None,
    c_nat_24h: Sequence[float] | np.ndarray | None,
    params: Mapping[str, Any],
    *,
    matched_reports: Mapping[int, Mapping[str, Any]] | None = None,
    latest_report: Mapping[str, Any] | None = None,
    event_date: str | None = None,
    tz_name: str | None = None,
    hour: int | None = None,
    max_eff_h: float | None = None,
    max_obs_ts: datetime | str | None = None,
) -> dict[str, Any]:
    """Stateless, deterministic, `obs_ts`-deduplicated 2D OU + NIS Kalman state for one trajectory.

    Accepts either:
      - Pre-extracted `reports` items with keys `("eff_h", "t_obs_c", "c_now_c")` (and optional `"obs_ts"`), OR
      - Raw METAR/SPECI `reports` (`all_settling_reports` / `matched_reports` / `latest_report`) paired with
        `c_nat_24h`, `event_date`, `tz_name`, and `hour`.
    """
    lam = float(params["lam"])
    kap = float(params["kap"])
    s_bet = float(params["s_bet"])
    r_obs = float(params["r_obs"])
    c_nis = max(0.0, float(params.get("c_nis", 0.0)))
    c_nis_fast = max(0.0, float(params.get("c_nis_fast", 0.0)))
    nu_0 = float(params.get("prior_nis_df", PRIOR_NIS_DF))

    is_precomputed = (
        reports is not None
        and len(reports) > 0
        and isinstance(reports[0], Mapping)
        and "eff_h" in reports[0]
        and "t_obs_c" in reports[0]
    )
    if is_precomputed and reports is not None:
        series = _normalize_precomputed_series(reports, c_nat_24h)
    elif event_date is not None and tz_name is not None and c_nat_24h is not None:
        h_use = int(hour) if hour is not None else int(HOURS_PER_DAY) - 1
        series = build_dedup_intraday_obs_series(
            matched_reports=matched_reports,
            all_settling_reports=reports,
            latest_report=latest_report,
            c_nat_24h=c_nat_24h,
            event_date=event_date,
            tz_name=tz_name,
            hour=h_use,
            max_eff_h=max_eff_h,
            max_obs_ts=max_obs_ts,
        )
    else:
        series = []

    n_obs = len(series)
    if n_obs == 0:
        return {
            "enabled": True,
            "d_hat": 0.0,
            "b_hat": 0.0,
            "v_hat": 1.0,
            "nis": 1.0,
            "nis_scale": 1.0,
            "n_obs": 0,
            "n_updates": 0,
            "last_obs_ts": None,
            "last_eff_h": None,
        }

    q_b = s_bet * s_bet
    r_var = r_obs * r_obs

    # Exact stationary Lyapunov prior covariance A P + P A^T + Q_c = 0
    p11_s = q_b / (2.0 * kap)
    p01_s = p11_s / (lam + kap)
    p00_s = p01_s / lam

    # Exact causal Bayesian update at k = 0
    s0 = p00_s + r_var
    k0_0 = p00_s / s0
    k1_0 = p01_s / s0
    y0 = float(series[0]["t_obs_c"]) - float(series[0]["c_now_c"])
    d_hat = k0_0 * y0
    b_hat = k1_0 * y0
    om0 = 1.0 - k0_0
    p00 = om0 * om0 * p00_s + r_var * k0_0 * k0_0
    p01 = om0 * (p01_s - k1_0 * p00_s) + r_var * k0_0 * k1_0
    p11 = p11_s - 2.0 * k1_0 * p01_s + k1_0 * k1_0 * p00_s + r_var * k1_0 * k1_0

    n_acc = 0.0
    v_acc = 0.0
    nis_last = 1.0
    t_prev = float(series[0]["eff_h"])

    for k in range(1, n_obs):
        t_cur = float(series[k]["eff_h"])
        dt = max(0.0, t_cur - t_prev)
        if dt > DT_MIN:
            eL, phi_k, eK, q00, q01, q11 = exact_ou2d_transition_scalar(dt, lam, kap, s_bet)
            e2L = eL * eL
            e2K = eK * eK
            eLK = eL * eK

            dp = eL * d_hat + phi_k * b_hat
            bp = eK * b_hat

            pp00 = e2L * p00 + 2.0 * eL * phi_k * p01 + phi_k * phi_k * p11 + q00
            pp01 = eLK * p01 + eK * phi_k * p11 + q01
            pp11 = e2K * p11 + q11

            y_k = float(series[k]["t_obs_c"]) - float(series[k]["c_now_c"])
            innov = y_k - dp
            s_innov = pp00 + r_var
            nis = (innov * innov) / s_innov

            k0 = pp00 / s_innov
            k1 = pp01 / s_innov
            d_hat = dp + k0 * innov
            b_hat = bp + k1 * innov
            omk0 = 1.0 - k0
            p00 = omk0 * omk0 * pp00 + r_var * k0 * k0
            p01 = omk0 * (pp01 - k1 * pp00) + r_var * k0 * k1
            p11 = pp11 - 2.0 * k1 * pp01 + k1 * k1 * pp00 + r_var * k1 * k1

            n_acc += 1.0
            v_acc += nis
            nis_last = nis
        t_prev = t_cur

    v_hat = (nu_0 + v_acc) / (nu_0 + n_acc)
    log_nis_scale = 0.5 * c_nis * math.log(max(v_hat, EPS))
    if c_nis_fast > 0.0:
        log_nis_scale += 0.5 * c_nis_fast * math.log1p(max(0.0, nis_last - 1.0))
    nis_scale = math.exp(log_nis_scale)
    return {
        "enabled": True,
        "d_hat": float(d_hat),
        "b_hat": float(b_hat),
        "v_hat": float(v_hat),
        "nis": float(nis_last),
        "nis_scale": float(nis_scale),
        "n_obs": int(n_obs),
        "n_updates": int(n_acc),
        "last_obs_ts": series[-1]["obs_ts"],
        "last_eff_h": float(series[-1]["eff_h"]),
    }
