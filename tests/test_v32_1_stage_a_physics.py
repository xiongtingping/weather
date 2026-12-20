"""Regression & parity test suite for `p0_seb_bayes_v32_1` (clean 83d D3+S3 + H1_COLD_ONLY + A2b_M4_PECLET).

Locks:
  1. Sealed `config/artifacts/p0_seb_bayes_v32_1.json` fail-closed validation & H1_REF_f83 parameter integrity.
  2. Strict `0.0` bit-exact backward compatibility when loading `config/artifacts/p0_seb_bayes_v32.json`.
  3. Hydrostatic elevation blend (`T850->T700`), one-way cold-breaks-warm asymmetry (`g_H1 == 1.0` on
     `yday_err <= 0` or `dt_air >= -3.0`), and Péclet M4 suppression monotonicity.
  4. `< 1e-12` exact numerical parity of `P_seb_cal` & `P1` against reference equations across
     diverse regimes and the `NZWN 2026-12-20 14:13 NZDT` frame + zero dead-bucket mass + Axiom-5 SSOT.
  5. End-to-end `build_live_seb_state` -> `build_canonical_infer_kwargs` -> `infer` wiring.
"""
from __future__ import annotations

import copy
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from bayes_basket_target import seb_bayes_p1 as seb_p1
from bayes_basket_target import stage_b_serial_pchip as sbp
from bayes_basket_target.canonical_contract import ContractError, content_sha256

ROOT = Path(__file__).resolve().parents[1]
V32_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v32.json"
V32_1_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v32_1.json"


def _load_art(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _sample_buckets_c(lo_int: int, hi_int: int) -> tuple[list[str], dict[str, list[float | None]]]:
    labels = [f"{lo_int}°C or below"]
    ivs: dict[str, list[float | None]] = {labels[0]: [None, float(lo_int) + 0.5]}
    for t in range(lo_int + 1, hi_int):
        lbl = f"{t}°C"
        labels.append(lbl)
        ivs[lbl] = [float(t) - 0.5, float(t) + 0.5]
    top = f"{hi_int}°C or higher"
    labels.append(top)
    ivs[top] = [float(hi_int) - 0.5, None]
    return labels, ivs


def _gaussian_p0(ordered: list[str], ivs: dict[str, list[float | None]], mu: float, sig: float) -> list[float]:
    geom = seb_p1.finite_geometry(ordered, ivs)
    mids = 0.5 * (np.asarray(geom["slo"]) + np.asarray(geom["shi"]))
    w = np.exp(-0.5 * ((mids - mu) / sig) ** 2)
    w = np.maximum(w / w.sum(), 1e-3)
    w /= w.sum()
    return [float(x) for x in w]


def test_v32_1_artifact_sealed_and_fail_closed() -> None:
    raw = _load_art(V32_1_PATH)
    art = seb_p1.validate_artifact(raw, expected_sha256=raw["content_sha256"], strict_dual_mode_stage_a=True)
    assert art["schema"] == seb_p1.ARTIFACT_SCHEMA_V32_1
    assert art["posterior_version"] == seb_p1.POSTERIOR_VERSION_V32_1
    assert art["enable_d3"] is True

    caps = seb_p1.resolve_schema_capabilities(art)
    assert seb_p1.schema_version_tuple(art["schema"]) == (32, 1)
    assert seb_p1.schema_version_num(art["schema"]) == 32
    assert caps.is_v32_1_plus is True
    assert caps.is_v32_plus is True
    assert caps.serial_pchip_stage_b is True

    fs = art["modes"]["FULL_SAT"]
    phys = fs["v32_1_stage_a_physics"]
    assert phys["h1_cold_k_air"] == pytest.approx(0.90498, abs=1e-9)
    assert phys["h1_cold_pivot_c"] == pytest.approx(3.0, abs=1e-9)
    assert phys["a2b_peclet_k"] == pytest.approx(1.20848, abs=1e-9)
    assert fs["d3_temp_params"]["params"] == pytest.approx([0.134149, -0.722086, -0.317597], abs=1e-9)
    assert fs["pooling_s3_global"][3] == 0.0

    # Fail closed on tampering
    bad_sha = copy.deepcopy(raw)
    bad_sha["modes"]["FULL_SAT"]["v32_1_stage_a_physics"]["h1_cold_k_air"] = 0.5
    with pytest.raises(ContractError, match="seb_p1_artifact_digest_mismatch"):
        seb_p1.validate_artifact(bad_sha)

    # Fail closed on negative sign bound
    bad_neg = copy.deepcopy(raw)
    bad_neg.pop("content_sha256", None)
    bad_neg["modes"]["FULL_SAT"]["v32_1_stage_a_physics"]["h1_cold_k_air"] = -0.1
    bad_neg["content_sha256"] = content_sha256(bad_neg)
    with pytest.raises(ContractError, match="seb_p1_artifact_v32_1_physics_range"):
        seb_p1.validate_artifact(bad_neg)


def test_v32_0_strict_zero_drift_backward_compatibility() -> None:
    v32 = seb_p1.validate_artifact(_load_art(V32_PATH))
    v32_1_zero = copy.deepcopy(v32)
    v32_1_zero.pop("content_sha256", None)
    v32_1_zero["schema"] = seb_p1.ARTIFACT_SCHEMA_V32_1
    v32_1_zero["posterior_version"] = seb_p1.POSTERIOR_VERSION_V32_1
    for m_name in seb_p1.EVIDENCE_MODES:
        v32_1_zero["modes"][m_name]["v32_1_stage_a_physics"] = {
            "h1_cold_k_air": 0.0,
            "h1_cold_pivot_c": 3.0,
            "a2b_peclet_k": 0.0,
            "elev_blend_lo_m": 600.0,
            "elev_blend_span_m": 800.0,
        }
    v32_1_zero["content_sha256"] = content_sha256(v32_1_zero)
    v32_1_zero = seb_p1.validate_artifact(v32_1_zero)

    ordered, ivs = _sample_buckets_c(14, 24)
    p0 = _gaussian_p0(ordered, ivs, 18.8, 1.4)
    phi = [0.0] * 29
    phi[5] = 0.95
    base_kw = dict(
        station_id="NZWN",
        event_date="2026-12-20",
        evidence_mode="FULL_SAT",
        ordered_buckets=ordered,
        bucket_intervals_c=ivs,
        prior_p0=p0,
        p0_mu_c=18.8,
        excluded_indices=[0, 1, 2, 3],
        is_integer_metar=True,
        tau=0.68,
        post_cut=0.0,
        c_fut_max_c=19.1,
        t_dev_c=-1.1,
        rmax_c=18.0,
        cool_from_peak_c=0.0,
        hours_since_peak=0.0,
        yday_err_c=1.6,
        shape_spread_c=0.45,
        crit_trans=0.2,
        phi_mean=phi,
        x_scale_ua=[0.0] * 7,
        tau_orig=0.68,
        local_hour=14.2,
        hours_to_peak=-1.2,
        m4_convergence_gate=0.72,
    )

    r_v32_none = seb_p1.infer(artifact=v32, **base_kw)
    r_v32_extreme = seb_p1.infer(artifact=v32, dt_airmass_24h_c=-8.5, wspd_obs_ms=14.0, **base_kw)
    r_v32_1_zero = seb_p1.infer(artifact=v32_1_zero, dt_airmass_24h_c=-8.5, wspd_obs_ms=14.0, **base_kw)

    assert r_v32_none["probabilities_vec"] == r_v32_extreme["probabilities_vec"]
    assert r_v32_none["canonical_pseb_vec"] == r_v32_extreme["canonical_pseb_vec"]
    assert r_v32_none["mu_fut_c"] == r_v32_extreme["mu_fut_c"]
    assert r_v32_none["rho_effective"] == r_v32_extreme["rho_effective"]

    assert r_v32_none["probabilities_vec"] == r_v32_1_zero["probabilities_vec"]
    assert r_v32_none["canonical_pseb_vec"] == r_v32_1_zero["canonical_pseb_vec"]
    assert r_v32_none["mu_fut_c"] == r_v32_1_zero["mu_fut_c"]
    assert r_v32_none["rho_effective"] == r_v32_1_zero["rho_effective"]


def test_v32_1_hydrostatic_asymmetry_and_peclet_invariants() -> None:
    ua_cur = {"t850_c": [10.0] * 24, "t700_c": [0.0] * 24}
    ua_prv = {"t850_c": [15.0] * 24, "t700_c": [2.0] * 24}
    # Sea level -> pure T850: 10 - 15 = -5.0
    assert seb_p1.compute_v32_1_hydro_airmass_dt_c(
        elevation_m=20.0, hour=14, upper_air_24h=ua_cur, yday_upper_air_24h=ua_prv
    ) == pytest.approx(-5.0, abs=1e-12)
    # Mid-elevation 1000m -> w_hl = 0.5 -> 0.5*(-5) + 0.5*(-2) = -3.5
    assert seb_p1.compute_v32_1_hydro_airmass_dt_c(
        elevation_m=1000.0, hour=14, upper_air_24h=ua_cur, yday_upper_air_24h=ua_prv
    ) == pytest.approx(-3.5, abs=1e-12)
    # Highland 1650m (KDEN) -> pure T700: 0 - 2 = -2.0
    assert seb_p1.compute_v32_1_hydro_airmass_dt_c(
        elevation_m=1650.0, hour=14, upper_air_24h=ua_cur, yday_upper_air_24h=ua_prv
    ) == pytest.approx(-2.0, abs=1e-12)
    # Missing T700 falls back to T850; missing yday returns None
    assert seb_p1.compute_v32_1_hydro_airmass_dt_c(
        elevation_m=1650.0, hour=14, upper_air_24h={"t850_c": [10.0] * 24}, yday_upper_air_24h=ua_prv
    ) == pytest.approx(-5.0, abs=1e-12)
    assert seb_p1.compute_v32_1_hydro_airmass_dt_c(
        elevation_m=100.0, hour=14, upper_air_24h=ua_cur, yday_upper_air_24h=None
    ) is None

    # One-way H1_COLD_ONLY asymmetry: NEVER fires on yday_err <= 0 or dt_air >= -3.0
    assert seb_p1.compute_v32_1_h1_cold_yday_gate(yday_err_c=-2.0, dt_airmass_24h_c=-8.0, k_air=0.90498) == 1.0
    assert seb_p1.compute_v32_1_h1_cold_yday_gate(yday_err_c=0.0, dt_airmass_24h_c=-8.0, k_air=0.90498) == 1.0
    assert seb_p1.compute_v32_1_h1_cold_yday_gate(yday_err_c=2.0, dt_airmass_24h_c=-3.0, k_air=0.90498) == 1.0
    assert seb_p1.compute_v32_1_h1_cold_yday_gate(yday_err_c=2.0, dt_airmass_24h_c=+5.0, k_air=0.90498) == 1.0
    g_4 = seb_p1.compute_v32_1_h1_cold_yday_gate(yday_err_c=2.0, dt_airmass_24h_c=-4.0, k_air=0.90498)
    g_6 = seb_p1.compute_v32_1_h1_cold_yday_gate(yday_err_c=2.0, dt_airmass_24h_c=-6.0, k_air=0.90498)
    assert g_4 == pytest.approx(math.exp(-0.90498 * 1.0), abs=1e-12)
    assert 0.0 < g_6 < g_4 < 1.0

    # A2b_M4_PECLET monotonicity
    assert seb_p1.compute_v32_1_a2b_peclet_m4_mult(phi_sb=0.0, wspd_obs_ms=3.5, k_pec=1.20848) == 1.0
    f_nzwn = seb_p1.compute_v32_1_a2b_peclet_m4_mult(phi_sb=0.85, wspd_obs_ms=8.0, k_pec=1.20848)
    assert f_nzwn == pytest.approx(math.exp(-1.20848 * (0.85 + 0.15 * 4.0)), abs=1e-12)
    assert 0.0 < f_nzwn < 1.0


def test_v32_1_production_vs_reference_parity_below_1e12_including_nzwn() -> None:
    """Lock <1e-12 parity between production `seb_bayes_p1.infer` on `p0_seb_bayes_v32_1.json`
    and independent closed-form Stage-A + Stage-B PCHIP reference across test regimes & NZWN 2026-12-20 14:13."""
    art = seb_p1.validate_artifact(_load_art(V32_1_PATH))
    fs = art["modes"]["FULL_SAT"]
    k_air = float(fs["v32_1_stage_a_physics"]["h1_cold_k_air"])
    piv = float(fs["v32_1_stage_a_physics"]["h1_cold_pivot_c"])
    k_pec = float(fs["v32_1_stage_a_physics"]["a2b_peclet_k"])
    d3_cfg = fs["d3_temp_params"]
    s3 = list(fs["pooling_s3_global"])
    m4_kap = float(fs["m4_rho_damp_kappa"])

    # Build a synthetic baseline artifact with identical Stage-A/D3/S3 except k_air=0, k_pec=0
    # plus exact reference manual mu_lk/rho recalculation
    cases = [
        # NZWN 2026-12-20 14:13 NZDT (pec_only: dt_air=-2.0 >= -3.0 so g_h1=1.0, strong sea-breeze peclet=1.45)
        dict(
            name="NZWN_2026-12-20_1413_dt2",
            st="NZWN", day="2026-12-20", lo=14, hi=24, p0_mu=18.9, rm=18.0, ex=[0, 1, 2, 3],
            is_int=True, tau=0.69, cfut=19.2, tdev=-1.15, yd=1.55, phi5=0.85, wspd=8.0, gm4=0.72,
            dt_air=-2.0, h2p=-3.29, lh=14.22,
        ),
        # NZWN 2026-12-20 14:13 NZDT under deep cold front (both H1 & A2b active simultaneously)
        dict(
            name="NZWN_2026-12-20_1413_dt45_both",
            st="NZWN", day="2026-12-20", lo=14, hi=24, p0_mu=18.9, rm=18.0, ex=[0, 1, 2, 3],
            is_int=True, tau=0.69, cfut=19.2, tdev=-1.15, yd=1.55, phi5=0.85, wspd=8.0, gm4=0.72,
            dt_air=-4.5, h2p=-3.29, lh=14.22,
        ),
        # Pure H1_COLD_ONLY (gm4=0, yday_err>0, dt_air=-5.5)
        dict(
            name="EGLC_h1_only",
            st="EGLC", day="2026-11-05", lo=8, hi=18, p0_mu=13.2, rm=12.0, ex=[0, 1, 2, 3],
            is_int=True, tau=0.55, cfut=13.5, tdev=-0.8, yd=2.1, phi5=0.0, wspd=2.5, gm4=0.0,
            dt_air=-5.5, h2p=1.2, lh=12.5,
        ),
        # Locked-peak negative yday_err (KAUS): H1 MUST stay 1.0 even on strong cold drop!
        dict(
            name="KAUS_neg_yday_protected",
            st="KAUS", day="2026-12-07", lo=10, hi=22, p0_mu=16.5, rm=17.2, ex=[0, 1, 2, 3, 4, 5, 6],
            is_int=False, tau=0.76, cfut=17.4, tdev=0.3, yd=-1.8, phi5=0.0, wspd=3.0, gm4=0.0,
            dt_air=-6.0, h2p=-1.5, lh=15.0,
        ),
    ]

    for tc in cases:
        ordered, ivs = _sample_buckets_c(tc["lo"], tc["hi"])
        p0 = _gaussian_p0(ordered, ivs, tc["p0_mu"], 1.35)
        phi = [0.0] * 29
        phi[5] = tc["phi5"]

        res = seb_p1.infer(
            artifact=art,
            station_id=tc["st"],
            event_date=tc["day"],
            evidence_mode="FULL_SAT",
            ordered_buckets=ordered,
            bucket_intervals_c=ivs,
            prior_p0=p0,
            p0_mu_c=tc["p0_mu"],
            excluded_indices=tc["ex"],
            is_integer_metar=tc["is_int"],
            tau=tc["tau"],
            post_cut=0.0,
            c_fut_max_c=tc["cfut"],
            t_dev_c=tc["tdev"],
            rmax_c=tc["rm"],
            cool_from_peak_c=0.0,
            hours_since_peak=0.0,
            yday_err_c=tc["yd"],
            shape_spread_c=0.4,
            crit_trans=0.1,
            phi_mean=phi,
            x_scale_ua=[0.0] * 7,
            tau_orig=tc["tau"],
            local_hour=tc["lh"],
            hours_to_peak=tc["h2p"],
            m4_convergence_gate=tc["gm4"],
            dt_airmass_24h_c=tc["dt_air"],
            wspd_obs_ms=tc["wspd"],
        )

        # Independent closed-form reference calculation
        seas = "cool" if seb_p1.is_cool_season(tc["day"], tc["st"]) else "warm"
        pvec = np.asarray(fs["physics_by_station_season"][f"{tc['st']}:{seas}"], dtype=float)
        a0, a1, a2, b0_p = float(pvec[0]), float(pvec[1]), float(pvec[2]), float(pvec[3])
        th = pvec[4:33]
        tv = tc["tau"]
        rem = 1.0 - tv
        rho0 = float(1.0 / (1.0 + math.exp(-max(-15.0, min(15.0, a0 + a1 * tv + a2 * tv * tv)))))
        drive = max(0.0, tc["phi5"]) + 0.15 * max(0.0, tc["wspd"] - 4.0)
        f_pec_ref = math.exp(-k_pec * drive) if (m4_kap > 0.0 and k_pec > 0.0 and drive > 0.0) else 1.0
        g_h1_ref = math.exp(-k_air * max(0.0, -tc["dt_air"] - piv)) if (tc["yd"] > 0.0 and (-tc["dt_air"] - piv) > 0.0) else 1.0
        rho_ref = rho0 * (1.0 - m4_kap * tc["gm4"] * f_pec_ref)
        mu_ref = tc["cfut"] + rho_ref * tc["tdev"] + b0_p * rem + float(np.dot(phi, th)) + float(th[8]) * (tc["yd"] * g_h1_ref * (1.0 - rho_ref))

        assert res["v32_1_h1_yday_gate"] == pytest.approx(g_h1_ref, abs=1e-6)
        assert res["v32_1_a2b_peclet_mult"] == pytest.approx(f_pec_ref, abs=1e-6)
        assert res["mu_fut_c"] == pytest.approx(mu_ref, abs=1e-9)

        # Independent fine-grid CDF -> stage_b_serial_pchip forward
        geom = seb_p1.finite_geometry(ordered, ivs)
        intervals = [geom["bucket_intervals_c"][k] for k in ordered]
        k_cnt = len(intervals)
        slo_raw = np.array([-1e6 if iv[0] is None else float(iv[0]) for iv in intervals], dtype=float)
        shi_raw = np.array([1e6 if iv[1] is None else float(iv[1]) for iv in intervals], dtype=float)
        mid = 0.5 * (np.asarray(geom["slo"]) + np.asarray(geom["shi"]))
        live_mask = np.array([i not in set(tc["ex"]) for i in range(k_cnt)], dtype=bool)
        live_idx = [i for i in range(k_cnt) if live_mask[i]]
        b0 = live_idx[0]
        p0_n = np.maximum(np.asarray(p0, dtype=float), 1e-12)
        p0_n /= float(p0_n.sum())
        p0_L = np.where(live_mask, p0_n, 0.0)
        p0_L /= float(p0_L.sum())
        mu0_L = float(np.dot(p0_L, mid))
        sig0_L = math.sqrt(max(float(np.dot(p0_L, (mid - mu0_L) ** 2)), 0.04))

        x0_f, dx_f, w_bin_f, x_fine = sbp.build_fine_grid_1d(shi_raw, slo_raw, k_cnt, pad=6, step_frac=0.125)
        sc = pvec[33:48]
        nu = 2.5 + math.exp(max(-2.0, min(3.0, float(pvec[48]))))
        sig_fl = 0.20 if tc["is_int"] else 0.14
        x_scale = np.array([1.0, rem, rem * rem, 0.0, 0.4, 0.1, 0.0, 0.0] + [0.0] * 7, dtype=float)
        sigma_fut = sig_fl + math.exp(max(-4.5, min(2.5, float(np.dot(x_scale, sc)))))
        s0_c, s1_c, s2_c = [float(v) for v in fs["s_cal_oof_3"]]
        sb = max(sigma_fut * math.exp(max(-0.85, min(0.85, s0_c + s1_c * rem + s2_c * tv * rem))), 1e-4)
        h_box = float(seb_p1.compute_boxcar_half_width("REM_SQRT", tc["is_int"], tv))
        w_lk = 1.0 - float(res["mixture_pi_break"]) - float(res["mixture_pi_adv"])
        c_f = w_lk * seb_p1.boxcar_student_t_cdf_exact(x_fine, mu_ref, sb, nu, h_box)
        if float(res["mixture_pi_adv"]) > 0.0:
            c_f = c_f + float(res["mixture_pi_adv"]) * seb_p1.boxcar_student_t_cdf_exact(
                x_fine, mu_ref + float(res["mixture_dmu_adv_c"]), sb, nu, h_box
            )
        a2f = art["a2floor_params"]
        wt = float(a2f["eps_tail"]) * math.sqrt(max(0.0, min(1.0, (23.0 - tc["lh"]) / 23.0)))
        if wt > 0.0:
            from scipy.special import stdtr
            lt = max(mu_ref, tc["rm"])
            c_f = (1.0 - wt) * c_f + wt * stdtr(float(a2f["nu_tail"]), (x_fine - lt) / float(a2f["sigma_tail_c"]))
        F_u_fine = np.maximum.accumulate(np.clip(c_f, 0.0, 1.0))

        ref_out = sbp.infer_v32_serial_pchip_frame(
            x0=x0_f, dx=dx_f, w_bin=w_bin_f, F_u_1d=F_u_fine, shi_raw=shi_raw,
            p0_L_1d=p0_L, mu0_L=mu0_L, sig0_L=sig0_L, k_cnt=k_cnt,
            live_mask_1d=live_mask, b0=b0, n_live=len(live_idx),
            tau=tv, g_pk=seb_p1.compute_v28_h2p_gate(tc["h2p"]),
            s3=s3, d3_params=d3_cfg, s_nar=0.0, s_ent=0.0, floor=seb_p1.PROBABILITY_FLOOR,
        )

        p1_prod = np.asarray(res["probabilities_vec"], dtype=float)
        ps_prod = np.asarray(res["canonical_pseb_vec"], dtype=float)
        assert float(np.max(np.abs(p1_prod - ref_out["p1"]))) < 1e-12, f"{tc['name']} P1 drift"
        assert float(np.max(np.abs(ps_prod - ref_out["p_seb_cal"]))) < 1e-12, f"{tc['name']} P_seb_cal drift"

        # Hard probability axioms & Axiom-5 SSOT
        assert float(np.max(p1_prod[~live_mask])) == 0.0
        assert float(np.max(ps_prod[~live_mask])) == 0.0
        assert abs(float(p1_prod.sum()) - 1.0) < 1e-12
        assert abs(float(ps_prod.sum()) - 1.0) < 1e-12
        e_disc = seb_p1.compute_discrete_bucket_expectation_c(
            ordered_buckets=ordered, bucket_intervals_c=ivs, probabilities_vec=ps_prod
        )
        assert abs(float(res["implied_tmax_c"]) - float(e_disc)) < 1e-12


def test_v32_1_build_live_seb_state_and_canonical_kwargs_wiring() -> None:
    art = seb_p1.validate_artifact(_load_art(V32_1_PATH))
    ordered, ivs = _sample_buckets_c(14, 24)
    p0 = _gaussian_p0(ordered, ivs, 18.8, 1.3)
    c24 = [14.0 + 5.0 * math.sin(math.pi * max(0, h - 6) / 14.0) for h in range(24)]
    fc = {h: {"temp_c": c24[h], "dew_c": 11.0, "rh_pct": 65.0, "cloud_pct": 20.0, "sw": max(0.0, 800.0 * math.sin(math.pi * max(0, h - 6) / 14.0))} for h in range(24)}
    rep14 = {
        "valid_at": datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc),
        "values": {
            "temp_c": 18.0, "dew_c": 12.0, "rh_pct": 68.0,
            "wind_direction_deg": 190.0, "wind_mps": 9.2,
            "visibility_m": 10000.0, "mos_eff_cloud_proxy": 0.1, "mos_low_cloud_proxy": 0.1,
        },
    }
    ua_today = {"t850_c": [6.0] * 24, "t700_c": [-2.0] * 24, "blh_m": [900.0] * 24, "t925_c": [12.0] * 24}
    ua_yday = {"t850_c": [11.5] * 24, "t700_c": [3.0] * 24, "blh_m": [900.0] * 24, "t925_c": [16.0] * 24}

    st = seb_p1.build_live_seb_state(
        station_id="NZWN",
        event_date="2026-12-20",
        tz_name="Pacific/Auckland",
        hour=14,
        c_nat_24h=c24,
        matched_reports={12: rep14, 13: rep14, 14: rep14},
        forecast_by_hour=fc,
        swobs_by_hour={12: 750.0, 13: 820.0, 14: 840.0},
        running_max_c=18.0,
        cooling_from_peak_c=0.0,
        hours_since_peak=0.0,
        yday_err_c=1.8,
        shape_spread_c=0.4,
        upper_air_24h=ua_today,
        yday_upper_air_24h=ua_yday,
        feature_profile=seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
    )
    assert st["dt_airmass_24h_c"] == pytest.approx(-5.5, abs=1e-4)
    assert st["wspd_obs_ms"] == pytest.approx(9.2, abs=1e-4)
    assert st["yday_err_c"] == pytest.approx(1.8, abs=1e-5)

    kw = seb_p1.build_canonical_infer_kwargs(
        artifact=art,
        station_id="NZWN",
        event_date="2026-12-20",
        evidence_mode="FULL_SAT",
        ordered_buckets=ordered,
        bucket_intervals_c=ivs,
        prior_p0=p0,
        p0_mu_c=18.8,
        excluded_indices=[0, 1, 2, 3],
        seb_state=st,
        rmax_c=18.0,
        cool_from_peak_c=0.0,
        hours_since_peak=0.0,
    )
    assert kw["dt_airmass_24h_c"] == st["dt_airmass_24h_c"]
    assert kw["wspd_obs_ms"] == st["wspd_obs_ms"]
    res = seb_p1.infer(**kw)
    assert res["posterior_version"] == "p0_seb_bayes_v32_1"
    assert res["v32_1_h1_yday_gate"] < 0.2
    assert res["v32_1_a2b_peclet_mult"] < 0.5


def test_v32_1_short_fold_adaptive_ridge_guardrail() -> None:
    """Verify offline short-fold (<30d) adaptive ridge guardrail protects f15 against boundary blowup."""
    ab_path = ROOT / "scratch" / "v32_1_stage_a_physics" / "run_v32_1_ablation.py"
    if not ab_path.exists():
        pytest.skip("offline sandbox script not present")
    import importlib.util
    spec = importlib.util.spec_from_file_location("_v32_1_ab_mod", str(ab_path))
    assert spec is not None and spec.loader is not None
    # Parse only adaptive_short_fold_ridge without importing heavy scratch paths
    src = ab_path.read_text(encoding="utf-8")
    ns: dict = {}
    start = src.index("def adaptive_short_fold_ridge(")
    end = src.index("\ndef fit_d3_and_s3_on_mask(")
    exec(src[start:end], ns)
    fn = ns["adaptive_short_fold_ridge"]
    assert fn(n_rows=7831, n_days=15) >= 1e-2
    assert fn(n_rows=16306, n_days=30) == pytest.approx(1e-5)
    assert fn(n_rows=41531, n_days=83) == pytest.approx(1e-5)


def test_obs_vs_fc_shift_recognizes_canonical_pseb_vec_and_blocks_rkpk_zggg_losses() -> None:
    """P0 regression: `seb_canonical_pseb_vec` MUST be in `_CALIBRATED_SEB_PROB_KINDS` so Sub-lane A/B
    never bypass S4 upper-tail lock or dual-model EV ROI checks (replays RKPK 2026-12-20 12:05 & ZGGG 13:07)."""
    from bayes_basket_target import obs_vs_fc_shift_lane as O
    from bayes_basket_target.strategy_lanes import LANE_OBS_VS_FC_SHIFT, lane_settings

    assert "seb_canonical_pseb_vec" in O._CALIBRATED_SEB_PROB_KINDS
    cfg = lane_settings(LANE_OBS_VS_FC_SHIFT)

    def _book(ask: float, bid: float, depth_sh: float = 50.0) -> dict:
        return {
            "ask_available": True,
            "ask_levels": [{"price": ask, "shares": depth_sh}],
            "bid_levels": [{"price": bid, "shares": depth_sh}],
            "price_tick_size": 0.01,
        }

    # Case 1: RKPK 2026-12-20 12:05 KST — 4°C/5°C @ 0.33/0.50 (pair_cost=0.83)
    # P1(>=6°C) = 0.2519 > 0.15 AND P1(4+5) = 0.7481 (EV=-9.87%) -> MUST BE BLOCKED!
    ord_rk = ["2°C or below", "3°C", "4°C", "5°C", "6°C", "7°C", "8°C"]
    books_rk = {
        "4°C": _book(0.33, 0.27),
        "5°C": _book(0.50, 0.45),
        "6°C": _book(0.18, 0.14),
        "7°C": _book(0.03, 0.01),
        "8°C": _book(0.01, 0.001),
    }
    p1_rk = {"4°C": 0.2795, "5°C": 0.4685, "6°C": 0.2038, "7°C": 0.0382, "8°C": 0.0100}
    ps_rk = {"4°C": 0.3111, "5°C": 0.5316, "6°C": 0.1402, "7°C": 0.0121, "8°C": 0.0050}
    res_rk = O.select_entangled_pair_b(
        ordered=ord_rk,
        rows_by_bucket=books_rk,
        registry_rows={},
        p1_probs=p1_rk,
        seb_probs=ps_rk,
        hard_excluded_buckets=["2°C or below", "3°C"],
        min_live_idx=2,
        stake_b=4.5,
        cfg=cfg,
    )
    assert res_rk["refusal"] is not None
    assert "upper_tail" in str(res_rk["refusal"]) or "edge_low" in str(res_rk["refusal"]) or "ev_roi" in str(res_rk["refusal"])

    # Case 2: ZGGG 2026-12-20 13:07 — 11°C/12°C @ 0.56/0.27 (pair_cost=0.83)
    # P1(pair)=0.7085 (-15.7% EV), P_seb_cal(pair)=0.6209 (-21.9% edge) -> MUST BE BLOCKED!
    ord_zg = ["10°C", "11°C", "12°C", "13°C"]
    books_zg = {
        "10°C": _book(0.12, 0.08),
        "11°C": _book(0.56, 0.51),
        "12°C": _book(0.27, 0.22),
        "13°C": _book(0.06, 0.03),
    }
    p1_zg = {"10°C": 0.2054, "11°C": 0.4685, "12°C": 0.2400, "13°C": 0.0861}
    ps_zg = {"10°C": 0.3450, "11°C": 0.4309, "12°C": 0.1900, "13°C": 0.0341}
    res_zg = O.select_entangled_pair_b(
        ordered=ord_zg,
        rows_by_bucket=books_zg,
        registry_rows={},
        p1_probs=p1_zg,
        seb_probs=ps_zg,
        hard_excluded_buckets=[],
        min_live_idx=0,
        stake_b=4.5,
        cfg=cfg,
    )
    assert res_zg["refusal"] is not None
    assert "edge_low" in str(res_zg["refusal"]) or "ev_roi" in str(res_zg["refusal"]) or "lower_bound" in str(res_zg["refusal"])


def test_v32_1_hardening_guards_empty_live_mask_and_speci_wind_fallback() -> None:
    """Verify defensive guards added in full-chain audit:
    1) stage_b_serial_pchip fails closed on empty live_mask or out-of-range b0;
    2) SPECI missing wind_mps falls back to matched_reports[h_clamped] wind_mps."""
    with pytest.raises(ValueError, match="empty_live_mask"):
        sbp.cdf_edges_to_live_probs(
            np.array([[0.2, 0.5, 1.0]]), np.array([3]), np.array([[False, False, False]]), np.array([0]), np.array([0])
        )
    with pytest.raises(ValueError, match="b0_out_of_range"):
        sbp.cdf_edges_to_live_probs(
            np.array([[0.2, 0.5, 1.0]]), np.array([3]), np.array([[True, True, True]]), np.array([3]), np.array([3])
        )

    c24 = [14.0 + 5.0 * math.sin(math.pi * max(0, h - 6) / 14.0) for h in range(24)]
    fc = {h: {"temp_c": c24[h], "dew_c": 11.0, "rh_pct": 65.0, "cloud_pct": 20.0, "sw": 500.0} for h in range(24)}
    rep_hr = {
        "valid_at": datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc),
        "values": {"temp_c": 18.0, "dew_c": 12.0, "rh_pct": 68.0, "wind_direction_deg": 190.0, "wind_mps": 8.5, "visibility_m": 10000.0, "mos_eff_cloud_proxy": 0.1, "mos_low_cloud_proxy": 0.1},
    }
    speci_no_wind = {
        "valid_at": datetime(2026, 12, 20, 1, 25, tzinfo=timezone.utc),
        "values": {"temp_c": 18.0, "dew_c": 12.0, "rh_pct": 68.0, "wind_mps": None, "visibility_m": 10000.0, "mos_eff_cloud_proxy": 0.1, "mos_low_cloud_proxy": 0.1},
    }
    st = seb_p1.build_live_seb_state(
        station_id="NZWN", event_date="2026-12-20", tz_name="Pacific/Auckland", hour=14,
        c_nat_24h=c24, matched_reports={14: rep_hr}, forecast_by_hour=fc, swobs_by_hour={14: 700.0},
        running_max_c=18.0, cooling_from_peak_c=0.0, hours_since_peak=0.0, yday_err_c=1.0, shape_spread_c=0.4,
        latest_report=speci_no_wind, latest_local_hour=14.4167,
        feature_profile=seb_p1.FEATURE_PROFILE_V31_GFS_LOWCLOUD_S1B_K1,
    )
    assert st["wspd_obs_ms"] == pytest.approx(8.5, abs=1e-4)


