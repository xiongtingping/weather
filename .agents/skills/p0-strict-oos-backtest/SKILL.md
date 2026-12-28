---
name: p0-strict-oos-backtest
description: >-
  Mandatory anti-future-leakage protocol and canonical rolling-60d OOS replay workflow
  for Layer-1 P0 distributional calibration (`p0_ngr` / `p0_analog_shift` / `fit_p0_ngr`).
  MUST activate whenever the user asks to backtest, ablate, audit, calibrate, or upgrade
  Layer-1 P0 models or verify P0 OOS performance.
---

# Layer-1 `P0` Rolling-60d Strict-OOS & Anti-Leakage Skill

Before running, writing, or reporting ANY Layer-1 `P0` backtest, ablation, or candidate upgrade, enforce every rule below without exception.

## 1. Single Mandatory Judge & Banned Shortcuts
- **Always** run Layer-1 `P0` evaluations through the canonical read-only rolling-60d judge:
  - Official `P0` OOS judge & poison-future canary: [scripts/replay_p0_strict_oos.py](../../../scripts/replay_p0_strict_oos.py)
  - Daily archived production snapshots (`03:36Z`): `/Users/xiong/weather_hot/cache/p0_daily_fit_archive/p0_fit_v17_{YYYY-MM-DD}.json.gz`
  - Hot 90-day committed morning `P0` receipt sidecar: `/Users/xiong/weather_hot/cache/p0_committed_receipts_90d.sqlite`
- **STRICTLY BANNED**:
  1. Loading today's mutable `data/runtime/bayes_basket_target_nwp/p0_ngr_fit_v17.json` or `p0_ngr_analog_ledger_v17.json` to score historical closed days `<= fit["window"][1]` (`p0_ngr.serve(..., mode="replay")` and `p0_ngr.assert_no_future_fit_leak` fail closed with `FAIL_CLOSED_FUTURE_FIT_LEAK`).
  2. Using deprecated un-windowed expanding-window research pickles (`v16_clean_states_82d.pkl`, `v17_5_clean_82d_batches.pkl`), which omitted `fit_p0_ngr.py`'s `WINDOW_DAYS = 60` rolling cutoff and artificially depressed `GOOGLE_WN3` baseline weights by `+0.00308` LogScore.
  3. Hand-rolling ad-hoc `scratch/*.py` evaluators that read raw `p0_ngr_records_cache_v1.json` without `_apply_v16_surgical_s3b_and_full_day_guard`, `query_long_short_det_as_of`, `apply_s3b_overlap_deduct`, and causal `< target_day` `compute_causal_bcal_asof`.

## 2. Four Non-Negotiable Layer-1 `P0` Admission Gates
1. **Strict Rolling-60d Causality (`max_fit_end_minus_eval_day == -1`) & Poison-Future Canary (`0.0` Drift)**:
   - Every evaluation day `d` must fit `theta`, `aux` (`bias`, `station_bias`, `station_mae`, `ls_over`), `station_sd_mult`, `copula_calibrator`, and `analog_ledger` strictly on `[d - 60d, d - 1d]` with `eod_utc <= decision_at_utc`.
   - `run_poison_future_canary_check` (`+50°C` fake truth & forecast injected on `day >= T`) MUST pass with `max_prob_diff == 0.0` (`<= 1e-14`).
2. **Layer-Decoupled Proper Scoring Rules (`AGENTS.md` 四层解耦消融原则)**:
   - Evaluate strictly on causal `LogScore` (primary), `CRPS`, `PIT` uniformity (`ECE` / `max_bin_dev`), and heavy-disaster station `RMSE`. Never select `P0` candidates by downstream L2 PnL; run a unidirectional cross-layer check only after `P0` passes all Layer-1 gates.
3. **`G2-Cluster` Five-Terrain-Cluster Veto Gate**:
   - Disclose `C1_COAST`, `C2_BASIN`, `C3_HIGHLAND`, `C4_HIGHLAT`, `C5_DRYLINE_MONSOON`; any cluster with OOS `ΔLogScore > +0.0010` triggers an automatic veto.
4. **Flat Hyperparameter Plateau & Day-Level Bootstrap**:
   - Verify flat/monotonic neighborhood stability and day-level Bootstrap 95% CI across dev (`Pre-Dec`), pure blind OOS, and newly closed forward days.

## 3. Mandatory Pre-Flight & Report Fingerprint Header
- Before reporting any `P0` ablation, run:
  ```bash
  /Users/xiong/weather_hot/.venv/bin/python -m pytest -q tests/test_p0_anti_leakage_and_l2_oos_locks.py
  /Users/xiong/weather_hot/.venv/bin/python scripts/replay_p0_strict_oos.py --canary-only
  ```
- Include the machine-verified `fingerprint` block (`git_head_sha`, `rolling_window_days=60`, `max_fit_end_minus_eval_day=-1`, `poison_future_canary.verdict=PASS`, `v17_variant`) at the top of every `P0` report.
