#!/bin/bash
# Read-only automatic SHA256-triggered refresh of the L2 evaluation panel chain:
#   _zero_leak_p0_timelines_v2.pkl -> zero_leakage_panel_v2.pkl -> live_regime_l2_clob_60d_current.pkl
#
# Runs strictly inside the daemon's read-only executor (`HOSTED_SWEEP_WRITE_DOMAIN = "none"`,
# zero SSOT writer lock, zero new launchd daemon).
# - When live SEB + P0 SHA256s already match the manifest: exits 0 in <0.1s (no-op).
# - When SHA256 drifts: refreshes single-flight (`flock`), bounded to 3 workers and OMP=1.
# - Fails closed on unsupported future `feature_profile` (non-zero exit); skips cleanly
#   without clobbering existing panels if the external cold archive disk is unmounted.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
. "$PROJECT_DIR/scripts/lib/resolve_project_python.sh"
. "$PROJECT_DIR/scripts/lib/single_instance.sh"
single_instance sync_l2_eval_panel
PY="$(resolve_project_python "$PROJECT_DIR")" || {
  echo "missing project python runtime" >&2
  exit 1
}

export OMP_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1
export VECLIB_MAXIMUM_THREADS=1
export MKL_NUM_THREADS=1
export PYTHONPATH="$PROJECT_DIR"

cd "$PROJECT_DIR"
out=""
if out="$(nice -n 15 "$PY" scripts/build_live_regime_l2_v29_panel.py --auto --non-blocking-lock --workers 3 2>&1)"; then
  echo "$out"
  # Automatically keep live_regime_l2_clob_backtest_summary.json synced with the active panel + lane config.
  if echo "$out" | grep -q "sync_lock_busy"; then
    exit 0
  fi
  bt_out=""
  if bt_out="$(nice -n 15 "$PY" scripts/refresh_l2_backtest_summary.py --auto 2>&1)"; then
    echo "$bt_out"
    exit 0
  else
    bt_rc=$?
    echo "$bt_out" >&2
    exit "$bt_rc"
  fi
else
  rc=$?
  echo "$out" >&2
  # Unmounted external HDD must not page as a daemon crash or clobber existing panels.
  if echo "$out" | grep -q "zero_leakage_cold_db_unavailable"; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] sync_l2_eval_panel deferred: external cold DB unmounted"
    exit 0
  fi
  exit "$rc"
fi
