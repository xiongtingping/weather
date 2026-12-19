#!/usr/bin/env python3
"""Standalone lightweight incremental collector for 49-station native NOAA GFS 0.25°
4 core upper-air fields into the independent hot WAL sidecar
`/Users/xiong/weather_hot/gfs025_upper_air_live.db`.

Zero SSOT writes, zero GRIB2 files on disk, idempotent re-entry (`0.001s / 0 B`).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

for _ek in ("OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_ek, "1")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target import gfs025_upper_air_live_stream as gfs_live


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", type=Path, default=None, help="Override sidecar SQLite path")
    ap.add_argument("--cycles-back", type=int, default=2, help="Number of latest 6h cycles to ensure")
    ap.add_argument("--steps", default="0,6,12,18,24,30,36,42,48", help="Comma-separated forecast hours")
    ap.add_argument("--workers", type=int, default=8, help="Concurrent HTTP Range workers")
    ap.add_argument(
        "--historical-asof-mode",
        action="store_true",
        help="Use nominal run_utc+4h published_at_utc (for warmup/backfill of already-published cycles)",
    )
    ap.add_argument("--json", action="store_true", help="Print compact JSON receipt")
    args = ap.parse_args(argv)

    steps = tuple(int(x.strip()) for x in str(args.steps).split(",") if x.strip())
    res = gfs_live.refresh_latest_gfs025_sidecar(
        args.db,
        cycles_back=max(1, int(args.cycles_back)),
        steps=steps,
        workers=max(1, min(16, int(args.workers))),
        historical_asof_mode=bool(args.historical_asof_mode),
    )
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(
            f"[gfs025_live] state={res.get('state')} latest={res.get('latest_cycle_utc')} "
            f"rows={res.get('total_rows_written')} bytes={res.get('total_bytes')} "
            f"elapsed={res.get('elapsed_sec')}s db={res.get('db_path')}"
        )
    return 0 if res.get("state") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
