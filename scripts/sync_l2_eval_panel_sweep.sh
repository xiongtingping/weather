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
export PYTHONUNBUFFERED=1
export PYTHONPATH="$PROJECT_DIR"

cd "$PROJECT_DIR"
LOG_TMP="$(mktemp "${TMPDIR:-/tmp}/sync_l2_eval_panel.XXXXXX")"
trap 'rm -f "$LOG_TMP"' EXIT

# Stream subprocess output live so timeout_killed receipts retain the last stage in last_failure_tail.
rc=0
nice -n 15 "$PY" scripts/build_live_regime_l2_v29_panel.py --auto --non-blocking-lock --workers 3 2>&1 | tee "$LOG_TMP" || rc=${PIPESTATUS[0]}
if [ "$rc" -eq 0 ]; then
  # Automatically keep both the strictly post-cutoff (> pool_train_cutoff) real L2 blind panel
  # and live_regime_l2_clob_backtest_summary.json synced with the active panel + lane config.
  if grep -q "sync_lock_busy" "$LOG_TMP"; then
    exit 0
  fi
  nice -n 15 "$PY" scripts/build_post_cutoff_l2_blind_panel.py --auto 2>&1 | tee "$LOG_TMP" || true
  bt_rc=0
  nice -n 15 "$PY" scripts/refresh_l2_backtest_summary.py --auto 2>&1 | tee "$LOG_TMP" || bt_rc=${PIPESTATUS[0]}
  exit "$bt_rc"
else
  # Even if the external HDD for the 60d historical panel is unmounted, still keep the hot SSD
  # post-cutoff blind panel synced without clobbering existing panels.
  if grep -q "zero_leakage_cold_db_unavailable" "$LOG_TMP"; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] sync_l2_eval_panel: external cold DB unmounted; syncing hot post-cutoff blind panel only"
    nice -n 15 "$PY" scripts/build_post_cutoff_l2_blind_panel.py --auto 2>&1 || true
    exit 0
  fi
  exit "$rc"
fi
