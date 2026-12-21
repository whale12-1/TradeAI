"""Stage 17A Honest Ablation Study Benchmark.

Evaluates the 5-layer modular bot engine on identical shared-equity replays:

* **Experiment A (FORTS 1D, per_instrument_asymmetric, limit_pullback, Stress 2x):**
  Adds one layer at a time (Cluster Risk Cap -> Smart Exit Manager -> Drawdown
  Throttle -> adaptive_multi_layer_swing) on the 7 core FORTS perpetuals and on
  the expanded basket including new Stage 17A perpetuals.
* **Experiment B (SPBDMFUT Neo-Assets intraday 1h & 15m, force_eod_flat=True,
  0% intraday commission, causal 1d HTF projection, Stress 2x):**
  Evaluates neo_intraday_momentum, keltner_impulse, and donchian_breakout.

Usage (from ``backend/``):
    uv run python -m scripts.benchmark_stage17a
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from src.bots.evaluator import (
    GateConfig,
    PortfolioReplayConfig,
    PortfolioReplayResult,
    run_portfolio_replay,
)
from src.bots.layers import ExitPolicy
from src.bots.strategies import (
    STRATEGIES_BY_ID,
    BarContext,
    BotStrategy,
    build_bar_contexts,
)
from src.db.market_store import MarketStore
from src.domain.models import ZERO, Timeframe
from src.domain.universe import EXTENDED_FORTS_PERPETUAL_TICKERS, NEO_PERP_TICKERS


@dataclass(frozen=True)
class RowMetrics:
    label: str
    trades: int
    net_rub: Decimal
    stress2x_rub: Decimal
    max_dd_pct: Decimal
    daily_t: Decimal | None
    trade_t: Decimal | None
    cluster_rej: int
    dd_trigs: int
    verdict: str
    exact_acct: bool


def _compute_trade_t_stat(res: PortfolioReplayResult) -> Decimal | None:
    rs = [t.pnl_r for t in res.trades]
    n = len(rs)
    if n < 2:
        return None
    mean = sum(rs, ZERO) / Decimal(n)
    var = sum(((r - mean) * (r - mean) for r in rs), ZERO) / Decimal(n - 1)
    if var <= ZERO:
        return None
    sd = float(var.sqrt())
    if sd <= 0.0:
        return None
    return Decimal(str(round((float(mean) / sd) * math.sqrt(n), 2)))


def _verdict(res: PortfolioReplayResult, trade_t: Decimal | None) -> str:
    if res.trades_count == 0:
        return "NO_TRADES"
    if res.gross_pnl_rub <= ZERO:
        return "COST_DOMINATED"
    neg_costs = res.fees_rub + res.slippage_rub + res.funding_debit_rub
    if (neg_costs / res.gross_pnl_rub) * Decimal("100") > Decimal("80"):
        return "COST_DOMINATED"
    if res.trades_count < 25:
        return "LOW_SAMPLE"
    dt = res.daily_t_stat or ZERO
    tt = trade_t or ZERO
    if res.stress_2x_net_pnl_rub > ZERO and dt >= Decimal("1.65") and tt >= Decimal("1.65"):
        return "PROMOTED_SHADOW"
    if res.net_pnl_rub > ZERO and res.stress_2x_net_pnl_rub > ZERO:
        return "CANDIDATE_WATCH"
    return "REJECT"


def _run_case(
    label: str,
    contexts: dict[str, list[BarContext]],
    strategy: BotStrategy,
    cfg: PortfolioReplayConfig,
    *,
    gates: GateConfig,
) -> RowMetrics:
    res = run_portfolio_replay(contexts, strategy, cfg, use_gates=True, gate_config=gates)
    trade_t = _compute_trade_t_stat(res)
    expected_final = cfg.initial_capital_rub + res.net_pnl_rub
    exact = abs(res.final_equity_rub - expected_final) <= Decimal("0.05")
    return RowMetrics(
        label=label,
        trades=res.trades_count,
        net_rub=res.net_pnl_rub,
        stress2x_rub=res.stress_2x_net_pnl_rub,
        max_dd_pct=res.max_dd_pct,
        daily_t=res.daily_t_stat,
        trade_t=trade_t,
        cluster_rej=res.rejected_cluster_cap,
        dd_trigs=res.dd_throttle_triggers,
        verdict=_verdict(res, trade_t),
        exact_acct=exact,
    )


def _fmt_t(v: Decimal | None) -> str:
    return f"{v:.2f}" if v is not None else "—"


def _print_table(title: str, rows: list[RowMetrics]) -> None:
    print()
    print(f"=== {title} ===")
    hdr = (
        f"{'CONFIG':<42} {'N':>4} {'NET RUB':>11} {'STRESS2X':>11} "
        f"{'MAXDD%':>7} {'DAY_T':>6} {'TRD_T':>6} {'CREJ':>4} {'DDT':>3} {'VERDICT':<15} ACCT"
    )
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        print(
            f"{r.label:<42} {r.trades:>4} {r.net_rub:>11,.0f} {r.stress2x_rub:>11,.0f} "
            f"{r.max_dd_pct:>6.2f}% {_fmt_t(r.daily_t):>6} {_fmt_t(r.trade_t):>6} "
            f"{r.cluster_rej:>4} {r.dd_trigs:>3} {r.verdict:<15} {'OK' if r.exact_acct else 'ERR'}"
        )


def _load_contexts(
    store: MarketStore,
    tickers: list[str],
    tf: Timeframe,
    *,
    htf_tf: Timeframe | None = None,
) -> dict[str, list[BarContext]]:
    out: dict[str, list[BarContext]] = {}
    for t in tickers:
        candles = store.get_candles(t, tf, limit=10000)
        if len(candles) < 30:
            continue
        htf_candles = store.get_candles(t, htf_tf, limit=5000) if htf_tf is not None else None
        out[t] = build_bar_contexts(
            candles, htf_candles=htf_candles, htf_timeframe=htf_tf or Timeframe.D1
        )
    return out


def main() -> None:
    market_dir = Path(__file__).resolve().parents[2] / "data" / "market"
    store = MarketStore(market_dir)
    gates = GateConfig(base_spread_bps=Decimal("4.00"), max_spread_to_atr_ratio=Decimal("0.35"))

    # ------------------------------------------------------------------
    # Experiment A: FORTS 1D Ablation Study (Core 7 + Expanded Basket)
    # ------------------------------------------------------------------
    core_forts = list(EXTENDED_FORTS_PERPETUAL_TICKERS)
    expanded_forts = core_forts + [
        "BTCUSDF",
        "ETHUSDF",
        "SOLUSDF",
        "AMDF",
        "AMZNF",
        "TSLAF",
        "SP500F",
        "RGBIF",
    ]

    core_ctx = _load_contexts(store, core_forts, Timeframe.D1)
    exp_ctx = _load_contexts(store, expanded_forts, Timeframe.D1)

    base_kw: dict[str, object] = {
        "timeframe": Timeframe.D1,
        "initial_capital_rub": Decimal("1000000.00"),
        "risk_per_trade_pct": Decimal("0.75"),
        "max_concurrent_positions": 4,
        "max_portfolio_risk_pct": Decimal("3.00"),
        "tp_atr_mult": Decimal("3.0"),
        "sl_atr_mult": Decimal("2.0"),
        "time_exit_bars": 24,
        "execution_mode": "limit_pullback",
        "limit_offset_atr": Decimal("0.15"),
        "limit_ttl_bars": 2,
        "funding_preset": "per_instrument_asymmetric",
        "allow_overnight": True,
        "allow_short": True,
    }

    smart_exit = ExitPolicy(
        breakeven_r=Decimal("1.0"),
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
    )
    be_trail_exit = ExitPolicy(
        breakeven_r=Decimal("1.0"),
        chandelier_atr_mult=Decimal("2.5"),
    )

    exp_a_rows: list[RowMetrics] = []
    # Core 7 ablation with donchian_breakout & volatility_squeeze & adaptive_multi_layer_swing
    for strat_id in ("donchian_breakout", "volatility_squeeze"):
        strat = STRATEGIES_BY_ID[strat_id]
        exp_a_rows.append(
            _run_case(
                f"Core7 {strat_id} (base)",
                core_ctx,
                strat,
                PortfolioReplayConfig(**base_kw),  # type: ignore[arg-type]
                gates=gates,
            )
        )
        exp_a_rows.append(
            _run_case(
                f"Core7 {strat_id} + ClusterCap(1.25%)",
                core_ctx,
                strat,
                PortfolioReplayConfig(**base_kw, max_cluster_risk_pct=Decimal("1.25")),  # type: ignore[arg-type]
                gates=gates,
            )
        )
        exp_a_rows.append(
            _run_case(
                f"Core7 {strat_id} + SmartExit",
                core_ctx,
                strat,
                PortfolioReplayConfig(**base_kw, exit_policy=smart_exit),  # type: ignore[arg-type]
                gates=gates,
            )
        )
        exp_a_rows.append(
            _run_case(
                f"Core7 {strat_id} + DDThrottle(4%)",
                core_ctx,
                strat,
                PortfolioReplayConfig(**base_kw, dd_throttle_pct=Decimal("4.00")),  # type: ignore[arg-type]
                gates=gates,
            )
        )

    adaptive = STRATEGIES_BY_ID["adaptive_multi_layer_swing"]
    exp_a_rows.append(
        _run_case(
            "Core7 adaptive_multi_layer (base)",
            core_ctx,
            adaptive,
            PortfolioReplayConfig(**base_kw),  # type: ignore[arg-type]
            gates=gates,
        )
    )
    exp_a_rows.append(
        _run_case(
            "Core7 adaptive + Cluster(1.25%)+BE+Trail",
            core_ctx,
            adaptive,
            PortfolioReplayConfig(
                **base_kw,  # type: ignore[arg-type]
                max_cluster_risk_pct=Decimal("1.25"),
                exit_policy=be_trail_exit,
            ),
            gates=gates,
        )
    )
    exp_a_rows.append(
        _run_case(
            "Core7 adaptive + All Layers",
            core_ctx,
            adaptive,
            PortfolioReplayConfig(
                **base_kw,  # type: ignore[arg-type]
                max_cluster_risk_pct=Decimal("1.25"),
                exit_policy=smart_exit,
                dd_throttle_pct=Decimal("4.00"),
            ),
            gates=gates,
        )
    )
    exp_a_rows.append(
        _run_case(
            "Exp15 adaptive (base)",
            exp_ctx,
            adaptive,
            PortfolioReplayConfig(**base_kw),  # type: ignore[arg-type]
            gates=gates,
        )
    )
    exp_a_rows.append(
        _run_case(
            "Exp15 adaptive + Cluster(1.25%)+DD(4%)",
            exp_ctx,
            adaptive,
            PortfolioReplayConfig(
                **base_kw,  # type: ignore[arg-type]
                max_cluster_risk_pct=Decimal("1.25"),
                dd_throttle_pct=Decimal("4.00"),
            ),
            gates=gates,
        )
    )
    exp_a_rows.append(
        _run_case(
            "Exp15 adaptive + All Layers",
            exp_ctx,
            adaptive,
            PortfolioReplayConfig(
                **base_kw,  # type: ignore[arg-type]
                max_cluster_risk_pct=Decimal("1.25"),
                exit_policy=smart_exit,
                dd_throttle_pct=Decimal("4.00"),
            ),
            gates=gates,
        )
    )
    _print_table(
        "Experiment A: FORTS 1D Ablation Study (per_instrument_asymmetric, limit_pullback)",
        exp_a_rows,
    )

    # ------------------------------------------------------------------
    # Experiment B: SPBDMFUT Neo-Assets Intraday (1h & 15m, EOD flat, 0% fee)
    # ------------------------------------------------------------------
    neo_tickers = list(NEO_PERP_TICKERS)
    neo_gates = GateConfig(base_spread_bps=Decimal("6.00"), max_spread_to_atr_ratio=Decimal("0.35"))
    neo_eod = ExitPolicy(
        breakeven_r=Decimal("1.0"),
        chandelier_atr_mult=Decimal("2.0"),
        force_eod_flat=True,
        eod_flat_time_msk="23:40",
    )
    neo_eod_plain = ExitPolicy(force_eod_flat=True, eod_flat_time_msk="23:40")

    exp_b_rows: list[RowMetrics] = []
    for tf in (Timeframe.H1, Timeframe.M15):
        neo_ctx = _load_contexts(store, neo_tickers, tf, htf_tf=Timeframe.D1)
        neo_kw: dict[str, object] = {
            "timeframe": tf,
            "initial_capital_rub": Decimal("1000000.00"),
            "risk_per_trade_pct": Decimal("0.50"),
            "max_concurrent_positions": 3,
            "max_portfolio_risk_pct": Decimal("1.50"),
            "tp_atr_mult": Decimal("2.5"),
            "sl_atr_mult": Decimal("1.5"),
            "time_exit_bars": 12 if tf == Timeframe.H1 else 24,
            "execution_mode": "market_next_open",
            "allow_overnight": False,
            "allow_short": True,
            "funding_preset": "per_instrument_asymmetric",
        }
        for strat_id in ("neo_intraday_momentum", "keltner_impulse", "donchian_breakout"):
            strat = STRATEGIES_BY_ID[strat_id]
            exp_b_rows.append(
                _run_case(
                    f"Neo {tf.value} {strat_id} (EOD flat)",
                    neo_ctx,
                    strat,
                    PortfolioReplayConfig(**neo_kw, exit_policy=neo_eod_plain),  # type: ignore[arg-type]
                    gates=neo_gates,
                )
            )
            exp_b_rows.append(
                _run_case(
                    f"Neo {tf.value} {strat_id} (EOD+BE+Trail)",
                    neo_ctx,
                    strat,
                    PortfolioReplayConfig(**neo_kw, exit_policy=neo_eod),  # type: ignore[arg-type]
                    gates=neo_gates,
                )
            )
    _print_table(
        "Experiment B: SPBDMFUT Neo-Assets Intraday (0% intraday fee, EOD 23:40 MSK, 6bps spread)",
        exp_b_rows,
    )


if __name__ == "__main__":
    main()
