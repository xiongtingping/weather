"""Pure-domain Three-Stage Causal Engine for NASA GISS Global Temperature (`LOTI`) & Hottest-Rank Markets.

Models Polymarket's macro climate temperature contracts settling on NASA GISS `GLB.Ts+dSST.txt`
(`0.01°C` integer hundredths relative to `1951–1980` baseline):
  1. Monthly Anomaly Brackets (`[Month Year] Temperature Increase (ºC)`, e.g. `<1.60ºC`, `1.60–1.64ºC`, ...).
  2. Monthly Hottest Rank (`[Month Year] 1st, 2nd, or 3rd hottest on record?`, standard competition rank with ties).
  3. Annual Hottest Rank (`Where will [Year] rank among the hottest years on record?`, `J-D` column).

Three-stage strict-as-of causal formulation (zero future leakage, fail-closed on stale reanalysis):
  - Stage 1 (Intra-Month Partial ERA5 Global Assimilation + Remaining-Days AR/Thermal-Inertia Projection):
      Splits month `(year, month)` of length `M` at causal `as_of_date` (with `k in [0..M]` observed
      ERA5 daily global `2t` days, requiring `as_of_date - era5_cutoff <= max_era5_staleness_days`):
          A_full = (k / M) * A_obs(1..k) + ((M - k) / M) * E[A_rem(k+1..M) | F_{as_of}]
      When `k == M` (month physically closed, awaiting NASA GISS publication ~Day +12), `A_full == A_obs`
      with zero weather-forecast error.
  - Stage 2 (ERA5-to-GISS Basis Bridge + Seasonal Harmonics + Causal EWMA ERSSTv5/Polar Drift Tracker):
      Maps `(A_2t_full, sin_m, cos_m)` -> `Y_GISS` (in `0.01°C` hundredths) using ONLY strictly closed
      and already-published GISS months (`giss_month_knowable_date(y, m) <= as_of_date`), plus causal
      out-of-sample EWMA residual bias correction (`b_ewma`) capturing slow multi-year `ERSSTv5 - ERA5` drift.
  - Stage 3 (Closed-Form `0.01°C` Integer PMF via Student-t CDF):
      Evaluates exact integer hundredth probabilities `P(Y_GISS == v)` for `v in [-100..400]`, projecting
      both `0.05°C` anomaly brackets and `1st/2nd/3rd/4th+` rank probabilities from the exact same PMF.

Zero database writes, zero live T_max coupling, deterministic closed-form math.
"""
from __future__ import annotations

import bisect
import calendar
from dataclasses import dataclass
from datetime import date, timedelta
import math
import re
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.special import stdtr

MACRO_GISS_SCHEMA = "macro_giss_loti_three_stage_v2"
GISS_PUBLICATION_DAY_OF_NEXT_MONTH: int = 16


def giss_month_knowable_date(year: int, month: int) -> date:
    """Conservative strict-as-of date on which NASA GISS `(year, month)` becomes publicly knowable."""
    if month == 12:
        return date(year + 1, 1, GISS_PUBLICATION_DAY_OF_NEXT_MONTH)
    return date(year, month + 1, GISS_PUBLICATION_DAY_OF_NEXT_MONTH)


def parse_giss_loti_table(text: str) -> dict[str, Any]:
    """Parse NASA GISS `GLB.Ts+dSST.txt` into `monthly[(year, month)]` and `annual_jd[year]` (in `0.01°C` ints)."""
    monthly: dict[tuple[int, int], int] = {}
    annual_jd: dict[int, int] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or not line[:4].isdigit():
            continue
        parts = line.split()
        if len(parts) < 14:
            continue
        year = int(parts[0])
        if not (1880 <= year <= 2100):
            continue
        for m_idx in range(1, 13):
            tok = parts[m_idx]
            if tok.lstrip("-").isdigit():
                monthly[(year, m_idx)] = int(tok)
        jd_tok = parts[13]
        if jd_tok.lstrip("-").isdigit():
            annual_jd[year] = int(jd_tok)
    return {"monthly": monthly, "annual_jd": annual_jd}


def parse_era5_climatepulse_csv(text: str) -> dict[date, float]:
    """Parse ECMWF Climate Pulse daily CSV (`date,value,...`) into `{date: float_deg_c}`."""
    series: dict[date, float] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("date,"):
            continue
        parts = line.split(",")
        if len(parts) < 2:
            continue
        try:
            d = date.fromisoformat(parts[0].strip())
            val = float(parts[1].strip())
        except ValueError:
            continue
        if math.isfinite(val):
            series[d] = val
    return series


def build_1951_1980_daily_climatology(daily_series: Mapping[date, float]) -> dict[tuple[int, int], float]:
    """Compute exact 30-year `1951–1980` calendar `(month, day)` baseline matching NASA GISS."""
    buckets: dict[tuple[int, int], list[float]] = {}
    years_seen: set[int] = set()
    for d, val in daily_series.items():
        if 1951 <= d.year <= 1980:
            buckets.setdefault((d.month, d.day), []).append(val)
            years_seen.add(d.year)
    if len(years_seen) < 25:
        raise ValueError(f"FAIL_CLOSED_INCOMPLETE_1951_1980_BASELINE:years={len(years_seen)}")
    clim = {k: float(np.mean(vs)) for k, vs in buckets.items() if vs}
    if (2, 29) not in clim and (2, 28) in clim and (3, 1) in clim:
        clim[(2, 29)] = 0.5 * (clim[(2, 28)] + clim[(3, 1)])
    return clim


def daily_anomalies_1951_1980_hundredths(
    daily_series: Mapping[date, float],
) -> dict[date, float]:
    """Convert absolute daily temperatures (°C) to `1951–1980` anomalies in `0.01°C` hundredths."""
    clim = build_1951_1980_daily_climatology(daily_series)
    out: dict[date, float] = {}
    for d, val in sorted(daily_series.items()):
        base = clim.get((d.month, d.day))
        if base is not None:
            out[d] = (val - base) * 100.0
    return out


def competition_rank_descending(candidate_val: int, prior_values: Sequence[int]) -> int:
    """Polymarket competition rank (`1, 2, 2, 4`): `1 + count(prior > candidate)` (ties share top rank)."""
    return 1 + sum(1 for pv in prior_values if int(pv) > int(candidate_val))


def parse_giss_anomaly_bracket_hundredths(label: str) -> tuple[int, int]:
    """Parse Polymarket `Temperature Increase (ºC)` bucket label into inclusive `(lo_01c, hi_01c)` integer bounds."""
    s = str(label).strip().replace("°", "º").replace("–", "-").replace("—", "-")
    m_lt = re.search(r"(?:<|less\s+than\s*)(?P<v>-?\d+\.\d+)", s, re.IGNORECASE)
    if m_lt:
        v = int(round(float(m_lt.group("v")) * 100))
        return (-9999, v - 1)
    m_gt = re.search(r"(?:>|more\s+than\s*|greater\s+than\s*)(?P<v>-?\d+\.\d+)", s, re.IGNORECASE)
    if m_gt:
        v = int(round(float(m_gt.group("v")) * 100))
        return (v + 1, 9999)
    m_ge = re.search(r"(?P<v>-?\d+\.\d+)\s*º?C?\s+or\s+(?:higher|greater|more|above)", s, re.IGNORECASE)
    if m_ge:
        v = int(round(float(m_ge.group("v")) * 100))
        return (v, 9999)
    m_le = re.search(r"(?P<v>-?\d+\.\d+)\s*º?C?\s+or\s+(?:lower|less|below)", s, re.IGNORECASE)
    if m_le:
        v = int(round(float(m_le.group("v")) * 100))
        return (-9999, v)
    m_rng = re.search(r"(?P<lo>-?\d+\.\d+)\s*(?:º?C)?\s*(?:-|to)\s*(?P<hi>-?\d+\.\d+)", s, re.IGNORECASE)
    if m_rng:
        lo = int(round(float(m_rng.group("lo")) * 100))
        hi = int(round(float(m_rng.group("hi")) * 100))
        return (lo, hi)
    raise ValueError(f"unrecognized_giss_bracket_label:{label}")


@dataclass(frozen=True)
class MacroMonthPosterior:
    year: int
    month: int
    as_of_date: date
    era5_last_obs_date: date
    observed_days_in_month: int
    nwp_forecast_days_in_month: int
    total_days_in_month: int
    mu_hundredths: float
    sigma_hundredths: float
    df: float
    grid_values: np.ndarray
    grid_probs: np.ndarray

    def bracket_prob(self, lo_01c: int, hi_01c: int) -> float:
        mask = (self.grid_values >= lo_01c) & (self.grid_values <= hi_01c)
        return float(np.sum(self.grid_probs[mask]))

    def monthly_rank_probs(self, prior_same_month_values: Sequence[int], max_named_rank: int = 3) -> dict[str, float]:
        out = {str(r): 0.0 for r in range(1, max_named_rank + 1)}
        other_key = f"{max_named_rank + 1}+"
        out[other_key] = 0.0
        for v, p in zip(self.grid_values.tolist(), self.grid_probs.tolist()):
            if p <= 0.0:
                continue
            rk = competition_rank_descending(int(v), prior_same_month_values)
            if rk <= max_named_rank:
                out[str(rk)] += p
            else:
                out[other_key] += p
        return out


# Keyed by `id(anom_2t)` so mutated/poisoned test dicts never share state (`0` leakage).
_SERIES_2T_MEMO: dict[int, dict[str, Any]] = {}


def _get_2t_index(anom_2t: Mapping[date, float]) -> dict[str, Any]:
    key = id(anom_2t)
    cached = _SERIES_2T_MEMO.get(key)
    if cached is not None and cached["len"] == len(anom_2t):
        return cached
    if len(_SERIES_2T_MEMO) > 8:
        _SERIES_2T_MEMO.clear()
    s_dates = sorted(anom_2t.keys())
    cached = {
        "len": len(anom_2t),
        "dates": s_dates,
        "full_month": {},
        "feat": {},
    }
    _SERIES_2T_MEMO[key] = cached
    return cached


def _full_month_2t_mean(year: int, month: int, anom_2t: Mapping[date, float]) -> float | None:
    idx = _get_2t_index(anom_2t)
    fmc = idx["full_month"]
    if (year, month) in fmc:
        return fmc[(year, month)]
    n_days = calendar.monthrange(year, month)[1]
    vals = [anom_2t[date(year, month, d)] for d in range(1, n_days + 1) if date(year, month, d) in anom_2t]
    res = None if len(vals) < n_days - 2 else float(np.mean(vals))
    fmc[(year, month)] = res
    return res


def _extract_2t_asof_features(
    year: int,
    month: int,
    *,
    cutoff_era5_date: date,
    anom_2t: Mapping[date, float],
) -> dict[str, float] | None:
    idx = _get_2t_index(anom_2t)
    fc = idx["feat"]
    ck = (year, month, cutoff_era5_date)
    if ck in fc:
        return fc[ck]

    n_days = calendar.monthrange(year, month)[1]
    m_start = date(year, month, 1)
    m_end = date(year, month, n_days)
    eff_end = min(cutoff_era5_date, m_end)

    obs_in_m: list[float] = []
    if eff_end >= m_start:
        cur = m_start
        while cur <= eff_end:
            if cur in anom_2t:
                obs_in_m.append(anom_2t[cur])
            cur += timedelta(days=1)

    t5 = [anom_2t[cutoff_era5_date - timedelta(days=lag)] for lag in range(5) if (cutoff_era5_date - timedelta(days=lag)) in anom_2t]
    t15 = [anom_2t[cutoff_era5_date - timedelta(days=lag)] for lag in range(15) if (cutoff_era5_date - timedelta(days=lag)) in anom_2t]
    t45 = [anom_2t[cutoff_era5_date - timedelta(days=lag)] for lag in range(45) if (cutoff_era5_date - timedelta(days=lag)) in anom_2t]
    if not t5 or not t15 or not t45:
        fc[ck] = None
        return None

    k_obs = len(obs_in_m)
    res = {
        "k_obs": float(k_obs),
        "n_days": float(n_days),
        "frac_obs": k_obs / float(n_days),
        "mean_obs_2t": float(np.mean(obs_in_m)) if k_obs > 0 else 0.0,
        "t5_2t": float(np.mean(t5)),
        "t15_2t": float(np.mean(t15)),
        "t45_2t": float(np.mean(t45)),
        "sin_m": math.sin(2.0 * math.pi * month / 12.0),
        "cos_m": math.cos(2.0 * math.pi * month / 12.0),
    }
    fc[ck] = res
    return res


def predict_giss_month_strict_asof(
    target_year: int,
    target_month: int,
    *,
    as_of_date: date,
    giss_monthly: Mapping[tuple[int, int], int],
    anom_2t: Mapping[date, float],
    forecast_2t_anom_hundredths: Mapping[date, float] | None = None,
    era5_operational_lag_days: int = 3,
    max_era5_staleness_days: int = 10,
    rolling_train_months: int = 240,
    enable_ewma_drift: bool = True,
    ewma_halflife_months: float = 18.0,
    df: float = 8.0,
    prob_floor: float = 1e-5,
) -> MacroMonthPosterior:
    """Predict NASA GISS `(target_year, target_month)` strictly as-of `as_of_date` with optional 15d NWP trajectory.

    When `forecast_2t_anom_hundredths` is provided (`{future_date: global_2t_anom_01c}` for `d > era5_cutoff`
    and `d <= as_of_date + 15d`), unobserved days inside the target month split into:
      - Segment B (NWP 15-day ensemble horizon): damped smoothly by `w_nwp(lead) = exp(-lead_days / 10.0)`
        into the Stage-1 planetary thermal-inertia projection `pred_rem_2t`, reducing forecast variance on
        NWP-covered days by the ensemble skill factor.
      - Segment C (beyond 15-day NWP horizon): projected purely by Stage-1 `(t5, t15, t45)` thermal inertia.
    """
    idx = _get_2t_index(anom_2t)
    s_dates = idx["dates"]
    target_cut = as_of_date - timedelta(days=era5_operational_lag_days)
    pos = bisect.bisect_right(s_dates, target_cut) - 1
    if pos < 0:
        raise RuntimeError(f"no_era5_data_before:{as_of_date}")
    era5_cutoff = s_dates[pos]
    if (as_of_date - era5_cutoff).days > max_era5_staleness_days:
        raise RuntimeError(f"FAIL_CLOSED_STALE_ERA5:{era5_cutoff}_at_asof_{as_of_date}")

    cur_feat = _extract_2t_asof_features(target_year, target_month, cutoff_era5_date=era5_cutoff, anom_2t=anom_2t)
    if cur_feat is None:
        raise RuntimeError(f"missing_target_features:{target_year}-{target_month:02d}@{era5_cutoff}")

    k_target = int(round(cur_feat["k_obs"]))
    n_target = int(round(cur_feat["n_days"]))
    m_start = date(target_year, target_month, 1)
    pre_lead_days = max(0, (m_start - era5_cutoff).days)

    eligible_ym = sorted(
        ym for ym in giss_monthly.keys()
        if ym < (target_year, target_month)
        and ym >= (1970, 1)
        and giss_month_knowable_date(ym[0], ym[1]) <= as_of_date
    )
    if len(eligible_ym) > rolling_train_months:
        eligible_ym = eligible_ym[-rolling_train_months:]
    if len(eligible_ym) < 48:
        raise RuntimeError(f"insufficient_historical_giss_months:{len(eligible_ym)}")

    # Stage 2 fit: Full-month ERA5 `(1, A_2t, sin_m, cos_m) -> Y_GISS` on `eligible_ym`
    x_basis_rows: list[list[float]] = []
    y_basis_vals: list[float] = []
    ym_valid: list[tuple[int, int]] = []
    fm_vals: dict[tuple[int, int], float] = {}

    for y, m in eligible_ym:
        fm = _full_month_2t_mean(y, m, anom_2t)
        if fm is None:
            continue
        fm_vals[(y, m)] = fm
        x_basis_rows.append([
            1.0,
            fm,
            math.sin(2.0 * math.pi * m / 12.0),
            math.cos(2.0 * math.pi * m / 12.0),
        ])
        y_basis_vals.append(float(giss_monthly[(y, m)]))
        ym_valid.append((y, m))

    xb = np.asarray(x_basis_rows, dtype=np.float64)
    yb = np.asarray(y_basis_vals, dtype=np.float64)
    reg_b = np.diag([0.0, 1e-4, 1e-2, 1e-2])
    beta_basis = np.linalg.solve(xb.T @ xb + reg_b, xb.T @ yb)
    raw_res = yb - xb @ beta_basis

    # Causal EWMA basis drift (`ERSSTv5` ocean SST & polar coverage offset vs `ERA5 2t`)
    if enable_ewma_drift:
        decay = math.exp(-math.log(2.0) / max(3.0, ewma_halflife_months))
        ewma_b = 0.0
        oos_res: list[float] = []
        for i_r, r_val in enumerate(raw_res.tolist()):
            if i_r >= 24:
                oos_res.append(r_val - ewma_b)
            ewma_b = decay * ewma_b + (1.0 - decay) * r_val
        sigma_basis = float(np.sqrt(np.mean(np.square(oos_res)))) if oos_res else float(np.std(raw_res, ddof=1))
    else:
        ewma_b = 0.0
        dof_b = max(1, len(yb) - xb.shape[1])
        sigma_basis = float(np.sqrt(np.sum(np.square(raw_res)) / dof_b))

    # Stage 1 fit: matched-horizon projection of remaining unobserved days `A_rem` from `(t5_2t, t15_2t, t45_2t)`
    # Note: `t45_2t` acts as the multi-week ocean/planetary thermal-inertia anchor!
    k_nwp = 0
    if k_target >= n_target:
        hat_a2t = cur_feat["mean_obs_2t"]
        sigma_fc_giss = 0.0
    else:
        x_fc_rows: list[list[float]] = []
        y_rem_2t: list[float] = []
        for y, m in ym_valid:
            fm = fm_vals[(y, m)]
            nd_m = calendar.monthrange(y, m)[1]
            if k_target == 0:
                sim_cut = date(y, m, 1) - timedelta(days=max(1, pre_lead_days))
            else:
                k_sim = min(nd_m - 1, max(1, int(round(k_target * nd_m / float(n_target)))))
                sim_cut = date(y, m, k_sim)
            ft = _extract_2t_asof_features(y, m, cutoff_era5_date=sim_cut, anom_2t=anom_2t)
            if ft is None or ft["frac_obs"] >= 0.999:
                continue
            f_sim = ft["frac_obs"]
            rem_2t = (fm - f_sim * ft["mean_obs_2t"]) / (1.0 - f_sim)
            x_fc_rows.append([1.0, ft["t5_2t"], ft["t15_2t"], ft["t45_2t"], ft["sin_m"], ft["cos_m"]])
            y_rem_2t.append(rem_2t)

        xf = np.asarray(x_fc_rows, dtype=np.float64)
        y2 = np.asarray(y_rem_2t, dtype=np.float64)
        reg_f = np.diag([0.0, 1e-2, 1e-2, 1e-2, 1e-1, 1e-1])
        w_2t = np.linalg.solve(xf.T @ xf + reg_f, xf.T @ y2)

        f_cur = cur_feat["frac_obs"]
        rem_err = y2 - xf @ w_2t
        full_err_in_giss = (1.0 - f_cur) * beta_basis[1] * rem_err
        dof_f = max(1, len(y2) - xf.shape[1])
        base_sigma_fc_giss = float(np.sqrt(np.sum(np.square(full_err_in_giss)) / dof_f))

        x_cur = np.array(
            [1.0, cur_feat["t5_2t"], cur_feat["t15_2t"], cur_feat["t45_2t"], cur_feat["sin_m"], cur_feat["cos_m"]],
            dtype=np.float64,
        )
        pred_rem_2t = float(x_cur @ w_2t)

        # Blend strict-as-of 15-day global NWP ensemble trajectory on unobserved target-month days `(era5_cutoff < d <= as_of + 15d)`
        if forecast_2t_anom_hundredths:
            max_nwp_date = as_of_date + timedelta(days=15)
            m_end = date(target_year, target_month, n_target)
            unobs_start = max(m_start, era5_cutoff + timedelta(days=1))
            day_preds: list[float] = []
            var_weight_sum = 0.0
            n_unobs = 0
            cur_d = unobs_start
            while cur_d <= m_end:
                n_unobs += 1
                if cur_d <= max_nwp_date and cur_d in forecast_2t_anom_hundredths:
                    k_nwp += 1
                    lead_d = max(1, (cur_d - era5_cutoff).days)
                    w_nwp = math.exp(-lead_d / 10.0)
                    day_preds.append(w_nwp * float(forecast_2t_anom_hundredths[cur_d]) + (1.0 - w_nwp) * pred_rem_2t)
                    # NWP ensemble explains ~65% of short-lead global anomaly variance, decaying with lead_d
                    var_weight_sum += 1.0 - 0.65 * (w_nwp ** 2)
                else:
                    day_preds.append(pred_rem_2t)
                    var_weight_sum += 1.0
                cur_d += timedelta(days=1)
            if n_unobs > 0 and k_nwp > 0:
                eff_rem_2t = float(np.mean(day_preds))
                var_scale = math.sqrt(max(0.20, var_weight_sum / float(n_unobs)))
                hat_a2t = f_cur * cur_feat["mean_obs_2t"] + (1.0 - f_cur) * eff_rem_2t
                sigma_fc_giss = base_sigma_fc_giss * var_scale
            else:
                hat_a2t = f_cur * cur_feat["mean_obs_2t"] + (1.0 - f_cur) * pred_rem_2t
                sigma_fc_giss = base_sigma_fc_giss
        else:
            hat_a2t = f_cur * cur_feat["mean_obs_2t"] + (1.0 - f_cur) * pred_rem_2t
            sigma_fc_giss = base_sigma_fc_giss

    mu_giss = float(
        beta_basis[0]
        + beta_basis[1] * hat_a2t
        + beta_basis[2] * cur_feat["sin_m"]
        + beta_basis[3] * cur_feat["cos_m"]
        + ewma_b
    )
    total_sd = math.hypot(sigma_basis, sigma_fc_giss)
    t_scale = max(0.6, total_sd * math.sqrt((df - 2.0) / df))

    grid = np.arange(-100, 401, dtype=np.int64)
    z_hi = (grid.astype(np.float64) + 0.5 - mu_giss) / t_scale
    z_lo = (grid.astype(np.float64) - 0.5 - mu_giss) / t_scale
    pmf = np.maximum(0.0, stdtr(df, z_hi) - stdtr(df, z_lo))
    pmf[0] += float(stdtr(df, (-100.5 - mu_giss) / t_scale))
    pmf[-1] += float(1.0 - stdtr(df, (400.5 - mu_giss) / t_scale))
    pmf = np.maximum(pmf, prob_floor / len(grid))
    pmf = pmf / float(np.sum(pmf))

    return MacroMonthPosterior(
        year=target_year,
        month=target_month,
        as_of_date=as_of_date,
        era5_last_obs_date=era5_cutoff,
        observed_days_in_month=k_target,
        nwp_forecast_days_in_month=k_nwp,
        total_days_in_month=n_target,
        mu_hundredths=mu_giss,
        sigma_hundredths=total_sd,
        df=df,
        grid_values=grid,
        grid_probs=pmf,
    )
