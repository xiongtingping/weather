#!/usr/bin/env python3
"""Decoupled Runtime Stage-B Overlay, Pointer Resolution & 16-DOF Bounded Causal Fitter.

Separates Stage-B (`P0 x P_seb_cal -> P1` pure probability/CDF fusion: `s3[0..10]` +
`stage_b_v2_params`, 16 bounded physical parameters with `s3[3] == 0.0` retired) from the
sealed 2-year Stage-A physical kernel (`config/artifacts/p0_seb_bayes_vXX.json`), while
keeping Stage-A's standalone fine-grid temperature calibration `d3_temp_params` inside Stage-A.

Key invariants:
  1. Pure-probability interface: consumes ONLY `(x0, dx, w_bin, F_u_experts, expert_weights,
     shi, p0_L, mu0_L, sig0_L, k_cnt, live_mask, b0, n_live, tau, g_pk)` — ZERO physical
     feature leakage (`正交铁律 #2`).
  2. Invariant `P_seb_cal`: because `d3_temp_params` stays in Stage-A, Stage-B refits NEVER
     alter `canonical_pseb_vec`, `raw_expected_tmax_c`, `implied_tmax_c`, `delta_total_c`,
     or T8 °C channel ledgers.
  3. Anti-cross-contamination (`bound_stage_a_sha256`): a decoupled `stage_b_fit_v1.json`
     only applies when its `bound_stage_a_sha256` matches the active Stage-A artifact's
     `content_sha256`; on Stage-A version upgrade before Stage-B refits, serving falls back
     in <5 us to Stage-A's built-in baseline Stage-B with zero interruption.
  4. Strict `< day` walk-forward OOS gate: `verdict == "PASS"` requires rolling OOS `P1`
     LogLoss improvement (`delta_p1_ll_bps <= 0.0`), non-degraded calibration (`delta_ece_bps <= 15.0`),
     and 5-cluster `G2-Cluster` veto compliance (`max_cluster5_delta_p1_ll_bps <= 10.0`, i.e. `+0.0010` nats).
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.optimize import minimize

from . import seb_bayes_p1 as seb_p1
from . import stage_b_serial_pchip as sbp
from .contracts import ContractError

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_NWP_DIR = ROOT / "data" / "runtime" / "bayes_basket_target_nwp"
DEFAULT_STAGE_B_FIT_PATH = RUNTIME_NWP_DIR / "stage_b_fit_v1.json"
DEFAULT_STAGE_B_POINTER_PATH = RUNTIME_NWP_DIR / "stage_b_active_pointer.json"

STAGE_B_FIT_SCHEMA = "seb_stage_b_decoupled_fit_v1"
STAGE_B_POINTER_SCHEMA = "seb_stage_b_active_pointer_v1"

CLUSTERS_5: tuple[str, ...] = (
    "C1_COAST",
    "C2_BASIN",
    "C3_HIGHLAND",
    "C4_HIGHLAT",
    "C5_DRYLINE_MONSOON",
)

# 16 active full-fusion Stage-B parameters (s3[3] is permanently retired == 0.0;
# D3 fine-grid standalone calibration remains locked inside Stage-A).
THETA_16_NAMES: tuple[str, ...] = (
    "s3_0_w_intercept",
    "s3_1_w_tau",
    "s3_2_w_gpk",
    "s3_4_fs_log_g0",
    "delta_s3_4_mo_log_g0",
    "s3_5_log_g_rem",
    "s3_6_log_g_taurem",
    "s3_7_log_g_remls0",
    "s3_8_log_g_dis",
    "s3_9_shift_c",
    "s3_10_lam_logit",
    "kappa_prec",
    "alpha_decay",
    "c_temp_mis",
    "gamma_p0",
    "gamma_pseb",
)

# Native monotone physical bounds enforced directly inside L-BFGS-B (`正交铁律 #6`)
THETA_16_BOUNDS: tuple[tuple[float, float], ...] = (
    (-3.00, 2.00),   # 0: s3[0] morning baseline logit weight
    (0.00, 4.00),    # 1: s3[1] >= 0 monotone diurnal progress slope
    (0.00, 6.00),    # 2: s3[2] >= 0 peak-proximity gate boost
    (-1.00, 0.40),   # 3: s3_fs[4] FULL_SAT baseline outer log_g
    (0.00, 0.50),    # 4: s3_mo[4] - s3_fs[4] >= 0 (METAR_ONLY never sharper than FULL_SAT)
    (-0.60, 1.00),   # 5: s3[5] rem linear log_g slope
    (-0.60, 1.00),   # 6: s3[6] tau*rem midday parabolic log_g term
    (-0.40, 0.80),   # 7: s3[7] rem*log(sig0/sig_ref) prior-width coupling
    (0.00, 0.60),    # 8: s3[8] >= 0 disagreement broadening slope
    (0.00, 1.00),    # 9: s3[9] in [0, 1] PCHIP location shift fraction
    (-4.00, 1.50),   # 10: s3[10] linear mixture tail-protection logit
    (0.00, 2.00),    # 11: kappa_prec >= 0 morning Bayesian precision restoration
    (0.00, 1.50),    # 12: alpha_decay >= 0 midday mismatch prior decay
    (0.00, 1.50),    # 13: c_temp_mis >= 0 paired disagreement temperature cushion
    (0.70, 1.35),    # 14: gamma_p0 P0 log-odds exponent
    (0.70, 1.35),    # 15: gamma_pseb P_seb log-odds exponent
)

# Anisotropic Empirical-Bayes prior standard deviations around Stage-A's sealed baseline theta_0.
# Prevents collinearity drift (e.g. log_g vs gamma_p0/gamma_pseb) and tail over-softening on
# 60-75d rolling windows while allowing genuine calibration shifts to express cleanly.
DEFAULT_PRIOR_SD_16: np.ndarray = np.array(
    [
        0.22,  # s3_0_w_intercept
        0.22,  # s3_1_w_tau
        0.35,  # s3_2_w_gpk
        0.14,  # s3_4_fs_log_g0
        0.12,  # delta_s3_4_mo_log_g0
        0.14,  # s3_5_log_g_rem
        0.14,  # s3_6_log_g_taurem
        0.10,  # s3_7_log_g_remls0
        0.06,  # s3_8_log_g_dis
        0.14,  # s3_9_shift_c
        0.25,  # s3_10_lam_logit
        0.22,  # kappa_prec
        0.08,  # alpha_decay
        0.14,  # c_temp_mis
        0.07,  # gamma_p0
        0.07,  # gamma_pseb
    ],
    dtype=np.float64,
)

# G2-Cluster veto threshold (+0.0010 nats == +10.0 bps) and ECE drift guard (+15.0 bps)
MAX_CLUSTER5_REGRESSION_BPS: float = 10.0
MAX_ECE_DRIFT_BPS: float = 15.0

# In-process mtime cache for <5us hot-path resolution
_OVERLAY_CACHE: dict[str, Any] = {
    "ptr_path": "",
    "ptr_mtime_ns": -1,
    "fit_path": "",
    "fit_mtime_ns": -1,
    "fit_doc": None,
}


def clear_stage_b_runtime_cache() -> None:
    _OVERLAY_CACHE.update(
        {
            "ptr_path": "",
            "ptr_mtime_ns": -1,
            "fit_path": "",
            "fit_mtime_ns": -1,
            "fit_doc": None,
        }
    )


def canonical_stage_b_sha256(payload: Mapping[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "content_sha256"}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def seal_stage_b_fit_doc(payload: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in payload.items() if k != "content_sha256"}
    out["content_sha256"] = canonical_stage_b_sha256(out)
    return out


def clamp_theta16(theta: Sequence[float]) -> np.ndarray:
    if len(theta) != len(THETA_16_NAMES):
        raise ValueError(f"stage_b_theta16_dim_invalid:{len(theta)}")
    out = np.empty(len(THETA_16_NAMES), dtype=np.float64)
    for i, (val, (lo, hi)) in enumerate(zip(theta, THETA_16_BOUNDS)):
        vf = float(val)
        if not math.isfinite(vf):
            raise ValueError(f"stage_b_theta16_nonfinite:{THETA_16_NAMES[i]}")
        out[i] = max(float(lo), min(float(hi), vf))
    return out


def extract_baseline_theta16_from_stage_a(artifact: Mapping[str, Any]) -> np.ndarray:
    """Extract the 16-parameter baseline Stage-B vector `theta_0` from a sealed Stage-A artifact."""
    modes = artifact.get("modes") or {}
    s3_fs = [float(v) for v in modes["FULL_SAT"]["pooling_s3_global"]]
    s3_mo = [float(v) for v in modes["METAR_ONLY_NO_SAT"]["pooling_s3_global"]]
    sbv2 = seb_p1.extract_stage_b_v2_params(artifact) or {
        "kappa_prec": 0.0,
        "alpha_decay": 0.0,
        "c_temp_mis": 0.0,
        "gamma_p0": 1.0,
        "gamma_pseb": 1.0,
    }
    raw = [
        s3_fs[0],
        max(0.0, s3_fs[1]),
        max(0.0, s3_fs[2]),
        s3_fs[4],
        max(0.0, s3_mo[4] - s3_fs[4]),
        s3_fs[5],
        s3_fs[6],
        s3_fs[7],
        max(0.0, s3_fs[8]),
        max(0.0, min(1.0, s3_fs[9])),
        s3_fs[10],
        max(0.0, float(sbv2.get("kappa_prec", 0.0))),
        max(0.0, float(sbv2.get("alpha_decay", 0.0))),
        max(0.0, float(sbv2.get("c_temp_mis", 0.5))),
        float(sbv2.get("gamma_p0", 1.0)),
        float(sbv2.get("gamma_pseb", 1.0)),
    ]
    return clamp_theta16(raw)


def unpack_theta16(
    theta: Sequence[float],
    *,
    template_sbv2: Mapping[str, Any] | None = None,
) -> tuple[list[float], list[float], dict[str, Any]]:
    """Unpack `theta_16` into `(s3_fs_11, s3_mo_11, stage_b_v2_params)` with `s3[3] == 0.0`."""
    t = [float(v) for v in theta]
    if len(t) != len(THETA_16_NAMES):
        raise ValueError(f"stage_b_theta16_dim_invalid:{len(t)}")
    s3_4_fs = t[3]
    s3_4_mo = t[3] + max(0.0, t[4])
    s3_fs = [
        t[0],
        max(0.0, t[1]),
        max(0.0, t[2]),
        0.0,  # retired_pool_slots = [3]
        s3_4_fs,
        t[5],
        t[6],
        t[7],
        max(0.0, t[8]),
        t[9],
        t[10],
    ]
    s3_mo = list(s3_fs)
    s3_mo[4] = s3_4_mo

    base_v2 = dict(template_sbv2 or {})
    sbv2 = {
        "kappa_prec": max(0.0, t[11]),
        "beta_prec": float(base_v2.get("beta_prec", 0.0)),
        "q_prec": float(base_v2.get("q_prec", 2.0)),
        "alpha_decay": max(0.0, t[12]),
        "p_tau": float(base_v2.get("p_tau", 2.0)),
        "c_temp_mis": max(0.0, t[13]),
        "mismatch_source": str(
            base_v2.get("mismatch_source", seb_p1.STAGE_B_V2_REQUIRED_MISMATCH_SOURCE)
        ),
        "sigma_joint_floor_c": float(base_v2.get("sigma_joint_floor_c", 0.35)),
        "gamma_p0": t[14],
        "gamma_pseb": t[15],
    }
    return s3_fs, s3_mo, sbv2


def validate_stage_b_fit_artifact(
    doc: Mapping[str, Any],
    *,
    expected_stage_a_sha256: str | None = None,
    require_pass_verdict: bool = True,
) -> dict[str, Any]:
    """Validate a decoupled `stage_b_fit_v1.json` runtime artifact (raises `ContractError` on failure)."""
    if not isinstance(doc, Mapping) or doc.get("schema") != STAGE_B_FIT_SCHEMA:
        raise ContractError("stage_b_fit_schema_invalid")
    got_sha = str(doc.get("content_sha256") or "")
    exp_doc_sha = canonical_stage_b_sha256(doc)
    if not got_sha or got_sha != exp_doc_sha:
        raise ContractError("stage_b_fit_content_sha256_mismatch")

    bound_sa_sha = str(doc.get("bound_stage_a_sha256") or "").strip()
    if len(bound_sa_sha) != 64:
        raise ContractError("stage_b_fit_bound_stage_a_sha256_invalid")
    if expected_stage_a_sha256 and bound_sa_sha != str(expected_stage_a_sha256):
        raise ContractError("stage_b_fit_stage_a_sha256_mismatch")

    names = doc.get("parameter_names")
    theta = doc.get("theta_16")
    if list(names or ()) != list(THETA_16_NAMES):
        raise ContractError("stage_b_fit_parameter_names_invalid")
    if not isinstance(theta, Sequence) or len(theta) != len(THETA_16_NAMES):
        raise ContractError("stage_b_fit_theta16_dim_invalid")
    for idx, (val, (lo, hi)) in enumerate(zip(theta, THETA_16_BOUNDS)):
        try:
            vf = float(val)
        except (TypeError, ValueError) as exc:
            raise ContractError(f"stage_b_fit_theta_nonfinite:{idx}") from exc
        if not math.isfinite(vf) or vf < lo - 1e-6 or vf > hi + 1e-6:
            raise ContractError(f"stage_b_fit_theta_out_of_bounds:{THETA_16_NAMES[idx]}:{vf}")

    modes = doc.get("modes")
    if not isinstance(modes, Mapping):
        raise ContractError("stage_b_fit_modes_missing")
    for mode_name in seb_p1.EVIDENCE_MODES:
        md = modes.get(mode_name)
        if not isinstance(md, Mapping):
            raise ContractError(f"stage_b_fit_mode_missing:{mode_name}")
        s3_vec = md.get("pooling_s3_global")
        if not isinstance(s3_vec, Sequence) or len(s3_vec) != seb_p1.N_POOL_S3_V11:
            raise ContractError(f"stage_b_fit_s3_dim_invalid:{mode_name}")
        s3_f = [float(x) for x in s3_vec]
        if any(not math.isfinite(x) for x in s3_f):
            raise ContractError(f"stage_b_fit_s3_nonfinite:{mode_name}")
        if abs(s3_f[3]) > 1e-12:
            raise ContractError(f"stage_b_fit_retired_slot3_nonzero:{mode_name}")
        if s3_f[1] < -1e-9 or s3_f[2] < -1e-9 or s3_f[8] < -1e-9:
            raise ContractError(f"stage_b_fit_s3_monotone_sign_violation:{mode_name}")
    if float(modes["METAR_ONLY_NO_SAT"]["pooling_s3_global"][4]) + 1e-9 < float(
        modes["FULL_SAT"]["pooling_s3_global"][4]
    ):
        raise ContractError("stage_b_fit_mo_sharper_than_fs_violation")

    # Reuse canonical Stage-B v2 validator from seb_bayes_p1
    seb_p1.extract_stage_b_v2_params({"stage_b_v2_params": doc.get("stage_b_v2_params")})

    wf = doc.get("walk_forward_gate")
    if not isinstance(wf, Mapping):
        raise ContractError("stage_b_fit_walk_forward_gate_missing")
    if require_pass_verdict and str(wf.get("verdict") or "") != "PASS":
        raise ContractError(f"stage_b_fit_verdict_not_pass:{wf.get('verdict')}")
    if require_pass_verdict and float(wf.get("max_cluster5_delta_p1_ll_bps", 999.0)) > MAX_CLUSTER5_REGRESSION_BPS + 1e-6:
        raise ContractError("stage_b_fit_cluster5_veto_exceeded")
    return dict(doc)


def resolve_active_stage_b_fit(
    stage_a_artifact: Mapping[str, Any],
    *,
    pointer_path: Path | str | None = None,
    explicit_fit_path: Path | str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Resolve active decoupled Stage-B fit artifact bound to `stage_a_artifact["content_sha256"]`.

    Precedence:
      1. `explicit_fit_path` argument (if provided).
      2. `PM_STAGE_B_FIT_PATH` environment variable (`"OFF"` / `"0"` forces baseline Stage-A fallback).
      3. Atomic pointer `data/runtime/bayes_basket_target_nwp/stage_b_active_pointer.json` when
         `enabled == True`.
      4. When pointer is absent, disabled, or `bound_stage_a_sha256` does not match the active
         Stage-A artifact (e.g. immediately after a Stage-A upgrade before Stage-B refits),
         returns `(None, reason)` so callers seamlessly use Stage-A's built-in baseline Stage-B.
    """
    sa_sha = str(stage_a_artifact.get("content_sha256") or "").strip()
    env_val = (os.environ.get("PM_STAGE_B_FIT_PATH") or "").strip()
    if explicit_fit_path is None and env_val.upper() in {"0", "OFF", "FALSE", "DISABLED", "NONE"}:
        return None, "disabled_by_env"

    target_fit_path: Path | None = None
    ptr_file: Path | None = None
    ptr_mtime_ns = -1

    if explicit_fit_path is not None:
        target_fit_path = Path(explicit_fit_path)
    elif env_val:
        target_fit_path = Path(env_val)
    else:
        ptr_file = Path(pointer_path) if pointer_path is not None else DEFAULT_STAGE_B_POINTER_PATH
        if not ptr_file.is_file():
            return None, "pointer_absent"
        try:
            ptr_st = ptr_file.stat()
            ptr_mtime_ns = int(ptr_st.st_mtime_ns)
            ptr_doc = json.loads(ptr_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, "pointer_unreadable"
        if not isinstance(ptr_doc, Mapping) or ptr_doc.get("schema") != STAGE_B_POINTER_SCHEMA:
            return None, "pointer_schema_invalid"
        if ptr_doc.get("enabled") is not True:
            return None, "pointer_disabled"
        raw_art = str(ptr_doc.get("artifact_path") or "").strip()
        if not raw_art:
            return None, "pointer_artifact_path_empty"
        cand = Path(raw_art)
        target_fit_path = cand if cand.is_absolute() else (ROOT / cand)

    if target_fit_path is None or not target_fit_path.is_file():
        return None, "fit_artifact_missing"

    try:
        fit_st = target_fit_path.stat()
        fit_mtime_ns = int(fit_st.st_mtime_ns)
    except OSError:
        return None, "fit_artifact_stat_failed"

    fit_key = str(target_fit_path.resolve())
    ptr_key = str(ptr_file.resolve()) if ptr_file is not None else ""
    if (
        _OVERLAY_CACHE["fit_doc"] is not None
        and _OVERLAY_CACHE["fit_path"] == fit_key
        and _OVERLAY_CACHE["fit_mtime_ns"] == fit_mtime_ns
        and _OVERLAY_CACHE["ptr_path"] == ptr_key
        and _OVERLAY_CACHE["ptr_mtime_ns"] == ptr_mtime_ns
    ):
        cached_doc = _OVERLAY_CACHE["fit_doc"]
    else:
        try:
            raw_doc = json.loads(target_fit_path.read_text(encoding="utf-8"))
            cached_doc = validate_stage_b_fit_artifact(raw_doc, require_pass_verdict=True)
        except (OSError, ValueError, ContractError) as exc:
            return None, f"fit_artifact_invalid:{exc}"
        _OVERLAY_CACHE.update(
            {
                "ptr_path": ptr_key,
                "ptr_mtime_ns": ptr_mtime_ns,
                "fit_path": fit_key,
                "fit_mtime_ns": fit_mtime_ns,
                "fit_doc": cached_doc,
            }
        )

    if sa_sha and str(cached_doc.get("bound_stage_a_sha256") or "") != sa_sha:
        return None, "stage_a_sha256_mismatch_fallback"
    return dict(cached_doc), "active_decoupled_stage_b"


def apply_stage_b_fit_to_artifact(
    stage_a_artifact: Mapping[str, Any],
    stage_b_fit_doc: Mapping[str, Any],
) -> dict[str, Any]:
    """Return a non-mutating shallow view of `stage_a_artifact` with decoupled Stage-B overlaid.

    Preserves `stage_a_artifact["content_sha256"]` for existing `mos_bayes_runtime` Stage-A
    contract checks while stamping `decoupled_stage_b_sha256` and `decoupled_stage_b_meta`
    so downstream receipts, dashboards, and L2 panel sync track Stage-B updates cleanly.
    """
    validated = validate_stage_b_fit_artifact(
        stage_b_fit_doc,
        expected_stage_a_sha256=str(stage_a_artifact.get("content_sha256") or "") or None,
        require_pass_verdict=False,
    )
    new_modes: dict[str, Any] = {}
    src_modes = stage_a_artifact.get("modes") or {}
    fit_modes = validated["modes"]
    for mode_name, mode_doc in src_modes.items():
        nm = dict(mode_doc)
        if mode_name in fit_modes:
            fm = fit_modes[mode_name]
            nm["pooling_s3_global"] = [float(x) for x in fm["pooling_s3_global"]]
            if "stage_b_s_nar" in fm:
                nm["stage_b_s_nar"] = float(fm["stage_b_s_nar"])
            if "stage_b_s_ent" in fm:
                nm["stage_b_s_ent"] = float(fm["stage_b_s_ent"])
        new_modes[mode_name] = nm

    out = dict(stage_a_artifact)
    out.pop("content_sha256", None)
    out["base_stage_a_content_sha256"] = str(stage_a_artifact.get("content_sha256") or "")
    out["modes"] = new_modes
    out["stage_b_v2_params"] = dict(validated["stage_b_v2_params"])
    out["decoupled_stage_b_sha256"] = str(validated["content_sha256"])
    out["decoupled_stage_b_meta"] = {
        "schema": STAGE_B_FIT_SCHEMA,
        "content_sha256": str(validated["content_sha256"]),
        "bound_stage_a_sha256": str(validated["bound_stage_a_sha256"]),
        "fitted_at_utc": str(validated.get("fitted_at_utc") or ""),
        "train_start_day": str(validated.get("train_start_day") or ""),
        "train_end_day": str(validated.get("train_end_day") or ""),
        "n_days": int(validated.get("n_days") or 0),
        "n_frames": int(validated.get("n_frames") or 0),
    }
    return seb_p1._seal(out)


def maybe_overlay_active_stage_b(
    stage_a_artifact: Mapping[str, Any],
    *,
    pointer_path: Path | str | None = None,
    explicit_fit_path: Path | str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve and apply decoupled Stage-B when active & matched; otherwise return baseline Stage-A untouched."""
    fit_doc, status = resolve_active_stage_b_fit(
        stage_a_artifact,
        pointer_path=pointer_path,
        explicit_fit_path=explicit_fit_path,
    )
    if fit_doc is None:
        return dict(stage_a_artifact), {
            "active": False,
            "status": status,
            "stage_b_sha256": "",
        }
    overlaid = apply_stage_b_fit_to_artifact(stage_a_artifact, fit_doc)
    return overlaid, {
        "active": True,
        "status": status,
        "stage_b_sha256": str(fit_doc["content_sha256"]),
        "train_window": f"{fit_doc.get('train_start_day')}..{fit_doc.get('train_end_day')}",
    }


def write_stage_b_active_pointer(
    *,
    fit_artifact_path: Path | str = DEFAULT_STAGE_B_FIT_PATH,
    pointer_path: Path | str = DEFAULT_STAGE_B_POINTER_PATH,
    enabled: bool = True,
    note: str = "",
) -> dict[str, Any]:
    """Atomically write or toggle `stage_b_active_pointer.json` after validating target fit artifact."""
    fit_p = Path(fit_artifact_path)
    if not fit_p.is_absolute():
        fit_p = (ROOT / fit_p).resolve()
    fit_doc = validate_stage_b_fit_artifact(
        json.loads(fit_p.read_text(encoding="utf-8")),
        require_pass_verdict=bool(enabled),
    )
    try:
        rel_str = str(fit_p.relative_to(ROOT))
    except ValueError:
        rel_str = str(fit_p)
    ptr_p = Path(pointer_path)
    ptr_p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": STAGE_B_POINTER_SCHEMA,
        "enabled": bool(enabled),
        "artifact_path": rel_str,
        "stage_b_content_sha256": str(fit_doc["content_sha256"]),
        "bound_stage_a_sha256": str(fit_doc["bound_stage_a_sha256"]),
        "bound_stage_a_version": str(fit_doc.get("bound_stage_a_version") or ""),
        "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "note": str(note),
    }
    tmp_p = ptr_p.with_suffix(".json.tmp")
    tmp_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    tmp_p.replace(ptr_p)
    _OVERLAY_CACHE["ptr_mtime_ns"] = -1
    return payload


# =============================================================================
# Pure-NumPy Vectorized N-Expert Stage-B Preparation, Forward Pass & 16-DOF Fit
# =============================================================================

def compute_bucket_midpoints_batch(shi: np.ndarray, k_cnt: np.ndarray, w_bin: np.ndarray) -> np.ndarray:
    n_rows, k_max = shi.shape
    mid = np.zeros((n_rows, k_max), dtype=np.float64)
    mid[:, 0] = shi[:, 0] - 0.5 * w_bin
    for k in range(1, k_max):
        mid[:, k] = 0.5 * (shi[:, k - 1] + shi[:, k])
    idx_n = np.arange(n_rows)
    last_k = np.maximum(1, k_cnt - 1)
    mid[idx_n, last_k] = shi[idx_n, last_k - 1] + 0.5 * w_bin
    return mid


def prep_expert_d3_matrix(
    bg: Mapping[str, np.ndarray],
    idx: np.ndarray,
    Fu_2d: np.ndarray,
    d3_params: Sequence[float] | None,
    *,
    c_nar: float = sbp.D3_CNAR_DEFAULT,
    floor: float = seb_p1.PROBABILITY_FLOOR,
) -> dict[str, np.ndarray]:
    """Precompute Stage-A standalone D3-calibrated CDF & slopes for one expert head across `idx`."""
    x0 = np.asarray(bg["x0"][idx], dtype=np.float64)
    dx = np.asarray(bg["dx"][idx], dtype=np.float64)
    wb = np.asarray(bg["w_bin"][idx], dtype=np.float64)
    shi = np.asarray(bg["shi"][idx], dtype=np.float64)
    p0_L = np.asarray(bg["p0_L"][idx], dtype=np.float64)
    mu0_L = np.asarray(bg["mu0_L"][idx], dtype=np.float64)
    sig0_L = np.asarray(bg["sig0_L"][idx], dtype=np.float64)
    kc = np.asarray(bg["k_cnt"][idx], dtype=np.int64)
    lm = np.asarray(bg["lm"][idx], dtype=bool)
    b0 = np.asarray(bg["b0"][idx], dtype=np.int64)
    nl = np.asarray(bg["n_live"][idx], dtype=np.int64)
    tv = np.asarray(bg["tv"][idx], dtype=np.float64)
    gpk = np.asarray(bg["g_pk"][idx], dtype=np.float64)
    wi = np.asarray(bg["wi"][idx], dtype=np.int64)

    Fu_f64 = np.maximum.accumulate(np.clip(np.asarray(Fu_2d, dtype=np.float64), 0.0, 1.0), axis=1)
    if d3_params is not None and len(d3_params) == 3:
        F_cal, mu_cal, sig_cal, inv_t_eff = sbp.apply_d3_temp_fine_cdf_narrow(
            x0, dx, Fu_f64, wb, [float(v) for v in d3_params], tv, c_nar=float(c_nar)
        )
    else:
        _, _, mu_cal, sig_cal = sbp.fine_cdf_to_density_mean_sd(x0, dx, Fu_f64)
        F_cal = Fu_f64
        inv_t_eff = np.ones(len(x0), dtype=np.float64)

    sl_cal = sbp.pchip_precompute_slopes(F_cal)
    ps_unsh = sbp.extract_market_pseb_from_cdf(x0, dx, F_cal, shi, kc, lm, b0, nl, floor=0.0, slopes=sl_cal)
    ps_cal = sbp.apply_floor_live(ps_unsh, lm, nl, floor=float(floor))
    mid = compute_bucket_midpoints_batch(shi, kc, wb)
    e_pseb_live = np.sum(np.where(lm, ps_unsh, 0.0) * mid, axis=1)

    rem = np.maximum(0.0, 1.0 - tv)
    s0_v = np.maximum(sig0_L, 0.0)
    ss_v = np.maximum(sig_cal, 0.0)
    s0_fl = np.maximum(s0_v, seb_p1.STAGE_B_V2_SIG0_FLOOR_C)
    ss_fl = np.maximum(ss_v, seb_p1.STAGE_B_V2_SIG0_FLOOR_C)
    ls0 = np.clip(
        np.log(s0_fl / seb_p1.STAGE_B_V2_SIG0_REF_C),
        seb_p1.STAGE_B_V2_LOG_SIG0_LO,
        seb_p1.STAGE_B_V2_LOG_SIG0_HI,
    )
    diff_live = mu_cal - mu0_L
    dis_f = np.minimum(seb_p1.STAGE_B_V2_DIS_CAP_C, np.abs(diff_live))
    r_var = np.minimum(1.0, (s0_fl / ss_fl) ** 2)
    log_p0 = np.where(lm, np.log(np.maximum(p0_L, seb_p1.STAGE_B_V2_EPS_PROB)), seb_p1.STAGE_B_V2_NEG_INF_LOGIT)
    return {
        "x0": x0,
        "dx": dx,
        "F_cal": F_cal,
        "sl_cal": sl_cal,
        "shi": shi,
        "kc": kc,
        "lm": lm,
        "b0": b0,
        "nl": nl,
        "p0_L": p0_L,
        "log_p0": log_p0,
        "ps_cal": ps_cal,
        "ps_unsh": ps_unsh,
        "tv": tv,
        "rem": rem,
        "gpk": gpk,
        "wi": wi,
        "s0_v": s0_v,
        "ss_v": ss_v,
        "ls0": ls0,
        "diff_live": diff_live,
        "dis_f": dis_f,
        "r_var": r_var,
        "e_pseb_live": e_pseb_live,
        "mu0_L": mu0_L,
        "inv_t_eff": inv_t_eff,
    }


def slice_prepared_experts(preps: Sequence[Mapping[str, np.ndarray]], mask: np.ndarray) -> list[dict[str, np.ndarray]]:
    return [{k: v[mask] for k, v in p.items()} for p in preps]


def _prep_head_location_state(
    prep: Mapping[str, np.ndarray],
    s3_0: float,
    s3_1: float,
    s3_2: float,
    s3_9: float,
    alpha: float,
    beta_prec: float,
    q_prec: float,
    p_tau: float,
    sig_fl: float,
) -> dict[str, np.ndarray]:
    """Compute head quantities depending ONLY on `(s3_0, s3_1, s3_2, s3_9, alpha)` (cached across 11/16 L-BFGS-B FD dirs)."""
    lm = prep["lm"]
    tv = prep["tv"]
    tv_cl = np.clip(tv, 0.0, 1.0)
    w_raw = sbp.expit_np(
        np.clip(
            s3_0 + s3_1 * tv + s3_2 * prep["gpk"],
            -seb_p1.STAGE_B_V2_ETA_CLIP,
            seb_p1.STAGE_B_V2_ETA_CLIP,
        )
    )
    if beta_prec > 0.0:
        s0_fl = np.maximum(prep["s0_v"], seb_p1.STAGE_B_V2_SIG0_FLOOR_C)
        ss_fl = np.maximum(prep["ss_v"], seb_p1.STAGE_B_V2_SIG0_FLOOR_C)
        ex_var = np.maximum(0.0, (ss_fl / s0_fl) ** 2 - 1.0)
        g_prec = 1.0 / (1.0 + beta_prec * (np.maximum(0.0, 1.0 - tv_cl) ** q_prec) * ex_var)
        w_seb_gated = w_raw * g_prec
    else:
        w_seb_gated = w_raw

    sig_j = np.maximum(np.hypot(prep["s0_v"], prep["ss_v"]), sig_fl)
    z_a = np.abs(prep["e_pseb_live"] - prep["mu0_L"]) / sig_j
    if alpha > 0.0:
        g_mis = np.clip(1.0 / (1.0 + alpha * (tv_cl ** p_tau) * (z_a * z_a)), 0.0, 1.0)
        neg_log_gmis = -np.log(np.maximum(g_mis, seb_p1.STAGE_B_V2_GMIS_LOG_FLOOR))
    else:
        g_mis = np.ones_like(tv)
        neg_log_gmis = np.zeros_like(tv)

    w_p0_eff = (1.0 - w_seb_gated) * g_mis
    w_eff = w_seb_gated / np.maximum(w_seb_gated + w_p0_eff, seb_p1.STAGE_B_V2_EPS_PROB)
    c_loss = np.maximum(seb_p1.STAGE_B_V2_CLOSS_FLOOR, 1.0 - w_eff * (1.0 - prep["r_var"]))
    log_closs = np.log(c_loss)

    shift_c = s3_9 * (1.0 - w_eff) * prep["diff_live"]
    c_hi_p = sbp.pchip_eval_batch_np(
        prep["x0"], prep["dx"], prep["F_cal"], prep["shi"] - shift_c[:, None], slopes=prep["sl_cal"]
    )
    ps_L = sbp.cdf_edges_to_live_probs(c_hi_p, prep["kc"], lm, prep["b0"], prep["nl"], floor=0.0)
    log_ps = np.where(lm, np.log(np.maximum(ps_L, seb_p1.STAGE_B_V2_EPS_PROB)), seb_p1.STAGE_B_V2_NEG_INF_LOGIT)
    return {
        "w_eff": w_eff,
        "log_closs": log_closs,
        "neg_log_gmis": neg_log_gmis,
        "ps_L": ps_L,
        "log_ps": log_ps,
    }


def _finish_head_from_location_state(
    prep: Mapping[str, np.ndarray],
    loc_state: Mapping[str, np.ndarray],
    s3_4_vec: np.ndarray,
    s3_5: float,
    s3_6: float,
    s3_7: float,
    s3_8: float,
    s3_10: float,
    kappa: float,
    alpha: float,
    c_mis: float,
    q_prec: float,
    gp0: float,
    gps: float,
    floor: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    lm = prep["lm"]
    tv = prep["tv"]
    rem = prep["rem"]
    w_eff = loc_state["w_eff"]
    ps_L = loc_state["ps_L"]
    log_ps = loc_state["log_ps"]

    d_lg_prec = kappa * (rem ** q_prec) * loc_state["log_closs"] if kappa > 0.0 else 0.0
    d_lg_mis = c_mis * loc_state["neg_log_gmis"] if (c_mis > 0.0 and alpha > 0.0) else 0.0

    log_g = np.clip(
        s3_4_vec
        + s3_5 * rem
        + s3_6 * tv * rem
        + s3_7 * rem * prep["ls0"]
        + s3_8 * prep["dis_f"]
        + d_lg_prec
        + d_lg_mis,
        seb_p1.STAGE_B_V2_LOG_G_LO,
        seb_p1.STAGE_B_V2_LOG_G_HI,
    )
    inv_g = np.exp(-log_g)
    lam_v = float(
        seb_p1.STAGE_B_V2_LAM_SCALE
        * sbp.expit_np(max(-seb_p1.STAGE_B_V2_ETA_CLIP, min(seb_p1.STAGE_B_V2_ETA_CLIP, s3_10)))
    )

    if gp0 == 1.0 and gps == 1.0:
        lp = np.where(
            lm,
            inv_g[:, None] * (prep["log_p0"] + w_eff[:, None] * (log_ps - prep["log_p0"])),
            seb_p1.STAGE_B_V2_NEG_INF_LOGIT,
        )
    else:
        lp = np.where(
            lm,
            inv_g[:, None] * (gp0 * (1.0 - w_eff[:, None]) * prep["log_p0"] + gps * w_eff[:, None] * log_ps),
            seb_p1.STAGE_B_V2_NEG_INF_LOGIT,
        )
    p_geo = np.where(lm, np.exp(lp - sbp.logsumexp_np(lp, axis=1, keepdims=True)), 0.0)
    w_col = w_eff[:, None]
    p1_raw = np.where(lm, (1.0 - lam_v) * p_geo + lam_v * ((1.0 - w_col) * prep["p0_L"] + w_col * ps_L), 0.0)
    p1 = sbp.apply_floor_live(p1_raw, lm, prep["nl"], floor=float(floor))
    return p1, w_eff, inv_g


def forward_stage_b_single_head(
    prep: Mapping[str, np.ndarray],
    s3_fs: Sequence[float],
    s3_mo: Sequence[float],
    has_full_sat: np.ndarray,
    sbv2: Mapping[str, Any],
    *,
    floor: float = seb_p1.PROBABILITY_FLOOR,
) -> dict[str, np.ndarray]:
    """Bit-exact vectorized counterpart of `seb_bayes_p1._infer_stage_b_v2_serial_pchip_frame`."""
    s3_0 = float(s3_fs[0])
    s3_1 = float(s3_fs[1])
    s3_2 = max(0.0, float(s3_fs[2]))
    s3_4_vec = np.where(has_full_sat, float(s3_fs[4]), float(s3_mo[4]))
    s3_5 = float(s3_fs[5])
    s3_6 = float(s3_fs[6])
    s3_7 = float(s3_fs[7])
    s3_8 = max(0.0, float(s3_fs[8]))
    s3_9 = float(s3_fs[9])
    s3_10 = float(s3_fs[10])

    kappa = float(sbv2["kappa_prec"])
    beta_prec = float(sbv2.get("beta_prec", 0.0))
    q_prec = float(sbv2.get("q_prec", 2.0))
    alpha = float(sbv2["alpha_decay"])
    p_tau = float(sbv2.get("p_tau", 2.0))
    c_mis = float(sbv2.get("c_temp_mis", 0.5))
    sig_fl = float(sbv2.get("sigma_joint_floor_c", 0.35))
    gp0 = float(sbv2.get("gamma_p0", 1.0))
    gps = float(sbv2.get("gamma_pseb", 1.0))

    loc_state = _prep_head_location_state(
        prep, s3_0, s3_1, s3_2, s3_9, alpha, beta_prec, q_prec, p_tau, sig_fl
    )
    p1, w_eff, inv_g = _finish_head_from_location_state(
        prep, loc_state, s3_4_vec, s3_5, s3_6, s3_7, s3_8, s3_10,
        kappa, alpha, c_mis, q_prec, gp0, gps, float(floor),
    )
    return {"p1": p1, "ps_cal": prep["ps_cal"], "w_eff": w_eff, "inv_g": inv_g}


def forward_stage_b_multi_expert(
    preps: Sequence[Mapping[str, np.ndarray]],
    expert_weights: np.ndarray,
    s3_fs: Sequence[float],
    s3_mo: Sequence[float],
    has_full_sat: np.ndarray,
    sbv2: Mapping[str, Any],
    *,
    floor: float = seb_p1.PROBABILITY_FLOOR,
) -> dict[str, np.ndarray]:
    """Exact N-expert Post-Stage-B ProbMix matching `W6.maybe_infer_w6_4expert_probmix` & `soft_season` (< 1e-12)."""
    n_exp = len(preps)
    p1_acc = np.zeros_like(preps[0]["ps_cal"], dtype=np.float64)
    ps_acc = np.zeros_like(preps[0]["ps_cal"], dtype=np.float64)
    for h in range(n_exp):
        wh_1d = expert_weights[:, h]
        active = wh_1d > 1e-9
        if not np.any(active):
            continue
        if np.all(active):
            oh = forward_stage_b_single_head(preps[h], s3_fs, s3_mo, has_full_sat, sbv2, floor=floor)
            wh = wh_1d[:, None]
            p1_acc += wh * oh["p1"]
            ps_acc += wh * oh["ps_cal"]
        else:
            sub_prep = {k: v[active] for k, v in preps[h].items()}
            oh = forward_stage_b_single_head(sub_prep, s3_fs, s3_mo, has_full_sat[active], sbv2, floor=floor)
            wh = wh_1d[active][:, None]
            p1_acc[active] += wh * oh["p1"]
            ps_acc[active] += wh * oh["ps_cal"]
    s_p1 = np.sum(p1_acc, axis=1, keepdims=True)
    p1_acc = np.where(s_p1 > 0.0, p1_acc / np.maximum(s_p1, 1e-300), p1_acc)
    s_ps = np.sum(ps_acc, axis=1, keepdims=True)
    ps_acc = np.where(s_ps > 0.0, ps_acc / np.maximum(s_ps, 1e-300), ps_acc)
    return {"p1": p1_acc, "ps_cal": ps_acc}


def score_stage_b_predictions(
    probs: np.ndarray,
    wi: np.ndarray,
    *,
    n_bins: int = 10,
) -> dict[str, Any]:
    """Compute proper LogLoss (`LogScore`), Top-1 10-bin ECE, overconfidence, and multiclass Brier."""
    n = int(len(wi))
    ar = np.arange(n)
    p_win = np.maximum(probs[ar, wi], 1e-12)
    ll_vec = -np.log(p_win)
    pred = np.argmax(probs, axis=1)
    p_top = probs[ar, pred]
    hit = (pred == wi).astype(np.float64)

    edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    for b in range(n_bins):
        m = (p_top >= edges[b]) & (p_top <= edges[b + 1] if b == n_bins - 1 else p_top < edges[b + 1])
        cnt = int(np.sum(m))
        if cnt > 0:
            ece += (cnt / n) * abs(float(np.mean(p_top[m])) - float(np.mean(hit[m])))

    onehot = np.zeros_like(probs)
    onehot[ar, wi] = 1.0
    brier = float(np.mean(np.sum((probs - onehot) ** 2, axis=1)))
    return {
        "n": n,
        "p1_ll": round(float(np.mean(ll_vec)), 6),
        "ece_bps": round(10000.0 * ece, 2),
        "overconf_pp": round(100.0 * float(np.mean(p_top - hit)), 3),
        "top1_pct": round(100.0 * float(np.mean(hit)), 3),
        "brier": round(brier, 6),
        "ll_vec": ll_vec,
    }


def day_bootstrap_ci_bps(
    days: Sequence[str] | np.ndarray,
    delta_ll: np.ndarray,
    *,
    draws: int = 2000,
    seed: int = 20261229,
) -> tuple[float, float, float]:
    """Day-cluster bootstrap 95% CI and day-resampled win probability (`delta_ll < 0` in bps)."""
    days_arr = np.asarray(days, dtype=object)
    uniq = sorted(set(str(d) for d in days_arr.tolist()))
    if not uniq:
        return 0.0, 0.0, 0.0
    sums = np.array([float(np.sum(delta_ll[days_arr == d])) for d in uniq], dtype=np.float64)
    cnts = np.array([float(np.sum(days_arr == d)) for d in uniq], dtype=np.float64)
    rng = np.random.default_rng(seed)
    ib = rng.integers(0, len(uniq), size=(int(draws), len(uniq)))
    boot_bps = 10000.0 * np.sum(sums[ib], axis=1) / np.maximum(np.sum(cnts[ib], axis=1), 1.0)
    return (
        round(float(np.percentile(boot_bps, 2.5)), 2),
        round(float(np.percentile(boot_bps, 97.5)), 2),
        round(100.0 * float(np.mean(boot_bps < 0.0)), 1),
    )


def fit_stage_b_full_fusion_16p(
    preps_train: Sequence[Mapping[str, np.ndarray]],
    expert_weights_train: np.ndarray,
    has_full_sat_train: np.ndarray,
    wi_train: np.ndarray,
    days_train: Sequence[str] | np.ndarray,
    theta_anchor: np.ndarray,
    *,
    template_sbv2: Mapping[str, Any] | None = None,
    prior_strength: float = 0.0025,
    prior_sd: np.ndarray = DEFAULT_PRIOR_SD_16,
    ref_window_days: float = 60.0,
    maxiter: int = 90,
    warm_start: np.ndarray | None = None,
) -> dict[str, Any]:
    """Fit all 16 bounded Stage-B parameters on strictly causal closed training days.

    Uses Empirical-Bayes anisotropic L2 shrinkage toward `theta_anchor` scaled by
    `ref_window_days / max(n_unique_days, 12)` so early warmup windows cannot overfit
    or soften tails while full 60-75d rolling windows adapt smoothly across all 16 DOF.
    Pre-slices active expert heads once and memoizes `_prep_head_location_state` across
    the 11/16 non-location L-BFGS-B finite-difference directions (~4x faster with 0.0 drift).
    """
    n_rows = int(len(wi_train))
    if n_rows <= 0:
        raise ValueError("stage_b_fit_empty_training_set")
    n_days = max(1, len({str(d) for d in np.asarray(days_train).tolist()}))
    eff_reg = float(prior_strength) * (float(ref_window_days) / max(float(n_days), 12.0))
    anchor = clamp_theta16(theta_anchor)
    x0 = clamp_theta16(warm_start) if warm_start is not None else anchor.copy()
    ar = np.arange(n_rows)
    inv_sd2 = 1.0 / np.maximum(np.asarray(prior_sd, dtype=np.float64) ** 2, 1e-8)

    base_v2 = dict(template_sbv2 or {})
    beta_prec = float(base_v2.get("beta_prec", 0.0))
    q_prec = float(base_v2.get("q_prec", 2.0))
    p_tau = float(base_v2.get("p_tau", 2.0))
    sig_fl = float(base_v2.get("sigma_joint_floor_c", 0.35))
    fl_prob = float(seb_p1.PROBABILITY_FLOOR)

    # Pre-slice active expert heads once outside the optimization loop!
    active_heads: list[tuple[bool, np.ndarray | None, dict[str, np.ndarray], np.ndarray, np.ndarray]] = []
    for h, ph in enumerate(preps_train):
        wh_1d = expert_weights_train[:, h]
        act = wh_1d > 1e-9
        if not np.any(act):
            continue
        if np.all(act):
            active_heads.append((True, None, dict(ph), wh_1d[:, None], has_full_sat_train))
        else:
            sub_p = {k: v[act] for k, v in ph.items()}
            active_heads.append((False, act, sub_p, wh_1d[act][:, None], has_full_sat_train[act]))

    loc_cache: dict[tuple[float, float, float, float, float], list[dict[str, np.ndarray]]] = {}

    def _loss(x: np.ndarray) -> float:
        s3_0 = float(x[0])
        s3_1 = max(0.0, float(x[1]))
        s3_2 = max(0.0, float(x[2]))
        s3_4_fs = float(x[3])
        s3_4_mo = s3_4_fs + max(0.0, float(x[4]))
        s3_5 = float(x[5])
        s3_6 = float(x[6])
        s3_7 = float(x[7])
        s3_8 = max(0.0, float(x[8]))
        s3_9 = float(x[9])
        s3_10 = float(x[10])
        kappa = max(0.0, float(x[11]))
        alpha = max(0.0, float(x[12]))
        c_mis = max(0.0, float(x[13]))
        gp0 = float(x[14])
        gps = float(x[15])

        loc_key = (s3_0, s3_1, s3_2, s3_9, alpha)
        loc_states = loc_cache.get(loc_key)
        if loc_states is None:
            if len(loc_cache) >= 2:
                loc_cache.clear()
            loc_states = [
                _prep_head_location_state(
                    sub_p, s3_0, s3_1, s3_2, s3_9, alpha, beta_prec, q_prec, p_tau, sig_fl
                )
                for _all_act, _act, sub_p, _wh, _hfs in active_heads
            ]
            loc_cache[loc_key] = loc_states

        p1_acc = np.zeros((n_rows, preps_train[0]["ps_cal"].shape[1]), dtype=np.float64)
        for (all_act, act, sub_p, wh_col, hfs), lst in zip(active_heads, loc_states):
            s3_4_vec = np.where(hfs, s3_4_fs, s3_4_mo)
            p1_h, _, _ = _finish_head_from_location_state(
                sub_p, lst, s3_4_vec, s3_5, s3_6, s3_7, s3_8, s3_10,
                kappa, alpha, c_mis, q_prec, gp0, gps, fl_prob,
            )
            if all_act:
                p1_acc += wh_col * p1_h
            else:
                p1_acc[act] += wh_col * p1_h

        s_tot = np.sum(p1_acc, axis=1)
        p_win = p1_acc[ar, wi_train]
        p_win = np.where(s_tot > 0.0, p_win / np.maximum(s_tot, 1e-300), p_win)
        nll = float(-np.mean(np.log(np.maximum(p_win, 1e-12))))
        diff = x - anchor
        pen = 0.5 * eff_reg * float(np.sum((diff * diff) * inv_sd2))
        return nll + pen

    res = minimize(
        _loss,
        x0,
        method="L-BFGS-B",
        bounds=list(THETA_16_BOUNDS),
        options={"maxiter": int(maxiter), "ftol": 1e-7},
    )
    loc_cache.clear()
    theta_hat = clamp_theta16(res.x)
    s3_fs_hat, s3_mo_hat, sbv2_hat = unpack_theta16(theta_hat, template_sbv2=template_sbv2)
    return {
        "theta_16": theta_hat,
        "s3_fs": s3_fs_hat,
        "s3_mo": s3_mo_hat,
        "stage_b_v2_params": sbv2_hat,
        "train_obj": round(float(res.fun), 6),
        "nit": int(res.nit),
        "nfev": int(res.nfev),
        "converged": bool(res.success),
        "n_train_rows": n_rows,
        "n_train_days": n_days,
        "effective_prior_reg": round(eff_reg, 6),
    }
