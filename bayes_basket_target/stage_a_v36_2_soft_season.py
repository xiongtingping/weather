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
DEFAULT_DECL_K = 3.5
DEFAULT_THERM_K = 0.75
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
