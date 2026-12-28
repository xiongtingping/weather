#!/bin/bash
# Read-only daily automatic full-fusion (16-DOF) Stage-B fit & <day causal walk-forward gate.
# Mirrors `scripts/fit_p0_ngr_sweep.sh`:
#   - Strictly read-only on all SQLite DBs (`?mode=ro` + `PRAGMA query_only=ON`, zero SSOT writer lock).
#   - Incrementally appends newly settled station-days (`O(Delta_days)`, <3s/day, zero cold HDD IOPS).
#   - Updates `data/runtime/bayes_basket_target_nwp/stage_b_fit_v1.json` and refreshes
#     `stage_b_active_pointer.json` ONLY when the pointer is enabled AND `<day` OOS + 5-cluster gates PASS.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
. "$PROJECT_DIR/scripts/lib/resolve_project_python.sh"
. "$PROJECT_DIR/scripts/lib/single_instance.sh"
single_instance fit_stage_b
PY="$(resolve_project_python "$PROJECT_DIR")" || {
  echo "missing project python runtime" >&2
  exit 1
}

export OMP_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1
export VECLIB_MAXIMUM_THREADS=1
export MKL_NUM_THREADS=1
export NUMEXPR_NUM_THREADS=1
export PYTHONUNBUFFERED=1
export PYTHONPATH="$PROJECT_DIR"

cd "$PROJECT_DIR"
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Decoupled Stage-B rolling causal full-fusion fit"
nice -n 12 "$PY" scripts/fit_stage_b.py --auto-pointer --workers 3
