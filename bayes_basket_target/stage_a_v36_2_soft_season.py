"""Pure-function Stage-A v36.2 Continuous Thermal-Declination Soft-Season Interpolation.

Replaces the hard calendar warm/cool binary split in Stage-A with a smooth, 0-extra-DOF
parameter-space convex combination of ``{st}:warm`` and ``{st}:cool``:
  p_soft(s, d) = w_warm(s, d) * p_{s:warm} + (1 - w_warm(s, d)) * p_{s:cool}

Mathematical guarantees (verified across both FULL_SAT & METAR_ONLY_NO_SAT):
  1) Linear interpolation on all mean flux slots (a0, a1, a2, b0, theta[0..28]);
  2) Exact log-domain geometric interpolation on all scale slots (sc[0..14]) and Student-t log_nu
     because Stage-A stores sc and log_nu natively in log space;
  3) Convexity preserves ALL native monotonic sign bounds (>=0, <=0) and ALL retired zero slots (==0.0),
     guaranteeing ``sign_violations == 0`` for every w_warm in [0, 1];
  4) Fail-closed v36.1 passthrough: when ``stage_a_soft_season`` is absent/disabled or either
     `:warm` / `:cool` key is missing, returns exact v36.1 parameters bit-for-bit (max|dP1| == 0.0).
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date
import json
import math
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

import numpy as np

from bayes_basket_target import seb_bayes_p1 as seb_p1

SOFT_SEASON_SCHEMA_V1 = "stage_a_v36_2_soft_season_v1"
EXACT_PROBMIX_MODE = "exact_probmix"
BOUNDARY_EPS = 1e-6
DEFAULT_DECL_K = 3.5
DEFAULT_THERM_K = 0.75
DEFAULT_V36_3_THERM_K = 0.35
DEFAULT_DECL_EQUINOX_DOY = 80.0
DEFAULT_THERM_SD_FLOOR_C = 3.0


def build_station_climatology_from_static_base(static_base_path: Path | str) -> dict[str, list[float]]:
    """Build static station annual (mean_c, sd_c) strictly from frozen <=2026-10-01 2yr base (zero leakage)."""
    doc = json.loads(Path(static_base_path).read_text(encoding="utf-8"))
    out: dict[str, list[float]] = {}
    for st, blk in sorted((doc.get("stations") or {}).items()):
        # Supports both v17_3 (seed_ortho4d_sum) and v17_4 (ecmwf_2yr_x6) static bases
        if "ecmwf_2yr_x6" in blk and blk["ecmwf_2yr_x6"]:
            arr = np.asarray([row[0] for row in blk["ecmwf_2yr_x6"]], dtype=np.float64)
            arr = arr[np.isfinite(arr)]
            if len(arr) >= 20:
                mu = float(np.median(arr))
                sd = max(float(np.std(arr)), DEFAULT_THERM_SD_FLOOR_C)
                out[str(st).upper()] = [round(mu, 3), round(sd, 3)]
                continue
        if "seed_ortho4d_sum" in blk and "seed_counts" in blk:
            n = max(int(blk["seed_counts"][0]), 1)
            mu = float(blk["seed_ortho4d_sum"][0]) / n
            sd = math.sqrt(max(float(blk["seed_ortho4d_sumsq"][0]) / n - mu * mu, DEFAULT_THERM_SD_FLOOR_C ** 2))
            out[str(st).upper()] = [round(mu, 3), round(sd, 3)]
    return out


def compute_soft_warm_weight(
    station_id: str,
    event_date: str,
    p0_mu_c: float,
    station_clim: Mapping[str, Sequence[float]],
    *,
    decl_k: float = DEFAULT_DECL_K,
    therm_k: float = DEFAULT_THERM_K,
) -> float:
    """Return smooth continuous ``w_warm in [0, 1]`` from solar declination + pre-market thermal anomaly."""
    st_u = str(station_id).upper()
    doy = date.fromisoformat(str(event_date)).timetuple().tm_yday
    decl_cool = -math.sin(2.0 * math.pi * (float(doy) - DEFAULT_DECL_EQUINOX_DOY) / 365.25)
    if st_u in seb_p1.SOUTHERN_HEMISPHERE_STATIONS:
        decl_cool = -decl_cool
    clim = station_clim.get(st_u)
    if clim is not None and len(clim) >= 2 and math.isfinite(float(p0_mu_c)):
        med_c = float(clim[0])
        sd_c = max(float(clim[1]), DEFAULT_THERM_SD_FLOOR_C)
        therm_cool = (med_c - float(p0_mu_c)) / sd_c
    else:
        therm_cool = 0.0
    logit_cool = max(-20.0, min(20.0, float(decl_k) * decl_cool + float(therm_k) * therm_cool))
    w_cool = 1.0 / (1.0 + math.exp(-logit_cool))
    return float(1.0 - w_cool)


def interpolate_stage_a_params(
    p_warm: Sequence[float],
    p_cool: Sequence[float],
    w_warm: float,
) -> list[float]:
    """Convex parameter-space interpolation (linear mean + exact log-domain scale & log_nu)."""
    ww = max(0.0, min(1.0, float(w_warm)))
    wc = 1.0 - ww
    return [ww * float(a) + wc * float(b) for a, b in zip(p_warm, p_cool)]


def attach_soft_season_config_to_artifact(
    base_art: Mapping[str, Any],
    station_clim: Mapping[str, Sequence[float]],
    *,
    version_tag: str = "p0_seb_bayes_v36_2_softseason_sbv2",
    decl_k: float = DEFAULT_DECL_K,
    therm_k: float = DEFAULT_THERM_K,
) -> dict[str, Any]:
    """Create a co-existing v36.2 artifact dict without mutating v36.1."""
    out = dict(base_art)
    out["artifact_version"] = version_tag
    out["posterior_version"] = version_tag
    out["stage_a_soft_season"] = {
        "schema": SOFT_SEASON_SCHEMA_V1,
        "enabled": True,
        "decl_k": float(decl_k),
        "therm_k": float(therm_k),
        "equinox_doy": DEFAULT_DECL_EQUINOX_DOY,
        "therm_sd_floor_c": DEFAULT_THERM_SD_FLOOR_C,
        "station_climatology_c": {str(k).upper(): [float(v[0]), float(v[1])] for k, v in sorted(station_clim.items())},
    }
    return out


def attach_exact_probmix_config_to_artifact(
    base_art: Mapping[str, Any],
    station_clim: Mapping[str, Sequence[float]],
    *,
    version_tag: str = "p0_seb_bayes_v36_3_probmix_sbv2",
    decl_k: float = DEFAULT_DECL_K,
    therm_k: float = DEFAULT_V36_3_THERM_K,
) -> dict[str, Any]:
    """Create a co-existing v36.3 Exact ProbMix artifact dict without mutating v36.1/v36.2."""
    out = attach_soft_season_config_to_artifact(
        base_art,
        station_clim if float(therm_k) > 0.0 else {},
        version_tag=version_tag,
        decl_k=decl_k,
        therm_k=therm_k,
    )
    out["stage_a_soft_season"]["mode"] = EXACT_PROBMIX_MODE
    return out


def strip_soft_and_force_season(
    artifact: Mapping[str, Any],
    station_id: str,
    event_date: str,
    evidence_mode: str,
    target_season: str,
) -> dict[str, Any]:
    """Zero-deepcopy shallow artifact view forcing ``{station_id}:{target_season}`` with soft-season stripped."""
    modes = artifact["modes"]
    m_doc = modes[evidence_mode]
    phys_map = m_doc["physics_by_station_season"]
    st_u = str(station_id).strip().upper()
    hard_key = f"{st_u}:{'cool' if seb_p1.is_cool_season(event_date, st_u) else 'warm'}"
    src_key = f"{st_u}:{target_season}"
    new_phys = dict(phys_map)
    new_phys[hard_key] = phys_map[src_key]
    new_m = dict(m_doc)
    new_m["physics_by_station_season"] = new_phys
    new_modes = dict(modes)
    new_modes[evidence_mode] = new_m
    new_art = dict(artifact)
    new_art["modes"] = new_modes
    new_art.pop("stage_a_soft_season", None)
    return new_art


def blend_receipts_exact_probmix(
    res_w: Mapping[str, Any],
    res_c: Mapping[str, Any],
    *,
    w_warm: float,
    ordered_buckets: Sequence[str],
    bucket_intervals_c: Mapping[str, Any],
    p0_mu_c: float,
    artifact_sha256: str,
) -> dict[str, Any]:
    """Exact two-head probability mixture + Law of Total Variance sigma_fut + Axiom-5 SSOT expectation."""
    ww = max(0.0, min(1.0, float(w_warm)))
    wc = 1.0 - ww
    ord_b = list(ordered_buckets)

    p1_w = np.asarray(res_w["probabilities_vec"], dtype=np.float64)
    p1_c = np.asarray(res_c["probabilities_vec"], dtype=np.float64)
    p1_m = np.clip(ww * p1_w + wc * p1_c, 0.0, 1.0)
    p1_sum = float(p1_m.sum())
    if p1_sum > 0.0:
        p1_m /= p1_sum

    ps_w = np.asarray(res_w.get("canonical_pseb_vec") or res_w["probabilities_vec"], dtype=np.float64)
    ps_c = np.asarray(res_c.get("canonical_pseb_vec") or res_c["probabilities_vec"], dtype=np.float64)
    ps_m = np.clip(ww * ps_w + wc * ps_c, 0.0, 1.0)
    ps_sum = float(ps_m.sum())
    if ps_sum > 0.0:
        ps_m /= ps_sum

    mu_w, mu_c = float(res_w["mu_fut_c"]), float(res_c["mu_fut_c"])
    mu_m = ww * mu_w + wc * mu_c

    def _ltv_sigma(key: str) -> float:
        sw, sc = float(res_w[key]), float(res_c[key])
        return math.sqrt(max(1e-12, ww * sw * sw + wc * sc * sc + ww * wc * (mu_w - mu_c) ** 2))

    sig_raw_m = _ltv_sigma("sigma_fut_c")
    sig_eff_m = _ltv_sigma("sigma_fut_eff_c")
    sig_half_m = _ltv_sigma("sigma_fut_half_eff_c")

    t_imp_ssot = seb_p1.compute_discrete_bucket_expectation_c(
        ordered_buckets=ord_b,
        bucket_intervals_c=bucket_intervals_c,
        probabilities_vec=ps_m,
    )
    delta_total = float(t_imp_ssot - float(p0_mu_c))

    out = dict(res_c if ww < 0.5 else res_w)
    out.pop("content_sha256", None)
    out["probabilities"] = {ord_b[i]: float(p1_m[i]) for i in range(len(ord_b))}
    out["probabilities_vec"] = [float(v) for v in p1_m]
    out["canonical_pseb_bucket_probabilities"] = {ord_b[i]: float(ps_m[i]) for i in range(len(ord_b))}
    out["canonical_pseb_vec"] = [float(v) for v in ps_m]
    out["raw_expected_tmax_c"] = float(t_imp_ssot)
    out["expected_tmax_eff_c"] = float(t_imp_ssot)
    out["implied_tmax_c"] = float(t_imp_ssot)
    out["delta_total_c"] = float(delta_total)
    out["mu_fut_c"] = round(mu_m, 10)
    out["mu_fut_eff_c"] = round(mu_m, 10)
    out["mixture_mu_lock_c"] = round(mu_m, 10)
    out["sigma_fut_c"] = round(sig_raw_m, 6)
    out["sigma_fut_eff_c"] = round(sig_eff_m, 10)
    out["sigma_fut_half_eff_c"] = round(sig_half_m, 10)

    b0 = int(out.get("b0_index", 0))
    if 0 <= b0 < len(ps_m):
        out["p_peak_locked"] = round(float(ps_m[b0]), 5)

    for k, nd in (
        ("continuous_censored_tmax_c", 5),
        ("sky_forcing_c", 5),
        ("rad_forcing_c", 5),
        ("wind_forcing_c", 5),
        ("wspd_anom_forcing_c", 5),
        ("upper_air_forcing_c", 5),
        ("shallow_inv_forcing_c", 5),
        ("entrain_forcing_c", 5),
        ("pressure_forcing_c", 5),
        ("w_seb", 5),
        ("lam_lin", 5),
        ("rho_effective", 5),
    ):
        if k in res_w and k in res_c and res_w[k] is not None and res_c[k] is not None:
            out[k] = round(ww * float(res_w[k]) + wc * float(res_c[k]), nd)

    out["artifact_content_sha256"] = str(artifact_sha256 or "")
    out["soft_season_w_warm"] = round(ww, 5)
    out["soft_season_mode"] = EXACT_PROBMIX_MODE
    return seb_p1._seal(out)


_INFER_PARAM_NAMES: frozenset[str] | None = None


def maybe_infer_exact_probmix(infer_fn: Any, raw_locals: Mapping[str, Any]) -> dict[str, Any] | None:
    """Native Exact ProbMix dispatch invoked by ``seb_bayes_p1.infer()``; returns None to fail-closed passthrough."""
    global _INFER_PARAM_NAMES
    if _INFER_PARAM_NAMES is None:
        import inspect
        _INFER_PARAM_NAMES = frozenset(inspect.signature(infer_fn).parameters.keys())

    art = raw_locals.get("artifact")
    w6_cfg = art.get("stage_a_ortho_w6_weather") if isinstance(art, Mapping) else None
    if isinstance(w6_cfg, Mapping) and w6_cfg.get("enabled") is True:
        from . import stage_a_w6_ortho_weather_experts as _w6_wx
        _w6_out = _w6_wx.maybe_infer_w6_4expert_probmix(infer_fn, raw_locals)
        if _w6_out is not None:
            return _w6_out
    ss_cfg = art.get("stage_a_soft_season") if isinstance(art, Mapping) else None
    if not isinstance(ss_cfg, Mapping) or ss_cfg.get("enabled") is not True or ss_cfg.get("mode") != EXACT_PROBMIX_MODE:
        return None
    st_u = str(raw_locals.get("station_id") or "").strip().upper()
    ev_date = str(raw_locals.get("event_date") or "")
    ev_mode = str(raw_locals.get("evidence_mode") or "")
    p0_mu = raw_locals.get("p0_mu_c")
    if not st_u or not ev_date or ev_mode not in seb_p1.EVIDENCE_MODES or p0_mu is None or not math.isfinite(float(p0_mu)):
        return None
    modes = art.get("modes") or {}
    m_doc = modes.get(ev_mode)
    if not isinstance(m_doc, Mapping):
        return None
    phys_map = m_doc.get("physics_by_station_season") or {}
    pw = phys_map.get(f"{st_u}:warm")
    pc = phys_map.get(f"{st_u}:cool")
    if pw is None or pc is None or len(pw) != len(pc):
        return None

    w_warm = compute_soft_warm_weight(
        st_u,
        ev_date,
        float(p0_mu),
        ss_cfg.get("station_climatology_c") or {},
        decl_k=float(ss_cfg.get("decl_k", DEFAULT_DECL_K)),
        therm_k=float(ss_cfg.get("therm_k", DEFAULT_V36_3_THERM_K)),
    )
    art_sha = str(art.get("content_sha256") or "")
    base_kw = {k: raw_locals[k] for k in _INFER_PARAM_NAMES if k in raw_locals}

    if w_warm <= BOUNDARY_EPS:
        kw_c = dict(base_kw)
        kw_c["artifact"] = strip_soft_and_force_season(art, st_u, ev_date, ev_mode, "cool")
        res = dict(infer_fn(**kw_c))
        res.pop("content_sha256", None)
        res["artifact_content_sha256"] = art_sha
        res["soft_season_w_warm"] = round(w_warm, 5)
        res["soft_season_mode"] = EXACT_PROBMIX_MODE
        return seb_p1._seal(res)
    if w_warm >= 1.0 - BOUNDARY_EPS:
        kw_w = dict(base_kw)
        kw_w["artifact"] = strip_soft_and_force_season(art, st_u, ev_date, ev_mode, "warm")
        res = dict(infer_fn(**kw_w))
        res.pop("content_sha256", None)
        res["artifact_content_sha256"] = art_sha
        res["soft_season_w_warm"] = round(w_warm, 5)
        res["soft_season_mode"] = EXACT_PROBMIX_MODE
        return seb_p1._seal(res)

    kw_w = dict(base_kw)
    kw_w["artifact"] = strip_soft_and_force_season(art, st_u, ev_date, ev_mode, "warm")
    res_w = infer_fn(**kw_w)

    kw_c = dict(base_kw)
    kw_c["artifact"] = strip_soft_and_force_season(art, st_u, ev_date, ev_mode, "cool")
    res_c = infer_fn(**kw_c)

    return blend_receipts_exact_probmix(
        res_w,
        res_c,
        w_warm=w_warm,
        ordered_buckets=list(base_kw["ordered_buckets"]),
        bucket_intervals_c=base_kw["bucket_intervals_c"],
        p0_mu_c=float(p0_mu),
        artifact_sha256=art_sha,
    )


def check_interpolated_vec_sign_violations(
    vec: Sequence[float],
    *,
    evidence_mode: str,
    base_art: Mapping[str, Any],
) -> tuple[int, int]:
    """Verify exact Stage-A monotonic sign bounds & retired-slot zeros on an interpolated parameter vector."""
    n_sign_bad = 0
    n_ret_bad = 0
    # a1 >= 0
    if float(vec[1]) < -1e-9:
        n_sign_bad += 1
    # Check v19/v34 retired mean slots & SAT slots in METAR_ONLY_NO_SAT
    frozen_mean = set(seb_p1.V19_RETIRED_MEAN_SLOTS) | set(seb_p1.V34_FULL_SAT_RETIRED_MEAN_SLOTS)
    if evidence_mode == "METAR_ONLY_NO_SAT":
        frozen_mean |= set(seb_p1.METAR_ONLY_SAT_MEAN_SLOTS)
    for j in frozen_mean:
        if abs(float(vec[4 + j])) > 1e-12:
            n_ret_bad += 1
    # Retired scale slots (v22 + v34)
    frozen_sc = set(seb_p1.V22_RETIRED_SCALE_SLOTS) | set(seb_p1.V34_FULL_SAT_RETIRED_SCALE_SLOTS)
    for k in frozen_sc:
        if abs(float(vec[33 + k])) > 1e-12:
            n_ret_bad += 1
    # Check mean slot sign bounds from V22_THETA_SIGN_BOUNDS / V19
    bounds = getattr(seb_p1, "V22_THETA_SIGN_BOUNDS", None) or getattr(seb_p1, "V19_THETA_SIGN_BOUNDS", {})
    if isinstance(bounds, Mapping):
        for j, (lo, hi) in bounds.items():
            v = float(vec[4 + int(j)])
            if (lo is not None and v < float(lo) - 1e-9) or (hi is not None and v > float(hi) + 1e-9):
                n_sign_bad += 1
    return n_sign_bad, n_ret_bad


@contextmanager
def soft_season_infer_hook(enabled: bool = True) -> Iterator[dict[str, int]]:
    """In-memory zero-main-repo-edit hook applying Stage-A v36.2 parameter-space soft-season inside seb_p1.infer."""
    stats = {"calls": 0, "soft_applied": 0, "passthrough": 0}
    if not enabled:
        yield stats
        return
    orig_infer = seb_p1.infer

    def _wrapped_infer(*args: Any, **kwargs: Any) -> dict[str, Any]:
        stats["calls"] += 1
        art = kwargs.get("artifact")
        ss_cfg = art.get("stage_a_soft_season") if isinstance(art, Mapping) else None
        if not isinstance(ss_cfg, Mapping) or not ss_cfg.get("enabled"):
            stats["passthrough"] += 1
            return orig_infer(*args, **kwargs)
        st_u = str(kwargs.get("station_id") or "").upper()
        ev_date = str(kwargs.get("event_date") or "")
        ev_mode = str(kwargs.get("evidence_mode") or "FULL_SAT")
        p0_mu = kwargs.get("p0_mu_c")
        if not st_u or not ev_date or p0_mu is None or not math.isfinite(float(p0_mu)):
            stats["passthrough"] += 1
            return orig_infer(*args, **kwargs)
        modes = art.get("modes") or {}
        m_doc = modes.get(ev_mode)
        if not isinstance(m_doc, Mapping):
            stats["passthrough"] += 1
            return orig_infer(*args, **kwargs)
        phys_map = m_doc.get("physics_by_station_season") or {}
        pw = phys_map.get(f"{st_u}:warm")
        pc = phys_map.get(f"{st_u}:cool")
        if pw is None or pc is None or len(pw) != len(pc):
            stats["passthrough"] += 1
            return orig_infer(*args, **kwargs)

        w_warm = compute_soft_warm_weight(
            st_u, ev_date, float(p0_mu), ss_cfg.get("station_climatology_c") or {},
            decl_k=float(ss_cfg.get("decl_k", DEFAULT_DECL_K)),
            therm_k=float(ss_cfg.get("therm_k", DEFAULT_THERM_K)),
        )
        p_soft = interpolate_stage_a_params(pw, pc, w_warm)
        cool_flag = seb_p1.is_cool_season(ev_date, st_u)
        s_key = f"{st_u}:{'cool' if cool_flag else 'warm'}"

        # Lightweight shallow override (ZERO deepcopy!)
        new_phys = dict(phys_map)
        new_phys[s_key] = p_soft
        new_m = dict(m_doc)
        new_m["physics_by_station_season"] = new_phys
        new_modes = dict(modes)
        new_modes[ev_mode] = new_m
        new_art = dict(art)
        new_art["modes"] = new_modes
        new_art.pop("stage_a_soft_season", None)

        kw2 = dict(kwargs)
        kw2["artifact"] = new_art
        stats["soft_applied"] += 1
        res = orig_infer(*args, **kw2)
        if isinstance(res, dict):
            res["soft_season_w_warm"] = round(w_warm, 5)
        return res

    seb_p1.infer = _wrapped_infer  # type: ignore[assignment]
    try:
        yield stats
    finally:
        seb_p1.infer = orig_infer  # type: ignore[assignment]
