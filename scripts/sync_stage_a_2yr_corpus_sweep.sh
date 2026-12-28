#!/bin/bash
# Daily read-only incremental Stage-A 2-year training corpus refresh on hot SSD.
# Appends newly closed formal-truth days (`O(Delta_days)`, <0.2s no-op when already up to date,
# ~2s when appending 1 newly closed day). Strictly read-only on all SQLite DBs; zero writer-turn usage.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
. "$PROJECT_DIR/scripts/lib/resolve_project_python.sh"
. "$PROJECT_DIR/scripts/lib/single_instance.sh"
single_instance sync_stage_a_2yr_corpus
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
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Auto-incremental Stage-A 2-year training corpus sync"
nice -n 12 "$PY" scripts/sync_stage_a_2yr_corpus.py --auto
