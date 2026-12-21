# TradeCursor — Project Rules & Architecture Invariants

TradeCursor is a native Windows AI trading terminal (Cursor + TradingView ergonomics) for the Russian equity market (MOEX) and T-Investments (T-Bank).

## Tech Stack (Locked)
- **Desktop shell:** Tauri v2 (Rust in `desktop/src-tauri/`) + Vite / React / TypeScript strict / Tailwind CSS / `lightweight-charts` in `desktop/src/`.
- **Backend service:** FastAPI on Python 3.12 managed by `uv` (`backend/`), strict `Decimal` for all monetary math, PyTorch (CPU-first diagnostic loop), DuckDB + Parquet (market candles), SQLite via SQLAlchemy 2.0 (operational/paper state).
- **Secrets:** Windows Credential Manager / DPAPI via `keyring` (`in-memory` backend strictly for automated tests).
- **Hardware budget (target laptop):** AMD Ryzen 7 8845H (8C/16T), ~32 GB DDR5 (27.8 GB visible to Windows, ~4 GB reserved by Radeon 780M iGPU). No CUDA / discrete GPU. **Single active LLM slot** policy for the future `Model Hub` (`llama-server` / Vulkan or CPU GGUF) and CPU-only PyTorch diagnostics so ML never competes with LLM memory.

## Architectural Invariants
1. **Strict module boundary:**
   - `desktop/` renders state, sends user commands, captures UI context. **Zero financial math in JS/TS** (only locale formatting: `null → —`, `0` stays `0`, `tabular-nums`, Russian comma decimal separator).
   - `backend/src/` layers:
     - `core/` — settings, logging with secret redaction, hardware telemetry, DPAPI vault (`keyring`), session auth.
     - `domain/` — pure `Decimal` models, calculations, P&L, fees, lot math, orderbook stats.
     - `db/` — SQLite (SQLAlchemy 2.0) and DuckDB + Parquet market candle store.
     - `market_data/` — MOEX ISS client, seed scripts, live quote polling/fan-out.
     - `brokers/` — unified `BrokerAdapter` protocol, `PaperBrokerAdapter`, `TInvestAdapter`.
     - `bots/` — causal `on_bar` strategies, pure `Decimal` Triple-Barrier evaluator, Walk-Forward search with embargo, `BotRunnerService` & Drift Guard.
     - `ml/` — CPU-first PyTorch diagnostic placeholder/scaffold (never competes with LLM slot).
     - `services/` — application orchestration (market hub, WebSocket broadcaster, risk/kill-switch).
     - `api/` — FastAPI routers, auth middleware, WebSocket `/ws/market`.
2. **Desktop security:**
   - T-Investments API tokens are **never** written to `.env`, JSON, SQLite, logs, or git. Only Windows Credential Manager / DPAPI (`keyring`), always redacted in logs/errors/responses.
   - When Tauri spawns FastAPI, it injects a random one-time `X-Session-Token` via environment variable (`TRADECURSOR_SESSION_TOKEN`). FastAPI enforces it on `/api/v1/*` (header `X-Session-Token`) and `/ws/*` (query param `token` or header). When unset in local dev mode, requests are allowed from loopback only with a clear warning in logs.
   - Hard broker mode isolation: `paper` (default sandbox, 1 000 000 RUB virtual cash) | `tinvest_sandbox` | `tinvest_readonly` | `tinvest_live` (gated by `TRADECURSOR_ALLOW_LIVE_TRADING=true`, explicit `confirm_phrase="LIVE"`, and passing `ReconciliationService` check). In `tinvest_readonly`, any order placement/modification/cancellation raises `ReadOnlyBrokerError` inside the adapter before any HTTP call.
   - Stop-order venue transparency: conditional stops explicitly carry `execution_venue` (`"BROKER_SERVER"` via T-Invest `StopOrdersService` vs `"LOCAL_TERMINAL"`). `Kill Switch` and `POST /api/v1/orders/cancel-all` must cancel all three classes: active limit orders, broker server-side stop orders, and local `ACTIVE`/`DRAFT` conditional orders.
   - Automatic broker reconciliation: `ReconciliationService` compares local orders, server stops, and positions against broker reality on startup, mode switch, recovery from `broker_degraded`, and manual request (`POST /api/v1/broker/reconcile`), classifying `ORPHAN_BROKER_ORDER` / `MISSING_LOCAL_ORDER` / `POSITION_DRIFT` and syncing safely **without ever re-submitting orders**.
3. **Git hygiene:**
   - Atomic local commits using `<scope>: <imperative>` in English.
   - **Never** `git push`.
   - Never commit secrets, `.env`, SQLite DBs, Parquet dumps, screenshots, `node_modules`, `.venv`, or `target/`.
4. **Strict `Decimal` financial math (backend-only):**
   - All prices, quantities, lot sizing (`ROUND_FLOOR`), P&L, commissions, slippage, drawdowns, quantiles, and strategy indicators are computed exclusively in Python `Decimal` on the backend.
   - Floats and booleans are rejected by strict validators (`parse_strict_decimal`) and serialized as plain decimal strings; `desktop/` performs zero financial arithmetic.
5. **`AI-to-Money` wall & bot promotion safety:**
   - Automatic promotion or execution in `LIVE` is strictly forbidden. In `tinvest_live`, `BotRunnerService` cannot run `PAPER` bots (auto-demoted to `SHADOW` on entry to `tinvest_live` and hard-blocked in `run_live_cycle`), and `OrderDiffService.approve_diff` rejects non-human sources (`bot_*`, `ai_*`, `copilot*`, `plugin*`, `auto_*`) with `RiskAuditEvent(event_type="ai_to_money_blocked")`. Bot modes are bounded to `STOPPED | SHADOW | PAPER | PAUSED | FROZEN | KILLED`.
   - Promotion/adoption is allowed **only** into `SHADOW` (manual operator switch to `PAPER`) when the global `Kill Switch` is OFF (fail-closed check), the bot is not `KILLED`, and the candidate is neither `COST_DOMINATED` nor failing active filters.
   - Drift & Cost Guard automatically switches active `SHADOW`/`PAPER` bots to `PAUSED` or `FROZEN` on daily stop-limit, consecutive loss streak, rolling expectancy drop, or `Max DD` breach.
6. **Anti-overfitting, honest accounting & candidate ranking:**
   - Strategy search must run rolling `Walk-Forward (train -> embargo -> test)` with an embargo gap between IS and OOS; promotion verdicts depend on OOS performance only and must never be weakened for cosmetic results.
   - Exact accounting identities: `Gross P&L` (pre-commission, pre-slippage), `Fees`, `Slippage`, `Net P&L = Gross - Fees - Slippage` anchored to realised equity delta (`final_equity == initial + net`), and `fees_to_gross_pct = total_costs / |gross| * 100`.
   - `COST_DOMINATED` triggers whenever `trades_count > 0` and (`gross_pnl_rub <= 0` or `fees_to_gross_pct > 80%`) and unconditionally blocks promotion.
   - `Max DD` (`max_dd_pct` / `max_dd_rub`) is measured as true peak-to-trough drawdown over the single mark-to-market equity curve.
   - `2×` cost stress test (`fees × 2`, `slippage × 2`, positive funding/borrow debit `× 2`; positive carry credit is **never** doubled).
   - **Directional funding model:** Perpetual futures support explicit `long_funding_bps_per_day` and `short_funding_bps_per_day` (`> 0` cost paid, `< 0` carry received) with backward-compatible fallback to `overnight_funding_bps_per_day`. The conservative FORTS `asymmetric` preset charges `LONG` `5.0 bps/day` and gives `SHORT` `0.0 bps/day`.
   - **Shared-equity portfolio replay & correlation safety:** Portfolio evaluation runs synchronized chronological replay over a single shared equity account enforcing `max_concurrent_positions`, `max_portfolio_risk_pct`, and cash/initial-margin caps (`rejected_portfolio_heat` tracked explicitly). Promotion requires **both** `daily_t_stat` (over the unified MTM equity curve, immune to duplicating correlated tickers) and `trade_t_stat` alongside `avg_pairwise_corr` and `concurrent_overlap_pct` diagnostics.
   - **Statistical OOS guards (pure `Decimal`):** `OUTLIER_DEPENDENT` (`net > 0` while `net_ex_top1 <= 0`), `FOLD_UNSTABLE` (profit concentrated in 1 fold or `< 50%` active folds positive), `STAT_INSIGNIFICANT` (`oos_t_stat` / `daily_t_stat` / multiple-testing deflated `t-stat` across `n_trials`), `LOW_OOS_SAMPLE` (`< 25` OOS trades capped at `CANDIDATE_WATCH`), and `ISOLATED_PEAK` (`< 50%` 1-step grid neighbors profitable) unconditionally block `PROMOTED_SHADOW`.
   - **Candidate ranking rule:** Live OOS samples (`oos_trades > 0`) always rank above zero-trade candidates (`oos_trades == 0`). Zero-trade candidates remain visible with `filter_reasons` and `SignalFunnel` diagnostics, but must never displace active candidates in top rankings.
7. **Zero look-ahead bias & conservative execution model:**
   - All `BarContext` indicators and strategy signals at bar `i` must satisfy strict **prefix-invariance** (`bars[:i+1]` produces identical `BarContext[i]` and `Signal` as `bars[:N]`); signals emit on bar close and never fill earlier than the next bar open.
   - `TQBR` equities default to `long_only` (`short_allowed=False`); explicit equity shorts (`allow_short=True`) accrue daily `short_borrow_bps_per_day`.
   - Conservative limit fills: a limit order fills only when price crosses strictly through the limit by at least 1 `price_step`, never on bare touch (`low <= limit` / `high >= limit`).
   - Honest overnight gaps: when `allow_overnight` is enabled and an opening gap breaches a stop, execution fills at `bar.open` plus adverse slippage (not at the stop level). Same-bar `SL` vs `TP` conflicts resolve conservatively in favour of `SL`.
8. **Deterministic tests:**
   - Tests covering MOEX trading sessions, `RiskEngine`, and `OrderDiffService` must never depend on wall-clock system time. Always inject a fixed `now_utc` / `clock` for `MAIN` session checks and test evening/thin/weekend/closed `WARN` paths explicitly with fixed timestamps.
9. **Bar Replay isolation & zero look-ahead (Stage 15A):**
   - `BarReplayService` runs every session on an ephemeral in-memory `PaperBrokerAdapter` (`StaticPool`, `seed_starter_positions=False`) with isolated virtual SL/TP orders — zero writes to production `PaperTrade`, `OrderDiffRecord`, or `DAILY_LOSS_LIMIT`.
   - `virtual_now_utc` (current bar timestamp) is always passed into `RiskEngine` and order evaluation (`FORTS_CLEARING_WINDOW`, `THIN_SESSION_MARKET`, `>= 1 price_step` limit fills, gap-through SL at `bar.open`, SL wins same-bar conflicts).
   - Responses strictly expose `bars[:cursor_idx + 1]` and causal `RegimeId` computed from that prefix only; future bars never reach the client. Session finish returns exact `Decimal` Post-Trade analytics via `domain/post_trade.py`.
10. **Process-sandboxed plugins & `ExtensionDataContext v1` (Stage 15A):**
    - User Python plugins execute inside a warm spawned child process (`multiprocessing.get_context("spawn")`, JSON-only pipe IPC, zero `pickle` of complex/DB objects) instead of `ThreadPoolExecutor`.
    - Exceeding `timeout_sec` triggers hard `terminate()` / `kill()`, records `PLUGIN_TIMEOUT_KILLED` (and `RiskAuditEvent` when `session_factory` is bound), and cleanly respawns a fresh worker on the next run; `shutdown()` runs on FastAPI `lifespan` exit and `system_shutdown`.
    - Plugins receive read-only versioned `ExtensionDataContext` (`schema_version="1.0"`) with string `Decimal`s (quote, candles, microstructure `spread_bps`/`cvd_rub`/`imbalance`, regime, portfolio, news shocks) and can only propose `DRAFT` `OrderDiff`s via `source="plugin:<id>"` behind the `AI-to-Money` wall.
11. **Purged Walk-Forward ML Meta-Labeling & `float -> Decimal` boundary (Stage 15B):**
    - All `meta_labeling.py` features are strictly prefix-invariant; scalers and models (`l2_logistic` via pure `numpy`/`scipy` L-BFGS-B and optional `shallow_catboost` with `allow_writing_files=False`) are fit **exclusively inside each `train` fold** on Triple-Barrier events with `exit_ts <= embargo_cutoff_ts` (purging overlapping events).
    - Every `float64` model output is immediately quantized to `Decimal("0.0001")` via `quantize_proba_to_decimal` before entering `evaluator.py`. A/B diagnostics compare ML vs baseline on identical folds and report honest `delta_daily_t_stat` and `ml_improved_oos`.
    - Per-instrument asymmetric FORTS funding (`per_instrument_asymmetric`) floors short carry credits at `0.00 bps/day` and never weakens any existing statistical or cost gate.
12. **5-Layer Modular Bot Engine, Causal MTF & Partial-Close Accounting (Stage 17A):**
    - `project_htf_context` (`bots/layers.py`) projects strictly the **last completely closed** higher-timeframe bar (`D1` date `< LTF MSK date`, intraday `htf_ts + duration <= ltf_ts`) onto every lower-timeframe `BarContext` with zero look-ahead (`prefix-invariance`).
    - `CrossSectionalAllocator` ranks simultaneous signals deterministically by `(-signal_score, ticker)` and enforces `max_cluster_risk_pct` across explicit `InstrumentSpec.risk_cluster` buckets (`FX_RUB`, `RU_INDEX`, `RU_EQUITY`, `METALS`, `CRYPTO`, `US_TECH`).
    - Partial exits (`PARTIAL_TP`) split `entry_comm`, `entry_slip_cost`, `funding_debit_rub`, `funding_credit_rub`, and `risk_rub` proportionally and keep the **exact remainder** on the open position so `final_equity == initial + net` holds to the kopeck.
    - Verified `SPBDMFUT` neo-asset specs carry USD-quoted / RUB-settled `step_price` (`0.8317` per `0.01` tick → `point_value=83.17`), `intraday_commission_bps=0.00`, and `force_eod_flat=True` (`23:40 MSK`). Intraday neo-asset preset defaults strictly to `SHADOW` when OOS ablation is `COST_DOMINATED`.
13. **Liquid Bonds Accounting, Safe Stop Replacement & Portfolio Vol-Targeting (Stage 17B):**
    - Bonds quoted in `%` of par (`is_bond=True`, `quote_is_percent_of_par=True`, `face_value=1000`) convert quote moves to RUB via `unit_multiplier = lot_size * (face_value / 100)` (`10 ₽` per `1%` for OFZ-PD), accrue honest daily positive coupon carry (`daily_coupon_rub = face_value * (annual_coupon_pct / 100) / 365 * days * qty`) into `funding_credit_rub` preserving `final_equity == initial + net`, and enforce strict `long_only` on `TQOB`. Money-market funds (`LQDT`, `TMON`) carry `annual_coupon_pct = 0` because their price series already embeds accrued yield.
    - Live `BROKER_SERVER` stop replacement (`_replace_server_stop_safely` in `bots/runner.py`) **always places the new stop FIRST**, confirms success, and **only then cancels the old stop**, persisting the updated `broker_stop_order_id` so a position is never left unprotected. `boot reconciliation` runs on `BotRunnerService.start()` without ever re-submitting orders.
    - Live `1R` lot sizing uses the shared pure-`Decimal` `compute_one_r_lots` helper (`ROUND_FLOOR` + `InstrumentSpec.unit_multiplier`), eliminating any sizing drift between `evaluator.py` and `runner.py`/`app.py`.
    - `PortfolioVolTargeter` (`bots/portfolio_vol.py`) scales daily portfolio P&L strictly causally from trailing returns `[:t]`, layers `Cash-Overlay` (`80%` free equity in `LQDT`/`TMON`, `20%` buffer for GO), and reports exact `CAGR`, `Calmar`, `Sharpe`, `daily_t`, and excess return over the CBR key rate (`14.0%`).
14. **Multi-Engine Orthogonality, Live Vol-Targeting & Pairs Accounting (Stage 17C):**
    - Four causal orthogonal strategy engines registered alongside the core 15 (`19` total): `tqbr_ibs_mean_reversion`, `tqbr_cross_sectional_momentum` (+ `LQDT` parking), `forts_carry_trend` (asymmetric funding-aware thresholds & stagnation), and `pairs_zscore_reversion` (`ln(P_A) - beta_t * ln(P_B)` in pure `Decimal`, `long_short` FORTS FX and `long_only_switch` TQBR common/pref). Every engine and indicator (`ema150`, `ema200`, `rsi2`, `ibs`, `high_10`, `mom_60_skip5`, rolling OLS `beta_t`/`z_t`) satisfies strict `prefix-invariance` and exact `final_equity == initial + net`.
    - TQBR sector `risk_cluster` buckets (`RU_BANKS`, `RU_OIL`, `RU_METALS`, `RU_TECH`, `RU_TELECOM`, `RU_FERT`) cover all 21 liquid blue-chips + prefs (`SBERP`, `TATNP`, `SNGSP`) with zero daily funding (`0 bps`). `TQBR_ACTIVE_COMMISSION_PCT = Decimal("0.04")` models realistic active equity commissions while preserving the default `0.05%` broker tariff contract.
    - Live `PortfolioVolTargeter` settings persist in `autopilot_risk_config` (`target_annual_vol_pct` in `{0, 10, 12, 15}`, `max_vol_scale=2.50`, `max_portfolio_heat_pct=8.00`, `cash_overlay_target_pct <= 80%` keeping `>= 20%` GO buffer). `compute_one_r_lots` applies `vol_scale` clamped by `max_vol_scale`, and `rebalance_sandbox_cash_overlay` is hard-blocked in `tinvest_live` / `tinvest_readonly`.
    - Stage 17C honest benchmark rule: only `PROMOTED_SHADOW` strategies (`forts_carry_trend`, `pairs_sber_sberp`) default to `PAPER` in sandbox presets; `tqbr_cross_sectional_momentum`, `tqbr_ibs_mean_reversion` (`COST_DOMINATED`), `pairs_sngs_sngsp`, and `pairs_fx_usdrubf_cnyrubf` (`COST_DOMINATED`) stay strictly in `SHADOW`.
15. **Stage 17D Quant Audit, CapitalBudget, Continuous TSMOM & Basis Radar:**
    - `CapitalBudget` in `PortfolioVolTargeter.combine(...)` explicitly tags every strategy leg as `"margin_futures"` (FORTS perpetuals, earning `cash_overlay_share` = `80%` `LQDT` on free margin) or `"spot_cash"` (TQBR equities, TQOB bonds, spot pairs, earning **`0.00`** extra `LQDT` overlay — zero double-counting of capital). Hybrid `70% FORTS / 30% Spot` therefore receives strictly `56%` effective `LQDT` overlay (`0.70 × 0.80`).
    - `pairs_sber_sberp` (`long_only_switch`) honest audit (`benchmark_stage17d.py`): `91.5%` of gross price P&L (`+411 961 ₽` of `+450 340 ₽`) originated from accidental long `SBER` market beta on rebound days (`InMkt=21.8%`), while pure spread alpha (`+38 379 ₽`) was smaller than round-trip costs (`44 500 ₽`). Equity `long_short` with `16%/yr` borrow is deeply negative (`−105 795 ₽`, `daily_t = −2.94`). Therefore `deploy_sandbox_pairs_preset()` keeps **all** pairs strictly in `SHADOW`.
    - `forts_tsmom_continuous` (`bots/tsmom.py`, `20` strategies total) combines causal `20d/60d/120d` vol-normalized signals, EWMA inverse-volatility sizing with cluster cap (`0.35`), asymmetric carry tilt, and a rebalance buffer deadband (`rebalance_buffer_pct`, cutting turnover by `22–29%`). Under `benchmark_stage17d.py` asymmetric funding (`22–26k ₽`), `Stress 2× < 0` and `daily_t = 0.61..1.14 < 1.65`, so it stays strictly in `SHADOW` (never added to `PAPER` in `Флот FORTS 1D`).
    - `BasisCarryCollector` (`bots/basis_collector.py`, SQLite table `perpetual_basis_snapshots`, `GET /api/v1/autopilot/basis-radar`) logs live perpetual-vs-spot basis snapshots (`SBERF/SBER`, `GAZPF/GAZP`, `IMOEXF/IMOEX`) every 15m without crashing on missing quotes or fabricating funding estimates.
16. **Stage 17E Continuous Dated Commodity Futures, Short-Carry & Pure-Margin Portable Alpha:**
    - `market_data/continuous_futures.py` stitches dated FORTS commodity futures (`BR_CONT` / `NG_CONT` monthly, `SV_CONT` / `GD_CONT` quarterly; `21` strategies total with `forts_parabolic_short_carry`) using a strictly causal roll rule (`T-3` or `2` closed bars of higher next-contract volume) and causal forward-ratio adjusted prices (`adj = raw * cum_ratio`, positive even under steep NG contango, strict `prefix-invariance`).
    - Evaluators (`evaluator.py` `run_portfolio_replay` and `tsmom.py` `run_forts_tsmom_replay`) accept `continuous_bundles` and execute P&L, SL/TP, and lot sizing strictly on **real unadjusted contract prices** (converting `ATR` from adjusted space back via `/ cum_ratio`), closing the expiring contract at `exit_old_open`, opening the next contract at `entry_new_open`, and charging honest round-trip `roll_costs_rub` with **zero fake roll profit/loss** and `0.00 bps/day` perpetual funding (`final_equity == initial + net` to the kopeck).
    - Verified live T-Invest sandbox specs (`2026-12-21`, `USD/RUB ~83.4458`): `BR_CONT` (`BRF7`, `pv=834.458`, `GO=15 876.83 ₽`), `NG_CONT` (`NGF7`, `pv=8344.58`, `GO=7 249.98 ₽`), `SV_CONT` (`SVH7`, `pv=834.458`, `GO=6 226.18 ₽`), `GD_CONT` (`GDH7`, `pv=83.4458`, `GO=23 492.57 ₽`). `select_front_month_contract` strictly matches 4-char `<PREFIX><MONTH><DIGIT>` codes (ignoring mini-contracts like `BMF7`) and rolls at `< 5` days to expiry.
    - Honest Stage 17E benchmark (`benchmark_stage17e.py`): commodities show near-zero correlation (`r = +0.04..+0.07`) to `FORTS Core7 Trio`; `comm_donchian+ClusterCap` (`Stress 2× = +41 704 ₽`, `dt = 1.15`, `tt = 1.35`, `CANDIDATE_WATCH`) and `comm_tsmom_cont (buf=35%)` (`Stress 2× = +22 136 ₽`, `DD = 1.47%`, `dt = 0.99`, confirming TSMOM recovers without perpetual funding) push the pure-margin portfolio (`100% margin_futures -> 80% LQDT`) to **`daily_t = 1.66..1.70`**, **`Calmar = 4.47..4.61`**, and **`Max DD = 8.84..10.67%`**, while `forts_parabolic_short_carry` is honestly falsified (`REJECT`, `Net = −403 967 ₽`, `dt = −3.36`). Because no commodity engine cleared both `dt >= 1.65` and `tt >= 1.65`, `POST /api/v1/bots/presets/sandbox-commodities` deploys **all** commodity bots strictly in `SHADOW` (hard-blocked in `tinvest_live`).
17. **Stage 17F Causal Strategy Risk Parity, Edge-to-Cost Filter & Expanded Commodities:**
    - `StrategyRiskParityAllocator` (`bots/portfolio_vol.py`) computes strictly lag-1 (`returns[:t]`, `vol_lookback=60`, `min_weight=0.05`, `max_weight=0.45`, `vol_floor=0.0012`) bounded inverse-volatility weights across strategies summing to exact `1.0000` (water-filling projection + `prefix-invariance`). Persisted in `autopilot_risk_config.allocation_mode` (`"equal" | "risk_parity"`) and wired into `BotRunnerService`, `AutopilotView` (`Аллокация: Равные / Risk Parity` + `Weight %`), and live `compute_one_r_lots` sizing (`risk_parity_multiplier`, `tinvest_live` remains hard-blocked).
    - `compute_edge_to_cost_ratio` (`bots/layers.py`) and optional `min_atr_to_cost_ratio` (`evaluator.py`) gate entries strictly causally when `ATR_bps / (round_trip_comm_bps + round_trip_slip_bps + positive_expected_funding_bps)` falls below threshold (carry credits never reduce friction).
    - Expanded FORTS commodity basket (`8` verified continuous series, `0 bps` daily funding + honest roll costs, strict TLS MOEX ISS & `tinvest_sandbox`): `PT_CONT` (`PTH7`, `1261` bars), `PD_CONT` (`PDH7`, `1261` bars), `CE_CONT` (`CEH7`, `560` bars, MOEX code `CE`), and `CC_CONT` (`CCG7`, `570` bars, `COMMODITIES_AGRI`). `KC` (`405` bars), `OJ` (`390` bars), and `SUGR` (`0` bars) were rejected.
    - `_close_position` in `evaluator.py` reuses the exact kopeck-rounded `final_leg_pnl` for `price_pnl` so `final_equity_rub == initial + net` holds to `0.00 ₽` even across partial TPs and rolled non-integer `unit_multiplier` contracts.
    - `17D vs 17E` audit root cause: no bug in `evaluator.py`; `benchmark_stage17e.py` changed `core_cfg` (`risk 0.75%→1.00%`, `tp 3.0→5.0`, `time 20→25`, `max_cluster 1.25%→2.50%`, `smart_exit` applied to all 3 legs), collapsing `donchian` (`S2x −17.4k→−167.6k`), while `Carry=0` in `forts_parabolic_short_carry` is intentional under `asymmetric_funding_bps()` credit flooring. `benchmark_stage17f.py` `Stress-Hardened Equal` achieves **`+19.14%` Base / `+14.13%` Stress 2×** (`Raw S2x +3.42%`, `dt=2.60`, `VT 10%`), while `Risk Parity` cuts `DD` nearly in half (`5.81%` Base / `11.07%` S2x, `Calmar 7.55 / 4.23`). All 8-commodity bots remain strictly `SHADOW` (`comm_vol_squeeze_1d [8B]` `dt=1.64 < 1.65`).
18. **Stage 17G Anti-Overfitting Validation (`DSR` / `Block-Bootstrap` / `Plateau`), Live `E2C_FILTERED` & Portable Alpha Preset:**
    - `bots/robustness.py` implements pure, deterministic statistical validation: `compute_yearly_breakdown` (calendar-year compounding, `Stress 2×`, `Max DD`, `Sharpe`, profit concentration risk at `> 60%`), `compute_deflated_sharpe_ratio` (Bailey & Lopez de Prado 2014 using skewness, Pearson kurtosis, sample length `T`, and `n_trials`; raising `n_trials` strictly lowers `dsr_prob`), `run_block_bootstrap` (`1 000` circular block-`10d` sims, `seed=42`, co-sampling raw/overlay/`Stress 2×`), and `evaluate_parameter_plateau` (`±20%` neighborhood stability).
    - `BotConfigRecord.min_atr_to_cost_ratio` (SQLite migration) gives `BotRunnerService.run_live_cycle` exact parity with `evaluator.py` via `compute_edge_to_cost_ratio`: signals with narrow ATR relative to round-trip costs + positive daily funding are logged as `E2C_FILTERED` without submitting an order and exposed in `AutopilotView` (`E2C ≥ X` layer badge, amber `E2C_FILTERED` event status, and `forward_test` readiness badge).
    - `POST /api/v1/bots/presets/sandbox-portable-alpha` is idempotent (preserves open positions and server stops), hard-blocked in `tinvest_live` (`AI-to-Money` wall), configures `allocation_mode="risk_parity"`, `VT=12%`, `max_vol_scale=3.00`, `LQDT 80%`, deploys `PROMOTED_SHADOW` core legs (`pa_core_vol_squeeze_1d` with `E2C ≥ 4.0`, `pa_core_carry_trend_1d` with `E2C=OFF`) to `PAPER` in sandbox, and keeps `CANDIDATE_WATCH` commodity legs (`pa_comm_vol_squeeze_1d` `dt=1.64`, `pa_comm_donchian_1d` `dt=1.16`) strictly in `SHADOW`.
    - Honest Stage 17G audit (`benchmark_stage17g.py`, `4L E2C=4.0 RP VT12% L3.0`): `4/5` positive years (max share `50.10% < 60%`), Monte Carlo `P(Raw>0)=99.40%`, `P(+80% LQDT>14%)=89.90%`, `P(S2x Raw>0)=91.30%`, `p95 Max DD=13.92%`, plateau `9/9` `S2x>0` (`ROBUST_PLATEAU`), while `DSR (n_trials=60) = 56.28%` (`OVERFIT_RISK` — `SR_ann=1.07` vs `SR*_ann=1.01`, confirming the mandatory 2–4 week live `tinvest_sandbox` forward-test before trusting backtest Sharpe).


## UI & Design System Invariants (Obsidian IDE)
1. **Palette & surfaces:** Use only the neutral obsidian tokens defined in `desktop/src/styles/tokens.css` (`--bg-canvas: #09090B`, `--bg-surface: #111113`, `--bg-elevated: #18181B`, `--bg-hover: #222226`, `--border-subtle: rgba(255, 255, 255, 0.07)`, `--border-strong: rgba(255, 255, 255, 0.14)`). Teal/cyan/blue background tinting and arbitrary hardcoded hex colors outside `tokens.css` are forbidden.
2. **Color budget & ban on Border Noise:** Reserve color strictly for market direction (`#22C55E` / `#EF4444` with muted `0.12` alpha tints), warnings (`#F59E0B`), real emergencies (`Kill Switch` / `BLOCK`), and a single restrained accent (`#3B82F6`). Multicolored borders on routine toolbar/action buttons and stacks of individually bordered colored boxes for check lists are forbidden.
3. **Flat IDE layout:** Primary panes (`LeftSidebar`, center `CandleChart`/`MultiChartView`, `BottomPanel`, `CopilotPanel`) dock flush along `1px` `--border-subtle` dividers without outer `gap` or nested floating rounded cards ("box-in-box"). Horizontal window overflow (`scrollWidth > clientWidth`) is strictly forbidden at viewport widths `>= 1280px`.
4. **Placement discipline (`TopBar` vs `StatusBar`):** `TopBar` (`h-10` / `<= 40px`, frameless Tauri window with `decorations: false` and `data-tauri-drag-region`) holds only brand/workspace tabs, `Ctrl+P` search, account equity & daily P&L, preset switcher (`Чистый / AI / Алго`), ghost tear-off controls, `Kill Switch`, and native window buttons (`— □ ✕`). All telemetry, broker status, feed/session state, reconciliation, pings/clock drift, module counters, hotkeys, and local LLM/RAM indicators must live in the bottom `StatusBar` (`h-6` / `24px`), never crowding `TopBar`.
5. **Typography & iconography:** Render all UI text and numeric trading values (prices, lots, P&L, percentages, balances) in `Inter` with `font-variant-numeric: tabular-nums`; reserve `monospace` (`JetBrains Mono`) strictly for logs, code/JSON, keyboard shortcuts (`Ctrl+K`, `Ctrl+P`), and technical telemetry. Use uniform `Lucide` icons (`14–15px`, `strokeWidth={1.5}`) inside borderless ghost buttons (`border-transparent hover:bg-white/[0.06] rounded-md`).

## Standard Commands
### Backend (`cd backend`)
- Sync env: `uv sync`
- Seed MOEX market data (3y `1d` + 60d `1h`, top-20 + `IMOEX`): `uv run python -m scripts.seed_moex`
- Run dev server: `uv run uvicorn src.api.app:app --host 127.0.0.1 --port 8765 --reload`
- Quality gates:
  - `uv run ruff check .`
  - `uv run ruff format --check .`
  - `uv run mypy src tests`
  - `uv run pytest -q --tb=short`

### Desktop (`cd desktop`)
- Install deps: `npm install`
- Run Vite UI only: `npm run dev`
- Run native Tauri window: `npm run tauri dev`
- Quality gates:
  - `npm run typecheck`
  - `npm run lint`
  - `npm test`
  - `npm run build`
  - `cargo check --manifest-path src-tauri/Cargo.toml`
  - `cargo test --manifest-path src-tauri/Cargo.toml`
- Visual QA (with backend + Vite running): `node scripts/ui-check.mjs`

## Definition of Done for Stage 1
- All backend and desktop gates pass with zero errors.
- Real MOEX candles seeded in `data/market/` and rendered in `lightweight-charts` (`1D` / `1H`, volumes, EMA 20/50, crosshair OHLCV).
- Live WebSocket `/ws/market` updates quotes and orderbook bid/ask levels.
- `Kill Switch`, broker mode switcher, and T-Invest connection modal work end-to-end.
- Zero console/network errors and `docOverflow = 0` at `1440×900` and `1280×800`.
