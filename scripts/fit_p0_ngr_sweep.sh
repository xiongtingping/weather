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
# Let fit_p0_ngr.py trigger detached read-only L2 eval panel auto-sync after
# writing p0_ngr_fit.json (and the independent hourly sync_l2_eval_panel hosted
# sweep reconciles any SHA256 drift), instead of blocking synchronously inside
# fit_p0_ngr's own 1800s sweep timeout.
nice -n 10 "$PY" scripts/fit_p0_ngr.py
# Chain decoupled daily rolling causal Stage-B full-fusion auto-fit and
# incremental Stage-A 2-year training corpus sync sequentially after P0 finishes
# so both caches track newly closed days with zero RAM overlap.
bash "$SCRIPT_DIR/fit_stage_b_sweep.sh" || true
bash "$SCRIPT_DIR/sync_stage_a_2yr_corpus_sweep.sh" || true
