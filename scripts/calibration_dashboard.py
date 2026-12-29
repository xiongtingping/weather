#!/usr/bin/env python3
"""Read-only dashboard for the model -> calibration -> serving chain.

Answers, in one page and in plain language: is each model still arriving,
is each calibration layer fitted and current, what got promoted and what is
still accumulating, where the data has holes, and which link of the chain
is the one holding everything else up.

Read-only by construction: opens the database read-only and writes nothing.

    python3 scripts/calibration_dashboard.py            # serve on :8787
    python3 scripts/calibration_dashboard.py --json     # print the payload
    python3 scripts/calibration_dashboard.py --html-out page.html
"""

from __future__ import annotations

import argparse
import ast
import collections
import hashlib
import importlib.util
import inspect
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import tempfile
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
import random
import resource
import sqlite3
import time
import sys
import traceback
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from collections.abc import Mapping, Sequence
from typing import Any
from zoneinfo import ZoneInfo

try:
    _soft_fd, _hard_fd = resource.getrlimit(resource.RLIMIT_NOFILE)
    if _soft_fd < 8192:
        resource.setrlimit(
            resource.RLIMIT_NOFILE,
            (8192, _hard_fd) if (_hard_fd == resource.RLIM_INFINITY or _hard_fd < 0)
            else (min(8192, _hard_fd), _hard_fd),
        )
except Exception:  # noqa: BLE001
    pass

ROOT = Path(__file__).resolve().parents[1]

# This file as it stood when the process loaded it, for the section cache's
# fingerprints -- see ``_loaded_source``.  Read once, here, before any render
# work starts.
try:
    _LOADED_SOURCE_LINES: list[str] = Path(__file__).read_text(
        encoding="utf-8"
    ).splitlines(keepends=True)
except OSError:  # pragma: no cover - a module that cannot read itself
    _LOADED_SOURCE_LINES = []
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

# Minimum-tick dust floor (under 1 cent USDC).
DUST_COST_FLOOR: float = 0.01
from bayes_basket_target.canonical_contract import FORMAL_TRUTH_LANES_SQL  # noqa: E402
# The live book (user ruling 2026-09-16: the paper ledger is a rule
# comparator; every reading of whether money was made reads live fills).
# Its settled-bucket resolver used to live here as ``_live_settled_buckets``
# and keeps that name, so the listing and the money sections still call one
# resolver.
import live_book  # noqa: E402
from live_book import settled_buckets as _live_settled_buckets  # noqa: E402
from bayes_basket_target.strategy_lanes import (  # noqa: E402
    DAILY_COST_DIALS as _DAILY_COST_DIALS,
    STAKE_DIALS as _STAKE_DIALS,
    load_strategy_lanes as _load_strategy_lanes,
)
from selection_market_dashboard import (  # noqa: E402
    STATION_LABELS,
)
DEFAULT_DB = ROOT / "data" / "bayes_basket_target_ssot.db"
STATUS_JSON = ROOT / "data" / "weather_basket_yes_status.json"
TRUTH_SWEEP_STATUS = ROOT / "data" / "settlement_truth_sweep_status.json"


DASHBOARD_ASSET_FILES: tuple[str, ...] = (
    "template.html",
    "styles.css",
    "app_01_core_and_lanes.js",
    "app_02_lanes_and_money.js",
    "app_03_health_and_sections.js",
    "app_04_calibration_charts.js",
    "app_05_station_day_core.js",
    "app_06_station_day_sky_mos.js",
    "app_07_station_day_trade_and_boot.js",
    "app_08_seb_bsm_native.js",
)
DASHBOARD_BACKEND_FILES: tuple[str, ...] = (
    "01_core_and_schema.py",
    "02_collectors_ops_and_lanes.py",
    "03_collectors_money_and_scorecard.py",
    "04_collectors_landing_and_runs.py",
    "05_section_cache_and_payload.py",
    "06_render_reinflate_and_cli.py",
)

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
_FALLBACK_SCRIPTS_DIR = Path("/Volumes/weather_data/weather/scripts")


def _resolve_dashboard_dir(name: str) -> Path:
    for base in (_SCRIPT_DIR, _REPO_SCRIPTS_DIR, _FALLBACK_SCRIPTS_DIR):
        candidate = base / name
        if candidate.is_dir():
            return candidate
    return _SCRIPT_DIR / name


DASHBOARD_ASSETS_DIR = _resolve_dashboard_dir("dashboard_assets")
DASHBOARD_BACKEND_DIR = _resolve_dashboard_dir("dashboard_backend")


def _asset_snapshot(assets_dir: Path | None = None) -> dict[str, bytes]:
    folder = assets_dir or DASHBOARD_ASSETS_DIR
    return {
        name: (folder / name).read_bytes()
        for name in DASHBOARD_ASSET_FILES
    }


def load_html_template(assets_dir: Path | None = None) -> str:
    """Assemble the standalone HTML template from split static asset files."""

    folder = assets_dir or DASHBOARD_ASSETS_DIR
    tpl = (folder / "template.html").read_text(encoding="utf-8")
    css = (folder / "styles.css").read_text(encoding="utf-8")
    js = "".join(
        (folder / name).read_text(encoding="utf-8")
        for name in DASHBOARD_ASSET_FILES
        if name.endswith(".js")
    )
    return tpl.replace("/*__STYLES_CSS__*/", css, 1).replace("/*__APP_JS__*/", js, 1)


def full_dashboard_source() -> str:
    """Concatenated source of entry script, backend modules, and HTML template."""

    parts: list[str] = [Path(__file__).read_text(encoding="utf-8")]
    for name in DASHBOARD_BACKEND_FILES:
        parts.append((DASHBOARD_BACKEND_DIR / name).read_text(encoding="utf-8"))
    parts.append(load_html_template())
    return "\n".join(parts)


_LOADED_SOURCE_BY_FILE: dict[str, list[str]] = {
    str(Path(__file__)): list(_LOADED_SOURCE_LINES),
    str(Path(__file__).resolve()): list(_LOADED_SOURCE_LINES),
}
_LOADED_ASSET_SNAPSHOT: dict[str, bytes] = _asset_snapshot()
HTML_TEMPLATE: str = load_html_template()


def _dashboard_files_changed_on_disk() -> bool:
    try:
        if Path(__file__).read_text(encoding="utf-8").splitlines(keepends=True) != _LOADED_SOURCE_LINES:
            return True
        for name in DASHBOARD_BACKEND_FILES:
            part = DASHBOARD_BACKEND_DIR / name
            if part.read_text(encoding="utf-8").splitlines(keepends=True) != _LOADED_SOURCE_BY_FILE.get(str(part)):
                return True
        if _asset_snapshot() != _LOADED_ASSET_SNAPSHOT:
            return True
    except OSError:
        return False
    return False


for _backend_name in DASHBOARD_BACKEND_FILES:
    _backend_path = DASHBOARD_BACKEND_DIR / _backend_name
    _backend_text = _backend_path.read_text(encoding="utf-8")
    _LOADED_SOURCE_BY_FILE[str(_backend_path)] = _backend_text.splitlines(keepends=True)
    exec(compile(_backend_text, str(_backend_path), "exec"), globals())
del _backend_name, _backend_path, _backend_text


if __name__ == "__main__":
    raise SystemExit(main())
