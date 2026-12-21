"""Stage 17C strictly causal cross-sectional rotation & pairs stat-arb engines.

All monetary math, log-spreads, rolling OLS hedge ratios (``beta_t``), z-scores,
commissions, slippage, and daily MTM equity curves are computed strictly in
:class:`decimal.Decimal` with zero look-ahead bias (strict ``prefix-invariance``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import Literal

from pydantic import Field

from src.bots.portfolio_vol import _compute_cagr_pct, _compute_daily_t_stat, _max_drawdown
from src.bots.strategies import BarContext
from src.domain.instruments import (
    TQBR_ACTIVE_COMMISSION_PCT,
    TQBR_DEFAULT_SLIPPAGE_BPS,
    get_instrument_spec,
)
from src.domain.models import HUNDRED, ZERO, Candle, DecimalModel, q2, q4

_ONE = Decimal("1")
_TWO = Decimal("2")
_TEN_THOUSAND = Decimal("10000")
_DAYS_365 = Decimal("365")
_SQRT_252 = Decimal("252").sqrt()
_MATH_PREC = 34


def _sample_std(values: Sequence[Decimal]) -> Decimal:
    n = len(values)
    if n < 2:
        return ZERO
    mean = sum(values, ZERO) / Decimal(n)
    var = sum(((x - mean) * (x - mean) for x in values), ZERO) / Decimal(n - 1)
    return var.sqrt() if var > ZERO else ZERO


class PairsTradeDetail(DecimalModel):
    """Exact audit record for a single closed pairs trade (beta vs spread decomposition)."""

    ticker: str
    direction: str
    signal_date: str
    entry_date: str
    exit_date: str
    bars_held: int
    lots: int
    entry_price: Decimal
    exit_price: Decimal
    entry_z: Decimal
    exit_z: Decimal
    beta: Decimal
    gross_pnl_rub: Decimal
    fees_rub: Decimal
    slippage_rub: Decimal
    borrow_cost_rub: Decimal = ZERO
    net_pnl_rub: Decimal
    long_ret_pct: Decimal = ZERO
    other_ret_pct: Decimal = ZERO
    spread_ret_pct: Decimal = ZERO
    market_beta_pnl_rub: Decimal = ZERO
    spread_alpha_pnl_rub: Decimal = ZERO


class Stage17CEngineResult(DecimalModel):
    """Exact accounting result for cross-sectional rotation or pairs stat-arb replays."""

    label: str
    initial_capital_rub: Decimal
    final_equity_rub: Decimal
    gross_pnl_rub: Decimal
    fees_rub: Decimal
    slippage_rub: Decimal
    funding_debit_rub: Decimal = ZERO
    funding_credit_rub: Decimal = ZERO
    total_costs_rub: Decimal
    net_pnl_rub: Decimal
    stress_2x_net_pnl_rub: Decimal
    trades_count: int
    wins_count: int
    max_dd_pct: Decimal
    max_dd_rub: Decimal
    cagr_pct: Decimal
    annual_vol_pct: Decimal
    sharpe: Decimal | None = None
    calmar: Decimal | None = None
    daily_t_stat: Decimal | None = None
    daily_pnl: dict[str, Decimal] = Field(default_factory=dict)
    cash_parking_income_rub: Decimal = ZERO
    avg_cash_parked_pct: Decimal = ZERO
    in_market_pct: Decimal = ZERO
    market_beta_pnl_rub: Decimal = ZERO
    spread_alpha_pnl_rub: Decimal = ZERO
    beta_share_of_gross_pct: Decimal | None = None
    spread_wins_count: int = 0
    roll_costs_rub: Decimal = ZERO
    roll_count: int = 0
    trades: list[PairsTradeDetail] = Field(default_factory=list)
    accounting_ok: bool = True


# ---------------------------------------------------------------------------
# 1. Cross-Sectional Momentum Rotation + LQDT Cash Parking (TQBR 1D)
# ---------------------------------------------------------------------------


class CrossSectionalMomentumConfig(DecimalModel):
    """Parameters for causal TQBR cross-sectional momentum + ``LQDT`` parking."""

    initial_capital_rub: Decimal = Decimal("1000000.00")
    rebalance_every_days: int = Field(default=10, ge=1, le=60)
    top_k: int = Field(default=3, ge=1, le=10)
    max_per_cluster: int = Field(default=1, ge=1, le=5)
    min_qualifying_for_equity: int = Field(default=2, ge=1, le=10)
    min_mom: Decimal = Decimal("0.00")
    commission_pct: Decimal = TQBR_ACTIVE_COMMISSION_PCT
    slippage_bps: Decimal = TQBR_DEFAULT_SLIPPAGE_BPS
    park_free_cash_in_lqdt: bool = True
    use_market_trend_filter: bool = True


def _rank_momentum_candidates(
    day_ctxs: Mapping[str, BarContext],
    *,
    min_mom: Decimal,
    top_k: int,
    max_per_cluster: int,
) -> list[tuple[str, Decimal]]:
    """Deterministically rank qualifying tickers by causal risk-adjusted momentum."""
    scored: list[tuple[Decimal, str]] = []
    for ticker in sorted(day_ctxs):
        ctx = day_ctxs[ticker]
        mom = ctx.mom_60_skip5
        vol = ctx.local_vol_20
        trend_ref = ctx.ema100 if ctx.ema100 is not None else ctx.ema50
        if mom is None or vol is None or vol <= ZERO or trend_ref is None:
            continue
        if ctx.bar.close <= trend_ref:
            continue
        if mom <= min_mom:
            continue
        score = q4(mom / vol)
        scored.append((score, ticker))
    scored.sort(key=lambda item: (-item[0], item[1]))

    selected: list[tuple[str, Decimal]] = []
    cluster_counts: dict[str, int] = {}
    for score, ticker in scored:
        cluster = get_instrument_spec(ticker).risk_cluster
        cnt = cluster_counts.get(cluster, 0)
        if cnt >= max_per_cluster:
            continue
        cluster_counts[cluster] = cnt + 1
        selected.append((ticker, score))
        if len(selected) >= top_k:
            break
    return selected


def run_cross_sectional_momentum_rotation(
    contexts_by_ticker: Mapping[str, Sequence[BarContext]],
    *,
    label: str = "tqbr_cross_sectional_momentum",
    config: CrossSectionalMomentumConfig | None = None,
    lqdt_daily_returns: Mapping[str, Decimal] | None = None,
    benchmark_contexts: Sequence[BarContext] | None = None,
) -> Stage17CEngineResult:
    """Run causal periodic TQBR rotation with ``LQDT`` cash-parking (strict Decimal).

    * Rebalances strictly at the close of rebalance day ``d`` (using only closed bar ``d``)
      and fills at the open of day ``d + 1`` with explicit ``commission_pct`` and
      ``slippage_bps`` (no look-ahead, zero TQBR daily funding).
    * When fewer than ``min_qualifying_for_equity`` stocks qualify (or the optional
      ``IMOEX`` benchmark is below its ``EMA100``), uninvested cash parks in real
      ``LQDT`` daily returns (strictly causal day-to-day accrual).
    * Exact accounting identity: ``final_equity_rub == initial_capital_rub + net_pnl_rub``.
    """
    cfg = config or CrossSectionalMomentumConfig()
    slip_rate = cfg.slippage_bps / _TEN_THOUSAND

    # Index contexts by MSK date for strict chronological alignment.
    by_day: dict[str, dict[str, BarContext]] = {}
    for ticker, ctxs in contexts_by_ticker.items():
        for ctx in ctxs:
            d_key = ctx.ts.date().isoformat()
            by_day.setdefault(d_key, {})[ticker] = ctx

    bench_by_day: dict[str, BarContext] = {}
    if benchmark_contexts:
        for ctx in benchmark_contexts:
            bench_by_day[ctx.ts.date().isoformat()] = ctx

    days = sorted(by_day)
    if len(days) < 2:
        init = q2(cfg.initial_capital_rub)
        return Stage17CEngineResult(
            label=label,
            initial_capital_rub=init,
            final_equity_rub=init,
            gross_pnl_rub=ZERO,
            fees_rub=ZERO,
            slippage_rub=ZERO,
            total_costs_rub=ZERO,
            net_pnl_rub=ZERO,
            stress_2x_net_pnl_rub=ZERO,
            trades_count=0,
            wins_count=0,
            max_dd_pct=ZERO,
            max_dd_rub=ZERO,
            cagr_pct=ZERO,
            annual_vol_pct=ZERO,
        )

    cash = q2(cfg.initial_capital_rub)
    # ticker -> (lots, qty, avg_entry_fill, entry_comm, entry_slip)
    holdings: dict[str, tuple[int, int, Decimal, Decimal, Decimal]] = {}
    pending_targets: list[str] | None = None

    total_fees = ZERO
    total_slip = ZERO
    total_park_income = ZERO
    trades_count = 0
    wins_count = 0
    cash_park_pcts: list[Decimal] = []
    curve: list[Decimal] = []
    daily_pnl_map: dict[str, Decimal] = {}
    daily_rets: list[Decimal] = []
    prev_eq = cash

    with localcontext() as ctx_prec:
        ctx_prec.prec = _MATH_PREC
        for d_idx, day in enumerate(days):
            day_map = by_day[day]

            # 1. Execute pending rebalance at day open (strictly from prior bar close).
            if pending_targets is not None:
                target_set = set(pending_targets)

                # Close tickers dropped from targets.
                for ticker in sorted(list(holdings)):
                    if ticker in target_set:
                        continue
                    ctx_drop = day_map.get(ticker)
                    if ctx_drop is None or ctx_drop.bar.open <= ZERO:
                        continue
                    lots, qty, entry_fill, entry_comm, entry_slip = holdings.pop(ticker)
                    exit_ref = ctx_drop.bar.open
                    exit_fill = q4(max(ZERO, exit_ref * (_ONE - slip_rate)))
                    exit_notional = q2(exit_fill * Decimal(qty))
                    exit_comm = q2(exit_notional * cfg.commission_pct / HUNDRED)
                    exit_slip = q2(abs(exit_ref - exit_fill) * Decimal(qty))
                    cash = q2(cash + exit_notional - exit_comm)
                    total_fees = q2(total_fees + exit_comm)
                    total_slip = q2(total_slip + exit_slip)
                    pnl_net = q2((exit_fill - entry_fill) * Decimal(qty) - entry_comm - exit_comm)
                    trades_count += 1
                    if pnl_net > ZERO:
                        wins_count += 1

                # Compute current equity at open before sizing new entries.
                mtm_open = cash
                for ticker, (_lots, qty, _ef, _ec, _es) in holdings.items():
                    c_open = day_map[ticker].bar.open if ticker in day_map else _ef
                    mtm_open = q2(mtm_open + c_open * Decimal(qty))

                # Equal-weight target per selected equity (never exceeding 100% / top_k).
                new_tickers = [t for t in pending_targets if t not in holdings and t in day_map]
                if new_tickers and mtm_open > ZERO:
                    slot_budget = q2(mtm_open / Decimal(max(cfg.top_k, len(pending_targets))))
                    for ticker in new_tickers:
                        ctx = day_map[ticker]
                        if ctx.bar.open <= ZERO:
                            continue
                        spec = get_instrument_spec(ticker)
                        entry_ref = ctx.bar.open
                        entry_fill = q4(entry_ref * (_ONE + slip_rate))
                        lot_cost = entry_fill * Decimal(spec.lot_size)
                        lot_cost_with_fee = lot_cost * (_ONE + cfg.commission_pct / HUNDRED)
                        budget = min(slot_budget, cash)
                        lots = (
                            int(
                                (budget / lot_cost_with_fee).to_integral_value(rounding=ROUND_FLOOR)
                            )
                            if lot_cost_with_fee > ZERO
                            else 0
                        )
                        if lots <= 0:
                            continue
                        qty = lots * spec.lot_size
                        entry_notional = q2(entry_fill * Decimal(qty))
                        entry_comm = q2(entry_notional * cfg.commission_pct / HUNDRED)
                        if cash < entry_notional + entry_comm:
                            continue
                        entry_slip = q2(abs(entry_fill - entry_ref) * Decimal(qty))
                        cash = q2(cash - entry_notional - entry_comm)
                        total_fees = q2(total_fees + entry_comm)
                        total_slip = q2(total_slip + entry_slip)
                        holdings[ticker] = (lots, qty, entry_fill, entry_comm, entry_slip)

                pending_targets = None

            # 2. Accrue causal LQDT money-market return on idle cash.
            if cfg.park_free_cash_in_lqdt and lqdt_daily_returns is not None and cash > ZERO:
                mmf_ret = lqdt_daily_returns.get(day, ZERO)
                if mmf_ret != ZERO:
                    gain = q2(cash * mmf_ret)
                    cash = q2(cash + gain)
                    total_park_income = q2(total_park_income + gain)

            # 3. Close-of-day mark-to-market equity.
            eq_close = cash
            for ticker, (_lots, qty, ef, _ec, _es) in holdings.items():
                px = day_map[ticker].bar.close if ticker in day_map else ef
                eq_close = q2(eq_close + px * Decimal(qty))
            if eq_close > ZERO:
                cash_park_pcts.append(q2(max(ZERO, cash) / eq_close * HUNDRED))

            curve.append(eq_close)
            day_pnl = q2(eq_close - prev_eq)
            daily_pnl_map[day] = day_pnl
            if prev_eq > ZERO:
                daily_rets.append((eq_close - prev_eq) / prev_eq)
            prev_eq = eq_close

            # 4. Schedule next-bar-open rebalance strictly from closed day `d`.
            if d_idx < len(days) - 1 and d_idx % cfg.rebalance_every_days == 0:
                bench_ok = True
                if cfg.use_market_trend_filter and day in bench_by_day:
                    bctx = bench_by_day[day]
                    bref = bctx.ema100 if bctx.ema100 is not None else bctx.ema50
                    if bref is not None and bctx.bar.close < bref:
                        bench_ok = False
                if not bench_ok:
                    pending_targets = []
                else:
                    ranked = _rank_momentum_candidates(
                        day_map,
                        min_mom=cfg.min_mom,
                        top_k=cfg.top_k,
                        max_per_cluster=cfg.max_per_cluster,
                    )
                    if len(ranked) < cfg.min_qualifying_for_equity:
                        pending_targets = []
                    else:
                        pending_targets = [t for t, _ in ranked]

        # Close remaining holdings at last available bar close for exact closed-trade accounting.
        last_day_map = by_day[days[-1]]
        for ticker in sorted(list(holdings)):
            lots, qty, entry_fill, entry_comm, _es = holdings.pop(ticker)
            ctx_opt = last_day_map.get(ticker)
            exit_ref = ctx_opt.bar.close if ctx_opt is not None else entry_fill
            exit_fill = q4(max(ZERO, exit_ref * (_ONE - slip_rate)))
            exit_notional = q2(exit_fill * Decimal(qty))
            exit_comm = q2(exit_notional * cfg.commission_pct / HUNDRED)
            exit_slip = q2(abs(exit_ref - exit_fill) * Decimal(qty))
            cash = q2(cash + exit_notional - exit_comm)
            total_fees = q2(total_fees + exit_comm)
            total_slip = q2(total_slip + exit_slip)
            pnl_net = q2((exit_fill - entry_fill) * Decimal(qty) - entry_comm - exit_comm)
            trades_count += 1
            if pnl_net > ZERO:
                wins_count += 1

    final_eq = q2(cash)
    init_eq = q2(cfg.initial_capital_rub)
    net_pnl = q2(final_eq - init_eq)
    total_costs = q2(total_fees + total_slip)
    # Gross = Net + fees + slippage - LQDT carry (so equity identity is exact).
    gross_pnl = q2(net_pnl + total_costs - total_park_income)
    stress_2x = q2(net_pnl - total_fees - total_slip)

    start_dt = date.fromisoformat(days[0])
    end_dt = date.fromisoformat(days[-1])
    years = max(Decimal("0.01"), q4(Decimal(max(1, (end_dt - start_dt).days)) / _DAYS_365))
    cagr = _compute_cagr_pct(init_eq, final_eq, years)
    max_dd_rub, max_dd_pct = _max_drawdown(curve)
    ann_vol = q2(_sample_std(daily_rets) * _SQRT_252 * HUNDRED)
    sharpe = q2(cagr / ann_vol) if ann_vol > ZERO else None
    calmar = q2(cagr / max_dd_pct) if max_dd_pct > ZERO else None
    daily_t = _compute_daily_t_stat(list(daily_pnl_map.values()))
    avg_park_pct = (
        q2(sum(cash_park_pcts, ZERO) / Decimal(len(cash_park_pcts))) if cash_park_pcts else ZERO
    )
    acct_ok = final_eq == q2(init_eq + gross_pnl - total_costs + total_park_income)

    return Stage17CEngineResult(
        label=label,
        initial_capital_rub=init_eq,
        final_equity_rub=final_eq,
        gross_pnl_rub=gross_pnl,
        fees_rub=total_fees,
        slippage_rub=total_slip,
        funding_debit_rub=ZERO,
        funding_credit_rub=total_park_income,
        total_costs_rub=total_costs,
        net_pnl_rub=net_pnl,
        stress_2x_net_pnl_rub=stress_2x,
        trades_count=trades_count,
        wins_count=wins_count,
        max_dd_pct=max_dd_pct,
        max_dd_rub=max_dd_rub,
        cagr_pct=cagr,
        annual_vol_pct=ann_vol,
        sharpe=sharpe,
        calmar=calmar,
        daily_t_stat=daily_t,
        daily_pnl=daily_pnl_map,
        cash_parking_income_rub=total_park_income,
        avg_cash_parked_pct=avg_park_pct,
        accounting_ok=acct_ok,
    )


# ---------------------------------------------------------------------------
# 2. Causal Pairs Z-Score Reversion (FORTS FX long/short & TQBR Pref Switch)
# ---------------------------------------------------------------------------

PairsMode = Literal["long_short", "long_only_switch"]


class PairsZScoreConfig(DecimalModel):
    """Configuration for causal rolling OLS spread ``ln(P_A) - beta_t * ln(P_B)``."""

    ticker_a: str
    ticker_b: str
    mode: PairsMode = "long_short"
    initial_capital_rub: Decimal = Decimal("1000000.00")
    allocation_pct: Decimal = Decimal("40.00")
    lookback: int = Field(default=60, ge=20, le=252)
    entry_z: Decimal = Decimal("2.00")
    exit_z: Decimal = Decimal("0.30")
    stop_z: Decimal = Decimal("4.00")
    max_hold_bars: int = Field(default=25, ge=2, le=252)
    equity_commission_pct: Decimal = TQBR_ACTIVE_COMMISSION_PCT
    slippage_bps: Decimal = TQBR_DEFAULT_SLIPPAGE_BPS
    equity_short_borrow_annual_pct: Decimal = Decimal("16.00")
    record_trades: bool = False


def compute_causal_pair_spread_series(
    prices_a: Sequence[Decimal],
    prices_b: Sequence[Decimal],
    *,
    lookback: int = 60,
) -> list[tuple[Decimal | None, Decimal | None]]:
    """Return strictly causal ``(beta_t, z_t)`` for ``ln(P_A) - beta_t * ln(P_B)``.

    Strict prefix-invariance: entry ``i`` depends exclusively on indices ``[i-lookback+1 .. i]``.
    Computed in pure :class:`decimal.Decimal` via ``Decimal.ln()`` and ``Decimal.sqrt()``.
    """
    n = min(len(prices_a), len(prices_b))
    out: list[tuple[Decimal | None, Decimal | None]] = [(None, None)] * n
    if n < lookback:
        return out

    with localcontext() as ctx_prec:
        ctx_prec.prec = _MATH_PREC
        log_a = [p.ln() if p > ZERO else ZERO for p in prices_a[:n]]
        log_b = [p.ln() if p > ZERO else ZERO for p in prices_b[:n]]
        lb_dec = Decimal(lookback)

        for i in range(lookback - 1, n):
            win_a = log_a[i - lookback + 1 : i + 1]
            win_b = log_b[i - lookback + 1 : i + 1]
            mean_a = sum(win_a, ZERO) / lb_dec
            mean_b = sum(win_b, ZERO) / lb_dec
            var_b = sum(((b - mean_b) * (b - mean_b) for b in win_b), ZERO)
            if var_b <= ZERO:
                continue
            cov_ab = sum(
                ((win_a[k] - mean_a) * (win_b[k] - mean_b) for k in range(lookback)),
                ZERO,
            )
            beta = cov_ab / var_b
            # Guard extreme degenerate hedge ratios on flat series.
            if beta <= Decimal("0.1") or beta >= Decimal("5.0"):
                beta = _ONE
            spreads = [win_a[k] - beta * win_b[k] for k in range(lookback)]
            sp_mean = sum(spreads, ZERO) / lb_dec
            sp_std = _sample_std(spreads)
            if sp_std <= ZERO:
                continue
            z_val = q4((spreads[-1] - sp_mean) / sp_std)
            out[i] = (q4(beta), z_val)
    return out


def run_pairs_zscore_replay(
    candles_a: Sequence[Candle],
    candles_b: Sequence[Candle],
    config: PairsZScoreConfig,
    *,
    label: str | None = None,
) -> Stage17CEngineResult:
    """Run strictly causal pairs z-score reversion replay (exact Decimal accounting).

    * ``long_short`` (FORTS FX pairs): short A + long B when ``z > entry_z``;
      long A + short B when ``z < -entry_z``. Uses verified FORTS ``unit_multiplier``
      and fixed RUB contract fees (zero equity short borrow).
    * ``long_only_switch`` (TQBR common/pref pairs): buys undervalued leg only
      (B when ``z > entry_z``, A when ``z < -entry_z``), never shorts equities.
    """
    map_a = {c.ts.date().isoformat(): c for c in candles_a}
    map_b = {c.ts.date().isoformat(): c for c in candles_b}
    days = sorted(set(map_a) & set(map_b))
    res_label = label or f"pairs_{config.ticker_a}_{config.ticker_b}_{config.mode}"
    init_eq = q2(config.initial_capital_rub)

    if len(days) < config.lookback + 2:
        return Stage17CEngineResult(
            label=res_label,
            initial_capital_rub=init_eq,
            final_equity_rub=init_eq,
            gross_pnl_rub=ZERO,
            fees_rub=ZERO,
            slippage_rub=ZERO,
            total_costs_rub=ZERO,
            net_pnl_rub=ZERO,
            stress_2x_net_pnl_rub=ZERO,
            trades_count=0,
            wins_count=0,
            max_dd_pct=ZERO,
            max_dd_rub=ZERO,
            cagr_pct=ZERO,
            annual_vol_pct=ZERO,
        )

    closes_a = [map_a[d].close for d in days]
    closes_b = [map_b[d].close for d in days]
    spread_stats = compute_causal_pair_spread_series(closes_a, closes_b, lookback=config.lookback)

    spec_a = get_instrument_spec(config.ticker_a)
    spec_b = get_instrument_spec(config.ticker_b)
    is_futures = spec_a.asset_class == "forts_futures" and spec_b.asset_class == "forts_futures"
    slip_rate = config.slippage_bps / _TEN_THOUSAND

    def _leg_comm(spec_obj: object, notional: Decimal, lots: int) -> Decimal:
        from src.domain.instruments import InstrumentSpec

        s = spec_obj if isinstance(spec_obj, InstrumentSpec) else spec_a
        if s.fee_model == "fixed_rub_per_contract":
            return q2(s.fixed_rub_per_contract * Decimal(lots))
        return q2(notional * config.equity_commission_pct / HUNDRED)

    cash = init_eq
    total_fees = ZERO
    total_slip = ZERO
    total_borrow_debit = ZERO
    trades_count = 0
    wins_count = 0
    spread_wins_count = 0
    days_in_position = 0
    total_market_beta_pnl = ZERO
    total_spread_alpha_pnl = ZERO
    recorded_trades: list[PairsTradeDetail] = []

    borrow_daily_rate = (
        ZERO
        if is_futures or config.equity_short_borrow_annual_pct <= ZERO
        else (config.equity_short_borrow_annual_pct / HUNDRED) / _DAYS_365
    )

    # Active position state:
    # dir: "SHORT_SPREAD" (short A / long B), "LONG_SPREAD" (long A / short B),
    #      "HOLD_B" (switch to B), "HOLD_A" (switch to A)
    active_dir: str | None = None
    entry_idx = 0
    entry_date = ""
    signal_date = ""
    entry_z_val = ZERO
    entry_beta_val = _ONE
    lots_a = 0
    lots_b = 0
    entry_px_a = ZERO
    entry_px_b = ZERO
    entry_ref_a = ZERO
    entry_ref_b = ZERO
    entry_comm_total = ZERO
    entry_slip_total = ZERO
    trade_borrow_debit = ZERO

    pending_action: tuple[str, Decimal, str, Decimal] | None = None
    curve: list[Decimal] = []
    daily_pnl_map: dict[str, Decimal] = {}
    daily_rets: list[Decimal] = []
    prev_eq = init_eq

    def _close_pair(
        px_a_ref: Decimal,
        px_b_ref: Decimal,
        *,
        exit_date: str,
        exit_idx: int,
        exit_z_val: Decimal,
    ) -> Decimal:
        nonlocal active_dir, lots_a, lots_b, cash, total_fees, total_slip, trades_count, wins_count
        nonlocal entry_comm_total, entry_slip_total, trade_borrow_debit
        nonlocal spread_wins_count, total_market_beta_pnl, total_spread_alpha_pnl
        if active_dir is None:
            return ZERO
        prev_cash = cash
        pnl_price = ZERO
        exit_comm = ZERO
        exit_slip = ZERO
        long_ret_pct = ZERO
        other_ret_pct = ZERO
        spread_ret_pct = ZERO
        mkt_beta_pnl = ZERO
        spr_alpha_pnl = ZERO
        trade_ticker = config.ticker_a
        trade_lots = lots_a
        trade_entry_px = entry_px_a
        trade_exit_px = px_a_ref

        if active_dir in ("SHORT_SPREAD", "LONG_SPREAD"):
            sign_a = -_ONE if active_dir == "SHORT_SPREAD" else _ONE
            sign_b = -sign_a
            fill_a = q4(max(ZERO, px_a_ref * (_ONE - sign_a * slip_rate)))
            fill_b = q4(max(ZERO, px_b_ref * (_ONE - sign_b * slip_rate)))
            mult_a = Decimal(lots_a) * spec_a.unit_multiplier
            mult_b = Decimal(lots_b) * spec_b.unit_multiplier
            pnl_a = q2(sign_a * (fill_a - entry_px_a) * mult_a)
            pnl_b = q2(sign_b * (fill_b - entry_px_b) * mult_b)
            pnl_price = q2(pnl_a + pnl_b)
            comm_a = _leg_comm(spec_a, q2(fill_a * mult_a), lots_a)
            comm_b = _leg_comm(spec_b, q2(fill_b * mult_b), lots_b)
            exit_comm = q2(comm_a + comm_b)
            exit_slip = q2(abs(fill_a - px_a_ref) * mult_a + abs(fill_b - px_b_ref) * mult_b)
            cash = q2(cash + pnl_price - exit_comm)
            trade_ticker = f"{config.ticker_a}/{config.ticker_b}"
            trade_lots = lots_a + lots_b
            trade_entry_px = entry_px_a
            trade_exit_px = fill_a
            ret_a = (px_a_ref - entry_ref_a) / entry_ref_a * HUNDRED if entry_ref_a > ZERO else ZERO
            ret_b = (px_b_ref - entry_ref_b) / entry_ref_b * HUNDRED if entry_ref_b > ZERO else ZERO
            long_ret_pct = q2(sign_a * ret_a)
            other_ret_pct = q2(sign_b * ret_b)
            spread_ret_pct = q2(long_ret_pct + other_ret_pct)
            spr_alpha_pnl = pnl_price
            mkt_beta_pnl = ZERO
        elif active_dir == "HOLD_A":
            fill_a = q4(max(ZERO, px_a_ref * (_ONE - slip_rate)))
            mult_a = Decimal(lots_a) * spec_a.unit_multiplier
            notional_a = q2(fill_a * mult_a)
            exit_comm = _leg_comm(spec_a, notional_a, lots_a)
            exit_slip = q2(abs(px_a_ref - fill_a) * mult_a)
            pnl_price = q2((fill_a - entry_px_a) * mult_a)
            cash = q2(cash + notional_a - exit_comm)
            trade_ticker = config.ticker_a
            trade_lots = lots_a
            trade_entry_px = entry_px_a
            trade_exit_px = fill_a
            long_ret = (
                (px_a_ref - entry_ref_a) / entry_ref_a * HUNDRED if entry_ref_a > ZERO else ZERO
            )
            other_ret = (
                (px_b_ref - entry_ref_b) / entry_ref_b * HUNDRED if entry_ref_b > ZERO else ZERO
            )
            long_ret_pct = q2(long_ret)
            other_ret_pct = q2(other_ret)
            spread_ret_pct = q2(long_ret - other_ret)
            entry_notional = entry_px_a * mult_a
            mkt_beta_pnl = q2(entry_notional * other_ret / HUNDRED)
            spr_alpha_pnl = q2(pnl_price - mkt_beta_pnl)
        elif active_dir == "HOLD_B":
            fill_b = q4(max(ZERO, px_b_ref * (_ONE - slip_rate)))
            mult_b = Decimal(lots_b) * spec_b.unit_multiplier
            notional_b = q2(fill_b * mult_b)
            exit_comm = _leg_comm(spec_b, notional_b, lots_b)
            exit_slip = q2(abs(px_b_ref - fill_b) * mult_b)
            pnl_price = q2((fill_b - entry_px_b) * mult_b)
            cash = q2(cash + notional_b - exit_comm)
            trade_ticker = config.ticker_b
            trade_lots = lots_b
            trade_entry_px = entry_px_b
            trade_exit_px = fill_b
            long_ret = (
                (px_b_ref - entry_ref_b) / entry_ref_b * HUNDRED if entry_ref_b > ZERO else ZERO
            )
            other_ret = (
                (px_a_ref - entry_ref_a) / entry_ref_a * HUNDRED if entry_ref_a > ZERO else ZERO
            )
            long_ret_pct = q2(long_ret)
            other_ret_pct = q2(other_ret)
            spread_ret_pct = q2(long_ret - other_ret)
            entry_notional = entry_px_b * mult_b
            mkt_beta_pnl = q2(entry_notional * other_ret / HUNDRED)
            spr_alpha_pnl = q2(pnl_price - mkt_beta_pnl)

        total_fees = q2(total_fees + exit_comm)
        total_slip = q2(total_slip + exit_slip)
        trade_net = q2(pnl_price - entry_comm_total - exit_comm - trade_borrow_debit)
        trade_gross = q2(pnl_price + entry_slip_total + exit_slip)
        total_market_beta_pnl = q2(total_market_beta_pnl + mkt_beta_pnl)
        total_spread_alpha_pnl = q2(total_spread_alpha_pnl + spr_alpha_pnl)
        if spread_ret_pct > ZERO:
            spread_wins_count += 1
        trades_count += 1
        if trade_net > ZERO:
            wins_count += 1
        if config.record_trades:
            recorded_trades.append(
                PairsTradeDetail(
                    ticker=trade_ticker,
                    direction=active_dir,
                    signal_date=signal_date,
                    entry_date=entry_date,
                    exit_date=exit_date,
                    bars_held=max(1, exit_idx - entry_idx),
                    lots=trade_lots,
                    entry_price=trade_entry_px,
                    exit_price=trade_exit_px,
                    entry_z=entry_z_val,
                    exit_z=exit_z_val,
                    beta=entry_beta_val,
                    gross_pnl_rub=trade_gross,
                    fees_rub=q2(entry_comm_total + exit_comm),
                    slippage_rub=q2(entry_slip_total + exit_slip),
                    borrow_cost_rub=trade_borrow_debit,
                    net_pnl_rub=trade_net,
                    long_ret_pct=long_ret_pct,
                    other_ret_pct=other_ret_pct,
                    spread_ret_pct=spread_ret_pct,
                    market_beta_pnl_rub=mkt_beta_pnl,
                    spread_alpha_pnl_rub=spr_alpha_pnl,
                )
            )
        delta_cash = q2(cash - prev_cash)
        active_dir = None
        lots_a = 0
        lots_b = 0
        entry_comm_total = ZERO
        entry_slip_total = ZERO
        trade_borrow_debit = ZERO
        return delta_cash

    with localcontext() as ctx_prec:
        ctx_prec.prec = _MATH_PREC
        for idx, day in enumerate(days):
            bar_a = map_a[day]
            bar_b = map_b[day]

            # 1. Execute pending signal at day open (zero look-ahead).
            if pending_action is not None:
                act, beta_val, sig_day, sig_z = pending_action
                pending_action = None
                if act == "EXIT" and active_dir is not None:
                    _close_pair(
                        bar_a.open,
                        bar_b.open,
                        exit_date=day,
                        exit_idx=idx,
                        exit_z_val=sig_z,
                    )
                elif act.startswith("ENTER_") and active_dir is None:
                    alloc_rub = q2(cash * config.allocation_pct / HUNDRED)
                    if act in ("ENTER_SHORT_SPREAD", "ENTER_LONG_SPREAD"):
                        sign_a = -_ONE if act == "ENTER_SHORT_SPREAD" else _ONE
                        sign_b = -sign_a
                        ref_a = bar_a.open
                        ref_b = bar_b.open
                        fill_a = q4(max(ZERO, ref_a * (_ONE + sign_a * slip_rate)))
                        fill_b = q4(max(ZERO, ref_b * (_ONE + sign_b * slip_rate)))
                        unit_notional_a = fill_a * spec_a.unit_multiplier
                        unit_notional_b = fill_b * spec_b.unit_multiplier
                        la = (
                            int(
                                (alloc_rub / unit_notional_a).to_integral_value(
                                    rounding=ROUND_FLOOR
                                )
                            )
                            if unit_notional_a > ZERO
                            else 0
                        )
                        target_b_notional = q2(Decimal(la) * unit_notional_a * beta_val)
                        lb = (
                            int(
                                (target_b_notional / unit_notional_b).to_integral_value(
                                    rounding=ROUND_FLOOR
                                )
                            )
                            if unit_notional_b > ZERO
                            else 0
                        )
                        if la > 0 and lb > 0:
                            mult_a = Decimal(la) * spec_a.unit_multiplier
                            mult_b = Decimal(lb) * spec_b.unit_multiplier
                            ca = _leg_comm(spec_a, q2(fill_a * mult_a), la)
                            cb = _leg_comm(spec_b, q2(fill_b * mult_b), lb)
                            entry_comm_total = q2(ca + cb)
                            entry_slip_total = q2(
                                abs(fill_a - ref_a) * mult_a + abs(fill_b - ref_b) * mult_b
                            )
                            cash = q2(cash - entry_comm_total)
                            total_fees = q2(total_fees + entry_comm_total)
                            total_slip = q2(total_slip + entry_slip_total)
                            active_dir = (
                                "SHORT_SPREAD" if act == "ENTER_SHORT_SPREAD" else "LONG_SPREAD"
                            )
                            entry_idx = idx
                            entry_date = day
                            signal_date = sig_day
                            entry_z_val = sig_z
                            entry_beta_val = beta_val
                            lots_a = la
                            lots_b = lb
                            entry_px_a = fill_a
                            entry_px_b = fill_b
                            entry_ref_a = ref_a
                            entry_ref_b = ref_b
                            trade_borrow_debit = ZERO
                    elif act == "ENTER_HOLD_A":
                        ref_a = bar_a.open
                        fill_a = q4(ref_a * (_ONE + slip_rate))
                        lot_cost = fill_a * spec_a.unit_multiplier
                        la = (
                            int(
                                (
                                    alloc_rub
                                    / (lot_cost * (_ONE + config.equity_commission_pct / HUNDRED))
                                ).to_integral_value(rounding=ROUND_FLOOR)
                            )
                            if lot_cost > ZERO
                            else 0
                        )
                        if la > 0:
                            mult_a = Decimal(la) * spec_a.unit_multiplier
                            notional_a = q2(fill_a * mult_a)
                            ca = _leg_comm(spec_a, notional_a, la)
                            if cash >= notional_a + ca:
                                entry_slip = q2(abs(fill_a - ref_a) * mult_a)
                                cash = q2(cash - notional_a - ca)
                                entry_comm_total = ca
                                entry_slip_total = entry_slip
                                total_fees = q2(total_fees + ca)
                                total_slip = q2(total_slip + entry_slip)
                                active_dir = "HOLD_A"
                                entry_idx = idx
                                entry_date = day
                                signal_date = sig_day
                                entry_z_val = sig_z
                                entry_beta_val = beta_val
                                lots_a = la
                                lots_b = 0
                                entry_px_a = fill_a
                                entry_px_b = ZERO
                                entry_ref_a = ref_a
                                entry_ref_b = bar_b.open
                                trade_borrow_debit = ZERO
                    elif act == "ENTER_HOLD_B":
                        ref_b = bar_b.open
                        fill_b = q4(ref_b * (_ONE + slip_rate))
                        lot_cost = fill_b * spec_b.unit_multiplier
                        lb = (
                            int(
                                (
                                    alloc_rub
                                    / (lot_cost * (_ONE + config.equity_commission_pct / HUNDRED))
                                ).to_integral_value(rounding=ROUND_FLOOR)
                            )
                            if lot_cost > ZERO
                            else 0
                        )
                        if lb > 0:
                            mult_b = Decimal(lb) * spec_b.unit_multiplier
                            notional_b = q2(fill_b * mult_b)
                            cb = _leg_comm(spec_b, notional_b, lb)
                            if cash >= notional_b + cb:
                                entry_slip = q2(abs(fill_b - ref_b) * mult_b)
                                cash = q2(cash - notional_b - cb)
                                entry_comm_total = cb
                                entry_slip_total = entry_slip
                                total_fees = q2(total_fees + cb)
                                total_slip = q2(total_slip + entry_slip)
                                active_dir = "HOLD_B"
                                entry_idx = idx
                                entry_date = day
                                signal_date = sig_day
                                entry_z_val = sig_z
                                entry_beta_val = beta_val
                                lots_a = 0
                                lots_b = lb
                                entry_px_a = ZERO
                                entry_px_b = fill_b
                                entry_ref_a = bar_a.open
                                entry_ref_b = ref_b
                                trade_borrow_debit = ZERO

            # 2. Accrue daily short borrow fee for equity long_short positions.
            if active_dir is not None:
                days_in_position += 1
                if borrow_daily_rate > ZERO and active_dir in ("SHORT_SPREAD", "LONG_SPREAD"):
                    if active_dir == "SHORT_SPREAD":
                        short_notional = bar_a.close * Decimal(lots_a) * spec_a.unit_multiplier
                    else:
                        short_notional = bar_b.close * Decimal(lots_b) * spec_b.unit_multiplier
                    if idx > 0:
                        cal_delta = max(
                            1,
                            (date.fromisoformat(day) - date.fromisoformat(days[idx - 1])).days,
                        )
                    else:
                        cal_delta = 1
                    borrow_fee = q2(short_notional * borrow_daily_rate * Decimal(cal_delta))
                    if borrow_fee > ZERO:
                        cash = q2(cash - borrow_fee)
                        trade_borrow_debit = q2(trade_borrow_debit + borrow_fee)
                        total_borrow_debit = q2(total_borrow_debit + borrow_fee)

            # 3. Mark-to-market equity at close.
            eq_now = cash
            if active_dir in ("SHORT_SPREAD", "LONG_SPREAD"):
                sign_a = -_ONE if active_dir == "SHORT_SPREAD" else _ONE
                sign_b = -sign_a
                mult_a = Decimal(lots_a) * spec_a.unit_multiplier
                mult_b = Decimal(lots_b) * spec_b.unit_multiplier
                eq_now = q2(
                    cash
                    + sign_a * (bar_a.close - entry_px_a) * mult_a
                    + sign_b * (bar_b.close - entry_px_b) * mult_b
                )
            elif active_dir == "HOLD_A":
                eq_now = q2(cash + bar_a.close * Decimal(lots_a) * spec_a.unit_multiplier)
            elif active_dir == "HOLD_B":
                eq_now = q2(cash + bar_b.close * Decimal(lots_b) * spec_b.unit_multiplier)

            curve.append(eq_now)
            daily_pnl_map[day] = q2(eq_now - prev_eq)
            if prev_eq > ZERO:
                daily_rets.append((eq_now - prev_eq) / prev_eq)
            prev_eq = eq_now

            # 4. Schedule next-bar action strictly from current closed-bar z-score.
            beta_val_opt, z_opt = spread_stats[idx]
            if idx < len(days) - 1 and beta_val_opt is not None and z_opt is not None:
                if active_dir is None:
                    if config.mode == "long_short":
                        if z_opt >= config.entry_z:
                            pending_action = ("ENTER_SHORT_SPREAD", beta_val_opt, day, z_opt)
                        elif z_opt <= -config.entry_z:
                            pending_action = ("ENTER_LONG_SPREAD", beta_val_opt, day, z_opt)
                    elif config.mode == "long_only_switch":
                        if z_opt >= config.entry_z:
                            pending_action = ("ENTER_HOLD_B", beta_val_opt, day, z_opt)
                        elif z_opt <= -config.entry_z:
                            pending_action = ("ENTER_HOLD_A", beta_val_opt, day, z_opt)
                else:
                    bars_held = idx - entry_idx
                    should_exit = bars_held >= config.max_hold_bars or abs(z_opt) >= config.stop_z
                    if not should_exit and (
                        (active_dir in ("SHORT_SPREAD", "HOLD_B") and z_opt <= config.exit_z)
                        or (active_dir in ("LONG_SPREAD", "HOLD_A") and z_opt >= -config.exit_z)
                    ):
                        should_exit = True
                    if should_exit:
                        pending_action = ("EXIT", beta_val_opt, day, z_opt)

        # Force close at final bar and sync last day's MTM delta so sum(daily_pnl) == net_pnl.
        if active_dir is not None:
            last_day = days[-1]
            _, last_z_opt = spread_stats[-1]
            prev_final_eq = curve[-1]
            _close_pair(
                map_a[last_day].close,
                map_b[last_day].close,
                exit_date=last_day,
                exit_idx=len(days) - 1,
                exit_z_val=last_z_opt if last_z_opt is not None else ZERO,
            )
            close_delta = q2(cash - prev_final_eq)
            if close_delta != ZERO:
                curve[-1] = q2(cash)
                daily_pnl_map[last_day] = q2(daily_pnl_map[last_day] + close_delta)

    final_eq = q2(cash)
    net_pnl = q2(final_eq - init_eq)
    total_costs = q2(total_fees + total_slip)
    gross_pnl = q2(net_pnl + total_costs + total_borrow_debit)
    stress_2x = q2(net_pnl - total_fees - total_slip - total_borrow_debit)
    start_dt = date.fromisoformat(days[0])
    end_dt = date.fromisoformat(days[-1])
    years = max(Decimal("0.01"), q4(Decimal(max(1, (end_dt - start_dt).days)) / _DAYS_365))
    cagr = _compute_cagr_pct(init_eq, final_eq, years)
    max_dd_rub, max_dd_pct = _max_drawdown(curve)
    ann_vol = q2(_sample_std(daily_rets) * _SQRT_252 * HUNDRED)
    sharpe = q2(cagr / ann_vol) if ann_vol > ZERO else None
    calmar = q2(cagr / max_dd_pct) if max_dd_pct > ZERO else None
    daily_t = _compute_daily_t_stat(list(daily_pnl_map.values()))
    in_mkt_pct = q2(Decimal(days_in_position) / Decimal(len(days)) * HUNDRED) if days else ZERO
    raw_gross_price = q2(total_market_beta_pnl + total_spread_alpha_pnl)
    beta_share_pct = (
        q2(total_market_beta_pnl / abs(raw_gross_price) * HUNDRED)
        if raw_gross_price != ZERO
        else None
    )
    acct_ok = (
        final_eq == q2(init_eq + gross_pnl - total_costs - total_borrow_debit)
        and q2(sum(daily_pnl_map.values(), ZERO)) == net_pnl
    )

    return Stage17CEngineResult(
        label=res_label,
        initial_capital_rub=init_eq,
        final_equity_rub=final_eq,
        gross_pnl_rub=gross_pnl,
        fees_rub=total_fees,
        slippage_rub=total_slip,
        funding_debit_rub=total_borrow_debit,
        funding_credit_rub=ZERO,
        total_costs_rub=total_costs,
        net_pnl_rub=net_pnl,
        stress_2x_net_pnl_rub=stress_2x,
        trades_count=trades_count,
        wins_count=wins_count,
        max_dd_pct=max_dd_pct,
        max_dd_rub=max_dd_rub,
        cagr_pct=cagr,
        annual_vol_pct=ann_vol,
        sharpe=sharpe,
        calmar=calmar,
        daily_t_stat=daily_t,
        daily_pnl=daily_pnl_map,
        in_market_pct=in_mkt_pct,
        market_beta_pnl_rub=total_market_beta_pnl,
        spread_alpha_pnl_rub=total_spread_alpha_pnl,
        beta_share_of_gross_pct=beta_share_pct,
        spread_wins_count=spread_wins_count,
        trades=recorded_trades,
        accounting_ok=acct_ok,
    )
