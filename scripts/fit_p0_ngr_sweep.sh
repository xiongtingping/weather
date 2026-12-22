#!/bin/bash
# Charter 281: fit P0's distributional regression (per-product bias, the
# parameters and the walk-forward verdict serving requires) on settled
# station-days and write the one JSON artifact the P0 compile reads.
# SSOT read-only; writes no database.  Niced: a daily fit on a busy box.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
. "$PROJECT_DIR/scripts/lib/resolve_project_python.sh"
. "$PROJECT_DIR/scripts/lib/single_instance.sh"
single_instance fit_p0_ngr
PY="$(resolve_project_python "$PROJECT_DIR")" || {
  echo "missing project python runtime" >&2
  exit 1
}

cd "$PROJECT_DIR"
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] P0 distributional regression fit"
nice -n 10 "$PY" scripts/fit_p0_ngr.py --no-panel-sync
# Read-only post-fit auto-sync of the L2 evaluation panel chain (no-op <0.1s if unchanged;
# single-flight flock, zero SSOT lock; never fails the daily P0 fit if cold disk unmounted).
bash "$PROJECT_DIR/scripts/sync_l2_eval_panel_sweep.sh" || echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] warn: sync_l2_eval_panel_sweep failed (non-fatal to P0 fit)" >&2
