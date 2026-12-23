#!/bin/bash
# Periodic & event-triggered Vercel public dashboard publisher (read-only against SSOT).
#
# Full automation chain:
#   1. If any frontend asset (scripts/dashboard_assets/* or scripts/calibration_dashboard.py)
#      is newer than tmp/cal_dashboard.html, automatically reinflates tmp/cal_dashboard.html
#      first (with built-in JS syntax check; fail closed on syntax error).
#   2. Checks all publish inputs (tmp/cal_dashboard.html, scripts/seb_bsm_assets/board.html,
#      tmp/seb_bsm_board.json, and station snapshot freshness) so neither main dashboard nor
#      SEB-BSM updates are ever missed, while skipping in <50ms when unchanged.
#   3. Builds data/vercel_dashboard_site (--page-only when station snapshots are fresh, or
#      full 48-station rebuild when stale) and runs pre-deploy integrity & privacy checks.
#   4. Deploys to Vercel production via user-local Vercel CLI and writes an atomic status
#      receipt to data/runtime/vercel_dashboard_publish_status.json.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
. "$PROJECT_DIR/scripts/lib/resolve_project_python.sh"
. "$PROJECT_DIR/scripts/lib/single_instance.sh"
. "$PROJECT_DIR/scripts/lib/run_with_timeout.sh"
single_instance publish_vercel_dashboard

PY="$(resolve_project_python "$PROJECT_DIR")" || {
  echo "missing project python runtime" >&2
  exit 1
}

cd "$PROJECT_DIR"
SRC="$PROJECT_DIR/tmp/cal_dashboard.html"
OUT="$PROJECT_DIR/data/vercel_dashboard_site"
STATIONS_MARKER="$OUT/stations/_complete.json"
STATUS_FILE="$PROJECT_DIR/data/runtime/vercel_dashboard_publish_status.json"
PROD_URL="${PM_VERCEL_PROD_URL:-https://weather-dashboard-peach-nu-19.vercel.app}"

FORCE=0
CHECK_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --force) FORCE=1 ;;
    --check-only) CHECK_ONLY=1 ;;
  esac
done

START_EPOCH="$(date +%s)"
STARTED_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
REINFLATED=0
MODE="page_only"
DEPLOY_URL=""

write_status() {
  local st="$1"
  local err="${2:-}"
  local end_epoch dur finished_utc
  end_epoch="$(date +%s)"
  dur=$((end_epoch - START_EPOCH))
  finished_utc="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  mkdir -p "$(dirname "$STATUS_FILE")"
  "$PY" - "$STATUS_FILE" "$st" "$MODE" "$REINFLATED" "$DEPLOY_URL" "$PROD_URL" "$STARTED_UTC" "$finished_utc" "$dur" "$err" <<'PY'
import json, os, sys
from pathlib import Path

path, st, mode, reinflated, deploy_url, prod_url, started, finished, dur, err = sys.argv[1:11]
p = Path(path)
prev = {}
if p.is_file():
    try:
        loaded = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            prev = loaded
    except Exception:
        prev = {}
prev_last_ok = prev.get("last_ok_finished_at_utc") or (
    prev.get("finished_at_utc") if str(prev.get("status") or "").lower() == "ok" else None
)
prev_fails = int(prev.get("consecutive_failures") or 0)
if st == "ok":
    last_ok = finished
    consecutive_failures = 0
elif st == "failed":
    last_ok = prev_last_ok
    consecutive_failures = prev_fails + 1
else:
    last_ok = prev_last_ok
    consecutive_failures = prev_fails
tmp = p.with_suffix(".json.tmp")
doc = {
    "status": st,
    "mode": mode,
    "reinflated": reinflated == "1",
    "deploy_url": deploy_url or (prev.get("deploy_url") if st != "ok" else None),
    "prod_url": prod_url,
    "started_at_utc": started,
    "finished_at_utc": finished,
    "checked_at_utc": finished,
    "last_ok_finished_at_utc": last_ok,
    "consecutive_failures": consecutive_failures,
    "duration_sec": int(dur),
    "error": err or None,
}
tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
os.replace(tmp, p)
PY
}

touch_checked_if_ok() {
  [ -s "$STATUS_FILE" ] || return 0
  "$PY" - "$STATUS_FILE" <<'PY'
import json, os, sys
from datetime import datetime, timezone
from pathlib import Path

p = Path(sys.argv[1])
try:
    doc = json.loads(p.read_text(encoding="utf-8"))
except Exception:
    raise SystemExit(0)
if isinstance(doc, dict) and str(doc.get("status") or "").lower() == "ok":
    doc["checked_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)
PY
}

mtime_of() {
  stat -f %m "$1" 2>/dev/null || echo 0
}

if [ ! -s "$SRC" ]; then
  echo "[$STARTED_UTC] skip: $SRC missing or empty"
  write_status "skipped" "source_missing"
  exit 0
fi

# Step 1: Auto-reinflate when frontend assets or dashboard entry script are newer than tmp/cal_dashboard.html.
SRC_EPOCH="$(mtime_of "$SRC")"
LATEST_ASSET_EPOCH=0
for f in "$PROJECT_DIR/scripts/calibration_dashboard.py" "$PROJECT_DIR"/scripts/dashboard_assets/*; do
  [ -f "$f" ] || continue
  m="$(mtime_of "$f")"
  if [ "$m" -gt "$LATEST_ASSET_EPOCH" ]; then
    LATEST_ASSET_EPOCH="$m"
  fi
done

if [ "$LATEST_ASSET_EPOCH" -gt "$SRC_EPOCH" ]; then
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] frontend assets newer than $SRC; auto-reinflating"
  if ! "$PY" "$PROJECT_DIR/scripts/calibration_dashboard.py" --reinflate "$SRC"; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ERROR: reinflate failed (fail closed; aborting deploy)" >&2
    write_status "failed" "reinflate_failed"
    exit 1
  fi
  REINFLATED=1
  SRC_EPOCH="$(mtime_of "$SRC")"
fi

# Step 2: Determine whether stations rebuild or any publish input changed.
STATIONS_MAX_AGE="${PM_VERCEL_STATIONS_MAX_AGE_SEC:-14400}"
NEED_STATIONS=0
if [ ! -s "$STATIONS_MARKER" ]; then
  NEED_STATIONS=1
else
  MARKER_EPOCH="$(mtime_of "$STATIONS_MARKER")"
  if [ $((START_EPOCH - MARKER_EPOCH)) -ge "$STATIONS_MAX_AGE" ]; then
    NEED_STATIONS=1
  fi
fi

NEED_PUBLISH=0
if [ "$FORCE" -eq 1 ] || [ "$NEED_STATIONS" -eq 1 ] || [ ! -s "$OUT/index.html" ]; then
  NEED_PUBLISH=1
else
  OUT_IDX_EPOCH="$(mtime_of "$OUT/index.html")"
  OUT_SEB_HTML_EPOCH="$(mtime_of "$OUT/seb_bsm.html")"
  OUT_SEB_JSON_EPOCH="$(mtime_of "$OUT/seb_bsm_board.json")"
  OUT_SEB_YDAY_EPOCH="$(mtime_of "$OUT/seb_bsm_yesterday.json")"
  SEB_HTML_SRC="$PROJECT_DIR/scripts/seb_bsm_assets/board.html"
  SEB_JSON_SRC="$PROJECT_DIR/tmp/seb_bsm_board.json"
  SEB_YDAY_SRC="$PROJECT_DIR/tmp/seb_bsm_yesterday.json"
  if [ "$SRC_EPOCH" -gt "$OUT_IDX_EPOCH" ]; then
    NEED_PUBLISH=1
  elif [ -s "$SEB_HTML_SRC" ] && [ "$(mtime_of "$SEB_HTML_SRC")" -gt "$OUT_SEB_HTML_EPOCH" ]; then
    NEED_PUBLISH=1
  elif [ -s "$SEB_JSON_SRC" ] && [ "$(mtime_of "$SEB_JSON_SRC")" -gt "$OUT_SEB_JSON_EPOCH" ]; then
    NEED_PUBLISH=1
  elif [ -s "$SEB_YDAY_SRC" ] && [ "$(mtime_of "$SEB_YDAY_SRC")" -gt "$OUT_SEB_YDAY_EPOCH" ]; then
    NEED_PUBLISH=1
  fi
fi

if [ "$NEED_PUBLISH" -eq 0 ]; then
  touch_checked_if_ok
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] skip: $OUT already up-to-date"
  exit 0
fi

# Rate-limit guard against Vercel Free tier's 100 deployments / 24h ceiling
# (`api-deployments-free-per-day`): launchd polls every 15m AND full dashboard
# renders kickstart this job, so enforcing a 20m minimum interval between normal
# page-only deploys caps steady-state cadence at <=72/day while keeping the
# online board well within the 90m freshness bar.
MIN_DEPLOY_INTERVAL_SEC="${PM_VERCEL_MIN_DEPLOY_INTERVAL_SEC:-1200}"
if [ "$FORCE" -eq 0 ] && [ "$CHECK_ONLY" -eq 0 ] && [ "$REINFLATED" -eq 0 ] && [ "$NEED_STATIONS" -eq 0 ] && [ "$MIN_DEPLOY_INTERVAL_SEC" -gt 0 ] && [ -s "$STATUS_FILE" ]; then
  LAST_OK_AGE="$("$PY" - "$STATUS_FILE" "$START_EPOCH" <<'PY'
import json, sys
from datetime import datetime, timezone
from pathlib import Path

p = Path(sys.argv[1])
now_epoch = int(sys.argv[2])
try:
    doc = json.loads(p.read_text(encoding="utf-8"))
    if str(doc.get("status") or "").lower() != "ok":
        print(-1)
        raise SystemExit(0)
    stamp = str(doc.get("last_ok_finished_at_utc") or doc.get("finished_at_utc") or "").strip()
    if not stamp:
        print(-1)
        raise SystemExit(0)
    dt = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(timezone.utc)
    print(max(0, int(now_epoch - dt.timestamp())))
except Exception:
    print(-1)
PY
)"
  if [ "$LAST_OK_AGE" -ge 0 ] && [ "$LAST_OK_AGE" -lt "$MIN_DEPLOY_INTERVAL_SEC" ]; then
    touch_checked_if_ok
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] skip: deploy cooldown (${LAST_OK_AGE}s < ${MIN_DEPLOY_INTERVAL_SEC}s; Vercel 100/24h budget)"
    exit 0
  fi
fi

# Step 3: Build static bundle (page-only or full with station JSON snapshots).
if [ "$NEED_STATIONS" -eq 1 ]; then
  MODE="full"
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] building full Vercel bundle (page + stations)"
  if ! run_with_timeout "${PM_VERCEL_BUILD_TIMEOUT_SEC:-900}" "" \
    nice -n 5 "$PY" scripts/publish_vercel_dashboard.py --workers "${PM_VERCEL_WORKERS:-4}"; then
    if [ -s "$STATIONS_MARKER" ]; then
      echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] WARN: full station rebuild failed/timed out; falling back to page-only with existing stations" >&2
      MODE="page_only"
      if ! run_with_timeout 120 "" \
        "$PY" scripts/publish_vercel_dashboard.py --page-only; then
        write_status "failed" "bundle_build_failed"
        exit 1
      fi
    else
      write_status "failed" "bundle_build_failed"
      exit 1
    fi
  fi
else
  MODE="page_only"
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] building page-only Vercel bundle"
  if ! run_with_timeout 120 "" \
    "$PY" scripts/publish_vercel_dashboard.py --page-only; then
    write_status "failed" "bundle_build_failed"
    exit 1
  fi
fi

# Ensure seb_bsm.html in bundle always matches scripts/seb_bsm_assets/board.html directly.
if [ -s "$PROJECT_DIR/scripts/seb_bsm_assets/board.html" ]; then
  cp "$PROJECT_DIR/scripts/seb_bsm_assets/board.html" "$OUT/seb_bsm.html"
fi

# Step 4: Pre-deploy integrity & privacy gate (fail closed).
if ! "$PY" - "$OUT" <<'PY'
import json, sys
from pathlib import Path

out = Path(sys.argv[1])
idx = out / "index.html"
seb = out / "seb_bsm.html"
cfg = out / "vercel.json"
for p in (idx, seb, cfg):
    if not p.is_file() or p.stat().st_size < 100:
        raise SystemExit(f"missing or empty bundle artifact: {p}")
html = idx.read_text(encoding="utf-8")
if "vercel-public-shim" not in html or "vercel-public-site" not in html:
    raise SystemExit("index.html missing vercel public shim/css")
# Verify private account keys were stripped from embedded payload.
marker = "const D = "
start = html.index(marker) + len(marker)
dec = json.JSONDecoder()
if html.startswith("JSON.parse(", start):
    raw, _ = dec.raw_decode(html, start + len("JSON.parse("))
    payload = json.loads(raw)
else:
    payload, _ = dec.raw_decode(html, start)
for forbidden in ("live_money", "live_roster", "live_intent"):
    if forbidden in payload:
        raise SystemExit(f"privacy gate failed: {forbidden} present in public payload")
json.loads(cfg.read_text(encoding="utf-8"))
PY
then
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ERROR: pre-deploy bundle check failed (aborting)" >&2
  write_status "failed" "preflight_failed"
  exit 1
fi

if [ "$CHECK_ONLY" -eq 1 ]; then
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] check-only passed ($MODE)"
  write_status "ok" ""
  exit 0
fi

# Step 5: Deploy to Vercel production.
VERCEL_BIN="${PM_VERCEL_BIN:-/Users/xiong/weather_hot/tools/vercel/bin/vercel}"
PROXY_URL="${PM_EGRESS_PROXY:-http://127.0.0.1:1082}"
export PATH="/usr/local/bin:/opt/homebrew/bin:${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}"

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] deploying to Vercel production"
cd "$OUT"
DEPLOY_OUT=""
DEPLOY_ERR_FILE="$(mktemp "${TMPDIR:-/tmp}/vercel_deploy_err.XXXXXX")"
deploy_once() {
  : > "$DEPLOY_ERR_FILE"
  if [ -x "$VERCEL_BIN" ]; then
    HTTPS_PROXY="$PROXY_URL" HTTP_PROXY="$PROXY_URL" ALL_PROXY="$PROXY_URL" \
      NO_UPDATE_NOTIFIER=1 VERCEL_TELEMETRY_DISABLED=1 \
      run_with_timeout "${PM_VERCEL_DEPLOY_TIMEOUT_SEC:-420}" "" \
      "$VERCEL_BIN" --prod --yes </dev/null 2> >(tee "$DEPLOY_ERR_FILE" >&2)
  else
    HTTPS_PROXY="$PROXY_URL" HTTP_PROXY="$PROXY_URL" ALL_PROXY="$PROXY_URL" \
      NO_UPDATE_NOTIFIER=1 VERCEL_TELEMETRY_DISABLED=1 \
      run_with_timeout "${PM_VERCEL_DEPLOY_TIMEOUT_SEC:-420}" "" \
      npx -y vercel@latest --prod --yes </dev/null 2> >(tee "$DEPLOY_ERR_FILE" >&2)
  fi
}

is_quota_limited() {
  grep -qiE 'api-deployments-free-per-day|Resource is limited' "$DEPLOY_ERR_FILE" 2>/dev/null
}

if ! DEPLOY_OUT="$(deploy_once)"; then
  if is_quota_limited; then
    rm -f "$DEPLOY_ERR_FILE"
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ERROR: vercel daily deployment quota limited; skipping immediate retries" >&2
    write_status "failed" "vercel_daily_quota_limited"
    exit 1
  fi
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] WARN: vercel deploy attempt 1 failed; retrying after 20s" >&2
  sleep 20
  if ! DEPLOY_OUT="$(deploy_once)"; then
    if is_quota_limited; then
      rm -f "$DEPLOY_ERR_FILE"
      echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ERROR: vercel daily deployment quota limited; skipping remaining retry" >&2
      write_status "failed" "vercel_daily_quota_limited"
      exit 1
    fi
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] WARN: vercel deploy attempt 2 failed; retrying after 45s" >&2
    sleep 45
    if ! DEPLOY_OUT="$(deploy_once)"; then
      echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] ERROR: vercel deploy failed after 3 attempts" >&2
      if is_quota_limited; then
        rm -f "$DEPLOY_ERR_FILE"
        write_status "failed" "vercel_daily_quota_limited"
      else
        rm -f "$DEPLOY_ERR_FILE"
        write_status "failed" "vercel_deploy_failed"
      fi
      exit 1
    fi
  fi
fi
rm -f "$DEPLOY_ERR_FILE"

DEPLOY_URL="$("$PY" -c '
import json, re, sys
raw = sys.stdin.read()
try:
    j = json.loads(raw)
    u = ((j.get("deployment") or {}).get("url") or "").strip()
    if u:
        print(u)
        raise SystemExit(0)
except Exception:
    pass
m = re.findall(r"https://[^\s\",]+", raw)
print(m[-1] if m else "")
' <<< "$DEPLOY_OUT")"
printf '%s\n' "$DEPLOY_OUT"
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] done ($DEPLOY_URL -> $PROD_URL)"
write_status "ok" ""
