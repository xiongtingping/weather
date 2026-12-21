"""Hard-gate AST zero-magic whitelist audit for production v34.0 modules & sealed artifact.

Verifies:
  1. `bayes_basket_target/p2_intraday_kalman.py` has ZERO unregistered magic literals
     and ZERO hand-tuned clips outside `{0.0, 1.0}`.
  2. All new v34 physics functions (`v34_*`) and textbook physical constants in
     `bayes_basket_target/seb_bayes_p1.py` have ZERO unregistered magic literals and
     ZERO hand-tuned clips outside `{0.0, 1.0}`.
  3. Detector self-test proves unregistered floats, magic ints, and hand-tuned clips are caught.
  4. Sealed `config/artifacts/p0_seb_bayes_v34.json` satisfies `magic_count_true <= 376`
     with `v34_new_magic_added == 0`.
"""
from __future__ import annotations

import ast
import json
import math
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
P2_KALMAN_PATH = ROOT / "bayes_basket_target" / "p2_intraday_kalman.py"
SEB_P1_PATH = ROOT / "bayes_basket_target" / "seb_bayes_p1.py"
V34_ARTIFACT_PATH = ROOT / "config" / "artifacts" / "p0_seb_bayes_v34.json"

V34_SEB_P1_FUNCTIONS: tuple[str, ...] = (
    "v34_pure_3tier_layer_select",
    "v34_compute_ri_b_sfc",
    "v34_compute_breakup_feasibility",
    "v34_report_has_frozen_or_snow",
    "v34_compute_phi24_cap_gate",
    "v34_compute_solar_sin_pos",
    "v34_compute_phi28_solar_geom_factor",
    "v34_compute_density_ratio",
    "v34_compute_legendre_rem",
    "v34_apply_kalman_stage_a_modulation",
)

V34_PHYSICS_CONSTANTS: tuple[str, ...] = (
    "V34_G_GRAV",
    "V34_GAMMA_D",
    "V34_RI_C",
    "V34_H_SCALE_M",
    "V34_T0_K",
    "V34_TIER_LOW_ELEV_M",
    "V34_TIER_MID_ELEV_M",
    "V34_Z_925_M",
    "V34_Z_850_M",
    "V34_Z_700_M",
    "V34_EPS",
    "V34_DEG_TO_RAD",
)

# Strictly whitelisted textbook physics, math, ISA, WMO, astronomical, structural & eps floats
WHITELIST_FLOATS: set[float] = {
    9.80665,         # g: standard Earth gravity [m s^-2]
    1004.67,         # c_p: specific heat of dry air [J kg^-1 K^-1]
    287.05,          # R_d: specific gas constant for dry air [J kg^-1 K^-1]
    0.00976,         # gamma_d = g / c_p: dry adiabatic lapse rate [K m^-1]
    0.25,            # Ri_c: Miles-Howard critical bulk Richardson number
    8434.5,          # H_scale = R_d * T0 / g: ISA isothermal scale height [m]
    273.15,          # T0_K: Kelvin freezing offset [K]
    1361.0,          # S0_SOLAR: total solar irradiance [W m^-2]
    0.5,             # WMO calm-wind floor / Boxcar half-width / 1/2
    550.0,           # TIER_LOW_ELEV_M [m]
    760.0,           # Z_925_M [m]
    1350.0,          # TIER_MID_ELEV_M [m]
    1460.0,          # Z_850_M [m]
    3010.0,          # Z_700_M [m]
    24.0,            # Hours per day
    180.0,           # Degrees per pi radians
    360.0,           # Full circle degrees
    3600.0,          # Seconds per hour
    math.pi,
    math.e,
    math.sqrt(2.0),
    0.0,
    1.0,
    2.0,
    1e-15,
    1e-12,
    1e-9,
    1e-6,
    1e-4,
}

WHITELIST_INTS: set[int] = {
    0, 1, 2,
    24, 180, 360, 3600,
    550, 760, 1350, 1460, 3010,
}

EXEMPT_INT_KW_NAMES: set[str] = {"indent", "max_workers", "ndigits", "decimals"}


def _build_parent_map(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    return parents


def _is_exempt_structural_int(node: ast.Constant, parents: dict[ast.AST, ast.AST]) -> bool:
    p = parents.get(node)
    if p is None:
        return False
    cur: ast.AST = node
    if isinstance(p, ast.UnaryOp) and isinstance(p.op, ast.USub):
        cur = p
        p = parents.get(cur)
        if p is None:
            return False
    if isinstance(p, (ast.Subscript, ast.Slice)):
        if isinstance(p, ast.Subscript) and p.slice is cur:
            return True
        if isinstance(p, ast.Slice) and cur in (p.lower, p.upper, p.step):
            return True
    if isinstance(p, ast.Tuple):
        gp = parents.get(p)
        if isinstance(gp, ast.Subscript) and gp.slice is p:
            return True
    if isinstance(p, ast.Call):
        fn = p.func.id if isinstance(p.func, ast.Name) else (p.func.attr if isinstance(p.func, ast.Attribute) else "")
        if fn in ("round", "around") and len(p.args) >= 2 and p.args[1] is cur:
            return True
    if isinstance(p, ast.keyword) and p.value is cur and p.arg in EXEMPT_INT_KW_NAMES:
        if p.arg == "max_workers":
            return isinstance(node.value, int) and 1 <= node.value <= 4
        return True
    return False


def _extract_numeric_literal(node: ast.AST) -> float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        if isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, (int, float)) and not isinstance(node.operand.value, bool):
            return -float(node.operand.value)
    return None


def audit_ast_subtree(tree: ast.AST, label: str) -> dict[str, Any]:
    """Audit an AST module or function subtree for unregistered magic numbers and hand-tuned clips."""
    parents = _build_parent_map(tree)
    violations: list[dict[str, Any]] = []
    clip_violations: list[dict[str, Any]] = []
    whitelisted_seen = 0
    structural_int_exempt = 0

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            val = node.value
            rec = {
                "line": getattr(node, "lineno", -1),
                "col": getattr(node, "col_offset", -1),
                "value": val,
                "type": type(val).__name__,
            }
            if isinstance(val, int):
                if val in WHITELIST_INTS:
                    whitelisted_seen += 1
                elif _is_exempt_structural_int(node, parents):
                    structural_int_exempt += 1
                else:
                    violations.append(rec)
            else:
                if any(abs(val - w) <= 1e-12 for w in WHITELIST_FLOATS):
                    whitelisted_seen += 1
                else:
                    violations.append(rec)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn_name = node.func.attr if isinstance(node.func, ast.Attribute) else (node.func.id if isinstance(node.func, ast.Name) else "")
        if fn_name == "clip":
            bound_args = list(node.args[1:]) + [kw.value for kw in node.keywords if kw.arg in ("a_min", "a_max", "min", "max")]
            for arg in bound_args:
                if isinstance(arg, ast.Constant) and arg.value is None:
                    continue
                num = _extract_numeric_literal(arg)
                if num is not None and num not in (0.0, 1.0):
                    clip_violations.append({"line": getattr(node, "lineno", -1), "kind": "clip", "bound": num})
        if fn_name in ("max", "min") and len(node.args) == 2:
            other_fn = "min" if fn_name == "max" else "max"
            for i_arg, arg in enumerate(node.args):
                if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == other_fn:
                    outer_b = _extract_numeric_literal(node.args[1 - i_arg])
                    if outer_b is not None and outer_b not in (0.0, 1.0):
                        clip_violations.append({"line": getattr(node, "lineno", -1), "kind": f"{fn_name}_{other_fn}_clamp", "bound": outer_b})
                    for inner_a in arg.args:
                        inner_b = _extract_numeric_literal(inner_a)
                        if inner_b is not None and inner_b not in (0.0, 1.0):
                            clip_violations.append({"line": getattr(arg, "lineno", -1), "kind": f"{fn_name}_{other_fn}_clamp", "bound": inner_b})

    return {
        "target": label,
        "n_whitelisted_numeric_literals": whitelisted_seen,
        "n_structural_int_exempt": structural_int_exempt,
        "n_unregistered_magic_violations": len(violations),
        "n_handtuned_clip_violations": len(clip_violations),
        "violations": violations,
        "clip_violations": clip_violations,
        "passed": (len(violations) == 0 and len(clip_violations) == 0),
    }


def test_p2_intraday_kalman_zero_magic_whitelist() -> None:
    tree = ast.parse(P2_KALMAN_PATH.read_text(encoding="utf-8"), filename=str(P2_KALMAN_PATH))
    rep = audit_ast_subtree(tree, str(P2_KALMAN_PATH))
    assert rep["passed"], f"AST magic-whitelist violations in p2_intraday_kalman.py:\n{json.dumps(rep, indent=2)}"


def test_seb_bayes_p1_v34_physics_functions_zero_magic_whitelist() -> None:
    tree = ast.parse(SEB_P1_PATH.read_text(encoding="utf-8"), filename=str(SEB_P1_PATH))
    funcs_by_name = {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
    }
    const_nodes: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            const_nodes[node.target.id] = node
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    const_nodes[t.id] = node

    for cname in V34_PHYSICS_CONSTANTS:
        assert cname in const_nodes, f"Missing expected v34 physics constant {cname} in seb_bayes_p1.py"
        rep = audit_ast_subtree(const_nodes[cname], f"seb_bayes_p1.{cname}")
        assert rep["passed"], f"Magic violation in {cname}:\n{json.dumps(rep, indent=2)}"

    for fname in V34_SEB_P1_FUNCTIONS:
        assert fname in funcs_by_name, f"Missing expected v34 physics function {fname} in seb_bayes_p1.py"
        rep = audit_ast_subtree(funcs_by_name[fname], f"seb_bayes_p1.{fname}")
        assert rep["passed"], f"Magic violation in {fname}:\n{json.dumps(rep, indent=2)}"


def test_v34_artifact_magic_budget_cap() -> None:
    doc = json.loads(V34_ARTIFACT_PATH.read_text(encoding="utf-8"))
    assert int(doc["magic_count_true"]) <= 376
    ledger = doc["magic_ledger"]
    assert int(ledger["v34_new_magic_added"]) == 0
    assert int(ledger["v34_total_magic_true"]) <= 376
    assert ledger["within_budget"] is True


def test_v34_ast_detector_rejects_magic_and_clips() -> None:
    bad_code = (
        "import numpy as np\n"
        "def f(x):\n"
        "    a = x * 0.37\n"
        "    b = np.clip(x, -2.0, 3.0)\n"
        "    c = max(0.0, min(4.5, x))\n"
        "    return a + b + c + 7\n"
    )
    good_code = (
        "import math\n"
        "import numpy as np\n"
        "G = 9.80665\n"
        "H_SCALE = 8434.5\n"
        "RI_C = 0.25\n"
        "def f(x, arr):\n"
        "    y = np.clip(x / (1.0 + RI_C), 0.0, 1.0)\n"
        "    z = arr[:, 24] * math.exp(-H_SCALE / (287.05 * 273.15 / G))\n"
        "    return round(float(y + z[0] + 0.5), 6)\n"
    )
    r_bad = audit_ast_subtree(ast.parse(bad_code), "bad_code")
    r_good = audit_ast_subtree(ast.parse(good_code), "good_code")
    assert not r_bad["passed"]
    assert r_bad["n_unregistered_magic_violations"] >= 4
    assert r_bad["n_handtuned_clip_violations"] >= 2
    assert r_good["passed"]
