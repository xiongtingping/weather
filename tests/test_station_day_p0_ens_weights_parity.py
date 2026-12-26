"""Parity tests for P0 ensemble family weights (family_priors * exp(beta)) in station-day board."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

import pytest

from bayes_basket_target import p0_ngr as NGR
from bayes_basket_target import station_day_board as sdb

ROOT = Path(__file__).resolve().parents[1]
APP_03 = (ROOT / "scripts/dashboard_assets/app_03_health_and_sections.js").read_text(encoding="utf-8")
APP_05 = (ROOT / "scripts/dashboard_assets/app_05_station_day_core.js").read_text(encoding="utf-8")


def test_ngr_brief_computes_exact_station_effective_ens_weights(monkeypatch) -> None:
    fams = list(NGR.FAMILIES)
    betas = [-1.0, -0.8, 0.3, -1.1, 0.4, -0.4, 2.8][: len(fams)]
    theta = [*betas, *([0.0] * 16)]
    fit = {
        "schema": NGR.FIT_SCHEMA_V17,
        "rule": "p0_ngr_v17",
        "families": fams,
        "theta": theta,
        "bias": {},
    }
    monkeypatch.setattr(NGR, "load_fit_artifact", lambda path=None: fit)
    monkeypatch.setattr(NGR, "load_terrain_table", lambda path=None: None)

    priors = {fams[i]: w for i, w in enumerate([0.14, 0.28, 0.04, 0.09, 0.24, 0.04, 0.17][: len(fams)])}
    moments = {f: [10.5 + 0.2 * i, 0.8] for i, f in enumerate(fams)}
    receipt = {
        "rule": "p0_ngr_v17",
        "state": "SERVED",
        "hours_to_settlement": 8.0,
        "f_c": 11.4,
        "mu_c": 11.05,
        "sd_c": 0.9,
        "df": 10.0,
        "family_moments": moments,
        "family_priors": priors,
        "centre_terms": {"ensemble_c": 10.81, "f_pull_c": 0.24, "f_weight": 0.39},
        "deterministic": {},
    }
    brief = sdb._ngr_brief({NGR.LINEAGE_KEY: json.dumps(receipt)}, [], station="LFPB")
    assert brief is not None
    assert brief["family_priors"] == priors
    ew = brief["ens_weights"]
    assert set(ew.keys()) == set(fams)
    assert sum(ew.values()) == pytest.approx(1.0, abs=1e-4)

    raw = {fams[i]: priors[fams[i]] * math.exp(betas[i]) for i in range(len(fams))}
    tot = sum(raw.values())
    for f in fams:
        assert ew[f] == pytest.approx(raw[f] / tot, abs=1e-5)


def test_js_ngr_family_weights_supports_station_priors_and_fleet_default() -> None:
    node = shutil.which("node")
    if node is None:  # pragma: no cover
        pytest.skip("node is required")
    i0 = APP_03.index("function ngrFamilyWeights(")
    i1 = APP_03.index("function ngrFWeight(", i0)
    snippet = (
        "const NGR_FAM_CANONICAL = ['ECMWF','ECMWF_AIFS','NOAA_GEFS','NOAA_AIGEFS','DWD_ICON_EPS','ECCC_GEM','GOOGLE_WN3'];\n"
        "const NGR_FAM_BASE6 = NGR_FAM_CANONICAL.slice(0, 6);\n"
        + APP_03[i0:i1]
        + """
const theta = { beta_ECMWF: 0, beta_ECMWF_AIFS: Math.log(3) };
const fleetW = ngrFamilyWeights(theta, ['ECMWF', 'ECMWF_AIFS'], ['ECMWF', 'ECMWF_AIFS']);
const stW = ngrFamilyWeights(theta, ['ECMWF', 'ECMWF_AIFS'], ['ECMWF', 'ECMWF_AIFS'], { ECMWF: 0.75, ECMWF_AIFS: 0.25 });
console.log(JSON.stringify({ fleetW, stW }));
"""
    )
    out = subprocess.run([node, "-e", snippet], capture_output=True, text=True, check=True, timeout=15)
    res = json.loads(out.stdout)
    assert res["fleetW"]["ECMWF"] == pytest.approx(0.25)
    assert res["fleetW"]["ECMWF_AIFS"] == pytest.approx(0.75)
    # 0.75 * 1 vs 0.25 * 3 => equal 0.5 / 0.5
    assert res["stW"]["ECMWF"] == pytest.approx(0.5)
    assert res["stW"]["ECMWF_AIFS"] == pytest.approx(0.5)
    assert "G.ens_weights" in APP_05
    assert "G.family_priors" in APP_05
    assert "套集合加权中心" in APP_05
