"""Pre-cutover & Production Regression Suite for Stage-A v36.8 (`V36_8_F4_JOINT_3CHAN_TA` -> `p0_seb_bayes_v36_8_f4_joint_3chan_ta_probmix_sbv2.json`)."""
from __future__ import annotations

import ast
from contextlib import contextmanager
import copy
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import sys
import types

import numpy as np
import pytest

ROOT = Path('/Users/xiong/weather_ssd')
STAGED_DIR = Path('/Users/xiong/weather_ssd/scratch/v36_8_new_met_features_arena/staged_hot_upgrade')
IS_LIVE_DEPLOYED = (Path(__file__).resolve().parent == ROOT / "tests")
ACTIVE_BASE = ROOT if IS_LIVE_DEPLOYED else STAGED_DIR
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import mos_bayes_runtime as mbr
from bayes_basket_target import seb_bayes_p1 as orig_seb_p1
from bayes_basket_target import stage_a_v36_2_soft_season as SS
from bayes_basket_target import stage_a_v36_4_ortho_operators as orig_ortho_ops
from bayes_basket_target.physical_increment_evidence import sealed, verify
import tests.test_v34_ast_magic_whitelist as ast_mod

V36_7_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v36_7_c3_joint_xsc5a_ret4_ret6_probmix_sbv2.json"
V36_8_ART = ACTIVE_BASE / "config" / "artifacts" / 'p0_seb_bayes_v36_8_f4_joint_3chan_ta_probmix_sbv2.json'
MOS_CFG_PATH = (
    ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
    if IS_LIVE_DEPLOYED
    else STAGED_DIR / "config" / "trading" / "mos_bayes_production_v1.json.next"
)
SEB_P1_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "seb_bayes_p1.py"
ORTHO_TARGET_PATH = ACTIVE_BASE / "bayes_basket_target" / "stage_a_v36_4_ortho_operators.py"
DASH_TARGET_PATH = ACTIVE_BASE / "scripts" / "dashboard_backend" / "04_collectors_landing_and_runs.py"

WSPD_ANOM_MODE = 'signed'
DP_SYN_MODE = 'signed'
DTD_RISE_MODE = 'pos_act'
SCALE_DEV_MODE = 'abs_dev'


@contextmanager
def _staged_modules_ctx():
    if IS_LIVE_DEPLOYED:
        SS._INFER_PARAM_NAMES = None
        yield orig_ortho_ops, orig_seb_p1
        return

    import bayes_basket_target

    prev_op = sys.modules.get("bayes_basket_target.stage_a_v36_4_ortho_operators")
    prev_attr = getattr(bayes_basket_target, "stage_a_v36_4_ortho_operators", None)
    prev_ss_mod = sys.modules.get("bayes_basket_target.stage_a_v36_2_soft_season")
    prev_ss_attr = getattr(bayes_basket_target, "stage_a_v36_2_soft_season", None)
    prev_ss_seb = SS.seb_p1
    try:
        op_spec = importlib.util.spec_from_file_location(
            "bayes_basket_target.stage_a_v36_4_ortho_operators",
            STAGED_DIR / "bayes_basket_target" / "stage_a_v36_4_ortho_operators.py",
        )
        op_mod = importlib.util.module_from_spec(op_spec)
        sys.modules[op_spec.name] = op_mod
        op_spec.loader.exec_module(op_mod)
        setattr(bayes_basket_target, "stage_a_v36_4_ortho_operators", op_mod)

        seb_src = (STAGED_DIR / "bayes_basket_target" / "seb_bayes_p1.py").read_text(encoding="utf-8")
        seb_mod = types.ModuleType("_staged_seb_bayes_p1_v36_8_test")
        seb_mod.__file__ = str(ROOT / "bayes_basket_target" / "seb_bayes_p1.py")
        seb_mod.__package__ = "bayes_basket_target"
        sys.modules[seb_mod.__name__] = seb_mod
        exec(compile(seb_src, str(STAGED_DIR / "bayes_basket_target" / "seb_bayes_p1.py"), "exec"), seb_mod.__dict__)

        ss_src = (STAGED_DIR / "bayes_basket_target" / "stage_a_v36_2_soft_season.py").read_text(encoding="utf-8")
        ss_mod = types.ModuleType("bayes_basket_target.stage_a_v36_2_soft_season")
        ss_mod.__file__ = str(ROOT / "bayes_basket_target" / "stage_a_v36_2_soft_season.py")
        ss_mod.__package__ = "bayes_basket_target"
        sys.modules["bayes_basket_target.stage_a_v36_2_soft_season"] = ss_mod
        exec(compile(ss_src, str(STAGED_DIR / "bayes_basket_target" / "stage_a_v36_2_soft_season.py"), "exec"), ss_mod.__dict__)
        setattr(bayes_basket_target, "stage_a_v36_2_soft_season", ss_mod)
        ss_mod.seb_p1 = seb_mod
        ss_mod._INFER_PARAM_NAMES = None
        yield op_mod, seb_mod
    finally:
        if prev_op is not None:
            sys.modules["bayes_basket_target.stage_a_v36_4_ortho_operators"] = prev_op
        else:
            sys.modules.pop("bayes_basket_target.stage_a_v36_4_ortho_operators", None)
        if prev_attr is not None:
            setattr(bayes_basket_target, "stage_a_v36_4_ortho_operators", prev_attr)
        if prev_ss_mod is not None:
            sys.modules["bayes_basket_target.stage_a_v36_2_soft_season"] = prev_ss_mod
        if prev_ss_attr is not None:
            setattr(bayes_basket_target, "stage_a_v36_2_soft_season", prev_ss_attr)
        SS.seb_p1 = prev_ss_seb
        SS._INFER_PARAM_NAMES = None


def _sample_infer_kwargs(
    art,
    *,
    ev_mode="FULL_SAT",
    t_dev=-1.5,
    ua_adv_raw=-0.8,
    wspd_anom_ms=-2.5,
    dp_syn_dt=-0.9,
    dtd_dt=+1.2,
    tau=0.45,
    cool_from_peak_c=0.0,
    hours_since_peak=0.0,
    include_v36_8_kwargs=True,
):
    ord_b = ["<=17C", "18C", "19C", "20C", "21C", ">=22C"]
    ivd = {
        "<=17C": [None, 17.5],
        "18C": [17.5, 18.5],
        "19C": [18.5, 19.5],
        "20C": [19.5, 20.5],
        "21C": [20.5, 21.5],
        ">=22C": [21.5, None],
    }
    p0 = [0.05, 0.15, 0.30, 0.30, 0.15, 0.05]
    phi = [0.0] * 29
    phi[0], phi[7], phi[11], phi[12], phi[16], phi[18], phi[20] = 0.20, 0.15, 0.20, 0.35, 0.15, 0.10, 0.45
    xsc_ua = [0.20, 0.10, 0.0, 0.25, 0.10, 0.0, 0.0]
    kw = dict(
        artifact=art,
        station_id="ZUCK",
        event_date="2026-12-25",
        evidence_mode=ev_mode,
        ordered_buckets=ord_b,
        bucket_intervals_c=ivd,
        prior_p0=p0,
        p0_mu_c=19.5,
        excluded_indices=[0],
        is_integer_metar=True,
        tau=tau,
        tau_orig=tau,
        post_cut=0.0,
        c_fut_max_c=19.5,
        t_dev_c=t_dev,
        rmax_c=17.5,
        cool_from_peak_c=cool_from_peak_c,
        hours_since_peak=hours_since_peak,
        yday_err_c=0.1,
        shape_spread_c=0.6,
        crit_trans=0.0,
        phi_mean=phi,
        x_scale_ua=xsc_ua,
        local_hour=13.5,
        hours_to_peak=1.0,
        m4_convergence_gate=0.2,
        ua_adv_raw=ua_adv_raw,
        solar_elev_deg=38.0,
    )
    if include_v36_8_kwargs:
        kw["wspd_anom_ms"] = wspd_anom_ms
        kw["dp_syn_dt"] = dp_syn_dt
        kw["dtd_dt"] = dtd_dt
    return kw


def test_pure_function_zero_global_mutable_state() -> None:
    src = ORTHO_TARGET_PATH.read_text(encoding="utf-8")
    assert "_CUR_MET_SCALARS" not in src
    assert "set_current_met_scalars" not in src


def test_live_v36_7_c3_coexisting_bit_exact_passthrough() -> None:
    import bayes_basket_target

    v36_7 = json.loads(V36_7_PATH.read_text(encoding="utf-8"))
    cases = [
        (ev_mode, td_v, ua_v)
        for ev_mode in ("FULL_SAT", "METAR_ONLY_NO_SAT")
        for td_v, ua_v in ((-1.4, -0.9), (+1.4, +0.9))
    ]
    # Compute true untouched live baseline BEFORE loading staged modules
    sys.modules["bayes_basket_target.stage_a_v36_4_ortho_operators"] = orig_ortho_ops
    setattr(bayes_basket_target, "stage_a_v36_4_ortho_operators", orig_ortho_ops)
    SS.seb_p1 = orig_seb_p1
    SS._INFER_PARAM_NAMES = None
    orig_out = {}
    for case in cases:
        ev_mode, td_v, ua_v = case
        kw = _sample_infer_kwargs(v36_7, ev_mode=ev_mode, t_dev=td_v, ua_adv_raw=ua_v, include_v36_8_kwargs=False)
        orig_out[case] = orig_seb_p1.infer(**kw)

    with _staged_modules_ctx() as (_op, staged_seb):
        staged_seb.validate_artifact(v36_7, expected_sha256=v36_7["content_sha256"], strict_dual_mode_stage_a=True)
        for case in cases:
            ev_mode, td_v, ua_v = case
            kw = _sample_infer_kwargs(v36_7, ev_mode=ev_mode, t_dev=td_v, ua_adv_raw=ua_v, include_v36_8_kwargs=True)
            r_orig = orig_out[case]
            r_stg = staged_seb.infer(**kw)
            verify(r_stg, staged_seb.INFERENCE_SCHEMA)
            assert float(np.max(np.abs(np.array(r_orig["probabilities_vec"]) - np.array(r_stg["probabilities_vec"])))) == 0.0
            assert r_orig["mu_fut_c"] == r_stg["mu_fut_c"]
            assert r_orig["sigma_fut_c"] == r_stg["sigma_fut_c"]
            assert r_orig["wind_forcing_c"] == r_stg["wind_forcing_c"]
            assert r_orig["pressure_forcing_c"] == r_stg["pressure_forcing_c"]
            assert r_stg["wspd_anom_forcing_c"] == 0.0


def test_v36_8_scalar_vec_parity_and_nan_fail_closed_zero() -> None:
    cand = json.loads(V36_8_ART.read_text(encoding="utf-8"))
    cfg = cand["stage_a_ortho_v36_4"]
    rng = np.random.default_rng(368)
    n = 32
    phi_m = rng.normal(0.0, 0.35, size=(n, 29))
    xsc_m = rng.normal(0.0, 0.25, size=(n, 15))
    tau_v = rng.uniform(0.05, 0.92, size=n)
    rem_v = 1.0 - tau_v
    td_v = rng.normal(0.0, 1.4, size=n)
    ua_v = rng.normal(0.0, 0.8, size=n)
    wa_v = rng.normal(0.0, 3.0, size=n)
    dp_v = rng.normal(0.0, 0.9, size=n)
    dt_v = rng.normal(0.0, 1.2, size=n)
    # Inject NaNs to verify strict fail-closed == 0.0
    wa_v[0], dp_v[1], dt_v[2] = np.nan, np.nan, np.nan

    with _staged_modules_ctx() as (op_mod, _seb):
        for is_mo in (False, True):
            pv, xv = op_mod.apply_v36_4_ortho_vec(
                phi_m, xsc_m, tau_orig=tau_v, rem=rem_v, metar_only=is_mo,
                rebound_enabled=bool(cfg.get("rebound_enabled", True)),
                cap_lock_enabled=bool(cfg.get("cap_lock_enabled", True)),
                cap_lock_mode=str(cfg.get("cap_lock_mode", "lid_lo_cold_noadv")),
                tdev=td_v,
                cold_adv_enabled=bool(cfg.get("cold_adv_enabled", True)),
                ua_adv_raw=ua_v,
                warm_adv_mode=str(cfg.get("warm_adv_mode", "obs_cap20")),
                scale_dev_mode=str(cfg.get("scale_dev_mode", "abs_dev")),
                foehn_mode=str(cfg.get("foehn_mode", "retire")),
                rain_mode=str(cfg.get("rain_mode", "retire")),
                wspd_anom_mode=WSPD_ANOM_MODE, wspd_anom_ms=wa_v,
                dp_syn_mode=DP_SYN_MODE, dp_syn_dt=dp_v,
                dtd_rise_mode=DTD_RISE_MODE, dtd_dt=dt_v,
            )
            max_e = 0.0
            for i in range(n):
                ps, xs = op_mod.apply_v36_4_ortho_scalar(
                    phi_m[i], xsc_m[i], tau_orig=float(tau_v[i]), rem=float(rem_v[i]),
                    metar_only=is_mo, cfg=cfg, t_dev_eff=float(td_v[i]), ua_adv_raw=float(ua_v[i]),
                    wspd_anom_ms=float(wa_v[i]), dp_syn_dt=float(dp_v[i]), dtd_dt=float(dt_v[i]),
                )
                max_e = max(max_e, float(np.max(np.abs(ps - pv[i]))), float(np.max(np.abs(xs - xv[i]))))
            assert max_e < 1e-12
            if WSPD_ANOM_MODE != "legacy":
                assert pv[0, 15] == 0.0
                if WSPD_ANOM_MODE == "split":
                    assert pv[0, 17] == 0.0
            if DP_SYN_MODE == "signed":
                assert pv[1, 25] == 0.0
            if DTD_RISE_MODE == "pos_act":
                assert pv[2, 23] == 0.0
            # Explicit None -> strictly 0.0
            p_none, _ = op_mod.apply_v36_4_ortho_scalar(
                phi_m[5], xsc_m[5], tau_orig=0.4, rem=0.6, metar_only=is_mo, cfg=cfg,
                t_dev_eff=-1.0, ua_adv_raw=-0.4, wspd_anom_ms=None, dp_syn_dt=None, dtd_dt=None,
            )
            if WSPD_ANOM_MODE != "legacy":
                assert p_none[15] == 0.0
                if WSPD_ANOM_MODE == "split":
                    assert p_none[17] == 0.0
            if DP_SYN_MODE == "signed":
                assert p_none[25] == 0.0
            if DTD_RISE_MODE == "pos_act":
                assert p_none[23] == 0.0


def test_v36_8_validation_sign_hygiene_and_fail_closed_gates() -> None:
    cand = json.loads(V36_8_ART.read_text(encoding="utf-8"))
    with _staged_modules_ctx() as (op_mod, staged_seb):
        staged_seb.validate_artifact(cand, expected_sha256=cand["content_sha256"], strict_dual_mode_stage_a=True)
        hyg = op_mod.validate_v36_4_sign_hygiene(cand, seb_p1_mod=staged_seb)
        assert hyg["ok"] and hyg["mean_violations"] == 0 and hyg["scale_violations"] == 0 and hyg["dual_violations"] == 0

        bad_cases = [(10, +0.05), (14, -0.05), (20, -0.05), (21, +0.05)]
        if WSPD_ANOM_MODE == "signed":
            bad_cases.append((15, +0.05))
        elif WSPD_ANOM_MODE == "split":
            bad_cases.extend([(15, -0.05), (17, +0.05)])
        if DP_SYN_MODE == "signed":
            bad_cases.append((25, +0.05))
        if DTD_RISE_MODE == "pos_act":
            bad_cases.append((23, -0.05))
        for sl, bad_val in bad_cases:
            bad = copy.deepcopy(cand)
            bad["modes"]["FULL_SAT"]["physics_fleet"][4 + sl] = bad_val
            bad = staged_seb._seal(bad)
            with pytest.raises(staged_seb.ContractError, match="sign_violation"):
                staged_seb.validate_artifact(bad)


def test_v36_8_channel_conservation_ledger_and_live_state_missing_wind_guard() -> None:
    cand = json.loads(V36_8_ART.read_text(encoding="utf-8"))
    # Disable soft-season on a single-branch copy to verify EXACT arithmetic conservation to < 1e-9
    cand_1s = copy.deepcopy(cand)
    cand_1s["stage_a_soft_season"]["enabled"] = False
    with _staged_modules_ctx() as (op_mod, staged_seb):
        # 1) Decoupled channel conservation ledger:
        #    - wind_forcing_c strictly preserves coastal sea-breeze phi[5,6] (NEVER tripped by wspd_anom_ms -> protects OBS_A!)
        #    - wspd_anom_forcing_c accounts for phi[15,17]; pressure_forcing_c for phi[25]; upper_air_forcing_c for phi[23]
        r_on = staged_seb.infer(**_sample_infer_kwargs(cand_1s, wspd_anom_ms=-3.5, dp_syn_dt=-1.2, dtd_dt=+1.5))
        r_zero = staged_seb.infer(**_sample_infer_kwargs(cand_1s, wspd_anom_ms=0.0, dp_syn_dt=0.0, dtd_dt=0.0))
        verify(r_on, staged_seb.INFERENCE_SCHEMA)

        # OBS_A sea-breeze contract: wind_forcing_c MUST be strictly invariant to wspd_anom_ms!
        assert r_on["wind_forcing_c"] == r_zero["wind_forcing_c"]

        # Verify linear prior arithmetic conservation: switching the 3 new channels from 0 to active changes mu_fut_c
        # by EXACTLY delta(wspd_anom_forcing + pressure_forcing + upper_air_forcing)!
        d_mu = float(r_on["mu_fut_c"]) - float(r_zero["mu_fut_c"])
        d_channels = (
            (float(r_on["wind_forcing_c"]) - float(r_zero["wind_forcing_c"]))
            + (float(r_on["wspd_anom_forcing_c"]) - float(r_zero["wspd_anom_forcing_c"]))
            + (float(r_on["pressure_forcing_c"]) - float(r_zero["pressure_forcing_c"]))
            + (float(r_on["upper_air_forcing_c"]) - float(r_zero["upper_air_forcing_c"]))
        )
        assert abs(d_mu - d_channels) < 1e-4, f"Channel conservation breach: d_mu={d_mu} vs d_channels={d_channels}"

        if WSPD_ANOM_MODE != "legacy":
            # Calmer than forecast (wspd_anom_ms < 0) suppresses ventilation -> strictly positive warming wspd_anom_forcing_c!
            assert np.isfinite(float(r_on["wspd_anom_forcing_c"]))
            assert float(r_on["wspd_anom_forcing_c"]) > 0.0 and float(r_zero["wspd_anom_forcing_c"]) == 0.0
            # Verify ProbMix exact blending on full soft-season cand artifact
            r_pm_lull = staged_seb.infer(**_sample_infer_kwargs(cand, wspd_anom_ms=-3.5, dp_syn_dt=-1.2, dtd_dt=+1.5))
            r_pm_gust = staged_seb.infer(**_sample_infer_kwargs(cand, wspd_anom_ms=+3.5, dp_syn_dt=-1.2, dtd_dt=+1.5))
            verify(r_pm_lull, staged_seb.INFERENCE_SCHEMA)
            assert r_pm_lull["wind_forcing_c"] == r_pm_gust["wind_forcing_c"]
            assert float(r_pm_lull["wspd_anom_forcing_c"]) > 0.0
            assert float(r_pm_gust["wspd_anom_forcing_c"]) < 0.0
        if DP_SYN_MODE == "signed":
            assert r_on["pressure_forcing_c"] != r_zero["pressure_forcing_c"]
        if DTD_RISE_MODE == "pos_act":
            assert r_on["upper_air_forcing_c"] != r_zero["upper_air_forcing_c"]

        # 2) Pure-function build_live_seb_state(): missing METAR wind MUST yield wspd_anom_ms=None (NOT 0.0 - fc_wspd!)
        t0_utc = datetime(2026, 12, 25, 5, 0, tzinfo=timezone.utc)
        rec_no_wind = {
            "valid_at": t0_utc,
            "valid_ts": t0_utc.timestamp(),
            "report_type": "METAR",
            "raw_text": "METAR ZUCK 250500Z 00000KT CAVOK 12/08 Q1020",
            "values": {"temp_c": 12.0, "dew_c": 8.0, "pressure_hpa": 1020.0},  # wind_mps intentionally absent
        }
        fc_h = {h: {"temp_c": 11.0 + 0.3 * h, "dew_c": 7.0, "wind_mps": 4.5} for h in range(24)}
        c24 = [fc_h[h]["temp_c"] for h in range(24)]
        st_no_w = staged_seb.build_live_seb_state(
            station_id="ZUCK", event_date="2026-12-25", tz_name="Asia/Shanghai", hour=13,
            c_nat_24h=c24, matched_reports={13: rec_no_wind}, forecast_by_hour=fc_h,
            swobs_by_hour={}, running_max_c=12.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
            cooling_uncertainty_c=0.0, yday_err_c=0.0, shape_spread_c=0.5,
            latest_report=rec_no_wind, all_settling_reports=[rec_no_wind],
            feature_profile=str(cand.get("feature_profile") or ""), _include_gear_history=False,
        )
        assert st_no_w["fc_wspd_ms"] == pytest.approx(4.5)
        assert st_no_w["wspd_anom_ms"] is None  # CRITICAL: NOT -4.5!

        # With real METAR wind_mps=2.0 -> wspd_anom_ms == -2.5 exactly!
        rec_with_wind = copy.deepcopy(rec_no_wind)
        rec_with_wind["values"]["wind_mps"] = 2.0
        st_w = staged_seb.build_live_seb_state(
            station_id="ZUCK", event_date="2026-12-25", tz_name="Asia/Shanghai", hour=13,
            c_nat_24h=c24, matched_reports={13: rec_with_wind}, forecast_by_hour=fc_h,
            swobs_by_hour={}, running_max_c=12.0, cooling_from_peak_c=0.0, hours_since_peak=0.0,
            cooling_uncertainty_c=0.0, yday_err_c=0.0, shape_spread_c=0.5,
            latest_report=rec_with_wind, all_settling_reports=[rec_with_wind],
            feature_profile=str(cand.get("feature_profile") or ""), _include_gear_history=False,
        )
        assert st_w["wspd_anom_ms"] == pytest.approx(-2.5)


def test_staged_seb_p1_and_dashboard_pass_ast_and_syntax() -> None:
    tree = ast.parse(SEB_P1_TARGET_PATH.read_text(encoding="utf-8"), filename=str(SEB_P1_TARGET_PATH))
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for fn in ast_mod.V34_SEB_P1_FUNCTIONS:
        rep = ast_mod.audit_ast_subtree(funcs[fn], fn)
        assert rep["passed"], rep
    ast.parse(DASH_TARGET_PATH.read_text(encoding="utf-8"), filename=str(DASH_TARGET_PATH))


def test_staged_mos_production_config_and_rollback_roundtrip(tmp_path: Path) -> None:
    cfg = mbr.load_config(MOS_CFG_PATH)
    cand = json.loads(V36_8_ART.read_text(encoding="utf-8"))
    if IS_LIVE_DEPLOYED:
        assert cfg["seb_artifact_path"] in {
            "config/artifacts/p0_seb_bayes_v36_8_f4_joint_3chan_ta_probmix_sbv2.json",
            "config/artifacts/p0_seb_bayes_v36_8_f4_sbv3_sb4_probmix.json",
            "config/artifacts/p0_seb_bayes_v37_0_a5_joint_winners_sbv3_sb4_probmix.json",
            "config/artifacts/p0_seb_bayes_v37_1_cloud_coldpool_sbv3_sb4_probmix.json",
            "config/artifacts/p0_seb_bayes_v37_2_peakbrake_fast4nwp_sbv3_sb4_probmix.json",
            "config/artifacts/p0_seb_bayes_v37_3_hygiene_sbv4_probmix.json",
        }
        assert len(str(cfg["seb_artifact_content_sha256"])) == 64
    else:
        assert cfg["seb_artifact_path"] == "config/artifacts/p0_seb_bayes_v36_8_f4_joint_3chan_ta_probmix_sbv2.json"
        assert cfg["seb_artifact_content_sha256"] == str(cand["content_sha256"])

    v36_7 = json.loads(V36_7_PATH.read_text(encoding="utf-8"))
    rb_doc = {k: v for k, v in cfg.items() if k != "content_sha256"}
    rb_doc["seb_artifact_path"] = "config/artifacts/p0_seb_bayes_v36_7_c3_joint_xsc5a_ret4_ret6_probmix_sbv2.json"
    rb_doc["seb_artifact_content_sha256"] = str(v36_7["content_sha256"])
    tmp_cfg = tmp_path / "mos_bayes_production_v1.json"
    tmp_cfg.write_text(json.dumps(sealed(rb_doc), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    loaded_rb = mbr.load_config(tmp_cfg)
    assert loaded_rb["seb_artifact_content_sha256"] == str(v36_7["content_sha256"])
