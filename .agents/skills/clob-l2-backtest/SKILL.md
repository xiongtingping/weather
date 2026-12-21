---
name: clob-l2-backtest
description: >-
  Mandatory anti-fake-backtest protocol and live-regime multi-point L2 CLOB replay workflow
  for Polymarket weather trading lanes (obs_vs_fc_shift, seb_edge_stop, and joint portfolio).
  MUST activate whenever the user asks to backtest, replay, ablate, optimize, audit, or
  compare execution/trading strategies or verify backtest reliability against live trading.
---

# Live-Regime Multi-Point L2 CLOB Backtest & Anti-Fake-Backtest Skill

Before running, writing, or reporting ANY trading/execution backtest or ablation in this repository, read the full canonical specification in [docs/LIVE_REGIME_L2_BACKTEST_PROTOCOL.md](../../../docs/LIVE_REGIME_L2_BACKTEST_PROTOCOL.md) and enforce every step below.

## 1. Mandatory Judge Scripts & Read-Only Execution
- Always build upon the permanent read-only multi-point real-L2 judges:
  - Single-lane & regime parity judge: [scripts/replay_live_regime_clob.py](../../../scripts/replay_live_regime_clob.py)
  - Four-sub-lane (`OBS_A` + `OBS_B` + `SEB_1B` + `SEB_2B`) joint portfolio optimizer: [scripts/optimize_joint_portfolio_l2.py](../../../scripts/optimize_joint_portfolio_l2.py)
  - Active-version SHA256 panel syncer (rebuilds `live_regime_l2_clob_60d_current.pkl` on `100% zero_leakage_panel_v2` automatically whenever `mos_bayes_production_v1.json` advances, failing closed on unsupported future `feature_profile`): [scripts/build_live_regime_l2_v29_panel.py](../../../scripts/build_live_regime_l2_v29_panel.py)
- Never edit live strategy code or `config/trading/strategy_lanes_v1.json` before presenting the backtest report and receiving explicit user approval (`AGENTS.md` 最高禁令).

## 2. Five Non-Negotiable Anti-Fake-Backtest Gates
1. **100% Real Multi-Level L2 WS Books + Multi-Point Intra-Hour Sampling (`:03 / :25 / :45`)**:
   - **BANNED**: Synthetic fixed-depth L1 books (e.g., fake 100-share depth) and single end-of-hour snapshots (`LEGACY_EOH`).
   - Every local hour must replay at least 3 real official CLOB WS L2 checkpoints (`sub=0` `:03` window `[:00..:10]`, `sub=1` `:25` window `[:11..:35]`, `sub=2` `:45` window `[:36..:58]`) with real multi-level `ask_levels`, `bid_levels`, and `price_tick_size`.
2. **Strict-as-of Dual-Clock Causality (Zero Future Leakage & Exact `match_hours` Slot Alignment)**:
   - Recompute `rmax_asof` and `causal_ex_idx` strictly from observations with `valid_utc <= obs_ts - 60s`.
   - Use `replay_live_regime_clob.resolve_checkpoint_evidence_hour` (`matched_metar_h` via production `mos_prefix_acceptance.match_hours`: `[axis[H]-1500s, min(obs_ts-60s, axis[H]+1800s)]`) — **NEVER truncate routine `:40–:56` ASOS/`MMMX`/EU METARs with `int(loc.hour)`**, and enforce `max_evidence_lag_hours` strictly across ALL `sub in (0, 1, 2)` (NO hardcoded `sub==0` `H-1` bypass).
   - Reconstruct `hours_to_peak` and `peak_regime` strictly from pre-market forecast diurnal curves (NEVER observed `T_max` time).
   - Compute pre-entry `ask_drop_60m` strictly over `[obs_ts - 4500s, obs_ts - 300s]`.
3. **100% Production Execution Kernel Reuse (Single-Pass, Zero Fork Drift)**:
   - Directly import and invoke production sizing/stop functions (`small_stake_taker_take`, `dual_bucket_equal_payout_take`, `evaluate_stop_loss_mid`, `resolve_kelly_leg_sizing`), pass `ask_drop_60m` via `materialize_book_rows` and `tau/rmax_c/cooling_from_peak_c/p0_mu_c` via `attach_joint_auxiliary_fields`, route ablation overrides inside `cfg` so penalties run natively **once** (preserving `TAKER_1B -> TAKER_2B` fallthrough), deduct shared intra-checkpoint L2 depth (`_consume_book_rows`), enforce real `bid_depth_sh` on `SELL_STOP`, and deduct `0.001 USDC/share` `0.999` recycle friction on winners.
   - For historical live-ledger re-filtering (`DecLive`), always read exact persisted `features_json["req_edge"]` (NEVER approximate with bare regime thresholds).
4. **Live-Pathology Baseline Calibration Gate**:
   - Verify `00_LIVE_HEAD_BASE` first reproduces real live win-rate range, low-price (`<40¢`) fill share, `P_exec` overconfidence gap, and early/falling-knife bleed before trusting any ablation delta.
5. **Cross-Season OOS, Five-Cluster (`C1..C5`), Flat-Plateau & Anti-Starvation Retention Guard**:
   - Use order retention (reference `>=90%`) as an anti-patch-stacking starvation guardrail (NOT a sole hard-veto criterion); evaluate holistically on `PnL`, `ROI`, `Sharpe`, `MaxDD`, and decompose avoided losers, miskilled winners, and newly unlocked winners/losers; verify monotonic/flat parameter plateaus (no isolated spikes), 5 terrain clusters (`C1..C5`), and day-level Bootstrap `P(Δ>0)`.

## 3. Five Residual Biases That MUST Be Disclosed & Discounted in Every Report
Never present literal backtest ROI as guaranteed live ROI. Explicitly disclose and account for:
1. **35s Continuous Polling Adverse Selection**: 3 checkpoints/hr misses transient intra-window maker dumps caught by live `~35s` polling (`~100` scans/hr), making offline replay ~`2%–4% ROI` more optimistic than continuous live scanning (while live 30s `live_ws_ask_ring` detects slightly sharper 60m highs).
2. **Seasonal Weight Imbalance & Date Gaps**: Disclose exact trade share per season (e.g., Autumn vs thinner Winter OOS) and distinguish full L2 panel simulation from historical live-ledger re-filtering (`DecLive`).
3. **Execution Hyperparameter Selection Shrinkage**: Discount literal backtest ROI by **50%–70% (5~7 折)** when stating expected forward live ROI whenever thresholds touched historical evaluation sets.
4. **Hourly Base Frames vs Sub-Hourly Live Stream**: Note differences from live `:30`/late SPECI, ASOS IEM 1m / MADIS 5m soft-exceedance guards, due-METAR transit deferral, daytime satellite-dropout halts, and panel hour bounds (`08..21h` vs outer safety envelope).
5. **FOK Execution & Dual-Leg Slippage Friction**: Note fast-market FOK kills and residual single-leg exposure risk on 2-bucket pairs (`OBS_B` / `SEB_2B`) despite thinner-leg-first ordering.

## 4. Mandatory Pre-Flight Parity Gate & Report Fingerprint Header
- Before ANY backtest/ablation run, execute and require 100% green:
  ```bash
  /Users/xiong/weather_hot/.venv/bin/python -m pytest -q tests/test_l2_replay_judge_parity.py tests/test_clob_replay_disagree_k_parity.py
  ```
- Every reported table MUST include a **reproducibility fingerprint header**: git SHA + dirty status, clock mode (`match_hours` + `max_evidence_lag_hours` + active checkpoint count), panel cache/model version (`zero_leakage_panel_v2` + active `mos_bayes_production_v1.json` version), full active config snapshot (`brake_mode`, `disagree_penalty_k`, `open_peak_edge_floor`, `steady_min_kelly_f`, `falling_knife_low_px_k`, `spread_penalty_k`, `min_entry_tau`, `max_spread`, `dedup_mode`), and exact scope (`SEB_ONLY` vs `JOINT_4LANE`, `Active-45` vs `All-49`, excluded stations).
- When comparing `HEAD` vs uncommitted worktree code, isolate both module code and config dicts explicitly in memory so disk `strategy_lanes_v1.json` never leaks into a fake baseline.
