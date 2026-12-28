#!/usr/bin/env python3
"""CLI Entrypoint: Auto-Incremental Read-Only Stage-A 2-Year Training Corpus Refresh.

Usage:
  python scripts/sync_stage_a_2yr_corpus.py --auto
  python scripts/sync_stage_a_2yr_corpus.py --verify-cutoff 2026-10-07
"""
from __future__ import annotations

import os

for _ek in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ.setdefault(_ek, "1")

import argparse
import json
from pathlib import Path
import resource
import sys
import time
from typing import Sequence

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from bayes_basket_target import stage_a_corpus_sync as sac  # noqa: E402


def _rss_mb() -> float:
    raw = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return round(raw / (1024.0 * 1024.0) if sys.platform == "darwin" else raw / 1024.0, 1)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Incrementally sync rolling 2-year Stage-A training corpus on hot SSD")
    ap.add_argument("--auto", action="store_true", help="Fast-path incremental sync up to latest closed truth day")
    ap.add_argument("--retention-days", type=int, default=sac.DEFAULT_RETENTION_DAYS)
    ap.add_argument("--force-rebuild", action="store_true")
    ap.add_argument("--verify-cutoff", default="", help="Optional YYYY-MM-DD cutoff to verify anti-leakage slice")
    args = ap.parse_args(list(argv) if argv is not None else None)

    t0 = time.time()
    res = sac.sync_stage_a_2yr_corpus(
        retention_days=int(args.retention_days),
        force_rebuild=bool(args.force_rebuild),
    )
    res["elapsed_s"] = round(time.time() - t0, 3)
    res["peak_rss_mb"] = _rss_mb()

    if args.verify_cutoff and res.get("ok"):
        sl = sac.load_stage_a_2yr_for_training(physics_train_cutoff=str(args.verify_cutoff))
        res["verified_cutoff_slice"] = {
            "physics_train_cutoff": str(args.verify_cutoff),
            "min_day": sl["corpus"]["min_day"],
            "max_day": sl["corpus"]["max_day"],
            "n_rows": sl["corpus"]["N"],
            "n_days": sl["corpus"]["n_days"],
        }

    print(json.dumps(res, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
