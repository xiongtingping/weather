"""The dashboard's write path for the three live-preparation knobs.

Serves 127.0.0.1 only.  GET /api/state returns the three control files and
the contract facts the page's checklist renders; the POST endpoints below
move exactly one knob each, atomically (tmp + rename), inside hard bounds,
and append every change to an audit trail.  The page works without this
server -- controls simply render disabled with the command to start it.

What the live toggle does, stated here because it changed and the old
sentence is quoted all over this repo: until 2026-08-30 the worker was
contract-locked to production_no_live three times over, so arming placed no
order and could not.  The go-live migration removed that lock.  Arming now
starts live trading.

So the switch owns both operator gates rather than one of them.  Arming
writes the intent flag and lifts data/live_paused.flag; disarming places the
pause flag back before it records the intent.  One switch, both directions
(operator ruling, 2026-09-02): a go that leaves a second file to remember is
not a go, and the reader of a switch labelled ARMED is entitled to believe
money can move.

POST /api/kelly-fraction  {"value": 0.25}   -> kelly_fraction (凯利系数, charter 141)
POST /api/exposure        {"value": 0.80}   -> portfolio_risk_fraction (总敞口上限:
                  the share of the real account the basket's own open
                  exposure -- filled cost on unsettled station-days plus
                  resting buys, other lanes not counted -- may be; charter 223)
POST /api/station-sizing  {"value": 0.065}  -> station_day_sizing_fraction (单站日定注)
POST /api/station-ceiling {"value": 0.10}   -> station_day_ceiling_fraction (单站日上限)
POST /api/kelly  is retired: it wrote the exposure bound under Kelly's name, and a
                  board still open from before 2026-09-17 must fail loudly
                  rather than move the wrong dial.
POST /api/budget  {"value": 515}           -> target_remaining_budget_usdc
POST /api/lane-stake {"lane": "tail_short", "value": 10} -> one lane's per-trade stake_usdc
                  (秤砣线 charter 146; 远尾做空 H1 and Proper 下注线 charter 252)
POST /api/tiebreak-stake is retired (charter 252): /api/lane-stake took it over, and a
                  board still open from before must fail loudly rather than move nothing.
POST /api/lane    {"lane": "basket", "enabled": false} -> one strategy lane's switch (charter 146);
                  the board draws four of them -- 篮子, Proper 下注线, 秤砣线, 同心线 (charters 229, 231)
POST /api/live    {"enabled": true, "confirm": "LIVE", "by": "..."}
POST /api/allowlist {"stations": ["ZBAA", ...]}
POST /api/station-bar     {"station": "KSEA", "barred": true}
POST /api/station-waiver  {"station": "LIMC", "waived": true}
POST /api/station-hold    {"station": "KDAL", "held": true}
POST /api/station-bulk    {"action": "waive_all" | "bar_all"}
POST /api/manual-basket-order {"confirm":"BUY","station":"ZUUU","event_date":...,"batch_id":...,
                  "mode":"taker|maker|manual","legs":[{"bucket","shares","limit_price"}]}
                  -> the operator's own basket through the local gateway (board origin only)
GET  /api/station-day-holdings?station=ZUUU&event_date=... -> the wallet's shares (gateway) and
                  average cost (data API) on each rung of that day (board origin only)
GET  /api/station-day?station=ZUUU[&force=1|&token_only=1] -> one station's today and day-ahead
                  distributions, market, TAF/METAR (read-only; the board's 单站日 panel)

The three per-station ones are the station gate, one click each: 禁入 (the bar), 豁免
(trade before the evidence is in) and 待观察 (hold a qualified station back).
The bulk one moves every station at once (user, 2026-09-16): all open on a
waiver, or all barred.
All three are operator rulings and mutually exclusive, and the automatic
layer never touches a station carrying one.  Until 2026-09-02 the bar was
editable only by hand in the JSON, which is why it moved four times in one
day through a text editor and why one of those days is recorded in the file
as a same-day round trip.
"""

from __future__ import annotations

import faulthandler
import gzip
import json
import math
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
# The derivation this panel writes for, owned by the package because the
# send reads it too (bayes_basket_target.order_submission).  A copy here
# would be a second answer to "who may trade", and the board proved on
# 2026-08-31 how quickly two copies drift.
from bayes_basket_target import live_station_scope as scope_rules  # noqa: E402
from bayes_basket_target.database import HOT_ROOT as _HOT_ROOT  # noqa: E402
POLICY_PATH = ROOT / "config/trading/portfolio_capital_policy_v1.json"
RUNTIME_PATH = ROOT / "config/bayes_basket_target/no_live_runtime_v1.json"
# The live twin.  Production in production_live mode reads this file, not the
# no-live one, so a budget knob that wrote only the no-live file would be a
# dial connected to nothing -- the operator turns it, the number changes, and
# the running system never sees it.  Both are written whenever both exist.
LIVE_RUNTIME_PATH = ROOT / "config/bayes_basket_target/live_runtime_v1.json"
INTENT_PATH = ROOT / "config/trading/live_intent_v1.json"
EXCLUSION_PATH = ROOT / "config/trading/live_station_exclusions_v1.json"
AUDIT_PATH = ROOT / "data" / "live_control_audit.jsonl"
# Charter 141: read-only, for the station-day numbers the board shows.
SSOT_PATH = ROOT / "data" / "bayes_basket_target_ssot.db"
# Charter 141: the three capital dials, the file the resident re-reads before
# every compile (``basket_kernel.delta_v2.refresh_capital_layer``).
CAPITAL_LAYER_PATH = ROOT / "config/trading/capital_layer_v1.json"
# Charter 146: one switch per strategy lane, and the tiebreak lane's stake
# (user ruling 2026-09-18: 前端增加可自行调整每笔预算).  Read and written
# through ``bayes_basket_target.strategy_lanes`` so the board, the daemon and
# the submitter cannot hold different opinions about the file.
_DEFAULT_STRATEGY_LANES_PATH = ROOT / "config/trading/strategy_lanes_v1.json"
STRATEGY_LANES_PATH = _DEFAULT_STRATEGY_LANES_PATH
# The gateway's admission gate.  clob_order_service.mjs checks this file at
# every place-order, before any idempotency write, signing or exchange POST,
# and it stops every lane without exception.  The switch below owns it; the
# file stays the mechanism so a manual `touch` is still a working e-stop and
# so the install and cutover scripts that place it keep working unchanged.
PAUSE_FLAG_PATH = ROOT / "data" / "live_paused.flag"
PORT = 8788

# Charter 141: this knob is the whole-book exposure bound on the real
# account (the non-cash share: positions plus resting buys), so it may go to
# the whole account.
KELLY_BOUNDS = (0.05, 1.00)
KELLY_STEP_MAX = 1.00
EXPOSURE_BOUNDS = (0.05, 1.00)
BUDGET_BOUNDS = (0.0, 2000.0)
# The budget moves in whole multiples of 5 USDC (operator ruling,
# 2026-09-16).  Held here rather than only on the board's stepper, so a
# value that did not come from the board cannot put an odd cent back.
BUDGET_MULTIPLE = 5.0
STATION_RE = re.compile(r"^[A-Z0-9]{3,6}$")
_EXECUTION_MODE: str | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    ).replace("+00:00", "Z")


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_atomic(path: Path, payload: dict) -> None:
    handle, tmp = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name, suffix=".tmp"
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _pause_present() -> bool:
    return PAUSE_FLAG_PATH.is_file()


def _place_pause() -> bool:
    """Stop the gateway.  Returns whether this call is what stopped it."""

    if _pause_present():
        return False
    PAUSE_FLAG_PATH.parent.mkdir(parents=True, exist_ok=True)
    PAUSE_FLAG_PATH.touch()
    return True


def _lift_pause() -> bool:
    """Let the gateway admit orders.  Returns whether a flag was removed."""

    if not _pause_present():
        return False
    PAUSE_FLAG_PATH.unlink()
    return True


def _audit(entry: dict) -> None:
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(
            {"at_utc": _now(), **entry}, ensure_ascii=False,
        ) + "\n")


def _execution_mode() -> str:
    """The mode the production lane is compiled for, cached for the process.

    Read from the compiled constant rather than from a config file: the
    files describe two contracts that both exist on disk, and which one is
    in force is a property of the code.  Import failure answers "unknown"
    and the caller falls back to the no-live file -- the conservative
    direction, and the payload names the file it read so a reader can tell
    the fallback from the answer.
    """

    global _EXECUTION_MODE
    if _EXECUTION_MODE is None:
        try:
            from bayes_basket_target.production import (  # noqa: PLC0415
                PRODUCTION_EXECUTION_MODE,
            )
            _EXECUTION_MODE = str(PRODUCTION_EXECUTION_MODE)
        except Exception:  # noqa: BLE001
            _EXECUTION_MODE = "unknown"
    return _EXECUTION_MODE


def state() -> dict:
    policy = _read(POLICY_PATH)
    runtime = _read(RUNTIME_PATH)
    intent = _read(INTENT_PATH)
    paused = _pause_present()
    _scope = live_stations()
    # The contract the running mode selects.  This block read the no-live
    # file unconditionally, so after the go-live migration minted the live
    # twin it reported live_submit_authorized=false about a system whose
    # contract said true -- and the arming hover text on the board is
    # computed from exactly these three fields.  The two files carry the
    # same budget, which is why the same mistake went unnoticed elsewhere
    # for a week; naming the file read is the part that stops it repeating.
    mode = _execution_mode()
    contract_path = (
        LIVE_RUNTIME_PATH
        if mode == "production_live" and LIVE_RUNTIME_PATH.is_file()
        else RUNTIME_PATH
    )
    contract = _read(contract_path)
    contracts = {
        "execution_mode": mode,
        "runtime_file": contract_path.name,
        "live_submit_authorized": contract.get("live_submit_authorized"),
        "places_orders": contract.get("places_orders"),
        "calls_order_gateway": contract.get("calls_order_gateway"),
        "policy_authority_scope": policy.get("authority_scope"),
    }
    capital = _read_capital_layer()
    return {
        "schema": "live_control_state_v1",
        "at_utc": _now(),
        # Charter 141: the kernel's Kelly fraction, a real dial now.
        "kelly": {
            "kelly_fraction": capital["kelly_fraction"],
            "bounds": KELLY_BOUNDS,
            "step": 0.05,
        },
        # The whole-book exposure bound (this key was "kelly" until
        # 2026-09-17, which is what it was never).
        "exposure": {
            "portfolio_risk_fraction": policy["portfolio_risk_fraction"],
            "bounds": EXPOSURE_BOUNDS,
            "step": 0.05,
        },
        "station_sizing": {
            "station_day_sizing_fraction": capital["station_day_sizing_fraction"],
            "bounds": CAPITAL_BOUNDS["station_day_sizing_fraction"],
            "step": 0.005,
        },
        "station_ceiling": {
            "station_day_ceiling_fraction": capital["station_day_ceiling_fraction"],
            "bounds": CAPITAL_BOUNDS["station_day_ceiling_fraction"],
            "step": 0.01,
        },
        "budget": {
            # From the same mode-selected file as the contract facts above.
            # set_budget writes both twins, so they normally agree; when a
            # mirror write has failed, the number production will actually
            # spend is the one to show.
            "target_remaining_budget_usdc": contract.get(
                "target_remaining_budget_usdc",
                runtime["target_remaining_budget_usdc"],
            ),
            "bounds": BUDGET_BOUNDS,
            "step": BUDGET_MULTIPLE,
            "multiple": BUDGET_MULTIPLE,
        },
        # Charter 141: the station-day's two numbers, read-only.  The
        # per-station dollar dial they replace never bounded spend.
        "capital_layer": _capital_layer_state(),
        # Charter 146/252: every dialled lane's per-trade stake, and the lane
        # switches beside them.
        "lane_stakes": _lane_stakes_state(),
        "lane_daily_costs": _lane_daily_costs_state(),
        "strategy_lanes": _strategy_lanes_state(),
        "live": {
            "enabled": intent["live_enabled"],
            "armed_by": intent.get("armed_by"),
            "armed_at_utc": intent.get("armed_at_utc"),
            # Both halves of the one switch.  They can still disagree --
            # `touch data/live_paused.flag` is a working e-stop and the
            # gateway installer places one -- so the board gets the pair and
            # the derived answer, never one of the two on its own.  A reader
            # asking "is it sending" gets that question answered here.
            "submission_paused": paused,
            "submitting": bool(
                intent["live_enabled"]
                and not paused
                and contracts["live_submit_authorized"] is True
            ),
            # The derived set, not the stored one: a reader asking what
            # trades has to get the answer the system would act on, and in
            # all_except_barred mode the stored list is not that answer.
            "station_scope": _scope["scope"],
            "station_allowlist": _scope["stations"],
            "station_probation": _scope["probation"],
            # A waived station is live without having qualified, so the
            # reason has to travel with the answer -- otherwise the only way
            # to explain why a three-settlement station trades is to open the
            # config and know the mechanism exists.
            "station_probation_waivers": _scope.get("probation_waivers") or [],
            # The third switch.  A held station is out of the batch by
            # somebody's decision rather than by its settlement count, and a
            # board that could not tell the two apart would draw a hand
            # ruling as arithmetic.
            "station_probation_holds": _scope.get("probation_holds") or [],
            "station_exclusions": _scope["barred"],
            # Which of the two bar lists a station sits on.  The switch
            # behaves differently on them -- releasing an automatic bar has
            # to record a ruling as well, or the sweep undoes the click --
            # so the board has to be able to draw the difference.
            "station_bar_sources": scope_rules.operator_bar_sources(
                EXCLUSION_PATH
            ),
            "minimum_settlements_to_qualify": _scope["minimum_settlements"],
            "pinned_allowlist": intent.get("station_allowlist") or [],
        },
        "contracts": contracts,
    }


def set_exposure(value: float) -> dict:
    """The whole-book exposure bound (charter 141): positions plus resting buys
    may be at most this share of the real account."""

    if not EXPOSURE_BOUNDS[0] <= value <= EXPOSURE_BOUNDS[1]:
        raise ValueError(
            f"exposure out of bounds {EXPOSURE_BOUNDS}: {value}"
        )
    policy = _read(POLICY_PATH)
    before = float(policy["portfolio_risk_fraction"])
    policy["portfolio_risk_fraction"] = round(float(value), 4)
    _write_atomic(POLICY_PATH, policy)
    _audit({
        "knob": "portfolio_risk_fraction",
        "before": before, "after": policy["portfolio_risk_fraction"],
    })
    return state()


def _capital_kernel():
    from bayes_basket_target.basket_kernel import delta_v2  # noqa: PLC0415

    return delta_v2


def _read_capital_layer() -> dict:
    """The dials as the file says them, else the kernel's defaults."""

    kernel = _capital_kernel()
    try:
        raw = _read(CAPITAL_LAYER_PATH)
        if raw.get("schema") != kernel.CAPITAL_LAYER_SCHEMA:
            raise ValueError("capital_layer_schema_invalid")
        return {**kernel.validate_capital_layer(raw), "source": "config"}
    except Exception:  # noqa: BLE001 -- a missing or bad file reads as defaults
        return {**kernel.CAPITAL_LAYER_DEFAULTS, "source": "defaults"}


def _set_capital_dial(key: str, value: float) -> dict:
    kernel = _capital_kernel()
    current = _read_capital_layer()
    before = current[key]
    proposed = {
        k: current[k] for k in kernel.CAPITAL_LAYER_DEFAULTS
    }
    proposed[key] = round(float(value), 4)
    try:
        values = kernel.validate_capital_layer(proposed)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(str(exc)) from exc
    payload = {
        "schema": kernel.CAPITAL_LAYER_SCHEMA,
        **values,
        "updated_at_utc": _now(),
    }
    if CAPITAL_LAYER_PATH.is_file():
        existing = _read(CAPITAL_LAYER_PATH)
        if existing.get("rationale"):
            payload["rationale"] = existing["rationale"]
    _write_atomic(CAPITAL_LAYER_PATH, payload)
    _audit({"knob": key, "before": before, "after": values[key]})
    return state()


def _lanes_module():
    from bayes_basket_target import strategy_lanes  # noqa: PLC0415

    return strategy_lanes


def _effective_strategy_lanes_path() -> Path:
    if STRATEGY_LANES_PATH != _DEFAULT_STRATEGY_LANES_PATH:
        return STRATEGY_LANES_PATH
    return _lanes_module().config_path()


def _read_strategy_lanes() -> dict:
    return _lanes_module().load_strategy_lanes(_effective_strategy_lanes_path())


def _strategy_lanes_state() -> dict:
    doc = _read_strategy_lanes()
    lanes = {
        name: {"enabled": bool(lane.get("enabled") is True)}
        for name, lane in doc["lanes"].items()
    }
    for name, stages in _lane_opening_stages(doc).items():
        lanes[name]["opening_stages"] = stages
    return {
        "source": doc.get("source"),
        "updated_at_utc": doc.get("updated_at_utc"),
        "lanes": lanes,
    }


def _lane_opening_stages(doc: dict) -> dict:
    """Charter 229: the stages the basket and the tiebreak lane may open on,
    read where each rule lives -- the basket's in the compile, the tiebreak
    lane's in its lane file -- so the board's switches say what they reach
    without restating a rule.  A lane whose answer cannot be read is left
    out rather than guessed."""

    lanes = _lanes_module()
    order = lanes.KNOWN_STAGES
    out: dict = {}
    try:
        from bayes_basket_target.delta_v2_runtime import (  # noqa: PLC0415
            BASKET_BUYING_STAGES,
        )
        out[lanes.LANE_BASKET] = [s for s in order if s in BASKET_BUYING_STAGES]
    except Exception:  # noqa: BLE001
        pass
    return out


_PNL_CALENDAR_CACHE_LOCK = threading.Lock()
_PNL_CALENDAR_CACHE: dict[str, Any] = {"ts": 0.0, "payload": None}
_PNL_CALENDAR_CACHE_TTL_SEC = 15.0


def _pnl_calendar_state(*, force: bool = False) -> dict:
    """Fast read-only snapshot of active-lane PnL calendar (obs_vs_fc_shift + seb_edge_stop)."""
    now_mono = time.monotonic()
    with _PNL_CALENDAR_CACHE_LOCK:
        cached = _PNL_CALENDAR_CACHE.get("payload")
        if (
            not force
            and cached is not None
            and (now_mono - float(_PNL_CALENDAR_CACHE.get("ts") or 0.0)) < _PNL_CALENDAR_CACHE_TTL_SEC
        ):
            return cached

    import calibration_dashboard as cd  # noqa: PLC0415

    conn = cd._connect(cd.DEFAULT_DB)
    try:
        obs_lane = cd.collect_obs_vs_fc_shift_lane(conn)
        seb_lane = cd.collect_seb_edge_stop_lane(conn)
    finally:
        conn.close()
    payload = {
        "refreshed_at_utc": _now(),
        "obs_vs_fc_shift_lane": obs_lane,
        "seb_edge_stop_lane": seb_lane,
        "expansion_temp_monitor": cd.collect_expansion_temp_monitor(),
    }
    with _PNL_CALENDAR_CACHE_LOCK:
        _PNL_CALENDAR_CACHE["ts"] = time.monotonic()
        _PNL_CALENDAR_CACHE["payload"] = payload
    return payload


def _lane_stakes_state() -> dict:
    """Each dialled lane's stake as the lane will read it, with its bounds
    (``strategy_lanes.STAKE_DIALS``)."""

    lanes = _lanes_module()
    doc = _read_strategy_lanes()
    out: dict[str, dict] = {}
    for name, dial in lanes.STAKE_DIALS.items():
        target_lane = str(dial.get("lane") or name)
        field = str(dial.get("field") or "stake_usdc")
        lane_doc = doc["lanes"][target_lane]
        val = lane_doc.get(field)
        if val is None:
            val = lane_doc.get("stake_usdc")
        out[name] = {
            "stake_usdc": val,
            "bounds": list(dial["bounds"]),
            "step": dial["step"],
            "enabled": lane_doc.get("enabled") is True,
        }
    return out


def _lane_daily_costs_state() -> dict:
    """Each dialled lane's daily cost cap as the lane will read it, with its bounds
    (``strategy_lanes.DAILY_COST_DIALS``)."""

    lanes = _lanes_module()
    doc = _read_strategy_lanes()
    return {
        name: {
            "max_daily_cost_usdc": doc["lanes"][name].get("max_daily_cost_usdc"),
            "bounds": list(dial["bounds"]),
            "step": dial["step"],
            "enabled": doc["lanes"][name].get("enabled") is True,
        }
        for name, dial in lanes.DAILY_COST_DIALS.items()
    }


def _write_strategy_lanes(mutate) -> None:
    """Rewrite the lane file through ``mutate(document)``, keeping every
    field the operator or a charter wrote there.  An unreadable file is not
    edited into shape: the operator sees it refuse and repairs it."""

    lanes = _lanes_module()
    current = _read_strategy_lanes()
    if current.get("source") == "unreadable":
        raise ValueError(f"strategy_lanes_unreadable:{current.get('reason')}")
    target_lanes_path = _effective_strategy_lanes_path()
    try:
        document = _read(target_lanes_path)
    except Exception:  # noqa: BLE001 -- no file yet: start from the defaults
        document = {}
    if not isinstance(document.get("lanes"), dict):
        document["lanes"] = {}
    for name in lanes.KNOWN_LANES:
        document["lanes"].setdefault(name, {})
        for key, value in current["lanes"][name].items():
            document["lanes"][name].setdefault(key, value)
    document.setdefault("schema", lanes.SCHEMA)
    mutate(document)
    document["updated_at_utc"] = _now()
    _write_atomic(target_lanes_path, document)


def set_lane_stake(lane: str, value: float) -> dict:
    """POST /api/lane-stake {"lane": "obs_vs_fc_shift_a", "value": 3}: one dialled
    lane or sub-lane's per-trade stake."""

    lanes = _lanes_module()
    name = str(lane or "").strip()
    stake = lanes.validate_lane_stake(name, value)
    dial = lanes.STAKE_DIALS[name]
    target_lane = str(dial.get("lane") or name)
    field = str(dial.get("field") or "stake_usdc")
    before = _lane_stakes_state()[name]["stake_usdc"]

    def mutate(document: dict) -> None:
        document["lanes"][target_lane][field] = stake

    _write_strategy_lanes(mutate)
    _audit({"knob": f"{name}_{field}", "before": before, "after": stake})
    return state()


def set_lane_daily_cost(lane: str, value: float) -> dict:
    """POST /api/lane-daily-cost {"lane": "obs_vs_fc_shift", "value": 100}: one
    dialled lane's daily budget ceiling (max_daily_cost_usdc)."""

    lanes = _lanes_module()
    name = str(lane or "").strip()
    cap = lanes.validate_lane_daily_cost(name, value)
    before = _lane_daily_costs_state()[name]["max_daily_cost_usdc"]

    def mutate(document: dict) -> None:
        document["lanes"][name]["max_daily_cost_usdc"] = cap

    _write_strategy_lanes(mutate)
    _audit({"knob": f"{name}_max_daily_cost_usdc", "before": before, "after": cap})
    return state()


def set_lane_enabled(lane: str, enabled: bool, by: str = "") -> dict:
    """POST /api/lane {"lane": "basket", "enabled": false}: one lane's switch."""

    lanes = _lanes_module()
    name = str(lane or "").strip()
    if name not in lanes.KNOWN_LANES:
        raise ValueError(f"strategy_lane_unknown:{name}")
    before = _strategy_lanes_state()["lanes"][name]["enabled"]

    def mutate(document: dict) -> None:
        document["lanes"][name]["enabled"] = bool(enabled)
        document["lanes"][name][
            "paused_at_utc" if not enabled else "enabled_at_utc"
        ] = _now()

    _write_strategy_lanes(mutate)
    _audit({"knob": f"strategy_lane:{name}", "before": before, "after": bool(enabled), "by": str(by or "")})
    return state()


def set_kelly_fraction(value: float) -> dict:
    return _set_capital_dial("kelly_fraction", value)


def set_station_sizing(value: float) -> dict:
    return _set_capital_dial("station_day_sizing_fraction", value)


def set_station_ceiling(value: float) -> dict:
    return _set_capital_dial("station_day_ceiling_fraction", value)


def set_budget(value: float) -> dict:
    if not BUDGET_BOUNDS[0] <= value <= BUDGET_BOUNDS[1]:
        raise ValueError(
            f"budget out of bounds {BUDGET_BOUNDS}: {value}"
        )
    units = float(value) / BUDGET_MULTIPLE
    if abs(units - round(units)) > 1e-9:
        raise ValueError(
            f"budget must be a whole multiple of {BUDGET_MULTIPLE:g}: {value}"
        )
    runtime = _read(RUNTIME_PATH)
    before = float(runtime["target_remaining_budget_usdc"])
    runtime["target_remaining_budget_usdc"] = round(float(value), 2)
    _write_atomic(RUNTIME_PATH, runtime)
    if LIVE_RUNTIME_PATH.is_file():
        live_runtime = _read(LIVE_RUNTIME_PATH)
        live_runtime["target_remaining_budget_usdc"] = runtime[
            "target_remaining_budget_usdc"
        ]
        _write_atomic(LIVE_RUNTIME_PATH, live_runtime)
    _audit({
        "knob": "target_remaining_budget_usdc",
        "before": before, "after": runtime["target_remaining_budget_usdc"],
        "wrote_live_twin": LIVE_RUNTIME_PATH.is_file(),
    })
    return state()


CAPITAL_BOUNDS = {
    "station_day_sizing_fraction": (0.005, 0.25),
    "station_day_ceiling_fraction": (0.01, 0.50),
}


def _capital_layer_state() -> dict:
    """Charter 141's station-day fractions and the latest real account read."""

    out: dict = {}
    try:
        capital = _read_capital_layer()
        out.update({
            "rule": _capital_kernel().CAPITAL_LAYER_RULE_VERSION,
            "kelly_fraction": capital["kelly_fraction"],
            "sizing_fraction": capital["station_day_sizing_fraction"],
            "ceiling_fraction": capital["station_day_ceiling_fraction"],
            "source": capital["source"],
        })
    except Exception as exc:  # noqa: BLE001 -- a state read never fails the page
        out["error"] = f"{type(exc).__name__}:{exc}"[:160]
    if not Path(SSOT_PATH).is_file():
        return out
    try:
        import sqlite3  # noqa: PLC0415

        conn = sqlite3.connect(
            f"file:{SSOT_PATH}?mode=ro",
            uri=True, timeout=5.0,
        )
        try:
            row = conn.execute(
                "SELECT observed_at_utc,cash_usdc,positions_value_usdc,"
                "equity_usdc,resting_buy_usdc FROM basket_target_account_equity"
                " ORDER BY observed_at_utc DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
        if row is not None:
            out["account"] = {
                "observed_at_utc": row[0], "cash_usdc": row[1],
                "positions_value_usdc": row[2], "equity_usdc": row[3],
                "resting_buy_usdc": row[4],
            }
    except Exception as exc:  # noqa: BLE001
        out["account_error"] = f"{type(exc).__name__}:{exc}"[:160]
    return out


def set_live(enabled: bool, confirm: str, by: str) -> dict:
    """Move both operator gates at once, in the order that cannot leak.

    Two gates stop a live order and both are the operator's: the intent flag
    this file writes, and data/live_paused.flag, which the gateway reads at
    every place-order.  Until 2026-09-02 the switch moved only the first, so
    ARMED meant "armed, and now go delete a file" -- and the reverse asymmetry
    was worse, because a disarm left the gateway open and relied on the worker
    honouring the flag.  Operator ruling: the switch is the whole control.

    The order is the safety property, not an implementation detail.

    * Arming writes the intent first, then lifts the pause.  Between the two
      the system is armed-and-paused, which is stopped.
    * Disarming places the pause first, then writes the intent.  Between the
      two the system is paused-and-armed, which is also stopped.

    Either way the intermediate state is a stopped one, so a crash between
    the two writes cannot leave a gateway that sends without an operator who
    said so.  Lifting the pause is the last thing that happens on the way up
    and the first on the way down.

    The pause flag stays a real file, and the e-stop it has always been: a
    hand `touch` still stops every lane instantly.  What changes is that
    nobody has to remember it to go live -- and if the two ever disagree,
    state() reports both and the board draws the disagreement rather than
    picking one to believe.
    """

    if enabled and confirm != "LIVE":
        raise ValueError("arming live intent requires confirm='LIVE'")
    intent = _read(INTENT_PATH)
    before = bool(intent["live_enabled"])
    paused_before = _pause_present()

    moved = False
    flag_error = ""

    if not enabled:
        # Stop first, record second.  A failure here does not abandon the
        # disarm: the intent flag still has to go down, because the worker
        # reads it and a half-done stop must end on the stopping side.
        try:
            moved = _place_pause()
        except OSError as exc:
            flag_error = f"{type(exc).__name__}: {exc}"

    intent["live_enabled"] = bool(enabled)
    intent["armed_by"] = str(by or "dashboard") if enabled else None
    intent["armed_at_utc"] = _now() if enabled else None
    intent["updated_at_utc"] = _now()
    _write_atomic(INTENT_PATH, intent)

    if enabled:
        try:
            moved = _lift_pause()
        except OSError as exc:
            # Armed but still paused: the old two-key state, which is
            # stopped.  Reported rather than swallowed -- a switch reading
            # ARMED while a flag it could not remove still stops every
            # order is the exact lie this change exists to end, so it must
            # not return a success.
            flag_error = f"{type(exc).__name__}: {exc}"

    _audit({
        "knob": "live_enabled", "before": before,
        "after": intent["live_enabled"], "by": intent["armed_by"],
        "pause_flag_before": paused_before,
        "pause_flag_after": _pause_present(),
        "pause_flag_moved": bool(moved),
        **({"pause_flag_error": flag_error} if flag_error else {}),
    })
    if flag_error:
        raise RuntimeError((
            "intent armed but the gateway pause flag could not be lifted, "
            "so nothing will be sent: "
            if enabled else
            "intent lowered but the gateway pause flag could not be placed, "
            "so only the worker-side stop is in force: "
        ) + flag_error)
    return state()


def excluded_stations() -> set:
    """Stations barred from live trading, read fresh on every call.

    Read rather than cached because the file is the authority and an
    operator may edit it between requests; a stale copy would silently
    re-admit a station somebody just barred.  The rule itself -- two lists,
    one bar, fail open -- lives in ``bayes_basket_target.live_station_scope``
    now, because the send reads it too and a second copy here is how the
    screen and the gateway come to disagree about who is barred.
    """

    return scope_rules.barred_stations(EXCLUSION_PATH)


# Re-exported rather than restated: callers (the board, the tests, the
# migration) import these names from this module, and a second definition is
# a second thing to keep in step.
SCOPE_QUALIFIED = scope_rules.SCOPE_QUALIFIED
SCOPE_ALL_EXCEPT_BARRED = scope_rules.SCOPE_ALL_EXCEPT_BARRED
SCOPE_EXPLICIT = scope_rules.SCOPE_EXPLICIT
SSOT_DB = scope_rules.SSOT_DB
MIN_SETTLEMENTS_TO_QUALIFY = scope_rules.MIN_SETTLEMENTS_TO_QUALIFY


def tradeable_stations() -> set:
    """Every station the model actually produces for, read from the book."""

    return scope_rules.tradeable_stations()


def settlement_counts() -> dict:
    """How much evidence each station has actually produced."""

    return scope_rules.settlement_counts()


def live_stations() -> dict:
    """The three states, derived, with the operator's three switches applied.

    Paths are passed rather than defaulted so a test can point this whole
    control plane at a copy: monkeypatching ``INTENT_PATH`` has to move the
    derivation as well as the writers, or ``state()`` answers about the live
    configuration a test believed it had replaced.
    """

    return scope_rules.live_stations(
        intent_path=INTENT_PATH, exclusion_path=EXCLUSION_PATH,
    )


# --- the three operator switches ---------------------------------------
#
# 禁入 / 豁免 / 待观察, one click each, and all three are operator rulings:
# the automatic layer never touches a station that carries one.  They are
# mutually exclusive at this boundary rather than by a check somewhere
# downstream -- a station that is both barred and waived is a file that
# states two things, and whichever reader wins is an accident.
#
# The bar was hand-editable only until 2026-09-02, which is why it moved
# four times in a day through a text editor and why two of those moves are
# recorded in the file as a same-day round trip.  A ruling that has to be
# typed into JSON is a ruling that gets postponed.


def _station(value: str) -> str:
    station = str(value or "").strip().upper()
    if not STATION_RE.match(station):
        raise ValueError(f"bad station id: {value!r}")
    return station


def _book_rows(stations) -> dict:
    """Each station's own numbers, so a hand-ruled row carries its evidence.

    Same definition as the board's, and the board's is the live book since
    2026-09-16 (user ruling: the paper ledger is a rule comparator, so what
    a station is ruled on is its real money): the settled live baskets'
    stake and P&L summed, and ``settlements`` counts the settled live
    station-days.  A bar written without them would be a name in a list,
    and the next reader would have to re-derive what the operator was
    looking at -- which is exactly the re-litigation the file's
    ``why_not_automatic`` note exists to prevent.  One build for any number
    of stations, so the bulk switch reads the book once.
    """

    empty = {"full_sample_roi": None, "settlements": 0}
    wanted = {str(s) for s in stations}
    out = {station: dict(empty) for station in wanted}
    try:
        conn = sqlite3.connect(f"file:{SSOT_DB}?mode=ro", uri=True, timeout=30.0)
    except sqlite3.Error:
        return out
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        import live_book  # noqa: PLC0415
        rows = live_book.build(conn)["settlements"]
    except (sqlite3.Error, ImportError):
        return out
    finally:
        conn.close()
    totals: dict = {}
    for row in rows:
        station = str(row["station_id"])
        if station not in wanted:
            continue
        slot = totals.setdefault(station, {"stake": 0.0, "pnl": 0.0, "days": set()})
        slot["stake"] += float(row["stake_usdc"] or 0.0)
        slot["pnl"] += float(row["pnl_usdc"] or 0.0)
        slot["days"].add(str(row["event_date"]))
    for station, slot in totals.items():
        out[station] = {
            "full_sample_roi": (
                round(slot["pnl"] / slot["stake"], 3) if slot["stake"] else None
            ),
            "settlements": len(slot["days"]),
        }
    return out


def _book_row(station: str) -> dict:
    return _book_rows([station])[station]


def _city(station: str) -> str:
    """The readable name the file's rows carry.  Falls back to the code.

    The registry's city_label is empty for every station, so the labels live
    beside the other board (selection_market_dashboard).  A station the map
    has not caught up with -- the fleet went 45 to 48 -- gets its own code
    rather than an empty string, because every row in this file is asserted
    to carry a city and a switch must not be able to write one that fails.
    """

    try:
        from selection_market_dashboard import STATION_LABELS
    except ImportError:
        return station
    return str(STATION_LABELS.get(station) or station)


def _clear_intent_switches(station: str) -> dict:
    """A barred station is neither waived nor held -- take both back.

    Silently leaving them would make the file state two things about one
    station, and the reader that wins would be an accident of ordering.
    """

    intent = _read(INTENT_PATH)
    before = {
        "waivers": list(intent.get("station_probation_waivers") or []),
        "holds": list(intent.get("station_probation_holds") or []),
    }
    waivers = [s for s in before["waivers"] if str(s).upper() != station]
    holds = [s for s in before["holds"] if str(s).upper() != station]
    if waivers == before["waivers"] and holds == before["holds"]:
        return {}
    intent["station_probation_waivers"] = waivers
    intent["station_probation_holds"] = holds
    intent["updated_at_utc"] = _now()
    _write_atomic(INTENT_PATH, intent)
    return {
        "cleared_waiver": before["waivers"] != waivers,
        "cleared_hold": before["holds"] != holds,
    }


def set_station_bar(station: str, barred: bool, by: str = "") -> dict:
    """禁入, on or off, as an operator ruling with its evidence attached.

    Turning it OFF on a station the automatic layer barred does two things,
    and the second is the one that makes the switch mean anything: the
    automatic row is removed *and* a release is recorded in
    ``released_stations``, which is what the sweep reads as "the operator
    has ruled on this one".  Without it the next sweep -- minutes away --
    would put the station straight back and the switch would look broken to
    the person who just used it.

    There is no ceiling to make room under any more (operator ruling
    2026-09-02).  A hand ruling used to evict the automatic layer's weakest
    row once the union hit fifteen; barring a station now costs nothing but
    the market it skips, and nothing is released to pay for it.
    """

    station = _station(station)
    doc = _read(EXCLUSION_PATH)
    before = sorted(excluded_stations())
    was_auto = _bar_in(
        doc, station, barred, by, _book_row(station), _now()[:10]
    )
    doc["updated_at_utc"] = _now()
    _write_atomic(EXCLUSION_PATH, doc)
    cleared = _clear_intent_switches(station) if barred else {}
    # A barred station cannot stay pinned: the two lists are asserted
    # disjoint and the migration refuses to run on an overlap.
    intent = _read(INTENT_PATH)
    intent_changed = False
    pinned = [
        s for s in (intent.get("station_allowlist") or [])
        if str(s).strip().upper() != station
    ]
    if barred and pinned != list(intent.get("station_allowlist") or []):
        intent["station_allowlist"] = pinned
        intent_changed = True
    # P0-2: Unbarring a station (when not explicitly held) syncs station_probation_waivers & prunes retired KBKF
    waivers_raw = [str(s).strip().upper() for s in (intent.get("station_probation_waivers") or []) if str(s).strip()]
    waivers_clean = [s for s in waivers_raw if s != "KBKF"]
    holds_set = {str(s).strip().upper() for s in (intent.get("station_holds") or []) if str(s).strip()}
    if (not barred) and station != "KBKF" and station not in holds_set and station not in waivers_clean:
        waivers_clean.append(station)
    if waivers_clean != list(intent.get("station_probation_waivers") or []):
        intent["station_probation_waivers"] = sorted(set(waivers_clean))
        intent_changed = True
    if intent_changed:
        intent["updated_at_utc"] = _now()
        _write_atomic(INTENT_PATH, intent)
    _audit({
        "knob": "station_bar",
        "station": station,
        "before": before,
        "after": sorted(excluded_stations()),
        "barred": bool(barred),
        "was_auto_barred": was_auto,
        "by": by or "dashboard",
        **cleared,
    })
    return state()


def _bar_in(
    doc: dict, station: str, barred: bool, by: str, book: dict, stamp: str,
) -> bool:
    """Move one station's bar rows inside an exclusion doc already read.

    The row arithmetic of the 禁入 switch, apart from the file it lives in,
    so the single switch and the bulk one write exactly the same rows.
    Returns whether the station was on the automatic list.
    """

    operator_rows = list(doc.get("excluded_stations") or [])
    auto_rows = list(doc.get("auto_excluded_stations") or [])
    released_rows = list(doc.get("released_stations") or [])
    was_auto = any(
        str(row.get("station") or "").upper() == station for row in auto_rows
    )
    prior_release = next(
        (row for row in released_rows
         if str(row.get("station") or "").upper() == station),
        None,
    )
    if barred:
        existing = next(
            (row for row in operator_rows
             if str(row.get("station") or "").upper() == station),
            None,
        )
        if existing is None:
            operator_rows.append({
                "station": station,
                "city": _city(station),
                "full_sample_roi": book["full_sample_roi"],
                "settlements": book["settlements"],
                "added_utc": stamp,
                "by": by or "dashboard",
                "note": (
                    "Barred from the board's station switch."
                    + (" Took over a standing automatic bar." if was_auto else "")
                    + (" Re-barred after an earlier release." if prior_release
                       else "")
                ),
                # A station that went out and came back says so on its own
                # row.  EPWA and LTAC made that round trip inside a single
                # day on 2026-08-30, and a list that smooths its own
                # reversals away cannot be scored later: the interesting
                # question about a station is not only whether it is barred
                # but how many times the call has changed.
                **({
                    "released_utc": prior_release.get("released_utc"),
                    "rebarred_utc": stamp,
                } if prior_release else {}),
            })
        else:
            # A station that goes out, comes back and goes out again says so
            # on its own row.  EPWA and LTAC did exactly this inside one day
            # on 2026-08-30, and smoothing it away would leave the list
            # unable to be scored later: the interesting question about a
            # station is not only whether it is barred but how often the call
            # has changed.
            existing["rebarred_utc"] = stamp
            existing.setdefault("city", _city(station))
            existing.setdefault("full_sample_roi", book["full_sample_roi"])
        # One station, one bar list.  An operator ruling takes the row over
        # from the automatic layer rather than sitting beside it -- the two
        # lists are asserted disjoint, and a station in both would let the
        # machine appear to own a person's ruling.
        auto_rows = [
            row for row in auto_rows
            if str(row.get("station") or "").upper() != station
        ]
        released_rows = [
            row for row in released_rows
            if str(row.get("station") or "").upper() != station
        ]
        # Barring is a verdict, and the watchlist is for stations without
        # one, so the station leaves it in the same move.
        watch = doc.get("watchlist_not_excluded")
        if isinstance(watch, dict):
            watch["stations"] = [
                s for s in (watch.get("stations") or [])
                if str(s).strip().upper() != station
            ]
    else:
        operator_rows = [
            row for row in operator_rows
            if str(row.get("station") or "").upper() != station
        ]
        auto_rows = [
            row for row in auto_rows
            if str(row.get("station") or "").upper() != station
        ]
        released_rows = [
            row for row in released_rows
            if str(row.get("station") or "").upper() != station
        ]
        released_rows.append({
            "station": station,
            "city": _city(station),
            "full_sample_roi": book["full_sample_roi"],
            "settlements": book["settlements"],
            "released_utc": stamp,
            "by": by or "dashboard",
            "note": (
                "Released from the board's station switch."
                + (" Lifts a standing automatic bar, which is also what"
                   " keeps the sweep off it." if was_auto else "")
            ),
        })
    doc["excluded_stations"] = operator_rows
    doc["auto_excluded_stations"] = auto_rows
    doc["released_stations"] = released_rows
    return was_auto


def set_all_stations(action: str, by: str = "") -> dict:
    """一键全部开（豁免） / 一键全部禁入: every station at once (user, 2026-09-16).

    ``waive_all`` releases every bar -- operator and automatic rows alike,
    each release recorded as a ruling so the sweep stays off -- lifts every
    hold, and waives every station.  ``bar_all`` writes an operator bar for
    every station not already carrying one and takes back every waiver, hold
    and pinned allowlist entry, the same three things the single switch
    clears.  "Every station" is the production fleet
    (``tradeable_stations``) together with anything a switch already names,
    so no barred, waived or held station is left behind.

    The rows are the single switch's own (``_bar_in``), the book is read
    once, and each file is written once: the exclusions first, then the
    intent, so an interruption between the two leaves the safe half --
    released-but-not-waived trades nothing, and barred-but-still-waived is
    refused at the bar.  One audit line carries every list before and after.
    """

    if action not in ("waive_all", "bar_all"):
        raise ValueError(f"unknown bulk action: {action!r}")
    doc = _read(EXCLUSION_PATH)
    intent = _read(INTENT_PATH)

    def _upper(values) -> list:
        return sorted({
            str(s).strip().upper() for s in (values or []) if str(s).strip()
        })

    barred_before = sorted(excluded_stations())
    operator_before = set(scope_rules.operator_bar_sources(EXCLUSION_PATH)["operator"])
    waivers_before = _upper(intent.get("station_probation_waivers"))
    holds_before = _upper(intent.get("station_probation_holds"))
    pinned_before = _upper(intent.get("station_allowlist"))
    fleet = sorted(
        {_station(s) for s in tradeable_stations()}
        | set(barred_before) | set(waivers_before) | set(holds_before)
    )
    if not fleet:
        raise ValueError("no stations to switch: the fleet read came back empty")
    stamp = _now()[:10]
    if action == "bar_all":
        moving = [s for s in fleet if s not in operator_before]
        books = _book_rows(moving)
        for station in moving:
            _bar_in(doc, station, True, by, books[station], stamp)
        waivers_after: list = []
        holds_after: list = []
        pinned_after: list = []
    else:
        moving = list(barred_before)
        books = _book_rows(moving)
        for station in moving:
            _bar_in(doc, station, False, by, books[station], stamp)
        waivers_after = list(fleet)
        holds_after = []
        pinned_after = pinned_before
    if moving:
        doc["updated_at_utc"] = _now()
        _write_atomic(EXCLUSION_PATH, doc)
    intent["station_probation_waivers"] = waivers_after
    intent["station_probation_holds"] = holds_after
    intent["station_allowlist"] = pinned_after
    intent["updated_at_utc"] = _now()
    _write_atomic(INTENT_PATH, intent)
    _audit({
        "knob": "station_bulk",
        "action": action,
        "stations": fleet,
        "moved": moving,
        "barred_before": barred_before,
        "barred_after": sorted(excluded_stations()),
        "waivers_before": waivers_before,
        "waivers_after": waivers_after,
        "holds_before": holds_before,
        "holds_after": holds_after,
        "pinned_before": pinned_before,
        "pinned_after": pinned_after,
        "by": by or "dashboard",
    })
    return state()


def set_station_waiver(station: str, waived: bool, by: str = "") -> dict:
    """豁免: trade this station before its settlement count graduates it.

    The one dial that puts an unproven station on live money, so it is
    audited by name and refused on a barred station rather than accepted and
    left inert -- the bar is checked first in the derivation, so a waiver
    there would read like a decision and do nothing.
    """

    station = _station(station)
    if waived and station in excluded_stations():
        raise ValueError(
            "a waiver cannot admit a barred station: " + station
        )
    intent = _read(INTENT_PATH)
    before = sorted({
        str(s).strip().upper()
        for s in (intent.get("station_probation_waivers") or [])
    })
    after = sorted(set(before) | {station}) if waived else sorted(
        set(before) - {station}
    )
    holds = sorted({
        str(s).strip().upper()
        for s in (intent.get("station_probation_holds") or [])
    })
    # Waiving and holding are opposite instructions about the same station.
    holds_after = sorted(set(holds) - {station}) if waived else holds
    intent["station_probation_waivers"] = after
    intent["station_probation_holds"] = holds_after
    intent["updated_at_utc"] = _now()
    _write_atomic(INTENT_PATH, intent)
    _audit({
        "knob": "station_probation_waiver",
        "station": station, "before": before, "after": after,
        "cleared_hold": holds != holds_after,
        "by": by or "dashboard",
    })
    return state()


def set_station_hold(station: str, held: bool, by: str = "") -> dict:
    """待观察: keep a qualified station out of the live batch, by hand.

    The state that did not exist as a control: probation was arithmetic
    only, so an operator who wanted a station recorded but not traded had
    the bar as the only tool -- and the bar is a verdict that spends one of
    fifteen capped places and reads, correctly, as "found wanting".  A hold
    says the opposite thing: nothing is wrong with the station, it is not
    trading yet.  The paper ledger keeps seating and settling it, which is
    how a held station keeps earning the evidence that would end the hold.
    """

    station = _station(station)
    if held and station in excluded_stations():
        raise ValueError(
            "a barred station is already out; hold is for stations that"
            " could trade: " + station
        )
    intent = _read(INTENT_PATH)
    before = sorted({
        str(s).strip().upper()
        for s in (intent.get("station_probation_holds") or [])
    })
    after = sorted(set(before) | {station}) if held else sorted(
        set(before) - {station}
    )
    waivers = sorted({
        str(s).strip().upper()
        for s in (intent.get("station_probation_waivers") or [])
    })
    waivers_after = sorted(set(waivers) - {station}) if held else waivers
    intent["station_probation_holds"] = after
    intent["station_probation_waivers"] = waivers_after
    intent["updated_at_utc"] = _now()
    _write_atomic(INTENT_PATH, intent)
    _audit({
        "knob": "station_probation_hold",
        "station": station, "before": before, "after": after,
        "cleared_waiver": waivers != waivers_after,
        "by": by or "dashboard",
    })
    return state()


def set_probation_waivers(stations: list) -> dict:
    """Grant or revoke the waivers as a whole list.

    The per-station switch above is what the board uses; this stays because
    it is the way to revoke every waiver at once, and because the mechanism
    arrived on 2026-08-31 as a config field with no writer at all --
    readable everywhere, settable only by editing the JSON by hand, which
    left two stations trading below the qualifying threshold with nothing in
    ``live_control_audit.jsonl`` to say who decided that.
    """

    cleaned = sorted({str(s).strip().upper() for s in stations if s})
    for station in cleaned:
        if not STATION_RE.match(station):
            raise ValueError(f"bad station id: {station}")
    # A waiver cannot smuggle a barred station in -- the bar is checked first
    # in live_stations, so such a waiver would be inert -- but accepting one
    # silently would leave a list that reads like a decision and does
    # nothing.  Refuse, and say which.
    barred = sorted(set(cleaned) & excluded_stations())
    if barred:
        raise ValueError(
            "a waiver cannot admit a barred station: " + ",".join(barred)
        )
    intent = _read(INTENT_PATH)
    before = intent.get("station_probation_waivers") or []
    intent["station_probation_waivers"] = cleaned
    intent["updated_at_utc"] = _now()
    _write_atomic(INTENT_PATH, intent)
    _audit({
        "knob": "station_probation_waivers",
        "before": before, "after": cleaned,
    })
    return state()


def set_scope(scope: str) -> dict:
    if scope not in (SCOPE_QUALIFIED, SCOPE_ALL_EXCEPT_BARRED, SCOPE_EXPLICIT):
        raise ValueError(f"unknown station scope: {scope}")
    intent = _read(INTENT_PATH)
    before = intent.get("station_scope")
    intent["station_scope"] = scope
    intent["updated_at_utc"] = _now()
    _write_atomic(INTENT_PATH, intent)
    _audit({"knob": "station_scope", "before": before, "after": scope})
    return state()


def set_allowlist(stations: list) -> dict:
    cleaned = sorted({str(s).strip().upper() for s in stations if s})
    for station in cleaned:
        if not STATION_RE.match(station):
            raise ValueError(f"bad station id: {station}")
    if not cleaned:
        raise ValueError("allowlist cannot be empty")
    # The allowlist is the positive list and the exclusions are the negative
    # one; when they disagree the exclusion wins.  Refusing the whole request
    # rather than quietly dropping the barred entries is deliberate: a caller
    # that asked for a barred station has a different list in mind than the
    # one it would have got back, and silently returning a shorter list is how
    # an operator ends up believing a station is live when it is not.
    barred = sorted(set(cleaned) & excluded_stations())
    if barred:
        raise ValueError(
            "stations barred by live_station_exclusions_v1: "
            + ",".join(barred)
        )
    intent = _read(INTENT_PATH)
    before = intent.get("station_allowlist") or []
    intent["station_allowlist"] = cleaned
    # Pinning a list is what explicit mode means; saying so here keeps a
    # posted list from being silently ignored by a derived scope.
    intent["station_scope"] = SCOPE_EXPLICIT
    intent["updated_at_utc"] = _now()
    _write_atomic(INTENT_PATH, intent)
    _audit({
        "knob": "station_allowlist", "before": before, "after": cleaned,
    })
    return state()


# The board's one-click basket (user 2026-10-05「点击确认一键下单」): the
# pages allowed to send it -- the board as the static server serves it.
MANUAL_ORDER_ORIGINS = frozenset({
    "http://127.0.0.1:8791", "http://localhost:8791",
})

NATIVE_CONFIRM_TIMEOUT_SEC = 120


def native_order_confirmation(body: dict) -> tuple[bool, str]:
    """Ask the operator on this Mac, in a system dialog, to confirm the basket."""

    import subprocess  # noqa: PLC0415

    selling = body.get("confirm") == "SELL"
    order_legs = [body] if selling else (body.get("legs") or [])
    legs = "\n".join(
        f"  {leg.get('bucket')} {leg.get('side', 'YES')}：{leg.get('shares')} 份 × {'最低价' if selling else '限价'} {leg.get('limit_price')}"
        for leg in order_legs[:24]
    )
    mode = {"taker": "吃卖一（限价 FOK）", "maker": "挂买一+1（post-only GTC）",
            "manual": "手填价格（GTC）"}.get(str(body.get("mode")), str(body.get("mode")))
    if selling:
        mode = "吃买盘（限价 FOK，全成或零成）"
    text = (f"看板请求用实盘钱包{'卖出' if selling else '买入'}\n\n{body.get('station')} {body.get('event_date')}\n"
            f"{legs}\n\n方式：{mode}\n\n只有点「下单」才会发出。")
    script = [
        "on run argv",
        "activate",
        'set r to display dialog (item 1 of argv) with title "一键下单确认" '
        'buttons {"取消", "下单"} default button "取消" cancel button "取消" '
        f"with icon caution giving up after {NATIVE_CONFIRM_TIMEOUT_SEC}",
        "if gave up of r then return \"timeout\"",
        "return button returned of r",
        "end run",
    ]
    args = ["osascript"]
    for line in script:
        args += ["-e", line]
    try:
        out = subprocess.run(args + [text], capture_output=True, text=True,
                             timeout=NATIVE_CONFIRM_TIMEOUT_SEC + 15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"确认框无法弹出：{type(exc).__name__}"
    answer = (out.stdout or "").strip()
    if out.returncode == 0 and answer == "下单":
        return True, "confirmed"
    if answer == "timeout":
        return False, "超时未点"
    if "-128" in (out.stderr or ""):
        return False, "点了取消"
    return False, (out.stderr or answer or "未知").strip()[:120]


# The board's one-station panel (user 2026-10-05: ZUUU 单站日分布，自动刷新与一键
# 刷新).  A reader of what production stored, built on demand
# (bayes_basket_target.station_day_board, ~0.5 s of read-only reads); answers
# within STATION_DAY_CACHE_SEC are shared so several open tabs poll one read,
# and ``force=1`` (the panel's refresh button) skips the cache.
STATION_DAY_CACHE_SEC = 120.0
_STATION_DAY_CACHE: dict[str, tuple[float, dict]] = {}
_STATION_DAY_ENCODED_CACHE: dict[str, tuple[float, bytes, bytes]] = {}
_STATION_DAY_LOCK = threading.Lock()
# A build runs on its own thread and a request waits for it at most this
# long.  Under a saturated disk one build took minutes (2026-11-01); the board
# holds its panel "busy" for the whole read and drops order clicks meanwhile
# (user 「点击"确认下单"无效」).  Past the wait the last payload is served
# marked stale_busy and the build keeps filling the cache; the order
# endpoints re-check the newest book themselves.
# Sub-second interactive wait (user 2026-12-07 「极致提速到1s内」): when a
# previous payload exists, wait at most 0.75 s for a fresh rebuild before
# returning stale-while-revalidate; the background build + proactive warmer
# keep active stations fresh in memory for <5 ms pre-encoded gzip cache hits.
STATION_DAY_WAIT_SEC = 0.75
STATION_DAY_COLD_WAIT_SEC = 20.0
_STATION_DAY_BUILDS: dict[str, threading.Thread] = {}
_STATION_DAY_INTERACTIVE_SEM = threading.Semaphore(4)
_STATION_DAY_WARMER_SEM = threading.Semaphore(1)
_STATION_DAY_INTERACTIVE_INFLIGHT = 0
_STATION_DAY_OM_REFRESH_INFLIGHT: set[str] = set()
_STATION_DAY_POOL_LOCK = threading.Lock()
_STATION_DAY_POOL: ProcessPoolExecutor | None = None
_STATION_DAY_QUEUE: queue.PriorityQueue = queue.PriorityQueue()
_STATION_DAY_SEQ = 0
_STATION_DAY_DISPATCHER_STARTED = False
_PROB_TOKEN_CACHE: dict[str, tuple[float, dict]] = {}
_PROB_TOKEN_TTL_SEC = 10.0
_PROB_TOKEN_LOCK = threading.Lock()


def _raise_nofile_limit(target_soft: int = 8192) -> None:
    """Prevent macOS launchd's default 256-FD soft ceiling from causing SQLite
    ``OperationalError: unable to open database file`` under attached cold/hot DBs."""
    try:
        import resource  # noqa: PLC0415

        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft >= target_soft:
            return
        if hard == resource.RLIM_INFINITY or hard < 0:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target_soft, hard))
        else:
            new_hard = max(hard, target_soft)
            try:
                resource.setrlimit(resource.RLIMIT_NOFILE, (min(target_soft, new_hard), new_hard))
            except (ValueError, OSError):
                if hard > soft:
                    resource.setrlimit(resource.RLIMIT_NOFILE, (min(target_soft, hard), hard))
    except Exception:  # noqa: BLE001
        pass


def _sd_worker_init() -> None:
    _raise_nofile_limit(8192)
    os.environ["PM_BOARD_SAT_CACHE_ONLY"] = "1"
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        import bayes_basket_target.station_day_board  # noqa: F401, PLC0415
    except Exception:  # noqa: BLE001
        pass


def _sd_worker_build_station(station: str, fleet_shape_doc: dict) -> tuple[dict, bytes, bytes]:
    from bayes_basket_target import station_day_board  # noqa: PLC0415

    om_token = station_day_board.open_meteo_cache_only.set(True)
    try:
        payload = {
            **station_day_board.build(station),
            "fleet_shape": fleet_shape_doc,
            "skew_history": station_day_board.skew_history(),
            "mode_agreement": station_day_board.mode_agreement_history(),
        }
    finally:
        station_day_board.open_meteo_cache_only.reset(om_token)
    raw_hit, gz_hit = _encode_json_pair({**payload, "cache": "hit"})
    return payload, raw_hit, gz_hit


def _get_station_day_pool() -> ProcessPoolExecutor:
    global _STATION_DAY_POOL
    with _STATION_DAY_POOL_LOCK:
        if _STATION_DAY_POOL is None:
            # Single resident worker avoids multi-process import storms on the
            # 250-IOPS external HDD while keeping the HTTP server GIL 100% free.
            _STATION_DAY_POOL = ProcessPoolExecutor(max_workers=1, initializer=_sd_worker_init)
        return _STATION_DAY_POOL


def _reset_station_day_pool(stale_pool: ProcessPoolExecutor | None) -> None:
    """Tear down a stuck or broken station-day worker pool so a single timed-out
    station cannot pile up zombie futures in the max_workers=1 executor and
    starve every subsequent station build."""
    global _STATION_DAY_POOL
    if stale_pool is None:
        return
    with _STATION_DAY_POOL_LOCK:
        if _STATION_DAY_POOL is stale_pool:
            _STATION_DAY_POOL = None
    procs = list((getattr(stale_pool, "_processes", None) or {}).values())
    try:
        stale_pool.shutdown(wait=False, cancel_futures=True)
    except Exception:  # noqa: BLE001
        pass
    for proc in procs:
        try:
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=2.0)
            if proc.is_alive():
                proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _commit_station_day_result(
    station: str,
    payload: dict,
    encoded: tuple[bytes, bytes] | None = None,
) -> None:
    built_m = time.monotonic()
    with _STATION_DAY_LOCK:
        _STATION_DAY_CACHE[station] = (built_m, payload)
        if encoded is not None:
            _STATION_DAY_ENCODED_CACHE[station] = (built_m, encoded[0], encoded[1])
        else:
            _STATION_DAY_ENCODED_CACHE.pop(station, None)
        _STATION_DAY_DISK_SEEDED.discard(station)
        _STATION_DAY_ERRORS.pop(station, None)
    _save_station_day_snapshot(station, payload)


def _ensure_station_day_dispatcher() -> None:
    global _STATION_DAY_DISPATCHER_STARTED
    with _STATION_DAY_POOL_LOCK:
        if _STATION_DAY_DISPATCHER_STARTED:
            return
        _STATION_DAY_DISPATCHER_STARTED = True

    def _loop() -> None:
        while True:
            _prio, _seq, station, force, done_ev, box = _STATION_DAY_QUEUE.get()
            enqueued_m = float(box.get("enqueued_m") or time.monotonic())
            if box.get("abandoned"):
                done_ev.set()
                _STATION_DAY_QUEUE.task_done()
                continue
            pool: ProcessPoolExecutor | None = None
            run_start = time.monotonic()
            q_sec = max(0.0, run_start - enqueued_m)
            try:
                fleet_doc = _fleet_shape(force)
                pool = _get_station_day_pool()
                fut = pool.submit(_sd_worker_build_station, station, fleet_doc)
                try:
                    res = fut.result(timeout=120.0)
                    box["result"] = res
                    # Commit immediately inside the dispatcher so a completed
                    # build is never discarded even if the waiting thread timed out.
                    payload, raw_hit, gz_hit = res
                    _commit_station_day_result(station, payload, (raw_hit, gz_hit))
                    box["committed"] = True
                    run_sec = time.monotonic() - run_start
                    if run_sec >= 15.0 or q_sec >= 15.0:
                        print(
                            f"[live_control] station-day {station} ok queue={q_sec:.1f}s run={run_sec:.1f}s",
                            file=sys.stderr,
                            flush=True,
                        )
                except TimeoutError:
                    fut.cancel()
                    _reset_station_day_pool(pool)
                    run_sec = time.monotonic() - run_start
                    box["error"] = f"TimeoutError: station-day worker timed out (queue={q_sec:.1f}s run={run_sec:.1f}s)"
            except Exception as exc:  # noqa: BLE001
                if pool is not None and type(exc).__name__ == "BrokenProcessPool":
                    _reset_station_day_pool(pool)
                box["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                done_ev.set()
                _STATION_DAY_QUEUE.task_done()

    threading.Thread(target=_loop, name="station-day-priority-dispatcher", daemon=True).start()


def _is_station_daylight(station: str, now_utc: datetime | None = None) -> bool:
    """True iff the station's current solar elevation angle is strictly positive (> 0 deg)."""
    from bayes_basket_target import station_day_board  # noqa: PLC0415

    coords = station_day_board._COORDINATES_FOR_BOARD(station)
    if coords is None:
        return False
    lat, lon = coords
    when = now_utc or datetime.now(timezone.utc)
    return float(station_day_board._solar_elevation_deg(lat, lon, when)) > 0.0


def _preload_ssd_snapshots_to_ram() -> int:
    """Bulk-load persisted SSD snapshots for currently sunlit (solar elevation > 0)
    stations into RAM on startup so active daytime stations render in <5ms
    immediately after a reload without wasting RAM/CPU on nighttime stations."""
    if STATION_DAY_SNAPSHOT_DIR is None or not STATION_DAY_SNAPSHOT_DIR.is_dir():
        return 0
    now_utc = datetime.now(timezone.utc)
    loaded = 0
    for p in sorted(STATION_DAY_SNAPSHOT_DIR.glob("*.json")):
        st_id = p.stem.upper()
        if not re.fullmatch(r"[A-Z]{4}", st_id):
            continue
        if not _is_station_daylight(st_id, now_utc):
            continue
        restored = _load_station_day_snapshot(st_id)
        if restored is None:
            continue
        try:
            raw_stale, gz_stale = _encode_json_pair({
                **restored[1],
                "cache": "stale_busy",
                "cache_age_seconds": round(max(0.0, time.monotonic() - restored[0]), 1),
            })
        except Exception:  # noqa: BLE001
            continue
        with _STATION_DAY_LOCK:
            if st_id not in _STATION_DAY_CACHE:
                _STATION_DAY_CACHE[st_id] = restored
                _STATION_DAY_ENCODED_CACHE[st_id] = (restored[0], raw_stale, gz_stale)
                _STATION_DAY_DISK_SEEDED.add(st_id)
                loaded += 1
    return loaded


def _encode_json_pair(payload: dict) -> tuple[bytes, bytes]:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    gz = gzip.compress(raw, compresslevel=1)
    return raw, gz


def _refresh_open_meteo_bg(station: str) -> None:
    """Asynchronously refresh Open-Meteo disk caches for a station without ever
    blocking interactive /api/station-day responses."""
    with _STATION_DAY_LOCK:
        if station in _STATION_DAY_OM_REFRESH_INFLIGHT:
            return
        _STATION_DAY_OM_REFRESH_INFLIGHT.add(station)

    def _run() -> None:
        from bayes_basket_target import station_day_board  # noqa: PLC0415

        try:
            om_token = station_day_board.open_meteo_cache_only.set(False)
            try:
                station_day_board.build_sky_fast(station)
            finally:
                station_day_board.open_meteo_cache_only.reset(om_token)
        except Exception:  # noqa: BLE001 -- best-effort background refresh
            pass
        finally:
            with _STATION_DAY_LOCK:
                _STATION_DAY_OM_REFRESH_INFLIGHT.discard(station)

    threading.Thread(target=_run, name=f"station-day-om-{station}", daemon=True).start()


def _cached_probability_token(station: str) -> dict:
    from bayes_basket_target import station_day_board  # noqa: PLC0415

    now_m = time.monotonic()
    with _PROB_TOKEN_LOCK:
        hit = _PROB_TOKEN_CACHE.get(station)
        if hit is not None and (now_m - hit[0]) < _PROB_TOKEN_TTL_SEC:
            return hit[1]
    tok = station_day_board.probability_token(station)
    with _PROB_TOKEN_LOCK:
        _PROB_TOKEN_CACHE[station] = (time.monotonic(), tok)
        if len(_PROB_TOKEN_CACHE) > 128:
            _PROB_TOKEN_CACHE.pop(next(iter(_PROB_TOKEN_CACHE)))
    return tok
# 2026-12-02 (user ruling 「加」): persist the last successful station-day
# payload per station on the internal SSD hot layer (~/weather_hot/station_day_cache/)
# so that a code-reload restart still has a previous payload to serve as
# stale_busy while the first post-restart rebuild runs or yields to a large WAL.
STATION_DAY_SNAPSHOT_SCHEMA = "station_day_snapshot_v2"
STATION_DAY_SNAPSHOT_MAX_AGE_SEC = 24 * 3600.0
STATION_DAY_SNAPSHOT_MAX_BYTES = 16 * 1024 * 1024
STATION_DAY_SNAPSHOT_MIN_FREE_BYTES = 512 * 1024 * 1024
STATION_DAY_SNAPSHOT_DIR: Path | None = (
    (_HOT_ROOT / "station_day_cache") if _HOT_ROOT.is_dir() else None
)
_STATION_DAY_DISK_SEEDED: set[str] = set()


def _station_day_snapshot_path(station: str) -> Path | None:
    if STATION_DAY_SNAPSHOT_DIR is None or not re.fullmatch(r"[A-Z]{4}", station):
        return None
    return STATION_DAY_SNAPSHOT_DIR / f"{station}.json"


def _is_persistable_station_day_payload(station: str, payload: object) -> bool:
    return (
        isinstance(payload, dict)
        and "error" not in payload
        and payload.get("schema") == "station_day_board_v1"
        and payload.get("station_id") == station
        and isinstance(payload.get("built_at_utc"), str)
    )


def _save_station_day_snapshot(station: str, payload: dict) -> bool:
    if not _is_persistable_station_day_payload(station, payload):
        return False
    path = _station_day_snapshot_path(station)
    if path is None:
        return False
    tmp_path: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(path.parent).free < STATION_DAY_SNAPSHOT_MIN_FREE_BYTES:
            return False
        raw = json.dumps(
            {
                "schema": STATION_DAY_SNAPSHOT_SCHEMA,
                "station_id": station,
                "saved_at_epoch": time.time(),
                "payload": payload,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(raw) > STATION_DAY_SNAPSHOT_MAX_BYTES:
            return False
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{station}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(raw)
            handle.flush()
        os.replace(tmp_path, path)
        tmp_path = None
        return True
    except (OSError, TypeError, ValueError):
        return False
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _load_station_day_snapshot(station: str) -> tuple[float, dict] | None:
    path = _station_day_snapshot_path(station)
    if path is None:
        return None
    try:
        st = path.stat()
        if st.st_size <= 0 or st.st_size > STATION_DAY_SNAPSHOT_MAX_BYTES:
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(doc, dict)
            or doc.get("schema") != STATION_DAY_SNAPSHOT_SCHEMA
            or doc.get("station_id") != station
        ):
            return None
        payload = doc.get("payload")
        if not _is_persistable_station_day_payload(station, payload):
            return None
        saved_at = float(doc["saved_at_epoch"])
        if not math.isfinite(saved_at):
            return None
        age = max(0.0, time.time() - saved_at)
        if age > STATION_DAY_SNAPSHOT_MAX_AGE_SEC:
            return None
        try:
            from bayes_basket_target import station_day_board  # noqa: PLC0415

            station_day_board.seed_closed_day_cache_from_snapshot(payload)
        except Exception:  # noqa: BLE001 -- optimization only
            pass
        return (time.monotonic() - age, payload)
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _is_transient_db_yield_error(error: str) -> bool:
    if not error.startswith("OperationalError:"):
        return False
    low = error.lower()
    return ("interrupted" in low) or ("database is locked" in low) or ("database is busy" in low)


def _station_day_build(station: str, force: bool, *, interactive: bool = True) -> None:
    global _STATION_DAY_INTERACTIVE_INFLIGHT, _STATION_DAY_SEQ

    # Run heavy station_day_board.build() + JSON/gzip encoding inside the single
    # resident worker process via PriorityQueue so interactive cold stations
    # always jump ahead of background warmer jobs without multi-process HDD storms.
    if force:
        _refresh_open_meteo_bg(station)
    _ensure_station_day_dispatcher()
    if interactive:
        with _STATION_DAY_LOCK:
            _STATION_DAY_INTERACTIVE_INFLIGHT += 1
    encoded: tuple[bytes, bytes] | None = None
    try:
        done_ev = threading.Event()
        box: dict[str, Any] = {"enqueued_m": time.monotonic()}
        prio = 0 if interactive else 2
        with _STATION_DAY_LOCK:
            _STATION_DAY_SEQ += 1
            seq = _STATION_DAY_SEQ
        _STATION_DAY_QUEUE.put((prio, seq, station, force, done_ev, box))
        finished = done_ev.wait(timeout=130.0)
        if not finished:
            box["abandoned"] = True
        if "result" in box:
            payload, raw_hit, gz_hit = box["result"]
            encoded = (raw_hit, gz_hit)
        else:
            err_msg = box.get("error") or "TimeoutError: station-day queue wait timed out"
            payload = {"error": err_msg}
            print(f"[live_control] station-day {station} build error: {err_msg}", file=sys.stderr, flush=True)
    except Exception as exc:  # noqa: BLE001 -- the next request reports it
        payload = {"error": f"{type(exc).__name__}: {exc}"}
        print(f"[live_control] station-day {station} build error: {payload['error']}", file=sys.stderr, flush=True)
    finally:
        if interactive:
            with _STATION_DAY_LOCK:
                _STATION_DAY_INTERACTIVE_INFLIGHT = max(0, _STATION_DAY_INTERACTIVE_INFLIGHT - 1)
    if "error" not in payload:
        if not box.get("committed"):
            _commit_station_day_result(station, payload, encoded)
        with _STATION_DAY_LOCK:
            _STATION_DAY_BUILDS.pop(station, None)
    else:
        with _STATION_DAY_LOCK:
            _STATION_DAY_ERRORS[station] = payload["error"]
            _STATION_DAY_BUILDS.pop(station, None)


_STATION_DAY_ERRORS: dict[str, str] = {}


def _station_day_fast_hit_bytes(query: str) -> tuple[bytes, bytes] | None:
    """Zero-serialization, zero-SQLite fast path for /api/station-day RAM hits."""
    from urllib.parse import parse_qs  # noqa: PLC0415

    params = parse_qs(query or "")
    if str((params.get("token_only") or ["0"])[0]) == "1":
        return None
    if str((params.get("force") or ["0"])[0]) == "1":
        return None
    station = str((params.get("station") or ["ZUUU"])[0]).strip().upper()
    if not re.fullmatch(r"[A-Z]{4}", station):
        return None
    with _STATION_DAY_LOCK:
        cached = _STATION_DAY_CACHE.get(station)
        seeded = station in _STATION_DAY_DISK_SEEDED
        enc = _STATION_DAY_ENCODED_CACHE.get(station)
    if (
        cached is not None
        and enc is not None
        and enc[0] == cached[0]
    ):
        if seeded:
            # Trigger interactive-priority background refresh so the station the
            # user is actively viewing jumps ahead of background warmer jobs,
            # while immediately serving the pre-encoded SSD snapshot in <2ms.
            with _STATION_DAY_LOCK:
                if station not in _STATION_DAY_BUILDS:
                    t = threading.Thread(
                        target=_station_day_build,
                        args=(station, False),
                        kwargs={"interactive": True},
                        name=f"station-day-{station}",
                        daemon=True,
                    )
                    _STATION_DAY_BUILDS[station] = t
                    t.start()
            return (enc[1], enc[2])
        if (time.monotonic() - cached[0]) < STATION_DAY_CACHE_SEC:
            # If cached probability token is already known in RAM and differs,
            # miss so a fresh build runs; never block on SQLite here.
            with _PROB_TOKEN_LOCK:
                tok_hit = _PROB_TOKEN_CACHE.get(station)
            if tok_hit is None or tok_hit[1].get("token") == cached[1].get("token"):
                return (enc[1], enc[2])
    return None


def station_day(query: str) -> dict:
    from urllib.parse import parse_qs  # noqa: PLC0415

    from bayes_basket_target import station_day_board  # noqa: PLC0415

    params = parse_qs(query or "")
    station = str((params.get("station") or ["ZUUU"])[0]).strip().upper()
    if not re.fullmatch(r"[A-Z]{4}", station):
        raise ValueError(f"station must be four letters: {station!r}")
    force = str((params.get("force") or ["0"])[0]) == "1"
    if str((params.get("token_only") or ["0"])[0]) == "1":
        # The panel's poll: one index seek a day, cached 10s, no build.
        return _cached_probability_token(station)

    with _STATION_DAY_LOCK:
        cached = _STATION_DAY_CACHE.get(station)
        seeded = station in _STATION_DAY_DISK_SEEDED
    if cached is None:
        restored = _load_station_day_snapshot(station)
        if restored is not None:
            with _STATION_DAY_LOCK:
                cached = _STATION_DAY_CACHE.get(station)
                if cached is None:
                    _STATION_DAY_CACHE[station] = restored
                    _STATION_DAY_DISK_SEEDED.add(station)
                    cached = restored
                    seeded = True
                else:
                    seeded = station in _STATION_DAY_DISK_SEEDED
    if (cached and not seeded and not force
            and time.monotonic() - cached[0] < STATION_DAY_CACHE_SEC
            and cached[1].get("token") == _cached_probability_token(station)["token"]):
        return {**cached[1], "cache": "hit"}
    # Only the request that starts a build waits for it.  One arriving while
    # a build is already running gets the last payload at once: the board's
    # poll re-asks every 30 s while a long build runs, and each wait would be
    # another window in which its order button does nothing.
    with _STATION_DAY_LOCK:
        build = _STATION_DAY_BUILDS.get(station)
        started = build is None
        if started:
            _STATION_DAY_ERRORS.pop(station, None)
            use_interactive = True
            build = threading.Thread(
                target=_station_day_build,
                args=(station, force),
                kwargs={"interactive": use_interactive},
                name=f"station-day-{station}",
                daemon=True,
            )
            _STATION_DAY_BUILDS[station] = build
            build.start()
    if started:
        # When restoring from a persisted SSD snapshot (seeded=True), return it
        # immediately so the user sees the panels in <20ms while the interactive
        # worker refreshes in the background.
        if not seeded:
            build.join(STATION_DAY_COLD_WAIT_SEC if cached is None else STATION_DAY_WAIT_SEC)
    elif cached is None and build.is_alive():
        build.join(STATION_DAY_WAIT_SEC)
    with _STATION_DAY_LOCK:
        fresh = _STATION_DAY_CACHE.get(station)
        error = _STATION_DAY_ERRORS.get(station)
        still_seeded = station in _STATION_DAY_DISK_SEEDED
    if fresh and not still_seeded and (cached is None or seeded or fresh[0] > cached[0]):
        return {**fresh[1], "cache": "miss"}
    if not build.is_alive() and error:
        if fresh and _is_transient_db_yield_error(error):
            return {**fresh[1], "cache": "stale_busy",
                    "cache_age_seconds": round(max(0.0, time.monotonic() - fresh[0]), 1),
                    "refresh_error": error}
        raise RuntimeError(error)
    if fresh:
        return {**fresh[1], "cache": "stale_busy",
                "cache_age_seconds": round(max(0.0, time.monotonic() - fresh[0]), 1)}
    return {
        "schema": "station_day_board_v1",
        "station_id": station,
        "available": False,
        "building": True,
        "reason": "station-day 正在首次计算（后台继续），稍后自动刷新",
    }


STATION_DAY_SKY_CACHE_SEC = 10.0
STATION_DAY_SKY_HISTORY_CACHE_SEC = 300.0
_STATION_DAY_SKY_LOCK = threading.Lock()
_STATION_DAY_SKY_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}


def station_day_sky(query: str) -> dict[str, Any]:
    """Highest-priority read-only fast path for 「逐小时天气实况与预报」."""
    from urllib.parse import parse_qs  # noqa: PLC0415
    from bayes_basket_target import station_day_board  # noqa: PLC0415

    params = parse_qs(query or "")
    station = str((params.get("station") or ["ZUUU"])[0]).strip().upper()
    if not re.fullmatch(r"[A-Z]{4}", station):
        raise ValueError(f"station must be four letters: {station!r}")
    event_date = str((params.get("event_date") or [""])[0]).strip()
    if event_date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", event_date):
        raise ValueError(f"event_date must be YYYY-MM-DD: {event_date!r}")
    force = str((params.get("force") or ["0"])[0]) == "1"
    cache_key = (station, event_date)
    now_m = time.monotonic()
    if not force:
        with _STATION_DAY_SKY_LOCK:
            cached = _STATION_DAY_SKY_CACHE.get(cache_key)
        if cached:
            ttl = (
                STATION_DAY_SKY_HISTORY_CACHE_SEC
                if cached[1].get("role") == "history"
                else STATION_DAY_SKY_CACHE_SEC
            )
            if (now_m - cached[0]) < ttl:
                return {**cached[1], "cache": "hit"}
    doc = station_day_board.build_sky_fast(station, event_date=event_date or None)
    with _STATION_DAY_SKY_LOCK:
        _STATION_DAY_SKY_CACHE[cache_key] = (time.monotonic(), doc)
        if len(_STATION_DAY_SKY_CACHE) > 256:
            oldest_key = min(_STATION_DAY_SKY_CACHE, key=lambda k: _STATION_DAY_SKY_CACHE[k][0])
            _STATION_DAY_SKY_CACHE.pop(oldest_key, None)
    return {**doc, "cache": "miss"}


# The fleet's mean-rung-against-mode tally rides on every panel read (user
# 2026-10-10 「加一个总的统计：48站点每日的均值桶和众数桶的位置的统计」): ~0.5 s
# of read-only seeks over the 48 stations, shared for FLEET_SHAPE_CACHE_SEC.
FLEET_SHAPE_CACHE_SEC = 60.0
_FLEET_SHAPE_CACHE: list = []
_FLEET_SHAPE_LOCK = threading.Lock()
_FLEET_SHAPE_BUILD: threading.Thread | None = None


def _fleet_shape_build() -> None:
    global _FLEET_SHAPE_BUILD
    try:
        # Run the 48-station fleet scan in an isolated subprocess so it never
        # contends for live_control_server's Python GIL with /api/station-day.
        proc = subprocess.run(
            [
                sys.executable, "-c",
                "import json; from bayes_basket_target import station_day_board as s; "
                "print(json.dumps(s.fleet_shape(), ensure_ascii=False))",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            raise RuntimeError((proc.stderr or f"exit {proc.returncode}").strip().splitlines()[-1])
        doc = json.loads(proc.stdout)
    except Exception as exc:  # noqa: BLE001 -- the panel still draws without the tally
        with _FLEET_SHAPE_LOCK:
            doc = {**(_FLEET_SHAPE_CACHE[1] if _FLEET_SHAPE_CACHE else {}),
                   "refresh_error": f"{type(exc).__name__}: {exc}"}
    with _FLEET_SHAPE_LOCK:
        _FLEET_SHAPE_CACHE[:] = [time.monotonic(), doc]
        _FLEET_SHAPE_BUILD = None


def _fleet_shape(force: bool) -> dict:
    """A fleet scan must never delay publishing one station's new decision.

    Under cold I/O the fleet scan takes minutes, not the former 0.5 seconds.
    Share one background reader across all station requests and serve its
    last completed reading while it refreshes; no SSOT writes or writer slot.
    """

    global _FLEET_SHAPE_BUILD
    with _FLEET_SHAPE_LOCK:
        cached = _FLEET_SHAPE_CACHE
        if cached and not force and time.monotonic() - cached[0] < FLEET_SHAPE_CACHE_SEC:
            return cached[1]
        if _FLEET_SHAPE_BUILD is None and (force or _STATION_DAY_INTERACTIVE_INFLIGHT == 0):
            _FLEET_SHAPE_BUILD = threading.Thread(
                target=_fleet_shape_build, name="station-day-fleet-shape", daemon=True,
            )
            _FLEET_SHAPE_BUILD.start()
        return cached[1] if cached else {"state": "building", "days": []}


class Handler(BaseHTTPRequestHandler):
    def _accepts_gzip(self) -> bool:
        return "gzip" in str(self.headers.get("Accept-Encoding") or "").lower()

    def _send_preencoded(self, code: int, raw_body: bytes, gz_body: bytes | None = None) -> None:
        use_gz = gz_body is not None and self._accepts_gzip()
        body = gz_body if use_gz else raw_body
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if use_gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _send(self, code: int, payload: dict) -> None:
        raw_body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        gz_body = gzip.compress(raw_body, compresslevel=1) if (len(raw_body) >= 4096 and self._accepts_gzip()) else None
        self._send_preencoded(code, raw_body, gz_body)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(200, {"ok": True})

    def do_GET(self) -> None:  # noqa: N802
        path, _, query = self.path.partition("?")
        if path.rstrip("/") == "/api/state":
            self._send(200, state())
        elif path.rstrip("/") == "/api/pnl-calendar":
            from urllib.parse import parse_qs  # noqa: PLC0415

            params = parse_qs(query or "")
            force = str((params.get("force") or [""])[0]).strip() in {"1", "true", "yes"}
            try:
                self._send(200, _pnl_calendar_state(force=force))
            except Exception as exc:  # noqa: BLE001
                self._send(500, {"error": f"{type(exc).__name__}: {exc}"})
        elif path.rstrip("/") == "/api/station-day-holdings":
            # Reads the account (gateway point lookups + the data API): the
            # wallet's own positions are no one else's business, so the same
            # origin rule as the order endpoint.
            origin = str(self.headers.get("Origin") or "")
            if origin not in MANUAL_ORDER_ORIGINS and origin != "null":
                self._send(403, {"error": f"来源不被允许读取持仓：{origin or '无 Origin'}"})
                return
            from urllib.parse import parse_qs  # noqa: PLC0415

            from bayes_basket_target.manual_basket_order import (  # noqa: PLC0415
                ManualOrderError, station_day_holdings,
            )
            params = parse_qs(query or "")
            try:
                self._send(200, station_day_holdings(
                    str((params.get("station") or [""])[0]),
                    str((params.get("event_date") or [""])[0])))
            except ManualOrderError as exc:
                self._send(400, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001 -- the board shows the reason
                self._send(500, {"error": f"{type(exc).__name__}: {exc}"})
        elif path.rstrip("/") == "/api/manual-maker-orders":
            # The board's following maker orders for one station-day (user 2026-11-06
            # 「挂单改为best+1,1分钟更新一次」): the account's own, so the order origin rule.
            origin = str(self.headers.get("Origin") or "")
            if origin not in MANUAL_ORDER_ORIGINS and origin != "null":
                self._send(403, {"error": f"来源不被允许读取挂单：{origin or '无 Origin'}"})
                return
            from urllib.parse import parse_qs  # noqa: PLC0415

            from bayes_basket_target.manual_maker import listing  # noqa: PLC0415
            params = parse_qs(query or "")
            try:
                self._send(200, listing(str((params.get("station") or [""])[0]).upper(),
                                        str((params.get("event_date") or [""])[0])))
            except Exception as exc:  # noqa: BLE001 -- the board shows the reason
                self._send(500, {"error": f"{type(exc).__name__}: {exc}"})
        elif path.rstrip("/") == "/api/station-day-sky":
            try:
                self._send(200, station_day_sky(query))
            except Exception as exc:  # noqa: BLE001 -- the board shows the reason
                self._send(500, {"error": f"{type(exc).__name__}: {exc}"})
        elif path.rstrip("/") == "/api/station-day":
            try:
                fast = _station_day_fast_hit_bytes(query)
                if fast is not None:
                    self._send_preencoded(200, fast[0], fast[1])
                else:
                    self._send(200, station_day(query))
            except Exception as exc:  # noqa: BLE001 -- the board shows the reason
                self._send(500, {"error": f"{type(exc).__name__}: {exc}"})
        elif path.rstrip("/") == "/api/seb-bsm-check":
            from urllib.parse import parse_qs  # noqa: PLC0415

            params = parse_qs(query or "")
            st = str((params.get("station") or [""])[0]).strip().upper() or None
            try:
                self._send(200, check_seb_bsm_updates(station=st))
            except Exception as exc:  # noqa: BLE001
                self._send(500, {"error": f"{type(exc).__name__}: {exc}"})
        else:
            self._send(404, {"error": "unknown endpoint"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path.rstrip("/") == "/api/kelly":
                raise ValueError(
                    "/api/kelly is retired (charter 141): reload the board; "
                    "use /api/exposure or /api/kelly-fraction"
                )
            elif self.path.rstrip("/") == "/api/exposure":
                out = set_exposure(float(body["value"]))
            elif self.path.rstrip("/") == "/api/kelly-fraction":
                out = set_kelly_fraction(float(body["value"]))
            elif self.path.rstrip("/") == "/api/station-sizing":
                out = set_station_sizing(float(body["value"]))
            elif self.path.rstrip("/") == "/api/station-ceiling":
                out = set_station_ceiling(float(body["value"]))
            elif self.path.rstrip("/") == "/api/budget":
                out = set_budget(float(body["value"]))
            elif self.path.rstrip("/") == "/api/tiebreak-stake":
                raise ValueError(
                    "/api/tiebreak-stake is retired (charter 252): reload the board; "
                    "use /api/lane-stake"
                )
            elif self.path.rstrip("/") == "/api/lane-stake":
                out = set_lane_stake(str(body.get("lane") or ""), body["value"])
            elif self.path.rstrip("/") == "/api/lane-daily-cost":
                out = set_lane_daily_cost(str(body.get("lane") or ""), body["value"])
            elif self.path.rstrip("/") == "/api/lane":
                out = set_lane_enabled(
                    str(body.get("lane") or ""),
                    bool(body.get("enabled")),
                    str(body.get("by") or ""),
                )
            elif self.path.rstrip("/") == "/api/live":
                out = set_live(
                    bool(body.get("enabled")),
                    str(body.get("confirm") or ""),
                    str(body.get("by") or ""),
                )
            elif self.path.rstrip("/") == "/api/allowlist":
                out = set_allowlist(list(body.get("stations") or []))
            elif self.path.rstrip("/") == "/api/station-bar":
                out = set_station_bar(
                    str(body.get("station") or ""),
                    bool(body.get("barred")),
                    str(body.get("by") or ""),
                )
            elif self.path.rstrip("/") == "/api/station-waiver":
                out = set_station_waiver(
                    str(body.get("station") or ""),
                    bool(body.get("waived")),
                    str(body.get("by") or ""),
                )
            elif self.path.rstrip("/") == "/api/station-hold":
                out = set_station_hold(
                    str(body.get("station") or ""),
                    bool(body.get("held")),
                    str(body.get("by") or ""),
                )
            elif self.path.rstrip("/") in {"/api/manual-basket-order", "/api/manual-basket-sell", "/api/manual-basket-sell-quote",
                                           "/api/manual-maker-cancel"}:
                # Money leaves the wallet: only the board's own page may ask.
                # The CORS answer above lets any page's script reach this
                # loopback port, so the Origin is checked here, by name.
                origin = str(self.headers.get("Origin") or "")
                quoting = self.path.rstrip("/") == "/api/manual-basket-sell-quote"
                # Stopping an order moves no money in: no dialog for it either.
                if origin == "null" and not quoting and self.path.rstrip("/") != "/api/manual-maker-cancel":
                    # The board opened as a file:// page sends Origin: null --
                    # and so can any site's sandboxed frame.  Such a request
                    # goes ahead only after the operator says yes in a dialog
                    # on this Mac, which no web page can click.
                    confirmed, why = native_order_confirmation(body)
                    if not confirmed:
                        self._send(403, {"error": f"本机确认框未确认（{why}）"})
                        return
                elif origin not in MANUAL_ORDER_ORIGINS and origin != "null":
                    self._send(403, {"error": f"来源不被允许下单：{origin or '无 Origin'}"})
                    return
                from bayes_basket_target.manual_basket_order import (  # noqa: PLC0415
                    place_manual_basket,
                )
                if self.path.rstrip("/") == "/api/manual-maker-cancel":
                    from bayes_basket_target.manual_maker import cancel as maker_cancel  # noqa: PLC0415
                    out = maker_cancel(str(body.get("id") or ""))
                elif self.path.rstrip("/") == "/api/manual-basket-order":
                    out = place_manual_basket(body)
                else:
                    from bayes_basket_target.manual_basket_sell import quote_manual_sell, place_manual_sell
                    out = quote_manual_sell(body) if quoting else place_manual_sell(body)
            elif self.path.rstrip("/") == "/api/station-bulk":
                out = set_all_stations(
                    str(body.get("action") or ""),
                    str(body.get("by") or ""),
                )
            elif self.path.rstrip("/") == "/api/probation_waivers":
                # Empty list revokes; that is the intended way to take back a
                # waiver rather than editing the file the panel reads.
                out = set_probation_waivers(
                    list(body.get("stations") or [])
                )
            elif self.path.rstrip("/") == "/api/seb-bsm-refresh":
                out = refresh_seb_bsm_board(
                    station=str(body.get("station") or "").strip().upper() or None,
                    force=bool(body.get("force", True)),
                )
            else:
                self._send(404, {"error": "unknown endpoint"})
                return
            self._send(200, out)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self._send(400, {"error": str(exc)})
        except RuntimeError as exc:
            # A gate that half moved.  500, not 400: the caller's request was
            # well formed and part of it was carried out, and the message
            # says which part, so the operator is not left believing the
            # switch is where the label says it is.
            self._send(500, {"error": str(exc), "state": state()})

    def log_message(self, *_args) -> None:
        return


# 2026-11-28 (user ruling 「加」): long-lived live_control_server stayed on the
# pre-upgrade P0_MOS_POSTERIOR_VERSION in memory after production switched from
# p0_mos_bayes_v4 to p0_mos_bayes_v5, making the board show stale v4 for 9.5h.
# Watch loaded project Python files and gracefully shut down the HTTP server
# (launchd KeepAlive immediately respawns it) once modified files settle and
# compile cleanly.
_SEB_BSM_REFRESH_LOCK = threading.Lock()


def check_seb_bsm_updates(*, station: str | None = None) -> dict:
    """Fast read-only check whether SSOT has newer P1 v10 data than the SEB-BSM board snapshot."""
    from scripts import seb_bsm_board as board  # noqa: PLC0415

    return board.check_updates(station=station)


def refresh_seb_bsm_board(*, station: str | None = None, force: bool = True) -> dict:
    """Trigger a read-only SEB-BSM board snapshot rebuild (fast single-station or full)."""
    with _SEB_BSM_REFRESH_LOCK:
        from scripts import seb_bsm_board as board  # noqa: PLC0415

        doc = board.build(
            only_station=station,
            force=force,
            l2_join_timeout_seconds=0.0,
        )
    return {
        "ok": True,
        "station": station,
        "updated": doc.get("updated"),
        "snapshot": doc,
    }


def _seb_bsm_watcher_loop(stop_event: threading.Event, poll_sec: float = 15.0) -> None:
    """Background daemon: watch SSOT every 15s and incrementally update SEB-BSM on new P1."""
    # Wait briefly after boot so HTTP server binds port 8788 and serves initial station-day requests first.
    if stop_event.wait(15.0):
        return
    while not stop_event.is_set():
        # Yield to interactive station-day builds so 46-station SEB-BSM sync
        # does not compete for SSD/SSOT page cache while the user is waiting.
        while _STATION_DAY_INTERACTIVE_INFLIGHT > 0:
            if stop_event.wait(1.0):
                return
        try:
            with _SEB_BSM_REFRESH_LOCK:
                # Run in a child process so 46-station SEB-BSM sync never steals the
                # HTTP server's GIL from interactive /api/station-day requests.
                proc = subprocess.run(
                    [
                        sys.executable, "-c",
                        "import json; from scripts import seb_bsm_board as b; "
                        "print(json.dumps(b.sync_updated_stations(l2_join_timeout_seconds=0.0)))",
                    ],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    timeout=180,
                    check=False,
                )
                changed = json.loads(proc.stdout.strip().splitlines()[-1]) if (proc.returncode == 0 and proc.stdout.strip()) else []
            if changed:
                print(f"[live_control] seb_bsm synced {len(changed)} station(s): {','.join(changed[:8])}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[live_control] seb_bsm watcher error: {type(exc).__name__}: {exc}", flush=True)
        if stop_event.wait(max(float(poll_sec), 5.0)):
            return


_CODE_WATCH_CORE_RELPATHS: tuple[str, ...] = (
    "scripts/live_control_server.py",
    "scripts/seb_bsm_board.py",
    "scripts/replay_seb_bsm.py",
    "bayes_basket_target/contracts.py",
    "bayes_basket_target/station_day_board.py",
    "bayes_basket_target/stage_authority.py",
    "bayes_basket_target/live_book.py",
    "bayes_basket_target/manual_maker.py",
    "bayes_basket_target/manual_basket_order.py",
    "bayes_basket_target/manual_basket_sell.py",
)
CODE_RELOAD_POLL_SECONDS = 15.0
CODE_RELOAD_SETTLE_SECONDS = 3.0


def _watched_code_paths(root: Path = ROOT) -> list[Path]:
    """Core files plus every currently loaded project Python module under ``root``."""

    resolved_root = root.resolve()
    paths: set[Path] = set()
    for rel in _CODE_WATCH_CORE_RELPATHS:
        candidate = (resolved_root / rel).resolve()
        if candidate.is_file():
            paths.add(candidate)
    for mod in list(sys.modules.values()):
        mod_file = getattr(mod, "__file__", None)
        if not mod_file or not str(mod_file).endswith(".py"):
            continue
        try:
            candidate = Path(mod_file).resolve()
            rel_path = candidate.relative_to(resolved_root)
        except (OSError, ValueError):
            continue
        # SEB-BSM runs in an isolated child process per poll so edits under
        # bayes_basket_target/seb_bsm/ never require restarting :8788 and
        # wiping the 49-station RAM cache.
        if rel_path.parts[:2] == ("bayes_basket_target", "seb_bsm"):
            continue
        if candidate.is_file():
            paths.add(candidate)
    return sorted(paths)


def _snapshot_code_state(paths: list[Path]) -> dict[Path, tuple[int, int]]:
    snap: dict[Path, tuple[int, int]] = {}
    for path in paths:
        try:
            st = path.stat()
            snap[path] = (st.st_mtime_ns, st.st_size)
        except OSError:
            continue
    return snap


def _detect_code_changes(
    baseline: dict[Path, tuple[int, int]],
    current: dict[Path, tuple[int, int]],
) -> list[Path]:
    changed: list[Path] = []
    for path, meta in current.items():
        prev = baseline.get(path)
        if prev is not None and prev != meta:
            changed.append(path)
    return sorted(changed)


def _code_files_valid_python(paths: list[Path]) -> bool:
    for path in paths:
        try:
            source = path.read_text(encoding="utf-8")
            compile(source, str(path), "exec")
        except (OSError, SyntaxError, ValueError):
            return False
    return True


def _arm_hard_exit_watchdog(delay_sec: float) -> threading.Timer:
    """Force-exit if shutdown hangs in atexit or non-daemon worker threads."""

    def _force_exit() -> None:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)

    timer = threading.Timer(max(float(delay_sec), 0.5), _force_exit)
    timer.name = "live-control-hard-exit"
    timer.daemon = True
    timer.start()
    return timer


def _start_code_reload_watcher(
    server: ThreadingHTTPServer,
    *,
    poll_interval_sec: float = CODE_RELOAD_POLL_SECONDS,
    settle_sec: float = CODE_RELOAD_SETTLE_SECONDS,
    root: Path = ROOT,
    stop_event: threading.Event | None = None,
    hard_exit_sec: float | None = None,
) -> threading.Thread:
    """Shut down ``server`` cleanly when watched project code changes on disk."""

    resolved_root = root.resolve()
    baseline = _snapshot_code_state(_watched_code_paths(resolved_root))
    event = stop_event or threading.Event()

    def _watch() -> None:
        while not event.wait(max(float(poll_interval_sec), 0.1)):
            paths = _watched_code_paths(resolved_root)
            current = _snapshot_code_state(paths)
            # Newly lazy-imported modules enter the baseline without triggering reload.
            for path, meta in current.items():
                if path not in baseline:
                    baseline[path] = meta
            changed = _detect_code_changes(baseline, current)
            if not changed:
                continue
            if settle_sec > 0 and event.wait(float(settle_sec)):
                return
            settled = _snapshot_code_state(changed)
            if any(settled.get(p) != current.get(p) for p in changed):
                continue  # Still being edited; wait for next poll.
            if not _code_files_valid_python(changed):
                continue  # Do not restart into a syntax error.
            rel_names = []
            for p in changed[:5]:
                try:
                    rel_names.append(str(p.relative_to(resolved_root)))
                except ValueError:
                    rel_names.append(str(p))
            print(
                f"[live_control] code changed ({', '.join(rel_names)}); "
                "shutting down gracefully for launchd reload",
                flush=True,
            )
            if hard_exit_sec is not None:
                _arm_hard_exit_watchdog(hard_exit_sec)
            server.shutdown()
            return

    thread = threading.Thread(target=_watch, name="code-reload-watcher", daemon=True)
    thread.start()
    return thread


def main() -> None:
    _raise_nofile_limit(8192)
    # Keep live_control_server's GIL dedicated to sub-second HTTP responses:
    # satellite caches are maintained by the resident daemon; never spawn
    # in-process HDF5/NetCDF/HTTPS satellite downloaders inside :8788.
    os.environ.setdefault("PM_BOARD_SAT_CACHE_ONLY", "1")
    # `kill -USR1 <pid>` writes every thread's stack to the err log: the
    # 2026-11-01 hang could only be seen as "a thread blocked in read".
    import signal  # noqa: PLC0415
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    # The manual maker orders' walker: every minute, follow the book (user 2026-11-06).
    from bayes_basket_target.manual_maker import run_forever  # noqa: PLC0415
    threading.Thread(target=run_forever, name="manual-maker", daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    # Prevent slow/half-open request threads from blocking server_close() during
    # code-reload shutdown (otherwise :8788 closes while the process hangs forever).
    server.daemon_threads = True
    server.block_on_close = False
    stop_watcher = threading.Event()

    def _on_term(_signum: int, _frame: Any) -> None:
        stop_watcher.set()
        _arm_hard_exit_watchdog(4.0)
        threading.Thread(target=server.shutdown, name="sigterm-shutdown", daemon=True).start()

    signal.signal(signal.SIGTERM, _on_term)
    _start_code_reload_watcher(server, stop_event=stop_watcher, hard_exit_sec=5.0)
    threading.Thread(
        target=_seb_bsm_watcher_loop,
        args=(stop_watcher, 15.0),
        name="seb-bsm-watcher",
        daemon=True,
    ).start()
    def _station_day_warmer_loop() -> None:
        # Proactively keep currently sunlit stations (solar elevation > 0 deg)
        # warm in RAM (pre-encoded gzip) + SSD so daytime switches hit RAM in
        # <5 ms; nighttime stations are skipped until opened on demand.
        if stop_watcher.wait(2.0):
            return
        from bayes_basket_target import station_day_board  # noqa: PLC0415

        while not stop_watcher.is_set():
            try:
                now_utc = datetime.now(timezone.utc)
                candidates: list[str] = ["ZUUU", "RJTT", "RCSS"]
                if STATION_DAY_SNAPSHOT_DIR is not None and STATION_DAY_SNAPSHOT_DIR.is_dir():
                    for p in sorted(STATION_DAY_SNAPSHOT_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
                        st_id = p.stem.upper()
                        if re.fullmatch(r"[A-Z]{4}", st_id) and st_id not in candidates:
                            candidates.append(st_id)
                try:
                    conn_ro = station_day_board._open_target_read_only(station_day_board.DEFAULT_DB)
                    try:
                        conn_ro.execute("PRAGMA query_only=1")
                        for row in station_day_board.fleet(conn_ro):
                            st_id = str(row.get("station_id") or "").strip().upper()
                            if re.fullmatch(r"[A-Z]{4}", st_id) and st_id not in candidates:
                                candidates.append(st_id)
                    finally:
                        conn_ro.close()
                except Exception:  # noqa: BLE001
                    pass
                daylight_candidates = [st for st in candidates if _is_station_daylight(st, now_utc)]
                for st_id in daylight_candidates:
                    if stop_watcher.is_set():
                        return
                    # Yield immediately whenever an interactive station-day build is running.
                    while _STATION_DAY_INTERACTIVE_INFLIGHT > 0:
                        if stop_watcher.wait(0.25):
                            return
                    with _STATION_DAY_LOCK:
                        in_flight = st_id in _STATION_DAY_BUILDS
                        cached = _STATION_DAY_CACHE.get(st_id)
                        seeded = st_id in _STATION_DAY_DISK_SEEDED
                    if in_flight:
                        continue
                    try:
                        tok = _cached_probability_token(st_id).get("token")
                    except Exception:  # noqa: BLE001
                        continue
                    needs_refresh = (
                        cached is None
                        or seeded
                        or cached[1].get("token") != tok
                        or (time.monotonic() - cached[0]) >= STATION_DAY_CACHE_SEC
                    )
                    if needs_refresh:
                        _station_day_build(st_id, False, interactive=False)
                        if stop_watcher.wait(0.25):
                            return
            except Exception:  # noqa: BLE001
                pass
            if stop_watcher.wait(20.0):
                return

    threading.Thread(
        target=_preload_ssd_snapshots_to_ram,
        name="station-day-ssd-preload",
        daemon=True,
    ).start()
    threading.Thread(target=_station_day_warmer_loop, name="station-day-warmer", daemon=True).start()
    print(f"live control: http://127.0.0.1:{PORT}/api/state  (Ctrl-C 停止)", flush=True)
    try:
        server.serve_forever()
    finally:
        stop_watcher.set()
        server.server_close()
        _reset_station_day_pool(_STATION_DAY_POOL)
        # Guard against non-daemon thread pools (e.g. ThreadPoolExecutor) or
        # atexit hooks keeping the process alive after port 8788 has closed.
        _arm_hard_exit_watchdog(3.0)


if __name__ == "__main__":
    main()
