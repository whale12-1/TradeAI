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
     - `ml/` — CPU-first PyTorch diagnostic placeholder/scaffold (never competes with LLM slot).
     - `services/` — application orchestration (market hub, WebSocket broadcaster, risk/kill-switch).
     - `api/` — FastAPI routers, auth middleware, WebSocket `/ws/market`.
2. **Desktop security:**
   - T-Investments API tokens are **never** written to `.env`, JSON, SQLite, logs, or git. Only Windows Credential Manager / DPAPI (`keyring`), always redacted in logs/errors/responses.
   - When Tauri spawns FastAPI, it injects a random one-time `X-Session-Token` via environment variable (`TRADECURSOR_SESSION_TOKEN`). FastAPI enforces it on `/api/v1/*` (header `X-Session-Token`) and `/ws/*` (query param `token` or header). When unset in local dev mode, requests are allowed from loopback only with a clear warning in logs.
   - Hard broker mode isolation: `paper` (default sandbox, 1 000 000 RUB virtual cash) | `tinvest_sandbox` | `tinvest_readonly`. In `tinvest_readonly`, any order placement/modification/cancellation raises `ReadOnlyBrokerError` inside the adapter before any HTTP call.
3. **Git hygiene:**
   - Atomic local commits using `<scope>: <imperative>` in English.
   - **Never** `git push`.
   - Never commit secrets, `.env`, SQLite DBs, Parquet dumps, screenshots, `node_modules`, `.venv`, or `target/`.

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
