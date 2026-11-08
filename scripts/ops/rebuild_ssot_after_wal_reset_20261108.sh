#!/bin/bash
# One-off driver: rebuild the SSOT after the 11-07 WAL-reset corruption
# (2026-11-08, user 「按方案修」; docs/incidents/2026-11-07_ssot_wal_reset_corruption.md).
#
# Same passes as the 11-05 charter-284 rebuild, through
# scripts/rebuild_ssot_compact.py: stop every weather job except wrf_* and the two that never open it (the
# public tunnel, whose URL changes on restart, and the egress watchdog),
# checkpoint with the fixed SQLite, fingerprint, stage onto the external
# disk, keep the corrupt original there, build on the SSD from the staging
# file, verify, swap, bring the jobs back.  The six tables the bug damaged
# are carried through their salvage cuts (CUTS below, chosen from a scan of
# the source and recorded with their reason).
#
# Every step leaves a .done_<step> marker in W, so a re-run resumes.  Until
# the original leaves the SSD a failure restarts the jobs on it unchanged;
# after that a failure copies it back first.
#
# usage: scripts/ops/rebuild_ssot_after_wal_reset_20261108.sh CUTS_JSON
set -uo pipefail

R=/Volumes/weather_data/weather
H=/Users/xiong/weather_hot
W=/Volumes/weather_data/ssot_rebuild_20261108
SSOT=$H/bayes_basket_target_ssot.db
BUILD=$H/ssot_build.db
STAGE=$W/ssot_stage.db
KEEP=$W/ssot_source_corrupt_20261107.db
PY=$R/.venv/bin/python
U=gui/$(id -u)
LA=/Users/xiong/Library/LaunchAgents
CUTS=${1:?cuts json}
REB="$PY $R/scripts/rebuild_ssot_compact.py"
export SQLITE_TMPDIR=$W/tmp

mkdir -p "$W" "$SQLITE_TMPDIR"
log() { echo "[$(date -u +%FT%TZ)] $*"; }
done_() { [ -f "$W/.done_$1" ]; }
mark() { touch "$W/.done_$1"; }

start_jobs() {
  [ -f "$W/stopped_jobs.txt" ] || return 0
  while read -r l; do
    launchctl bootstrap "$U" "$LA/$l.plist" 2>&1 | sed "s/^/  bootstrap $l: /"
  done < "$W/stopped_jobs.txt"
}
restore_source() {
  if [ ! -f "$SSOT" ] && [ -f "$KEEP" ]; then
    log "copying the original back to the SSD"
    rm -f "$BUILD" "$BUILD-wal" "$BUILD-shm" "$BUILD-journal"
    cp "$KEEP" "$SSOT.tmp" && mv "$SSOT.tmp" "$SSOT"
  fi
}
abort() { log "ABORT: $*"; restore_source; start_jobs; log "jobs restarted on the original"; exit 1; }

"$PY" -c "import sqlite3,sys;print('sqlite',sqlite3.sqlite_version);sys.exit(sqlite3.sqlite_version_info<(3,51,3))" \
  || { log "the .venv SQLite is older than 3.51.3; run scripts/sqlite_override/install.sh"; exit 1; }

if ! done_ stop; then
  log "stop every weather job except wrf_*"
  launchctl list | awk '$3 ~ /^com\.weather\./ && $3 !~ /wrf_|station_board_tunnel|egress_proxy_watchdog/ {print $3}' | sort > "$W/stopped_jobs.txt"
  cp "$W/stopped_jobs.txt" "$W/stopped_jobs.keep.txt"
  while read -r l; do launchctl bootout "$U/$l" 2>&1 | sed "s/^/  bootout $l: /"; done < "$W/stopped_jobs.txt"
  for i in $(seq 1 120); do
    holders=$(lsof -t "$SSOT" "$SSOT-wal" 2>/dev/null | sort -u | tr '\n' ' ')
    [ -z "$holders" ] && break
    [ $((i % 6)) = 1 ] && log "still open by: $holders"
    sleep 5
  done
  holders=$(lsof -t "$SSOT" "$SSOT-wal" 2>/dev/null | sort -u | tr '\n' ' ')
  [ -z "$holders" ] || abort "SSOT still open after 10 min: $holders"
  log "writers stopped ($(wc -l < "$W/stopped_jobs.txt") jobs)"
  mark stop
fi

if ! done_ ckpt; then
  "$PY" - "$SSOT" <<'EOF' || abort "checkpoint failed"
import sqlite3, sys
c = sqlite3.connect(sys.argv[1], timeout=60)
row = c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
print("checkpoint", row)
c.close()
sys.exit(row[0] != 0)
EOF
  wal=$(stat -f %z "$SSOT-wal" 2>/dev/null || echo 0)
  [ "$wal" = 0 ] || abort "WAL not empty after checkpoint ($wal)"
  ls -la "$SSOT"
  mark ckpt
fi

if ! done_ fp; then
  log "fingerprint"
  cp "$CUTS" "$W/salvage_cuts.json"
  $REB --source "$SSOT" --salvage-cuts "$W/salvage_cuts.json" --fingerprint-out "$W/fingerprint.json" \
    || abort "fingerprint failed"
  mark fp
fi

if ! done_ stage; then
  log "stage -> $STAGE"
  for i in $(seq 1 30); do
    $REB --source "$SSOT" --target "$STAGE" --stage --salvage-cuts "$W/salvage_cuts.json" \
      --budget-seconds 7200 > "$W/stage_run.json"; rc=$?
    tail -c 2000 "$W/stage_run.json"
    grep -q '"state": "STAGED"' "$W/stage_run.json" && break
    grep -q '"state": "PARTIAL"' "$W/stage_run.json" || abort "stage failed (rc $rc)"
  done
  grep -q '"state": "STAGED"' "$W/stage_run.json" || abort "stage never finished"
  mark stage
fi

if ! done_ keep; then
  log "keep the corrupt original -> $KEEP"
  cp "$SSOT" "$KEEP.tmp" || abort "copy of the original failed"
  [ "$(stat -f %z "$SSOT")" = "$(stat -f %z "$KEEP.tmp")" ] || abort "copy size differs"
  mv "$KEEP.tmp" "$KEEP"
  mark keep
fi

if ! done_ freed; then
  rm -f "$SSOT" "$SSOT-wal" "$SSOT-shm"
  log "original removed from the SSD"; df -h /Users/xiong | tail -1
  mark freed
fi

if ! done_ build; then
  log "build -> $BUILD"
  for i in $(seq 1 40); do
    $REB --source "$STAGE" --target "$BUILD" --build --expect "$W/fingerprint.json" \
      --budget-seconds 7200 > "$W/build_run.json"; rc=$?
    tail -c 1500 "$W/build_run.json"
    grep -q '"state": "PARTIAL"' "$W/build_run.json" && continue
    [ $rc = 0 ] && break
    abort "build failed (rc $rc)"
  done
  [ -f "$BUILD.building.json" ] && abort "build never finished"
  mark build
fi

if ! done_ verify; then
  log "verify"
  for i in $(seq 1 20); do
    $REB --source "$STAGE" --target "$BUILD" --verify --expect "$W/fingerprint.json" \
      --budget-seconds 7200 > "$W/verify_run.json"; rc=$?
    grep -q '"state": "PARTIAL"' "$W/verify_run.json" && continue
    break
  done
  cat "$W/verify_run.json"
  grep -q '"state": "VERIFIED"' "$W/verify_run.json" || abort "verify did not pass"
  mark verify
fi

if ! done_ swap; then
  log "swap"
  rm -f "$BUILD-wal" "$BUILD-shm"
  mv "$BUILD" "$SSOT" || abort "swap failed"
  ls -la "$SSOT" "$R/data/bayes_basket_target_ssot.db"
  "$PY" -c "import sqlite3;c=sqlite3.connect('file:$SSOT?mode=ro',uri=True);print('journal',c.execute('pragma journal_mode').fetchone(),'pages',c.execute('pragma page_count').fetchone())"
  mark swap
fi

if ! done_ restored; then
  log "bring the jobs back"
  start_jobs
  bash "$R/scripts/restart_resident.sh" "SSOT rebuilt after the 11-07 WAL-reset corruption (user 「按方案修」)" \
    --record-only --who ssot-rebuild-20261108 2>&1 | tail -3
  mark restored
fi
df -h /Users/xiong | tail -1
log "COMPLETE"
