# TradeCursor — Architecture & ADRs

## 1. High-Level 4-Layer Architecture

```mermaid
flowchart TB
    subgraph L1["Layer 1: Native Desktop Shell (Tauri v2 / Rust)"]
        WIN["Frameless/Dark Native Window\n1440x900 (min 1100x720)"]
        IPC["Tauri IPC Commands\nsysinfo / backend health / screen capture stub"]
        SUP["Backend Process Supervisor\nspawns FastAPI with X-Session-Token\nclean shutdown on window close"]
    end

    subgraph L2["Layer 2: Terminal UI (Vite / React / TS / Tailwind)"]
        TOP["Top Bar (44px)\nBroker Mode + T-Invest Modal + Equity + RAM/GPU + Kill Switch"]
        LEFT["Left Pane (250px)\nPortfolio | Watchlist (WS live ticks)"]
        CENTER["Center Pane\nlightweight-charts (1D/1H, Vol, EMA 20/50)\n+ Orderbook / Stage 2-3 Tabs"]
        RIGHT["Right Pane (340px, Ctrl+K)\nAI Copilot Scaffold + Model Hub Hardware Status"]
    end

    subgraph L3["Layer 3: Local Backend Service (FastAPI / Python 3.12 / uv)"]
        AUTH["Session Auth Middleware\nX-Session-Token + loopback CORS"]
        API["REST /api/v1/* + WS /ws/market"]
        SVC["Services: MarketHub, RiskManager, Telemetry"]
        DOM["Domain (pure Decimal)\nP&L, fees, lot sizing, EMA, orderbook metrics"]
        BRK["Brokers\nPaperBrokerAdapter | TInvestAdapter"]
        ML["ML Scaffold (PyTorch CPU-only)\nnever competes with LLM slot"]
    end

    subgraph L4["Layer 4: Local Storage & External Gateways"]
        DPAPI["Windows Credential Manager / DPAPI\n(via keyring)"]
        SQLITE["SQLite (SQLAlchemy 2.0)\npaper accounts, positions, trades, risk, broker metadata"]
        DUCK["DuckDB + Parquet\ncandles_1d.parquet, candles_1h.parquet"]
        MOEX["MOEX ISS Public API"]
        TINV["T-Invest REST API\n(Sandbox / Production Read-Only)"]
    end

    WIN --> L2
    SUP -->|env TRADECURSOR_SESSION_TOKEN| AUTH
    L2 <-->|REST + WS + X-Session-Token| AUTH
    L2 <-->|Tauri IPC| IPC
    AUTH --> API --> SVC
    SVC --> DOM
    SVC --> BRK
    SVC --> ML
    BRK --> DPAPI
    BRK --> SQLITE
    BRK --> TINV
    SVC --> DUCK
    DUCK <--> MOEX
```

## 2. Hardware Profile & Resource Policy (Target Machine)
Measured on the developer workstation during Stage 0:
- **CPU:** AMD Ryzen 7 8845H w/ Radeon 780M Graphics (8 cores / 16 threads)
- **RAM:** ~32 GB DDR5 installed (~27.8 GB visible to OS; ~4 GB UMA allocated to iGPU)
- **GPU:** AMD Radeon 780M (integrated, no discrete NVIDIA/CUDA)

Because the machine relies on unified DDR5 memory shared with an integrated GPU:
1. **Single active LLM slot** (future `Model Hub` in Stage 2): at most one local `llama-server` model resident in memory at a time (e.g., 7B–14B Q4_K_M GGUF via Vulkan or CPU, capped context window).
2. **CPU-only PyTorch diagnostics**: lightweight statistical/feature diagnostics run strictly on CPU threads without reserving VRAM/shared GPU heaps.
3. **DuckDB memory cap**: fast columnar scans over Parquet files with bounded memory footprint.

## 3. Architecture Decision Records (ADRs)

### ADR-001: Tauri v2 + Vite/React/TS instead of Electron
- **Decision:** Use Tauri v2 (Rust + system WebView2) with a Vite/React/TypeScript frontend.
- **Rationale:** WebView2 is preinstalled on Windows (v159 observed), keeping binary size and idle RAM drastically lower than Electron — critical on a unified-memory laptop where DDR5 is reserved for local AI inference.

### ADR-002: Dedicated Local FastAPI Service (Python 3.12 + `uv`)
- **Decision:** Run all domain logic, market ingestion, broker integration, storage, and future ML/AI orchestration inside a local FastAPI process managed by Tauri.
- **Rationale:** Native access to `Decimal`, DuckDB, SQLAlchemy, PyTorch, `httpx`, and `keyring`. Isolating financial math in Python enforces zero calculation drift in JS/TS.

### ADR-003: Dual Local Storage — SQLite + DuckDB/Parquet
- **Decision:** Use SQLite (SQLAlchemy 2.0) for transactional state (`paper_accounts`, `paper_positions`, `paper_trades`, `risk_settings`, `broker_profiles`) and DuckDB over Parquet (`candles_1d.parquet`, `candles_1h.parquet`) for OLAP market data.
- **Rationale:** SQLite gives reliable ACID semantics for orders/positions; DuckDB + Parquet delivers millisecond columnar reads, rolling windows, and compact disk footprint for 3+ years of MOEX candles.

### ADR-004: Windows DPAPI (`keyring`) + Ephemeral `X-Session-Token`
- **Decision:** Store broker API tokens strictly in Windows Credential Manager / DPAPI via `keyring` (never `.env`/JSON/SQLite). Inject a CSPRNG `X-Session-Token` from Tauri to FastAPI on startup.
- **Rationale:** Prevents token leaks in files, git, or logs, and blocks cross-site/local-browser-tab access to the local HTTP/WebSocket port.

### ADR-005: Hard Broker Mode Separation
- **Decision:** Support `paper`, `tinvest_sandbox`, and `tinvest_readonly` behind a unified `BrokerAdapter` protocol.
- **Rationale:** Default `paper` eliminates accidental real trades. In `tinvest_readonly`, mutating calls raise `ReadOnlyBrokerError` unconditionally inside the adapter.

### ADR-006: Single-Slot `Model Hub` & CPU-First PyTorch
- **Decision:** Design the telemetry and AI panel around a single active LLM slot, paired with a CPU-only PyTorch diagnostic scaffold.
- **Rationale:** Prevents OOM / memory thrashing on 32 GB unified DDR5 hardware without CUDA.

### ADR-007: Pure `Decimal` Domain Layer & Locale-Aware UI Formatting
- **Decision:** Compute prices, averages, commissions, P&L, and EMA in Python `Decimal` and serialize cleanly as JSON strings/numbers without JS arithmetic. UI formats `null → —`, preserves `0`, applies `tabular-nums`, and uses Russian comma decimals.
- **Rationale:** Eliminates IEEE-754 rounding bugs in financial figures and enforces consistent Russian terminal ergonomics.

## 4. Roadmap (Stages 1–6)

| Stage | Scope | Status |
|---|---|---|
| **Stage 1** | Vertical skeleton: Windows toolchain, docs, DuckDB/Parquet + MOEX ISS (top-20 + `IMOEX`), SQLite paper state, DPAPI vault, `PaperBrokerAdapter` + `TInvestAdapter` (read-only guard), FastAPI + `X-Session-Token` + `/ws/market`, Tauri v2 shell + 3-pane Cursor/TradingView UI | **Done** |
| **Stage 2** | Windows TLS (`truststore`), `RiskEngine` + `OrderDiff` (`DRAFT` → live re-validated `Approve`), `Model Hub` (single-slot Vulkan Auto-Swap, catalog, local `.gguf`/LoRA, SHA-256 downloads, Ollama auto-detect, Cloud BYOK in DPAPI), AI Copilot (`@`-context, tool-calling with AI-to-Money Wall, deterministic Russian fallback, Vision attachments), native Tauri screen capture & `.gguf` picker, graceful backend shutdown, interactive chart lines & Journal/Limits tab | **Done** |
| **Stage 3** | CPU-first PyTorch ML engine (`1D-CNN` autoencoder/embedder index in `data/models/ml/`, historical analogue search `P10/P50/P90` + SVG mini-charts, 4 causal market regimes, empirical stop-loss noise analysis + `STOP_IN_NOISE` soft WARN in `OrderDiff`, 60d portfolio correlation matrix), strict `Decimal` DuckDB Backtest Lab (4 declarative strategies, zero look-ahead, SL-before-TP, ML stress filter, native SVG equity curve & chart markers), bidirectional `Chart ↔ AI Copilot` (`+ Уровень`, `@selection` range inspector, `chart_annotations` overlays) | **Done** |
| **Stage 4** | ML RAM cache (`SBER` warm diagnostics `~6.4 ms` direct / `~16.9 ms` HTTP vs `~1 155 ms` baseline, explicit `invalidate_ml_cache()`), incremental MOEX candle sync (`POST /api/v1/market/refresh`, background `POST /api/v1/ml/reindex`), `LIMIT` orders with exact `Decimal` cash/share reservation (`paper_active_orders`), live Trade Tape (`tape[]` + `order_update` over `/ws/market`) & adaptive T-Invest REST stream (`MarketStreamProvider`, `truststore` TLS, `ReadOnlyBrokerError`), draggable panel splitters (`usePanelLayout`), AI Trade Journal (`journal_entries` + `discipline_score` 0–100), Copilot feedback (`👍/👎` + corrections), sanitized LoRA Studio (`ChatML / Unsloth JSONL` + PII/secret scrubber + `scripts/train_lora_template.py`) | **Done** |
| **Stage 5** | Intraday MOEX + FORTS perpetual futures contour (`IMOEXF`, `CNYRUBF`, `USDRUBF`, `GLDRUBF` on `RFUD`, `short_allowed`, `0.01%` vs `0.05%` tariffs), `1m` Parquet store (`candles_1m.parquet`) with DuckDB `time_bucket` resampling to `5m`/`15m`, pure `Decimal` session VWAP (`±1σ`/`±2σ`), Opening Range (`ORH`/`ORL`), RVOL by time-of-day, intraday ATR(14) & «В игре» scanner, orderbook/tape microstructure analyzer (`spread_bps`, `imbalance_ratio`, tape buy pressure, liquidity `walls[]` `>= 2.8×` median over `/ws/market`), `RiskEngine` MOEX Session Guard (MSK UTC+3), anti-tilt cooldown (`MAX_TRADES_PER_DAY`, `ANTITILT_COOLDOWN`, manual reset with mandatory reason + audit trail), round-trip friction (`HIGH_FRICTION_RATIO` WARN > 25%), intraday `5m`/`15m` `EOD Flat` backtester (`vwap_reversion`, `orb_breakout`, `rvol_momentum`), Copilot `@intraday`/`@micro`/`@session`/`@IMOEXF` tools, `Ctrl+P` Cursor-style Command Palette & trader hotkeys | **Done** |
| **Stage 6** | Cursor Zone AI (`Shift + drag` / `✂ Выделить зону` + drag, floating bar, `ZoneAnalyzer` pure `Decimal` 6-pattern classifier + 16-bin `Volume POC` / support / resistance annotations, intraday auto-zoom & `1Д/3Д/Нед/Все` presets, VWAP clipped to loaded candles, 4-point Copilot `@selection` breakdown), honest closed-market `MarketHub` feed (`market_closed` pause without fake night ticks, `simulator_enabled` toggle via `POST /api/v1/market/simulator`), «Рентген счёта за 60 секунд» (strict `Decimal` FIFO matcher, T-Invest `GetOperationsByCursor` read-only import + Paper + 180-trade DuckDB-anchored MOEX demo generator, causal MOEX entry enrichment, top-3 P&L leak detector & double-count-free What-If dual SVG equity curve), personal CPU Meta-Labeling (`CatBoost 1.2.10` with `HistGradientBoostingClassifier` fallback, strict chronological 80/20 split, Shapley factor attribution in pp, RAM-cached inference `< 3 ms`), `OrderDiffCard` `personal_meta` + soft `LOW_PERSONAL_EDGE` WARN (`< 42%`), clickable `Fallback → Model Hub`, read-only Copilot `@xray` tool | **Done** |
| **Stage 7** | **Live UX Fixes:** transparent pointer-capture zone overlay (`select_range` & `Shift + drag` panning lock, auto-exit, `±%` floating bar, 2-click + `Escape`/`blur` reset), compact non-clipping `TopBar` at `1280×800`, bounded hardware telemetry fetch fallback, Unicode-aware `_italic_` Copilot markdown & single IIR disclaimer. **News Radar (`src/news/` + `NewsRadarService`):** MOEX ISS sitenews (`https://` with Russian-CA `http://` fallback, zero `verify=False`), CBR RSS (`RssPress`), e-disclosure RSS, custom RSS & public Telegram `t.me/s/<channel>` with SSRF validator (`asyncio.to_thread` DNS) + DTD/ENTITY stripping + `truststore` SSL (`8s` timeout); 25-ticker + `MACRO` alias matcher; 6h sliding-window Jaccard/bigram repost deduplication (`repost_count`, `sources_list[]`); deterministic Russian shock classifier (`DIVIDENDS`, `EARNINGS`, `CBR_MACRO`, `SANCTIONS_REG`, `CORPORATE`, `MARKET`, `HIGH >= 70`) with optional LLM JSON enrichment. **Black-Box Recorder (`data/blackbox/`, DuckDB + ZSTD Parquet, `max_days=90`, `max_mb=512`):** `market_snapshots.parquet` (closed-market guard) & `news_events_labeled.parquet` with causal Event-Study `T+5m / T+15m / T+60m` + `vol_spike_15m` labeling and `Decimal` category summaries. **Integration & UI:** `/api/v1/news/*` & `/api/v1/recorder/*` router, `OrderDiff` `active_news_shock` + `WARN: ACTIVE_NEWS_SHOCK` banner, `ZoneAnalysis.related_news` (`[from_ts-15m .. to_ts]`), read-only Copilot `@news` / `@recorder` tools, clustered `CandleChart` news markers + popover + `Новости` toggle, `BottomPanel` `Новости` tab (sources CRUD, `Демо MOEX`, Black-Box strip) | **Done** |
| **Stage 8** | **Modular Extensions Core (`src/core/modules.py`, `src/core/storage.py`, `src/api/routers/modules.py`):** 7 toggleable modules (`intraday_micro`, `market_table`, `bonds_yield`, `conditional_orders`, `news_blackbox`, `ml_xray`, `python_sdk`) over immutable Core; 4 one-click profiles (`intraday`, `swing`, `bonds_investor`, `quik_pro`); `BROKER_ADAPTERS` registry (`Paper` active, `T-Invest` configurable, `Alor / Finam / QUIK-Bridge` roadmap); `StorageManager` byte-accurate disk usage per module, retention days, safe containment-checked cache purge (never touches SQLite DB/keys); SQLite `module_states` & `user_workspaces` (4 default presets + custom CRUD); dynamic Copilot tool gating (`TOOL_MODULE_MAP` + `get_active_tool_schemas`, `10/19` under `bonds_investor` vs `19/19` under `quik_pro`); background loops in `NewsRadarService`, `BlackBoxRecorder`, and `MarketHub` tape auto-pause when disabled. **QUIK-Class Modules (`domain/bonds.py`, `market_data/bonds.py`, `services/screener.py`, `domain/conditional_orders.py`, `db/quik_store.py`, `services/conditional_orders.py`, `routers/quik.py`):** OFZ/CORP/VDO/FLOATER bonds module (25 issues, MOEX ISS `TQOB`/`TQCB` with `truststore` + clean `http://` fallback + Parquet cache, strict `Decimal` YTM/НКД/duration/spread-to-14% + purchase calculator with 13% NDFL); unified `ScreenerService` (`stock`/`futures`/`bond`, presets, sorting, dynamic `plugin_signals` columns); conditional/linked orders (`STOP_LIMIT` with protective spread %, `OCO` mutual cancellation, `TRAILING_STOP` ratchet) evaluated on `MarketHub` ticks with Kill Switch & `tinvest_readonly` guards; Copilot `@screener`/`@bonds` tools. **Local Python Extensions SDK (`src/plugins/sdk.py`, `manager.py`, `routers/plugins.py`, `plugins/*.py`):** modern `QLua` analog — read-only `PluginContext`, chart overlays, screener badges, `DRAFT`-only order proposals, AST security validator (blocks `subprocess`/`os`/`eval`/`exec`/`open`/`.env`/path traversal), `3s` execution timeout & error isolation; 3 built-in plugins (`vwap_zscore_monitor.py`, `orb_volume_alert.py`, `bond_keyrate_spread.py`). **Redesign & Modular Frontend (`desktop/src/`):** Cursor/Linear/T-Bank Pro dark palette (`index.css`), `WorkspaceBar` (`+ Стол`, profile pill, module-aware tab visibility), `ExtensionsHubModal` (Profiles / Modules & Brokers / Storage & Quotas / Python SDK IDE), `MarketScreenerView` (sortable QUIK table, `Колонки` popover, plugin badges), `BondsScreenerView` (YTM/НКД table + Decimal purchase calculator), `ConditionalOrdersModal` + `BottomPanel` `Условные` sub-tab & auto-switching module gating, `CandleChart` plugin overlays & disposal guards; full Stage 8 Playwright QA (`desktop/scripts/ui-check-stage8.mjs`, 0 errors/overflow on `1440×900` & `1280×800`). | **Done** |
| **Stage 9** | **Full MOEX Market Coverage & Lazy-Load LRU Candle Cache (`market_data/moex_wide.py`, `market_data/bonds.py`, `db/market_store.py`, `api/routers/market.py`):** In-memory `WideMarketFeed` (`TTL 45s` + atomic `wide_snapshot.json`, `truststore` + `http://` fallback on `ConnectError`, `8s` timeout) covering **1 021 live instruments** (`513` `TQBR` equities + `463` liquid `RFUD` FORTS perpetual/quarterly futures + `45+` cached / up to `200` liquid `TQOB`/`TQCB` bonds); fast `< 5 ms` RAM search (`GET /api/v1/market/search`); transparent on-demand candle fetching (`MarketStore.ensure_ticker_candles`) into `data/market/lazy_cache/{ticker}_{tf}.parquet` with cross-tf LRU eviction (`max_cached_tickers = 60`) wired into `/api/v1/market/{ticker}/candles`, `/api/v1/intraday/{ticker}/overlays`, and `/api/v1/market/{ticker}/analyze-zone`. **Instant Cold Start & `/api/v1/bootstrap` (`services/hardware.py`, `services/bootstrap.py`, `api/routers/bootstrap.py`, `ai/model_hub.py`):** Non-blocking `HardwareTelemetryService` (`asyncio.to_thread`, `30s` TTL, stale-while-revalidate, `< 1 ms` psutil fallback), `ModelHub` `15s` status cache with mutation invalidation (`0.6s` Ollama probe timeout), background warmup in FastAPI lifespan, single-request `/api/v1/bootstrap` (`~40–74 ms` warm), and `O(1)` `MarketStore.get_available_tickers()` + `15s` RAM-cached `ScreenerService` (`28 ms` warm over `1 021` instruments, pagination & `min_turnover_rub`, full-market `build_intraday_scanner` Top-50). **Deep Cursor / Antigravity / Linear UI Redesign (`desktop/src/`):** Floating `rounded-2xl` cards on `#07090d` atmospheric canvas (`index.css`), unified `46px` header fusing `TopBar` + embedded `WorkspaceBar` + central Spotlight command bar + restrained Kill Switch, airy `CandleChart` with single glass `Слои` popover & lazy-load indicator, Cursor-style `CopilotPanel` with empty-state quick chips & floating composer containing bottom compact model/RAM pill, Spotlight `CommandPalette` live MOEX search across 1 000+ instruments, `LeftSidebar` wide search + full-market `В игре`, paginated `MarketScreenerView`, and cohesive `BottomPanel`/`BondsScreenerView`/`ExtensionsHubModal` glass styling; Stage 9 Playwright QA (`desktop/scripts/ui-check-stage9.mjs`, 0 console/page/network errors, `overflow = 0` at `1440×900` & `1280×800`). | **Done** |
| **Stage 10** | **Trading Bots Contour & 4-Strategy Tournament (`src/bots/`, `db/bot_store.py`, `api/routers/bots.py`, tables `bot_states` / `bot_runs` / `bot_trades`):** unified causal `on_bar(ctx) -> Signal or None` strategies (`orb_rvol`, `vwap_pullback`, `mean_reversion_zscore`, `dip_buy_sweep`) shared by replay and `SHADOW` / `PAPER`; pure-`Decimal` Triple-Barrier evaluator (`TP` / `SL` / `TIME_EXIT` + EOD-flat, SL-first on the same bar, commission on both sides, dynamic slippage = base + half-spread + 10% ATR%, ATR-based barrier sizing, mark-to-market Max DD, session split MSK `morning / main / evening`); honest **raw vs gated** comparison via No-Trade Gate (`SPREAD_TO_ATR`, `ACTIVE_NEWS_SHOCK` through `NewsRadarService.get_active_shock(now_utc=ts)`, optional CatBoost score hook) and `SHADOW_READY / HOLD / FROZEN` decisions; `BotRunnerService` with bot modes `STOPPED / SHADOW / PAPER / PAUSED / KILLED` (no LIVE auto-trading), per-bot daily stop-limit with auto-`PAUSED`, per-bot Kill, global RiskEngine Kill Switch cascade (fail-closed probe), analytics (equity curve, drawdown, cost share, Decimal Pearson correlation of daily P&L); REST `GET /api/v1/bots/tournament`, `POST /api/v1/bots/replay`, `POST /api/v1/bots/{bot_id}/mode`, `GET /api/v1/bots/{bot_id}/trades`, `GET /api/v1/bots/analytics`. **QUIK extensions (`core/modules.py`, `api/routers/quik.py`, `desktop/src/components/`):** modules `bot_runner`, `execution_pro`, `multi_chart` registered (profile `quik_pro` = all 10 modules); `GET /api/v1/quik/screener/export.csv` (UTF-8 BOM, `;` delimiter, Excel-ready) with the `CSV` button in the screener; `execution_pro` click on an orderbook price row creates a pre-filled `LIMIT` Order Diff draft; `MultiChartView` compact 2-chart grid with `IMOEXF` / `CNY` companion synced to the active timeframe; `BotsTournamentTab` (`Боты` bottom tab) with «Прогнать анализ (выходной)», `С гейтами` / `Сырые` toggle, 4-bot table (`Статус`, `Сделок`, `Win Rate %`, `Expectancy (R)`, `Net P&L ₽`, `Max DD %`, `Доля издержек %`, `Gated − Raw`), `В SHADOW / Пауза / Kill / Сделки`, correlation matrix and expandable trade feed. | **Done** |
