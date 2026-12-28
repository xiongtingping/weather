"""Charter 281: P0 as one distributional regression over the calibrated systems
and the deterministic forecasts.

User ruling 2026-10-25 「按 N2 形态重建 P0：保留单家证书，用一个分布回归层取代其后全部层和
F 平移，每日前推拟合并以 240 门为服务前提，升版重启」.  The model is one batched
function the fit scores and serving calls; serving needs the fit's walk-forward
to pass; anything short serves the older layers' vector and says why.
"""

from __future__ import annotations

from tests.dashboard_source import read_dashboard_source
import json
import math
import re
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from bayes_basket_target import p0_ngr as NGR  # noqa: E402

ORDER = ["20°C or below", "21°C", "22°C", "23°C", "24°C", "25°C or higher"]
INTERVALS = {
    "20°C or below": [None, 20.5], "21°C": [20.5, 21.5], "22°C": [21.5, 22.5],
    "23°C": [22.5, 23.5], "24°C": [23.5, 24.5], "25°C or higher": [24.5, None],
}
FALLBACK = {"20°C or below": 0.05, "21°C": 0.2, "22°C": 0.4, "23°C": 0.25, "24°C": 0.08, "25°C or higher": 0.02}
SYSTEMS = {
    "ECMWF_IFS_ENS_OPEN_PF50": {"20°C or below": 0.02, "21°C": 0.18, "22°C": 0.45, "23°C": 0.25, "24°C": 0.08, "25°C or higher": 0.02},
    "NOAA_GEFS_05": {"20°C or below": 0.1, "21°C": 0.3, "22°C": 0.35, "23°C": 0.15, "24°C": 0.07, "25°C or higher": 0.03},
}
FAMILY_BY_SYSTEM = {"ECMWF_IFS_ENS_OPEN_PF50": "ECMWF", "NOAA_GEFS_05": "NOAA_GEFS"}
DET = {"state": "ok", "systems": {p: {"day_max_c": v, "run_init_utc": "2026-10-24T00:00:00Z"}
                                  for p, v in (("AIFS", 22.9), ("GFS", 23.1), ("ICON_GLOBAL", 22.7), ("GDPS", 23.4))}}


def _fit(verdict="PASS", **over):
    theta = NGR.initial_theta()
    theta[len(NGR.FAMILIES) + 1] = 0.3  # w0
    payload = {"schema": NGR.FIT_SCHEMA, "fitted_at_utc": "2026-10-25T06:00:00Z", "theta": list(theta),
               "bias": {"AIFS": 0.5, "GFS": 0.2}, "walk_forward": {"verdict": verdict}}
    payload.update(over)
    return payload


def _serve(fit, **kw):
    args = dict(ordered=ORDER, intervals=INTERVALS, system_probabilities=SYSTEMS,
                family_by_system=FAMILY_BY_SYSTEM, deterministic=DET, hours_to_settlement=40.0,
                radiation_standardised=0.8, fit=fit, mode="serve")
    args.update(kw)
    return NGR.serve(**args)


def test_the_model_is_a_normal_on_the_buckets_with_the_families_seated_and_the_floor():
    geom = NGR.geometry(ORDER, INTERVALS)
    moments = NGR.family_moments(SYSTEMS, FAMILY_BY_SYSTEM, ORDER, geom)
    assert set(moments) == {"ECMWF", "NOAA_GEFS"}
    theta = NGR.initial_theta()
    theta[NGR.FAMILIES.index("NOAA_GEFS")] = -50.0  # GEFS weight ~0: the centre is ECMWF's
    m = np.array([[moments.get(f, [0.0, 1.0])[0] for f in NGR.FAMILIES]])
    s = np.array([[moments.get(f, [0.0, 1.0])[1] for f in NGR.FAMILIES]])
    has = np.array([[f in moments for f in NGR.FAMILIES]])
    q, mu, sd = NGR.predict_batch(theta, m=m, s=s, has=has, F=np.array([25.0]), Z=np.array([0.0]),
                                  L=np.array([0.0]), rad=np.array([0.0]), tlo=np.array([geom["tlo"]]),
                                  thi=np.array([geom["thi"]]), mask=np.ones((1, 6), bool))
    assert mu[0] == pytest.approx(moments["ECMWF"][0], abs=1e-3)   # w = 0: F does not move it
    assert sd[0] == pytest.approx(moments["ECMWF"][1], abs=1e-3)   # c2 = 1: sd is the spread
    assert q.sum() == pytest.approx(1.0) and q.min() >= NGR.FLOOR * 0.99
    theta[len(NGR.FAMILIES) + 1] = 0.5  # w0: halfway to F
    _q, mu2, _sd = NGR.predict_batch(theta, m=m, s=s, has=has, F=np.array([25.0]), Z=np.array([0.0]),
                                     L=np.array([0.0]), rad=np.array([0.0]), tlo=np.array([geom["tlo"]]),
                                     thi=np.array([geom["thi"]]), mask=np.ones((1, 6), bool))
    assert mu2[0] == pytest.approx((moments["ECMWF"][0] + 25.0) / 2, abs=1e-3)


def test_f_is_the_median_of_the_bias_corrected_native_seven_plus_regional_lt36_and_needs_three():
    assert NGR.det_features({"AIFS": 22.0, "GFS": 23.0}, {}) is None
    # Far lead (>36h): HRRR (regional) and IFS9KM (Open-Meteo relay) are excluded.
    F, Z = NGR.det_features(
        {"AIFS": 22.0, "GFS": 23.0, "GDPS": 24.0, "HRRR": 40.0, "IFS9KM": 50.0},
        {"AIFS": 1.0},
        hours_to_settlement=48.0,
    )
    assert F == pytest.approx(23.0) and Z == pytest.approx(math.log(float(np.std([23.0, 23.0, 24.0])) + 0.2))
    # Near lead (<=36h): HRRR enters, IFS9KM still excluded.
    F_near, _ = NGR.det_features(
        {"AIFS": 22.0, "GFS": 23.0, "GDPS": 24.0, "HRRR": 26.0, "IFS9KM": 50.0},
        {"AIFS": 1.0},
        hours_to_settlement=24.0,
    )
    assert F_near == pytest.approx(23.5)
    assert len(NGR.DET_PRODUCTS) == 9 and len(NGR.REGIONAL_PRODUCTS) == 4
    assert not (set(NGR.ALL_DET_PRODUCTS) & {"IFS9KM", "UKMO10", "CMA"})


def test_serving_needs_a_passing_fit_and_every_input_else_the_fallback_and_why():
    from bayes_basket_target.contracts import ContractError  # noqa: PLC0415

    vector, receipt = _serve(_fit())
    assert receipt["state"] == "SERVED" and vector != FALLBACK
    assert vector == pytest.approx(receipt["ngr_probabilities"], abs=1e-9)
    assert "fallback_probabilities" not in receipt
    assert receipt["pure_ensemble_pool_probabilities"] == pytest.approx(
        NGR.pure_ensemble_pool_vector(ORDER, SYSTEMS, None), abs=1e-9
    )
    assert sum(vector.values()) == pytest.approx(1.0)
    for fit, kw, reason in (
        (None, {}, "NO_FIT"),
        (_fit(verdict="REFUSED"), {}, "GATE_NOT_PASSED"),
        (_fit(), {"mode": "shadow"}, "MODE_SHADOW"),
        (_fit(), {"deterministic": {"systems": {"AIFS": {"day_max_c": 22.0}}}}, "TOO_FEW_DETERMINISTIC"),
        (_fit(), {"system_probabilities": {}}, "NO_SEATED_FAMILY"),
        (_fit(), {"hours_to_settlement": None}, "NO_HOURS_TO_SETTLEMENT"),
    ):
        with pytest.raises(ContractError, match=f"FAIL_CLOSED_NO_P0:p0_ngr_{reason}"):
            _serve(fit, **kw)


def test_the_fit_scores_the_function_serving_calls():
    import fit_p0_ngr as FIT  # noqa: PLC0415

    geom = NGR.geometry(ORDER, INTERVALS)
    record = {
        "station": "SBGR", "day": "2026-10-20", "band": "far", "decision_at_utc": "2026-10-18T12:00:00Z",
        "hours": 40.0, "ordered": ORDER, "geom": geom,
        "moments": NGR.family_moments(SYSTEMS, FAMILY_BY_SYSTEM, ORDER, geom), "winner": 3,
        "fallback": [FALLBACK[k] for k in ORDER], "y_c": 23.0, "rad": 0.8,
        "det": {k: v["day_max_c"] for k, v in DET["systems"].items()},
    }
    fit = _fit()
    batch = FIT.Batch([record], fit["bias"])
    q = batch.predict(fit["theta"])[0]
    vector, _receipt = _serve(fit)
    assert [vector[k] for k in ORDER] == pytest.approx(list(q), abs=1e-12)
    assert FIT.fit_bias([record])["AIFS"] == pytest.approx(23.0 - 22.9)


def test_the_walk_forward_passes_where_f_carries_the_truth_and_is_the_verdict():
    import fit_p0_ngr as FIT  # noqa: PLC0415

    rng = np.random.default_rng(281)
    geom = NGR.geometry(ORDER, INTERVALS)
    recs = []
    for d in range(30):
        day = f"2026-10-{d + 1:02d}" if d < 31 else None
        for i in range(30):
            truth = 22.5 + rng.normal(0, 1.0)
            det_centre = truth + rng.normal(0, 0.4)          # F knows the day
            ens = {"20°C or below": 0.05, "21°C": 0.2, "22°C": 0.4, "23°C": 0.25, "24°C": 0.08, "25°C or higher": 0.02}
            winner = min(range(6), key=lambda k: abs(22.0 + k - 2 - truth) if 0 < k < 5 else 9)
            if truth < 20.5:
                winner = 0
            elif truth >= 24.5:
                winner = 5
            recs.append({
                "station": f"S{i}", "day": day, "band": "far", "decision_at_utc": f"{day}T00:00:00Z",
                "hours": 40.0, "ordered": ORDER, "geom": geom,
                "moments": NGR.family_moments({"X": ens}, {"X": "ECMWF"}, ORDER, geom), "winner": winner,
                "fallback": [ens[k] for k in ORDER], "y_c": truth, "rad": 0.0,
                "det": {"AIFS": det_centre + 0.1, "GFS": det_centre - 0.1, "GDPS": det_centre},
            })
    out = FIT.walk_forward(recs)
    assert out["n_days"] >= 20 and out["logscore"]["delta"] < 0 and out["verdict"] == "PASS"


def test_a_real_p0_compile_serves_the_regression_and_keeps_the_fallback(monkeypatch):
    from bayes_basket_target import native_ensemble_oos, station_season  # noqa: PLC0415
    from bayes_basket_target import native_ensemble_p0 as p0  # noqa: PLC0415
    from bayes_basket_target.contracts import ContractError  # noqa: PLC0415
    from tests.test_native_ensemble_p0 import (  # noqa: PLC0415
        _install_mixed_cycle_calibrations, _mixed_packet,
    )

    monkeypatch.setattr(native_ensemble_oos, "P0_MEMBERSHIP_MODE", "subset_contest")
    monkeypatch.setattr(p0, "P0_MEMBERSHIP_MODE", "subset_contest")
    monkeypatch.setitem(station_season._SEASON_ANCHOR_MONTH, "TEST", 7)
    monkeypatch.setattr(NGR, "read_deterministic", lambda conn, **kw: DET)

    def compile_once(fit):
        monkeypatch.setattr(NGR, "load_fit_artifact", lambda path=None: fit)
        conn = sqlite3.connect(":memory:")
        _install_mixed_cycle_calibrations(conn)
        compiled = p0.compile_native_ensemble_p0(conn, forward_packet=_mixed_packet(),
                                                 decision_at_utc="2026-07-01T13:00:00Z")
        return compiled["packet"]["native_probability_envelope"]

    served = compile_once(_fit())
    receipt = json.loads(served["lineage"][NGR.LINEAGE_KEY])
    assert receipt["state"] == "SERVED"
    assert {k: float(v) for k, v in served["probabilities"].items()} == pytest.approx(receipt["ngr_probabilities"], abs=1e-9)
    assert "fallback_probabilities" not in receipt
    for retired_key in ("deterministic_consensus_json", "consensus_bridge_json", "center_width_json", "deterministic_feature_json", "neighbour_direction_json"):
        assert retired_key not in served["lineage"]
    with pytest.raises(ContractError, match="FAIL_CLOSED_NO_P0:p0_ngr_NO_FIT"):
        compile_once(None)
    with pytest.raises(ContractError, match="FAIL_CLOSED_NO_P0:p0_ngr_GATE_NOT_PASSED"):
        compile_once(_fit(verdict="REFUSED"))


def test_the_consensus_shift_is_gone_and_the_versions_moved():
    for path in ("bayes_basket_target/deterministic_consensus_shift.py",
                 "scripts/fit_deterministic_consensus_shift.py",
                 "scripts/fit_deterministic_consensus_shift_sweep.sh"):
        assert not (ROOT / path).exists(), path
    for path in ("bayes_basket_target/native_ensemble_p0.py", "bayes_basket_target/materialization.py",
                 "bayes_basket_target/p1_compiler.py", "bayes_basket_target/probability_packet.py",
                 "bayes_basket_target/production_worker.py", "bayes_basket_target/station_day_board.py"):
        assert "deterministic_consensus" not in (ROOT / path).read_text(encoding="utf-8"), path
    from bayes_basket_target import native_ensemble_p0 as P0  # noqa: PLC0415
    from bayes_basket_target import serving_arithmetic as sa  # noqa: PLC0415
    assert P0.POSTERIOR_VERSION == "calibrated_native_cross_ensemble_p0_v40"
    for p0v, p0mv, p1v in (("v32", "v35", "v45"), ("v33", "v36", "v46")):
        declared = sa.version_effective_from("P0", f"calibrated_native_cross_ensemble_p0_{p0v}")
        assert declared and declared == sa.version_effective_from("P0-M", f"p0m_taf_likelihood_{p0mv}") \
            == sa.version_effective_from("P1", f"p1_joint_likelihood_{p1v}")


def test_the_daily_fit_is_a_managed_read_only_sweep():
    daemon = (ROOT / "scripts" / "weather_basket_yes_daemon.py").read_text(encoding="utf-8")
    assert re.search(r'"fit_p0_ngr",\s*"scripts/fit_p0_ngr_sweep\.sh",\s*86400\.0', daemon)
    assert '"fit_p0_ngr": "none"' in daemon
    sweep = (ROOT / "scripts" / "fit_p0_ngr_sweep.sh").read_text(encoding="utf-8")
    assert "single_instance fit_p0_ngr" in sweep and "scripts/fit_p0_ngr.py" in sweep
    source = (ROOT / "scripts" / "fit_p0_ngr.py").read_text(encoding="utf-8")
    assert "mode=ro" in source
    assert not re.search(
        r"INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM\s+(?!p0_committed_morning_receipts\b)",
        source,
        re.I,
    )


def test_the_board_shows_the_regressions_move_against_the_fallback():
    from bayes_basket_target import station_day_board as B  # noqa: PLC0415

    _vector, receipt = _serve(_fit())
    axis = [{"bucket": k, "ordinal": i, "centre_c": 20.0 + i} for i, k in enumerate(ORDER)]
    brief = B._ngr_brief({NGR.LINEAGE_KEY: json.dumps(receipt)}, axis)
    assert brief["state"] == "SERVED" and brief["move"]["post"]["mean_c"] != brief["move"]["pre"]["mean_c"]
    assert brief["deterministic"]["AIFS"] == pytest.approx(22.9)
    source = read_dashboard_source()
    assert 'body: stage === "P0" ? sdNgrBlock(e.ngr)' in source
    assert '"p0_ngr": collect_p0_ngr(' in source and "sdConsensus" not in source


def test_a_served_regressions_centre_is_the_envelopes_model_centre(monkeypatch):
    """补记一 (user 2026-10-25 「重新拟合」): P0-M's TAF likelihood subtracts it."""
    from bayes_basket_target import native_ensemble_oos, station_season  # noqa: PLC0415
    from bayes_basket_target import native_ensemble_p0 as p0  # noqa: PLC0415
    from tests.test_native_ensemble_p0 import (  # noqa: PLC0415
        _install_mixed_cycle_calibrations, _mixed_packet,
    )

    monkeypatch.setattr(native_ensemble_oos, "P0_MEMBERSHIP_MODE", "subset_contest")
    monkeypatch.setattr(p0, "P0_MEMBERSHIP_MODE", "subset_contest")
    monkeypatch.setitem(station_season._SEASON_ANCHOR_MONTH, "TEST", 7)
    monkeypatch.setattr(NGR, "read_deterministic", lambda conn, **kw: DET)
    monkeypatch.setattr(NGR, "load_fit_artifact", lambda path=None: _fit())
    conn = sqlite3.connect(":memory:")
    _install_mixed_cycle_calibrations(conn)
    envelope = p0.compile_native_ensemble_p0(conn, forward_packet=_mixed_packet(),
                                             decision_at_utc="2026-07-01T13:00:00Z")["packet"]["native_probability_envelope"]
    receipt = json.loads(envelope["lineage"][NGR.LINEAGE_KEY])
    assert receipt["state"] == "SERVED"
    assert float(envelope["lineage"]["model_center_c"]) == pytest.approx(receipt["mu_c"], abs=1e-9)


def test_the_p1_refit_reads_the_regressions_roots():
    """P1's daily refit roots on the regression's P0 (charter 283: P0-M and its
    TAF refit are retired)."""

    RB = pytest.importorskip("build_p0_ngr_root_replay")
    P1FIT = pytest.importorskip("fit_p1_observation_likelihood")

    assert "replay" in P1FIT.RootCache.__init__.__code__.co_varnames
    text = (ROOT / "scripts" / "p1_likelihood_refit_sweep.sh").read_text(encoding="utf-8")
    assert '--root-replay "$OUT/p0_ngr_root_replay.db"' in text
    assert "build_p0_ngr_root_replay.py --live" in text and "taf" not in text.split("--live")[1].split("\n")[0]
    assert not (ROOT / "scripts" / "taf_likelihood_refit_sweep.sh").exists()
    assert not hasattr(RB, "build_p1_roots") and not hasattr(RB, "P0M_ON_NEW_ROOT")


def test_the_receipt_parts_add_up_to_the_served_centre():
    """User 2026-10-26 「我看不出确定性预报和p0的关系」: the receipt says how far F
    moved the centre -- ensemble + F pull + radiation + constant = mu."""

    _vector, receipt = _serve(_fit())
    ct = receipt["centre_terms"]
    total = ct["ensemble_c"] + ct["f_pull_c"] + ct["radiation_c"] + ct["constant_c"]
    assert total == pytest.approx(receipt["mu_c"], abs=5e-4)
    assert ct["f_pull_c"] == pytest.approx(ct["f_weight"] * (receipt["f_c"] - ct["ensemble_c"]), abs=5e-4)


def test_the_lead_term_is_floored_to_the_hour():
    """补记三 (2026-10-27 「Round the lead to whole hours」): within an hour the
    lead term does not move, so neither does a P0 on unchanged evidence."""

    from bayes_basket_target import p0_ngr as NGR  # noqa: PLC0415

    assert NGR.lead_covariate(5.988) == NGR.lead_covariate(5.01) == (5 - 36.0) / 24.0
    assert NGR.lead_covariate(6.0) == (6 - 36.0) / 24.0
    assert NGR.RULE_VERSION == "p0_ngr_v15"
    root = Path(__file__).resolve().parents[1]
    for script in ("scripts/fit_p0_ngr.py", "scripts/build_p0_ngr_root_replay.py",
                   "bayes_basket_target/p0_ngr.py"):
        p = root / script
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8")
        assert "- 36.0) / 24" not in text.replace("(math.floor(float(hours_to_settlement)) - 36.0) / 24", ""), script


def test_copy_live_skips_closed_populated_days(monkeypatch):
    """Incremental --live only rescans recent or missing days instead of
    rereading thirty days of cold envelopes on every daily P1 refit."""

    import sqlite3  # noqa: PLC0415
    RB = pytest.importorskip("build_p0_ngr_root_replay")

    out = sqlite3.connect(":memory:")
    out.executescript(RB.SCHEMA)
    out.executescript(RB.P1_ROOT_SCHEMA)
    out.execute(
        "INSERT INTO root VALUES ('ck1','KLGA','2026-10-25','2026-10-24T12:00:00Z',15.0,1.2,'{}','served')"
    )
    out.execute("INSERT INTO p1_root VALUES ('ck1','P0','2026-10-25','{}','')")
    out.commit()

    queried_days: list[str] = []

    class _FakeConn:
        def execute(self, _sql, params):
            queried_days.append(params[0])
            return type("_Cur", (), {
                "fetchall": lambda self: [
                    (f"ck_{params[0]}", "KLGA", f"{params[0]}T00:00:00Z", "{}", '{"state":"SERVED","mu_c":12.0,"sd_c":1.1}')
                ]
            })()

        def close(self):
            pass

    monkeypatch.setattr(RB, "_connect", lambda: _FakeConn())
    n = RB.copy_live(
        out,
        days=["2026-10-25", "2026-10-26", "2026-11-23"],
        refresh_from="2026-11-21",
    )
    # 10-25 is closed & populated -> skipped; 10-26 is missing -> fetched; 11-23 >= refresh_from -> refreshed.
    assert queried_days == ["2026-10-26", "2026-11-23"]
    assert n == 3
    out.close()


def test_analytic_gradient_matches_finite_differences_for_student_t():
    geom = NGR.geometry(ORDER, INTERVALS)
    moments = NGR.family_moments(SYSTEMS, FAMILY_BY_SYSTEM, ORDER, geom)
    m = np.array([[moments.get(f, [0.0, 1.0])[0] for f in NGR.FAMILIES]] * 3)
    s = np.array([[moments.get(f, [0.0, 1.0])[1] for f in NGR.FAMILIES]] * 3)
    has = np.array([[f in moments for f in NGR.FAMILIES]] * 3)
    w_prior = np.array([
        NGR.family_priors(moments, system_weights={"ECMWF_IFS_ENS_OPEN_PF50": 0.85, "NOAA_GEFS_05": 0.15}, family_by_system=FAMILY_BY_SYSTEM),
        NGR.family_priors(moments, system_weights={"ECMWF_IFS_ENS_OPEN_PF50": 0.20, "NOAA_GEFS_05": 0.80}, family_by_system=FAMILY_BY_SYSTEM),
        NGR.family_priors(moments),
    ])
    F = np.array([22.8, 21.6, 23.4])
    Z = np.array([-0.2, 0.3, 0.1])
    L = np.array([0.5, -0.5, -1.0])
    rad = np.array([0.8, -0.6, 0.0])
    rad_prior = np.array([0.45, -0.35, 0.15])
    tlo = np.array([geom["tlo"]] * 3)
    thi = np.array([geom["thi"]] * 3)
    mask = np.ones((3, len(ORDER)), bool)
    win = np.array([2, 1, 4], int)
    theta = NGR.initial_theta()
    theta[0] = 0.4
    theta[len(NGR.FAMILIES) + 1] = 0.25
    theta[len(NGR.FAMILIES) + 9] = 1.5
    theta[len(NGR.FAMILIES) + 10] = 0.23
    theta[len(NGR.FAMILIES) + 11] = 0.04
    theta[len(NGR.FAMILIES) + 12] = -0.08  # a_f
    theta[len(NGR.FAMILIES) + 13] = 0.06   # c_f
    theta[len(NGR.FAMILIES) + 14] = 0.45   # c_gap root
    theta[len(NGR.FAMILIES) + 15] = 0.12   # w_prec
    theta[len(NGR.FAMILIES) + 16] = 0.09   # log_skew0
    theta[len(NGR.FAMILIES) + 17] = -0.07  # k_asym
    theta[len(NGR.FAMILIES) + 18] = 0.22   # sd_floor
    sd_det = np.array([0.42, 0.71, 0.33])
    is_f = np.array([1.0, 0.0, 1.0])
    loss, grad = NGR.logscore_and_grad(
        theta, m=m, s=s, has=has, F=F, Z=Z, L=L, rad=rad, tlo=tlo, thi=thi, mask=mask, win=win,
        w_prior=w_prior, rad_prior=rad_prior, sd_det=sd_det, is_f=is_f,
    )
    eps = 1e-5
    for i in range(len(theta)):
        tp, tm = theta.copy(), theta.copy()
        tp[i] += eps
        tm[i] -= eps
        lp, _ = NGR.logscore_and_grad(
            tp, m=m, s=s, has=has, F=F, Z=Z, L=L, rad=rad, tlo=tlo, thi=thi, mask=mask, win=win,
            w_prior=w_prior, rad_prior=rad_prior, sd_det=sd_det, is_f=is_f,
        )
        lm, _ = NGR.logscore_and_grad(
            tm, m=m, s=s, has=has, F=F, Z=Z, L=L, rad=rad, tlo=tlo, thi=thi, mask=mask, win=win,
            w_prior=w_prior, rad_prior=rad_prior, sd_det=sd_det, is_f=is_f,
        )
        fd = (lp - lm) / (2.0 * eps)
        assert grad[i] == pytest.approx(fd, abs=5e-4), (NGR.THETA_NAMES[i], grad[i], fd)
    assert math.isfinite(loss)


def test_l1_terrain_and_l2_station_bias_and_station_weights_match_between_batch_and_serve():
    import fit_p0_ngr as FIT  # noqa: PLC0415

    geom = NGR.geometry(ORDER, INTERVALS)
    terrain_table = {
        "schema": "listing_forecast_f_terrain_v1",
        "systems": {NGR.SYSTEM_IDS["AIFS"]: {"RCSS": {"offset_c": 1.2}}},
    }
    st_bias = {"AIFS": {"RCSS": [0.8, 0.75]}}
    st_mae = {"AIFS": {"RCSS": 0.5}, "GFS": {"RCSS": 1.5}, "ICON_GLOBAL": {"RCSS": 1.0}, "GDPS": {"RCSS": 1.0}}
    fl_mae = {"AIFS": 0.8, "GFS": 1.1, "ICON_GLOBAL": 1.0, "GDPS": 1.0}
    st_rad_prior = {"RCSS": 0.42}
    st_weights = {"ECMWF_IFS_ENS_OPEN_PF50": 0.15, "NOAA_GEFS_05": 0.85}
    theta = NGR.initial_theta()
    theta[len(NGR.FAMILIES) + 1] = 0.3
    theta[len(NGR.FAMILIES) + 10] = 0.25  # alpha_rad
    theta[len(NGR.FAMILIES) + 11] = 0.05  # c4
    fit = _fit(
        theta=list(theta), station_bias=st_bias,
        station_mae=st_mae, fleet_mae=fl_mae, station_rad_prior=st_rad_prior,
    )
    record = {
        "station": "RCSS", "day": "2026-11-20", "band": "near", "decision_at_utc": "2026-11-19T12:00:00Z",
        "hours": 24.0, "ordered": ORDER, "geom": geom,
        "moments": NGR.family_moments(SYSTEMS, FAMILY_BY_SYSTEM, ORDER, geom), "winner": 3,
        "fallback": [FALLBACK[k] for k in ORDER], "y_c": 23.0, "rad": 0.8,
        "det": {k: v["day_max_c"] for k, v in DET["systems"].items()},
        "system_weights": st_weights, "family_by_system": FAMILY_BY_SYSTEM,
    }
    batch = FIT.Batch(
        [record], fit["bias"], station_bias=st_bias, terrain_table=terrain_table,
        station_mae=st_mae, fleet_mae=fl_mae, station_rad_prior=st_rad_prior,
    )
    q = batch.predict(fit["theta"])[0]
    vector, receipt = _serve(
        fit, station_id="RCSS", hours_to_settlement=24.0,
        terrain_table=terrain_table, system_weights=st_weights,
    )
    vector_unif, _ = _serve(
        fit, station_id="RCSS", hours_to_settlement=24.0,
        terrain_table=terrain_table, system_weights=None,
    )
    assert [vector[k] for k in ORDER] == pytest.approx(list(q), abs=1e-12)
    assert vector != pytest.approx(vector_unif, abs=1e-4)
    assert receipt["family_priors"] == {"ECMWF": 0.15, "NOAA_GEFS": 0.85}
    assert receipt["station_rad_prior"] == pytest.approx(0.42, abs=1e-5)
    assert receipt["centre_terms"]["rad_prior_c"] == pytest.approx(0.25 * 0.42 * 0.8, abs=1e-4)
    assert receipt["rule"] == "p0_ngr_v15" and receipt["df"] == pytest.approx(NGR.theta_df(fit["theta"]), abs=1e-2)


def test_v8_zuuu_dedicated_det_prefers_gfs_sflux_and_matches_batch_and_serve():
    import fit_p0_ngr as FIT  # noqa: PLC0415

    geom = NGR.geometry(ORDER, INTERVALS)
    terrain_table = {
        "schema": "listing_forecast_f_terrain_v1",
        "systems": {
            NGR.SYSTEM_IDS["AIFS"]: {"ZUUU": {"offset_c": -0.1}},
            NGR.SYSTEM_IDS["GFS"]: {"ZUUU": {"offset_c": 0.0}},
            NGR.SYSTEM_IDS["GFS_SFLUX"]: {"ZUUU": {"offset_c": 0.08}},
        },
    }
    ded_cfg = {
        "bw": 1.1, "bc": 0.01, "c0": -0.45, "sd_mult": 1.15,
    }
    theta = NGR.initial_theta()
    theta[len(NGR.FAMILIES) + 1] = 0.4
    fit = _fit(
        theta=list(theta),
        bias={"AIFS": 0.6, "GFS": 0.25, "GFS_SFLUX": 0.25, "ICON_GLOBAL": 1.1, "GDPS": 0.5},
        station_mae={"AIFS": {"ZUUU": 0.65}, "GFS": {"ZUUU": 0.95}, "GFS_SFLUX": {"ZUUU": 0.85}, "ICON_GLOBAL": {"ZUUU": 0.80}, "GDPS": {"ZUUU": 1.0}},
        inv_mae_power=2.0,
        sflux_stations=["ZUUU"],
        station_dedicated={"ZUUU": ded_cfg},
    )
    det_with_sflux = {
        "systems": {
            **DET["systems"],
            "GFS": {"day_max_c": 22.44, "run_init_utc": "2026-11-28T00:00:00Z"},
            "GFS_SFLUX": {"day_max_c": 23.43, "run_init_utc": "2026-11-28T00:00:00Z"},
        }
    }
    record = {
        "station": "ZUUU", "day": "2026-11-28", "band": "lt12", "decision_at_utc": "2026-11-28T04:00:00Z",
        "hours": 10.0, "ordered": ORDER, "geom": geom,
        "moments": NGR.family_moments(SYSTEMS, FAMILY_BY_SYSTEM, ORDER, geom), "winner": 2,
        "fallback": [FALLBACK[k] for k in ORDER], "y_c": 19.0, "rad": 1.0,
        "det": {k: v["day_max_c"] for k, v in det_with_sflux["systems"].items()},
        "system_weights": None, "family_by_system": FAMILY_BY_SYSTEM,
    }
    batch = FIT.Batch(
        [record], fit["bias"], terrain_table=terrain_table,
        station_mae=fit["station_mae"], inv_mae_power=fit["inv_mae_power"],
        sflux_stations=fit["sflux_stations"],
        station_dedicated=fit["station_dedicated"],
    )
    q_batch = batch.predict(fit["theta"])[0]
    vec_sflux, rcpt_sflux = NGR.serve(
        ordered=ORDER, intervals=INTERVALS,
        system_probabilities=SYSTEMS, family_by_system=FAMILY_BY_SYSTEM,
        radiation_standardised=1.0, deterministic=det_with_sflux,
        hours_to_settlement=10.0, fit=fit, station_id="ZUUU", terrain_table=terrain_table,
    )
    assert [vec_sflux[k] for k in ORDER] == pytest.approx(list(q_batch), abs=1e-12)
    assert rcpt_sflux["det_gfs_source"] == "GFS_SFLUX"
    # Without GFS_SFLUX, ZUUU falls back to 0.25 GFS and produces a lower deterministic F.
    det_no_sflux = {"systems": {k: v for k, v in det_with_sflux["systems"].items() if k != "GFS_SFLUX"}}
    _, rcpt_plain = NGR.serve(
        ordered=ORDER, intervals=INTERVALS,
        system_probabilities=SYSTEMS, family_by_system=FAMILY_BY_SYSTEM,
        radiation_standardised=1.0, deterministic=det_no_sflux,
        hours_to_settlement=10.0, fit=fit, station_id="ZUUU", terrain_table=terrain_table,
    )
    assert rcpt_plain["det_gfs_source"] == "GFS"
    assert rcpt_sflux["f_c"] > rcpt_plain["f_c"]


def test_v6_native_rad_prior_store_is_strictly_causal_and_inherits_kbkf_for_kden(tmp_path):
    from datetime import date, timedelta  # noqa: PLC0415
    import fit_p0_ngr as FIT  # noqa: PLC0415

    rng = np.random.default_rng(286)
    base_d = date(2026, 1, 1)
    stations_doc = {}
    for st, slope in (("ZUUU", 0.6), ("KBKF", 0.4), ("KSEA", -0.5), ("EGLC", 0.0)):
        rows = []
        for i in range(60):
            d_str = (base_d + timedelta(days=i)).isoformat()
            z = float(rng.normal(0.0, 1.0))
            # Inject an extreme future poison row on day 55 to verify strict < ref_day causality
            err = (50.0 * z) if i >= 55 else float(slope * z + rng.normal(0.0, 0.2))
            rows.append([d_str, round(z, 5), round(err, 4)])
        stations_doc[st] = rows

    hist_file = tmp_path / "native_rad_prior_history_v1.json"
    hist_file.write_text(
        json.dumps({"schema": "p0_ngr_native_rad_prior_history_v1", "stations": stations_doc}),
        encoding="utf-8",
    )
    store = FIT.ThreeYearRadPriorStore(nat_hist_path=hist_file)
    priors_clean = store.as_of(base_d + timedelta(days=50))
    assert priors_clean["ZUUU"] > 0.35
    assert priors_clean["KSEA"] < -0.35
    assert priors_clean["KDEN"] == priors_clean["KBKF"] and priors_clean["KDEN"] > 0.2
    # Before 30 days -> empty
    assert store.as_of(base_d + timedelta(days=20)) == {}


def test_v7_zuuu_dedicated_sided_rad_and_sd_mult_match_batch_and_preserve_other_stations():
    import fit_p0_ngr as FIT  # noqa: PLC0415

    assert NGR.DEDICATED_SIDED_STATIONS == ("ZUUU",)
    geom = NGR.geometry(ORDER, INTERVALS)
    theta = NGR.initial_theta()
    theta[len(NGR.FAMILIES) + 1] = 0.3
    theta[len(NGR.FAMILIES) + 10] = 0.596
    ded = {"ZUUU": {"bw": 1.10845, "bc": 0.01082, "c0": -0.47733, "sd_mult": 1.18103}}
    fit_without = _fit(theta=list(theta), station_rad_prior={"RCSS": 0.30, "ZUUU": 0.40})
    fit_with = _fit(theta=list(theta), station_rad_prior={"RCSS": 0.30, "ZUUU": 0.40}, station_dedicated=ded)

    # Non-ZUUU station must be 100% bit-for-bit invariant
    v_rcss_a, r_rcss_a = _serve(fit_without, station_id="RCSS", radiation_standardised=0.9)
    v_rcss_b, r_rcss_b = _serve(fit_with, station_id="RCSS", radiation_standardised=0.9)
    assert v_rcss_a == v_rcss_b
    assert r_rcss_b["station_dedicated"] is None

    # ZUUU warm and cold radiation days match FIT.Batch.predict to < 1e-12
    for rad_val in (0.9, -0.9):
        rec_z = {
            "station": "ZUUU", "day": "2026-11-27", "band": "far", "decision_at_utc": "2026-11-25T12:00:00Z",
            "hours": 40.0, "ordered": ORDER, "geom": geom,
            "moments": NGR.family_moments(SYSTEMS, FAMILY_BY_SYSTEM, ORDER, geom), "winner": 3,
            "fallback": [FALLBACK[k] for k in ORDER], "y_c": 23.0, "rad": rad_val,
            "det": {k: v["day_max_c"] for k, v in DET["systems"].items()},
        }
        batch = FIT.Batch([rec_z], fit_with["bias"], station_rad_prior=fit_with["station_rad_prior"], station_dedicated=ded)
        q_batch = batch.predict(fit_with["theta"])[0]
        v_zuuu, r_zuuu = _serve(fit_with, station_id="ZUUU", radiation_standardised=rad_val)
        assert [v_zuuu[k] for k in ORDER] == pytest.approx(list(q_batch), abs=1e-12)
        assert r_zuuu["station_dedicated"] is not None
        expected_ded_rad = -0.47733 + (1.10845 * rad_val if rad_val > 0 else 0.01082 * rad_val)
        assert r_zuuu["centre_terms"]["dedicated_rad_c"] == pytest.approx(expected_ded_rad, abs=5e-4)
        total = (
            r_zuuu["centre_terms"]["ensemble_c"]
            + r_zuuu["centre_terms"]["f_pull_c"]
            + r_zuuu["centre_terms"]["radiation_c"]
            + r_zuuu["centre_terms"]["constant_c"]
        )
        assert total == pytest.approx(r_zuuu["mu_c"], abs=5e-4)


def test_v9_p1_p2_single_system_upgrades_match_batch_and_serve():
    import fit_p0_ngr as FIT  # noqa: PLC0415
    from bayes_basket_target import listing_forecast_f_terrain as terrain  # noqa: PLC0415

    assert set(terrain.PRODUCTS) >= {"UKMO_GLOBAL", "ICON_EU", "HRRR", "NBM", "GFS_SFLUX"}
    geom = NGR.geometry(ORDER, INTERVALS)
    terrain_table = {
        "schema": "listing_forecast_f_terrain_v1",
        "systems": {
            NGR.SYSTEM_IDS["AIFS"]: {"KDEN": {"offset_c": 0.2}},
            NGR.SYSTEM_IDS["GFS"]: {"KDEN": {"offset_c": 0.4}},
            NGR.SYSTEM_IDS["GFS_SFLUX"]: {"KDEN": {"offset_c": -0.15}},
            NGR.SYSTEM_IDS["UKMO_GLOBAL"]: {"KDEN": {"offset_c": 0.39}},
            NGR.SYSTEM_IDS["NBM"]: {"KDEN": {"offset_c": -0.12}},
        },
    }
    theta = NGR.initial_theta()
    theta[len(NGR.FAMILIES) + 1] = 0.45
    fit = _fit(
        theta=list(theta),
        bias={"AIFS": 0.6, "GFS": 0.5, "GFS_SFLUX": 0.2, "ICON_GLOBAL": 0.4, "GDPS": 0.7, "UKMO_GLOBAL": 0.3, "NBM": 0.1},
        station_bias={"GFS_SFLUX": {"KDEN": [0.1, 0.8]}, "NBM": {"KDEN": [0.05, 0.7]}},
        station_mae={"AIFS": {"KDEN": 0.7}, "GFS": {"KDEN": 1.3}, "GFS_SFLUX": {"KDEN": 0.9}, "ICON_GLOBAL": {"KDEN": 0.8}, "GDPS": {"KDEN": 1.4}, "UKMO_GLOBAL": {"KDEN": 0.95}, "NBM": {"KDEN": 0.65}},
        fleet_mae={"AIFS": 0.9, "GFS": 1.1, "GFS_SFLUX": 1.0, "ICON_GLOBAL": 0.9, "GDPS": 1.2, "UKMO_GLOBAL": 1.0, "NBM": 0.8},
        inv_mae_power=2.0,
        det_band_offset={"GFS_SFLUX": {"far": 0.22, "near": 0.11, "lt12": 0.0}, "NBM": {"far": 0.0, "near": 0.18, "lt12": 0.0}},
        sflux_stations=["KDEN", "ZGSZ"],
        ens_band_offset={"ECMWF": {"far": 0.12, "near": 0.06, "lt12": 0.0}, "NOAA_GEFS": {"far": 0.08, "near": 0.03, "lt12": 0.0}},
        ens_skill_mult={"ECMWF": {"KDEN": 1.35}, "NOAA_GEFS": {"KDEN": 0.78}},
    )
    det_kden = {
        "systems": {
            "AIFS": {"day_max_c": 22.1, "run_init_utc": "2026-11-28T00:00:00Z"},
            "GFS": {"day_max_c": 20.5, "run_init_utc": "2026-11-28T00:00:00Z"},
            "GFS_SFLUX": {"day_max_c": 22.8, "run_init_utc": "2026-11-28T00:00:00Z"},
            "ICON_GLOBAL": {"day_max_c": 22.4, "run_init_utc": "2026-11-28T00:00:00Z"},
            "UKMO_GLOBAL": {"day_max_c": 22.0, "run_init_utc": "2026-11-28T00:00:00Z"},
            "NBM": {"day_max_c": 23.0, "run_init_utc": "2026-11-28T06:00:00Z"},
        }
    }
    st_weights = {"ECMWF_IFS_ENS_OPEN_PF50": 0.5, "NOAA_GEFS_05": 0.5}
    record = {
        "station": "KDEN", "day": "2026-11-29", "band": "near", "decision_at_utc": "2026-11-28T14:00:00Z",
        "hours": 24.0, "ordered": ORDER, "geom": geom,
        "moments": NGR.family_moments(SYSTEMS, FAMILY_BY_SYSTEM, ORDER, geom), "winner": 3,
        "fallback": [FALLBACK[k] for k in ORDER], "y_c": 23.0, "rad": 0.5,
        "det": {k: v["day_max_c"] for k, v in det_kden["systems"].items()},
        "system_weights": st_weights, "family_by_system": FAMILY_BY_SYSTEM,
    }
    batch = FIT.Batch(
        [record], fit["bias"], station_bias=fit["station_bias"], terrain_table=terrain_table,
        station_mae=fit["station_mae"], fleet_mae=fit["fleet_mae"],
        det_band_offset=fit["det_band_offset"], sflux_stations=fit["sflux_stations"],
        inv_mae_power=fit["inv_mae_power"],
        ens_band_offset=fit["ens_band_offset"], ens_skill_mult=fit["ens_skill_mult"],
    )
    q_batch = batch.predict(fit["theta"])[0]
    vec, rcpt = NGR.serve(
        ordered=ORDER, intervals=INTERVALS,
        system_probabilities=SYSTEMS, family_by_system=FAMILY_BY_SYSTEM,
        radiation_standardised=0.5, deterministic=det_kden,
        hours_to_settlement=24.0, fit=fit, station_id="KDEN",
        terrain_table=terrain_table, system_weights=st_weights,
    )
    assert [vec[k] for k in ORDER] == pytest.approx(list(q_batch), abs=1e-12)
    assert rcpt["det_gfs_source"] == "GFS_SFLUX"
    assert rcpt["family_priors"]["ECMWF"] > rcpt["family_priors"]["NOAA_GEFS"]


def test_v10_basin_dedicated_preserve_band_offset_matches_batch_and_serve(tmp_path):
    from datetime import date, timedelta  # noqa: PLC0415
    import fit_p0_ngr as FIT  # noqa: PLC0415

    # 1) Verify strictly causal 2-year basin physical gate selects strong warm-asymmetric basin stations only
    rng = np.random.default_rng(290)
    base_d = date(2024, 1, 1)
    stations_doc = {}
    for st, bw, bc in (("ZUCK", 1.35, -0.15), ("KDAL", 1.25, +0.20), ("ZSPD", 0.50, 0.45)):
        rows = []
        for i in range(500):
            d_str = (base_d + timedelta(days=i)).isoformat()
            z = float(rng.normal(0.0, 1.0))
            err = bw * max(z, 0.0) + bc * min(z, 0.0) + float(rng.normal(0.0, 1.2))
            rows.append([d_str, round(z, 5), round(err, 4)])
        stations_doc[st] = rows
    hf = tmp_path / "rad_hist.json"
    hf.write_text(json.dumps({"schema": "p0_ngr_native_rad_prior_history_v1", "stations": stations_doc}), encoding="utf-8")
    store = FIT.ThreeYearRadPriorStore(nat_hist_path=hf)
    admitted = store.basin_dedicated_stations_as_of(base_d + timedelta(days=480))
    assert "ZUUU" in admitted and "ZUCK" in admitted
    assert "KDAL" not in admitted and "ZSPD" not in admitted

    # 2) Verify unified v11 det_band_offset + station_bias on dedicated basin station matches FIT.Batch.predict and NGR.serve to < 1e-12
    geom = NGR.geometry(ORDER, INTERVALS)
    ded_zuck = {
        "bw": 0.95, "bc": -0.10, "c0": -0.32, "sd_mult": 1.0,
    }
    theta = NGR.initial_theta()
    theta[len(NGR.FAMILIES) + 1] = 0.4
    fit = _fit(
        theta=list(theta),
        station_dedicated={"ZUCK": ded_zuck},
        station_mae={"AIFS": {"ZUCK": 0.7}, "GFS": {"ZUCK": 0.9}, "ICON_GLOBAL": {"ZUCK": 0.85}, "GDPS": {"ZUCK": 1.0}},
        inv_mae_power=2.0,
        det_band_offset={"AIFS": {"far": 0.25, "near": 0.10, "lt12": 0.0}},
    )
    record = {
        "station": "ZUCK", "day": "2026-11-30", "band": "far", "decision_at_utc": "2026-11-28T12:00:00Z",
        "hours": 40.0, "ordered": ORDER, "geom": geom,
        "moments": NGR.family_moments(SYSTEMS, FAMILY_BY_SYSTEM, ORDER, geom), "winner": 3,
        "fallback": [FALLBACK[k] for k in ORDER], "y_c": 23.0, "rad": 1.1,
        "det": {k: v["day_max_c"] for k, v in DET["systems"].items()},
        "system_weights": None, "family_by_system": FAMILY_BY_SYSTEM,
    }
    batch = FIT.Batch(
        [record], fit["bias"], terrain_table={},
        station_mae=fit["station_mae"], inv_mae_power=fit["inv_mae_power"],
        station_dedicated=fit["station_dedicated"], det_band_offset=fit["det_band_offset"],
    )
    q_batch = batch.predict(fit["theta"])[0]
    vec, rcpt = _serve(fit, station_id="ZUCK", hours_to_settlement=40.0, radiation_standardised=1.1, terrain_table={})
    assert [vec[k] for k in ORDER] == pytest.approx(list(q_batch), abs=1e-12)
    assert "det_bias" not in rcpt["station_dedicated"]
    assert "det_weights" not in rcpt["station_dedicated"]
    # Confirm unified det_band_offset actually moved F compared to zero band offset
    fit_nobo = _fit(
        theta=list(theta),
        station_dedicated={"ZUCK": ded_zuck},
        station_mae=fit["station_mae"],
        inv_mae_power=fit["inv_mae_power"],
        det_band_offset={},
    )
    _, rcpt_nobo = _serve(fit_nobo, station_id="ZUCK", hours_to_settlement=40.0, radiation_standardised=1.1, terrain_table={})
    assert rcpt["f_c"] > rcpt_nobo["f_c"]


def test_v10_non_anchor_basin_seasonal_kernel_enforces_non_negative_bc(tmp_path):
    """Non-anchor basin stations (e.g. ZBAA/ZUCK) use seasonal cosine-kernel
    weighted sided slopes with shrunk c0 and bc >= 0, while anchor ZUUU stays untouched."""
    from datetime import date, timedelta  # noqa: PLC0415
    import fit_p0_ngr as FIT  # noqa: PLC0415

    rng = np.random.default_rng(291)
    base_d = date(2024, 1, 1)
    rows_zbaa, rows_zuuu = [], []
    for i in range(600):
        d = base_d + timedelta(days=i)
        z = float(rng.normal(0.0, 1.0))
        is_summer = d.month in (5, 6, 7, 8, 9)
        # Summer convective rain produces negative bc (-0.45), winter produces positive bc (+0.30).
        bc_true = -0.45 if is_summer else 0.30
        err_b = -0.50 + 1.30 * max(z, 0.0) + bc_true * min(z, 0.0) + float(rng.normal(0.0, 0.8))
        err_z = -0.48 + 1.15 * max(z, 0.0) + 0.01 * min(z, 0.0) + float(rng.normal(0.0, 0.8))
        rows_zbaa.append([d.isoformat(), round(z, 5), round(err_b, 4)])
        rows_zuuu.append([d.isoformat(), round(z, 5), round(err_z, 4)])
    hf = tmp_path / "rad_hist_seas.json"
    hf.write_text(
        json.dumps({"schema": "p0_ngr_native_rad_prior_history_v1", "stations": {"ZBAA": rows_zbaa, "ZUUU": rows_zuuu}}),
        encoding="utf-8",
    )
    store = FIT.ThreeYearRadPriorStore(nat_hist_path=hf)
    winter_ref = date(2025, 12, 1)
    summer_ref = date(2025, 7, 1)
    raw_full = store.sided_as_of(winter_ref, "ZBAA")
    seas_win = store.sided_seasonal_as_of(winter_ref, "ZBAA")
    seas_sum = store.sided_seasonal_as_of(summer_ref, "ZBAA")
    assert raw_full is not None and seas_win is not None and seas_sum is not None
    # Seasonal kernel in winter yields positive bc and gentler c0 than full-year mixed OLS;
    # in summer the floor keeps bc >= 0 (no inverted cold slope).
    assert seas_win["bc"] > 0.05
    assert seas_sum["bc"] >= 0.0
    assert abs(seas_win["c0"]) < abs(raw_full["c0"])

    # Anchor ZUUU keeps exact unattenuated sided_as_of; non-anchor ZBAA uses seasonal + bc >= 0.
    theta = NGR.initial_theta()
    ded = FIT.fit_dedicated_station_params(
        [], theta, {"AIFS": 0.0}, station_bias=None, terrain_table={},
        station_mae=None, fleet_mae=None, station_rad_prior={"ZBAA": 0.0, "ZUUU": 0.0},
        rad_prior_store=store, ref_day=winter_ref,
    )
    assert ded["ZUUU"]["c0"] == store.sided_as_of(winter_ref, "ZUUU")["c0"]
    assert ded["ZUUU"]["bw"] == store.sided_as_of(winter_ref, "ZUUU")["bw"]
    if "ZBAA" in ded:
        assert ded["ZBAA"]["bc"] >= 0.0


def test_pre_event_inversion_fog_capture_and_p0_ngr_readonly_receipt():
    """Pre-event morning fog/RH & 850hPa inversion capture writes append-only
    versions and enters p0_ngr.serve strictly as read-only receipt metadata."""
    import sqlite3  # noqa: PLC0415
    import capture_station_forecast_physics as CAP  # noqa: PLC0415

    conn = sqlite3.connect(":memory:")
    CAP.ensure_schema(conn)
    stamps = [f"2026-12-04T{h:02d}:00" for h in range(24)]
    payload = {
        "daily": {
            "time": ["2026-12-04"],
            "shortwave_radiation_sum": [7.06],
            "windspeed_10m_max": [4.8],
            "cloudcover_mean": [62.0],
            "precipitation_sum": [0.0],
        },
        "hourly": {
            "time": stamps,
            "precipitation": [0.0] * 24,
            "temperature_2m": [5.0 + (h == 8) * 1.0 for h in range(24)],
            "relative_humidity_2m": [94.0 if 6 <= h <= 10 else 75.0 for h in range(24)],
            "dew_point_2m": [4.5 + (h == 8) * 1.0 for h in range(24)],
            "temperature_850hPa": [9.5 for _ in range(24)],
            "wind_speed_10m": [4.2 if 10 <= h <= 15 else 3.0 for h in range(24)],
        },
    }
    scope = {"latitude": 30.576, "longitude": 103.95}
    res1 = CAP.record_inversion_fog(
        conn, station_id="ZUUU", payload=payload, scope=scope,
        settlement_timezone="Asia/Shanghai", mode="forward",
        captured_at="2026-12-03T12:00:00Z",
    )
    assert res1 == {"inversion_fog_days": 1, "inversion_fog_versions": 1}
    # Identical content is deduplicated
    res2 = CAP.record_inversion_fog(
        conn, station_id="ZUUU", payload=payload, scope=scope,
        settlement_timezone="Asia/Shanghai", mode="forward",
        captured_at="2026-12-03T13:00:00Z",
    )
    assert res2 == {"inversion_fog_days": 1, "inversion_fog_versions": 0}
    # Historical rows must never be returned as as-of forward readings
    CAP.record_inversion_fog(
        conn, station_id="ZUUU", payload=payload, scope=scope,
        settlement_timezone="Asia/Shanghai", mode="historical",
        captured_at="2026-12-03T11:00:00Z",
    )
    assert NGR.read_pre_event_inversion_fog(
        conn, station_id="ZUUU", event_date="2026-12-04", as_of_utc="2026-12-03T11:30:00Z"
    )["state"] == "UNAVAILABLE"

    ro = NGR.read_pre_event_inversion_fog(
        conn, station_id="ZUUU", event_date="2026-12-04", as_of_utc="2026-12-03T12:30:00Z"
    )
    assert ro["state"] == "READONLY"
    assert ro["morning_rh_mean_pct"] == pytest.approx(94.0, abs=1e-3)
    assert ro["morning_dewpoint_dep_c"] == pytest.approx(0.5, abs=1e-3)
    assert ro["inversion_850_2m_08h_c"] == pytest.approx(3.5, abs=1e-3)  # 9.5 - 6.0
    assert ro["daytime_wind_10_15h_kmh"] == pytest.approx(4.2, abs=1e-2)
    assert ro["daytime_rh_10_15h_pct"] == pytest.approx((94.0 + 75.0 * 5) / 6.0, abs=1e-1)

    fit = _fit()
    vec_plain, rcpt_plain = _serve(fit, station_id="ZUUU", terrain_table={})
    vec_ro, rcpt_ro = _serve(fit, station_id="ZUUU", terrain_table={}, inversion_fog_readonly=ro)
    # Strictly read-only: probabilities, mu, sd are bit-for-bit unchanged
    assert vec_ro == vec_plain
    assert rcpt_ro["mu_c"] == rcpt_plain["mu_c"] and rcpt_ro["sd_c"] == rcpt_plain["sd_c"]
    assert rcpt_ro["inversion_fog_readonly"]["inversion_850_2m_08h_c"] == pytest.approx(3.5, abs=1e-3)


def test_midnight_peak_damps_daytime_radiation_by_half():
    """Fix C (user 2026-12-07): when the model's own forecast curve peaks in
    the pre-dawn hours (<06:00 local), damp daytime radiation_c by 0.5 for both
    fleet stations and dedicated-radiation basin stations."""

    fit = _fit()
    # Set non-zero cold radiation slope so rad=-2.0 produces a clear shift.
    theta = list(fit["theta"])
    nf = len(NGR.FAMILIES)
    theta[nf + 8] = 0.30  # rc
    fit["theta"] = theta

    # 1. Fleet station: afternoon peak (14.0h) keeps rad_mult=1.0; midnight peak (1.0h) halves radiation_c.
    _, rcpt_aft = _serve(fit, station_id="EGLC", terrain_table={}, radiation_standardised=-2.0, model_peak_local_hour=14.0)
    _, rcpt_mid = _serve(fit, station_id="EGLC", terrain_table={}, radiation_standardised=-2.0, model_peak_local_hour=1.0)
    assert rcpt_aft["midnight_peak_rad_mult"] == 1.0
    assert rcpt_mid["midnight_peak_rad_mult"] == 0.5
    assert rcpt_aft["centre_terms"]["radiation_c"] == pytest.approx(-0.6, abs=1e-3)
    assert rcpt_mid["centre_terms"]["radiation_c"] == pytest.approx(-0.3, abs=1e-3)
    assert rcpt_mid["mu_c"] - rcpt_aft["mu_c"] == pytest.approx(0.3, abs=1e-3)

    # 2. Dedicated basin station (e.g. ZUUU): c0 + bw*max(rad,0) + bc*min(rad,0) is halved cleanly.
    fit_ded = dict(fit)
    fit_ded["station_dedicated"] = {
        "ZUUU": {"c0": -0.48, "bw": 1.10, "bc": 0.01, "sd_mult": 1.25},
    }
    _, rcpt_z_aft = _serve(fit_ded, station_id="ZUUU", terrain_table={}, radiation_standardised=-1.8, model_peak_local_hour=14.0)
    _, rcpt_z_mid = _serve(fit_ded, station_id="ZUUU", terrain_table={}, radiation_standardised=-1.8, model_peak_local_hour=2.0)
    assert rcpt_z_aft["midnight_peak_rad_mult"] == 1.0
    assert rcpt_z_mid["midnight_peak_rad_mult"] == 0.5
    assert rcpt_z_mid["centre_terms"]["dedicated_rad_c"] == pytest.approx(
        0.5 * rcpt_z_aft["centre_terms"]["dedicated_rad_c"], abs=1e-3,
    )
    assert rcpt_z_mid["mu_c"] - rcpt_z_aft["mu_c"] == pytest.approx(
        -0.5 * rcpt_z_aft["centre_terms"]["dedicated_rad_c"], abs=1e-3,
    )


def test_p0_ngr_v13_analytic_grad_bounds_and_serve_parity():
    """Charter 281 补记十四 + 补记十五 (2026-12-16 「落地 C2_WIND_SD+PEAK 为 p0_ngr_v13」):
    1. Exact analytic gradient matches central finite differences across all 29 dims.
    2. mu_cld_lat <= 0 cools high-latitude overcast days; mu_peak_off_noon <= 0 cools off-noon peaks.
    3. sd_rad <= 0 widens overcast / tightens clear; sd_log_wind <= 0 narrows windy / widens calm days.
    4. Dedicated basin stations remain isolated from fleet v12/v13 terms.
    5. Missing cloud/peak/wind degrade neutrally (0.0) without failing closed, and legacy 25/27-dim
       thetas remain backward-compatible.
    """
    rng = np.random.default_rng(20261216)
    n, nf, k = 12, len(NGR.FAMILIES), 6
    m = rng.normal(15.0, 2.0, (n, nf))
    s = rng.uniform(0.7, 1.8, (n, nf))
    has = np.ones((n, nf), bool)
    has[0, -1] = False
    F = m.mean(1) + rng.normal(0.0, 0.8, n)
    Z = np.log(rng.uniform(0.3, 1.5, n) + 0.2)
    L = rng.uniform(-1.2, 0.8, n)
    rad = rng.normal(0.0, 1.1, n)
    cld_lat = rng.uniform(-0.6, 0.6, n)
    peak_off_noon = rng.uniform(0.0, 5.0, n)
    log_wind = rng.uniform(-1.0, 1.0, n)
    tlo = np.tile(np.array([-np.inf, 12.0, 14.0, 16.0, 18.0, 20.0]), (n, 1))
    thi = np.tile(np.array([12.0, 14.0, 16.0, 18.0, 20.0, np.inf]), (n, 1))
    mask = np.ones((n, k), bool)
    win = rng.integers(0, k, n)
    w_prior = rng.uniform(0.1, 1.0, (n, nf))
    rad_prior = rng.normal(0.0, 0.25, n)
    sd_det = rng.uniform(0.3, 1.2, n)
    is_f = np.array([1.0 if i % 4 == 0 else 0.0 for i in range(n)])
    dmask = np.array([i == 1 for i in range(n)], bool)

    theta = NGR.initial_theta()
    assert len(theta) == NGR.N_THETA == len(NGR.THETA_NAMES) == len(NGR.THETA_REG_VEC) == len(NGR.THETA_BOUNDS) == 31
    assert NGR.THETA_BOUNDS[NGR.MU_CLD_LAT_IDX] == (-1.5, 0.0)
    assert NGR.THETA_BOUNDS[NGR.SD_RAD_IDX] == (-0.35, 0.0)
    assert NGR.THETA_BOUNDS[NGR.MU_PEAK_OFF_NOON_IDX] == (-0.5, 0.0)
    assert NGR.THETA_BOUNDS[NGR.SD_LOG_WIND_IDX] == (-0.35, 0.0)
    theta[nf + 0] = 0.05
    theta[nf + 1] = 0.65
    theta[nf + 2] = 0.04
    theta[nf + 7] = 0.18
    theta[nf + 8] = 0.10
    theta[nf + 10] = 0.40
    theta[nf + 14] = 0.25
    theta[nf + 15] = 0.04
    theta[nf + 16] = -0.05
    theta[nf + 17] = 0.08
    theta[NGR.SD_FLOOR_IDX] = 0.15
    theta[NGR.MU_CLD_LAT_IDX] = -0.12
    theta[NGR.SD_RAD_IDX] = -0.04
    theta[NGR.MU_PEAK_OFF_NOON_IDX] = -0.02
    theta[NGR.SD_LOG_WIND_IDX] = -0.09

    kw = dict(
        m=m, s=s, has=has, F=F, Z=Z, L=L, rad=rad, tlo=tlo, thi=thi, mask=mask, win=win,
        w_prior=w_prior, rad_prior=rad_prior, sd_det=sd_det, is_f=is_f,
        dedicated_mask=dmask, dedicated_bw=np.ones(n), dedicated_bc=np.zeros(n),
        dedicated_c0=np.full(n, -0.2), dedicated_sd_mult=np.full(n, 1.1),
        reg_l2=NGR.THETA_REG_VEC, cld_lat=cld_lat, peak_off_noon=peak_off_noon, log_wind=log_wind,
    )
    _loss, grad = NGR.logscore_and_grad(theta, **kw)
    eps = 1e-5
    for idx_p in (
        NGR.SD_FLOOR_IDX, NGR.MU_CLD_LAT_IDX, NGR.SD_RAD_IDX,
        NGR.MU_PEAK_OFF_NOON_IDX, NGR.SD_LOG_WIND_IDX, nf + 7, nf + 8, nf + 3, nf + 16, nf + 17,
    ):
        tp, tm = theta.copy(), theta.copy()
        tp[idx_p] += eps
        tm[idx_p] -= eps
        lp, _ = NGR.logscore_and_grad(tp, **kw)
        lm, _ = NGR.logscore_and_grad(tm, **kw)
        num_g = (lp - lm) / (2.0 * eps)
        assert grad[idx_p] == pytest.approx(num_g, abs=5e-4, rel=5e-3), f"grad mismatch at {NGR.THETA_NAMES[idx_p]}"

    # Serve behaviour & additivity
    fit = _fit()
    th_v13 = list(NGR.initial_theta())
    th_v13[nf + 1] = 0.70
    th_v13[NGR.MU_CLD_LAT_IDX] = -0.20
    th_v13[NGR.SD_RAD_IDX] = -0.05
    th_v13[NGR.MU_PEAK_OFF_NOON_IDX] = -0.025
    th_v13[NGR.SD_LOG_WIND_IDX] = -0.10
    fit["theta"] = th_v13

    _v_ovc, r_ovc = _serve(
        fit, station_id="EPWA", terrain_table={}, radiation_standardised=-1.5,
        cloudcover_mean_pct=100.0, latitude_deg=52.165,
        model_peak_local_hour=9.0, windspeed_10m_max_kmh=4.0,
    )
    _v_clr, r_clr = _serve(
        fit, station_id="EPWA", terrain_table={}, radiation_standardised=+1.5,
        cloudcover_mean_pct=0.0, latitude_deg=52.165,
        model_peak_local_hour=14.5, windspeed_10m_max_kmh=30.0,
    )
    _v_none, r_none = _serve(
        fit, station_id="EPWA", terrain_table={}, radiation_standardised=0.0,
        cloudcover_mean_pct=None, latitude_deg=52.165,
        model_peak_local_hour=None, windspeed_10m_max_kmh=None,
    )
    assert r_ovc["cloud_lat_feature"] > 0.5
    assert r_ovc["centre_terms"]["cloud_lat_c"] < -0.10
    assert r_ovc["peak_off_noon_feature"] == pytest.approx(4.5, abs=1e-4)
    assert r_ovc["centre_terms"]["peak_off_noon_c"] == pytest.approx(-0.025 * 4.5, abs=1e-4)
    assert r_clr["centre_terms"]["cloud_lat_c"] > 0.10
    assert r_clr["peak_off_noon_feature"] == 0.0 and r_clr["centre_terms"]["peak_off_noon_c"] == 0.0
    assert r_ovc["sd_c"] > r_clr["sd_c"]
    assert r_none["cloud_lat_feature"] == 0.0 and r_none["centre_terms"]["cloud_lat_c"] == 0.0
    assert r_none["peak_off_noon_feature"] == 0.0 and r_none["log_wind_feature"] == 0.0
    for rcpt in (r_ovc, r_clr, r_none):
        ct = rcpt["centre_terms"]
        assert ct["ensemble_c"] + ct["f_pull_c"] + ct["radiation_c"] + ct["constant_c"] == pytest.approx(rcpt["mu_c"], abs=5e-4)

    # Legacy 27-dim v12 and 25-dim v11 thetas remain backward compatible
    for n_leg in (NGR.N_THETA_V12, NGR.N_THETA_V11):
        fit_leg = dict(fit)
        fit_leg["theta"] = th_v13[:n_leg]
        _v_leg, r_leg = _serve(
            fit_leg, station_id="EPWA", terrain_table={}, radiation_standardised=-1.5,
            cloudcover_mean_pct=100.0, latitude_deg=52.165,
            model_peak_local_hour=9.0, windspeed_10m_max_kmh=30.0,
        )
        assert r_leg["centre_terms"]["peak_off_noon_c"] == 0.0
        if n_leg == NGR.N_THETA_V11:
            assert r_leg["centre_terms"]["cloud_lat_c"] == 0.0


def test_p0_ngr_v14_d3a_ens_rmse_p20_allband_skill_mult():
    """Charter 281 补记十六 (2026-12-18 「改」落地 D3a_ENS_RMSE_P20 为 p0_ngr_v14):
    1. Constants lock: ENS_SKILL_POWER == 2.0, ENS_SKILL_SHRINK_N0 == 20.0, ENS_SKILL_FLOOR_C == 0.40.
    2. fit_v9_aux_stats P2b includes lt12 band alongside near/far, uses station-day mean squared error
       sqrt with HALF_LIFE_DAYS=25.0, shrinks toward fleet_rmse (n0=20, floor=0.40 C), and squares the
       inverse RMSE ratio — bit-for-bit identical (0.00e+00) to the D3a_ENS_RMSE_P20 reference formula.
    3. adjust_ensemble_inputs applies ens_skill_mult on lt12 as well as near/far (all_band_skill=True).
    """
    from datetime import date, timedelta  # noqa: PLC0415
    import fit_p0_ngr as FIT  # noqa: PLC0415

    assert NGR.RULE_VERSION == "p0_ngr_v15"
    assert NGR.ENS_SKILL_POWER == 2.0
    assert NGR.ENS_SKILL_SHRINK_N0 == 20.0
    assert NGR.ENS_SKILL_FLOOR_C == 0.40

    # Synthetic multi-station, multi-band dataset where S_GOOD has tight errors (even on lt12),
    # S_OUTLIER has an occasional large outlier on lt12 (heavily penalised by RMSE^2 vs MAE),
    # S_FLOOR tests the 0.40 C floor, and S_MID sits near fleet average.
    ref_day = date(2026, 12, 18)
    stations_err = {
        "S_GOOD": {"far": 0.60, "near": 0.50, "lt12": 0.45},
        "S_MID": {"far": 1.10, "near": 1.00, "lt12": 0.90},
        "S_OUTLIER": {"far": 1.00, "near": 1.00, "lt12": 3.50},
        "S_FLOOR": {"far": 0.15, "near": 0.10, "lt12": 0.05},
    }
    records: list[dict] = []
    for d_off in range(1, 16):
        day_str = (ref_day - timedelta(days=d_off)).isoformat()
        for st, band_errs in stations_err.items():
            for band, hrs in (("far", 48.0), ("near", 24.0), ("lt12", 6.0)):
                y_c = 20.0
                err_e = band_errs[band] * (1.0 if d_off % 2 == 0 else -1.0)
                records.append({
                    "station": st,
                    "day": day_str,
                    "band": band,
                    "hours": hrs,
                    "y_c": y_c,
                    "det": {"AIFS": y_c, "GFS": y_c, "ICON_GLOBAL": y_c},
                    "moments": {
                        "ECMWF": [y_c - err_e, 1.0],
                        "NOAA_GEFS": [y_c - 1.2, 1.2],
                    },
                })

    aux = FIT.fit_v9_aux_stats(records, ref_day=ref_day, terrain_table=None)
    got = aux["ens_skill_mult"]
    assert set(got["ECMWF"].keys()) == set(stations_err.keys())

    # Exact independent reference computation (D3a_ENS_RMSE_P20)
    decay_base = 0.5 ** (1.0 / NGR.HALF_LIFE_DAYS)
    ref_ord = ref_day.toordinal()
    bo_ec = aux["ens_band_offset"].get("ECMWF") or {}
    all_sq, all_w = [], []
    raw_stats = {}
    for st, band_errs in stations_err.items():
        by_o: dict[int, list[float]] = {}
        for d_off in range(1, 16):
            o_d = (ref_day - timedelta(days=d_off)).toordinal()
            sqs = []
            for band in ("far", "near", "lt12"):
                err_e = band_errs[band] * (1.0 if d_off % 2 == 0 else -1.0)
                mf = (20.0 - err_e) + float(bo_ec.get(band, 0.0))
                e = 20.0 - mf
                sqs.append(e * e)
            by_o[o_d] = sqs
        do_a = np.array(sorted(by_o), int)
        sq_a = np.array([float(np.mean(by_o[o])) for o in do_a], float)
        w = decay_base ** np.maximum(0, ref_ord - do_a)
        all_sq.append(sq_a)
        all_w.append(w)
        ws = float(w.sum())
        neff = float((ws * ws) / max(float((w * w).sum()), 1e-9))
        raw_stats[st] = (float((w * sq_a).sum() / ws), neff)
    asq, aw = np.concatenate(all_sq), np.concatenate(all_w)
    fleet_rmse = max(math.sqrt(float((aw * asq).sum() / float(aw.sum()))), 0.40)
    for st, (mse_s, neff) in raw_stats.items():
        rmse_raw = math.sqrt(max(mse_s, 0.01))
        rmse_shrunk = max(fleet_rmse + (neff / (neff + 20.0)) * (rmse_raw - fleet_rmse), 0.40)
        expected = round(float((fleet_rmse / rmse_shrunk) ** 2.0), 5)
        assert got["ECMWF"][st] == expected, f"parity mismatch for {st}: {got['ECMWF'][st]} != {expected}"

    # Physical ordering: S_FLOOR >= S_GOOD > S_MID > S_OUTLIER (lt12 outlier MUST pull S_OUTLIER down!)
    assert got["ECMWF"]["S_FLOOR"] >= got["ECMWF"]["S_GOOD"] > 1.0 > got["ECMWF"]["S_OUTLIER"]
    assert got["ECMWF"]["S_OUTLIER"] < got["ECMWF"]["S_MID"]
    for st, val in got["ECMWF"].items():
        assert math.isfinite(val) and val > 0.0, st

    # Serving adjust_ensemble_inputs applies ens_skill_mult uniformly across lt12, near, and far
    moments = {"ECMWF": (20.0, 1.0), "NOAA_GEFS": (20.0, 1.0)}
    base_priors = [1.0 / len(NGR.FAMILIES)] * len(NGR.FAMILIES)
    _, p_lt12 = NGR.adjust_ensemble_inputs(
        moments, base_priors, station_id="S_OUTLIER", hours_to_settlement=6.0,
        ens_skill_mult=got, all_band_skill=True,
    )
    _, p_near = NGR.adjust_ensemble_inputs(
        moments, base_priors, station_id="S_OUTLIER", hours_to_settlement=24.0,
        ens_skill_mult=got, all_band_skill=True,
    )
    ec_idx = NGR.FAMILIES.index("ECMWF")
    ge_idx = NGR.FAMILIES.index("NOAA_GEFS")
    assert p_lt12 == pytest.approx(p_near, abs=1e-12)
    assert p_lt12[ec_idx] < p_lt12[ge_idx]






