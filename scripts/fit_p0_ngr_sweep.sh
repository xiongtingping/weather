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
# fit_p0_ngr's own sweep timeout.
# If today's [today-60d, today-1d] window was already fitted cleanly and zero
# settlement truth rows in that window landed after ``fitted_at_utc``, reuse the
# identical fit via ``--archive-only`` instead of burning ~26m recomputing it.
if "$PY" - "$PROJECT_DIR" <<'PY'
import json, sqlite3, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

root = Path(sys.argv[1])
art = root / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_fit_v17.json"
led = root / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_analog_ledger_v17.json"
db = root / "data" / "bayes_basket_target_ssot.db"
if not art.is_file() or not led.is_file() or not db.exists():
    raise SystemExit(1)
doc = json.loads(art.read_text(encoding="utf-8"))
led_doc = json.loads(led.read_text(encoding="utf-8"))
today = datetime.now(timezone.utc).date()
expected_win = [(today - timedelta(days=60)).isoformat(), (today - timedelta(days=1)).isoformat()]
fitted_at = str(doc.get("fitted_at_utc") or "").strip()
wf = doc.get("walk_forward") or {}
v17_meta = doc.get("v17_analog_shift") if isinstance(doc.get("v17_analog_shift"), dict) else {}
if (
    doc.get("schema") != "bayes_basket_target_p0_ngr_fit_v17"
    or doc.get("window") != expected_win
    or not fitted_at
    or str(wf.get("verdict") or "").upper() != "PASS"
    or str(led_doc.get("ref_day") or "") != today.isoformat()
    or int(led_doc.get("station_count") or 0) < 48
    or str(led_doc.get("content_sha256") or "") != str(v17_meta.get("analog_ledger_sha256") or "")
):
    raise SystemExit(1)
conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30.0)
try:
    row = conn.execute(
        "SELECT COALESCE(MAX(created_at_utc), ''), COUNT(DISTINCT station_id) FROM basket_station_day_settlement_label"
        " WHERE event_date >= ? AND event_date <= ?",
        (expected_win[0], expected_win[1]),
    ).fetchone()
    yday_row = conn.execute(
        "SELECT COUNT(DISTINCT station_id) FROM basket_station_day_settlement_label"
        " WHERE event_date = ? AND settled_tmax_c IS NOT NULL",
        (expected_win[1],),
    ).fetchone()
finally:
    conn.close()
latest_truth_created = str((row or [""])[0] or "").strip()
yday_settled_stations = int((yday_row or [0])[0] or 0)
if not latest_truth_created or latest_truth_created > fitted_at or yday_settled_stations < 45:
    raise SystemExit(1)
print(f"p0_ngr_fit_v17 already current for {expected_win} (fitted_at={fitted_at} >= latest_truth={latest_truth_created}, yday_stations={yday_settled_stations}); running --archive-only")
PY
then
  nice -n 10 "$PY" scripts/fit_p0_ngr.py --archive-only
else
  nice -n 10 "$PY" scripts/fit_p0_ngr.py
fi
# Chain decoupled daily rolling causal Stage-B full-fusion auto-fit and
# incremental Stage-A 2-year training corpus sync sequentially after P0 finishes
# so both caches track newly closed days with zero RAM overlap.
bash "$SCRIPT_DIR/fit_stage_b_sweep.sh" || true
bash "$SCRIPT_DIR/sync_stage_a_2yr_corpus_sweep.sh" || true
