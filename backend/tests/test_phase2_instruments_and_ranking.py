"""Phase 2 tests: InstrumentSpec, FORTS fees, 4h resampling, overnight gaps, limits, ranking."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from src.bots.evaluator import GateConfig, ReplayConfig, run_strategy_replay
from src.bots.runner import BotRunnerService
from src.bots.search import (
    BotSearchRequest,
    CandidateParams,
    CandidateResult,
    candidate_rank_key,
    resolve_embargo_bars,
)
from src.bots.strategies import BarContext, BotStrategy, Signal
from src.db.bot_store import BotCandidateRecord, BotSearchRunRecord, init_bot_db
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory, utc_now
from src.domain.instruments import FORTS_INSTRUMENT_SPECS, get_instrument_spec
from src.domain.models import ZERO, Candle, Timeframe, q2


class _OnceSignalStrategy(BotStrategy):
    id = "test_once"
    name_ru = "Test Once"
    description_ru = "Emits LONG on configured bar indices."

    def __init__(self, bars: set[int]) -> None:
        self._bars = bars

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.idx in self._bars:
            return Signal(direction="LONG", reason="test")
        return None


def _make_ctx(
    idx: int,
    ts: datetime,
    ticker: str,
    timeframe: Timeframe,
    o: str,
    h: str,
    lo: str,
    c: str,
    *,
    atr: str = "1.00",
) -> BarContext:
    bar = Candle(
        ticker=ticker,
        timeframe=timeframe,
        ts=ts,
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(lo),
        close=Decimal(c),
        volume=Decimal("1000"),
    )
    return BarContext(
        ticker=ticker,
        timeframe=timeframe,
        idx=idx,
        ts=ts,
        bar=bar,
        session="main",
        bars_in_session=idx + 1,
        atr=Decimal(atr),
    )


def test_forts_instrument_specs_point_value_and_fees() -> None:
    cny = get_instrument_spec("CNYRUBF")
    assert cny.asset_class == "forts_futures"
    assert cny.fee_model == "fixed_rub_per_contract"
    assert cny.price_step == Decimal("0.001")
    assert cny.step_price == Decimal("1.0")
    assert cny.point_value == Decimal("1000")
    assert cny.leg_commission_rub(Decimal("12396.00"), 5) == Decimal("10.00")

    imoexf = FORTS_INSTRUMENT_SPECS["IMOEXF"]
    assert imoexf.point_value == Decimal("10")
    assert imoexf.leg_commission_rub(Decimal("21765.00"), 3) == Decimal("9.00")

    usd = FORTS_INSTRUMENT_SPECS["USDRUBF"]
    assert usd.point_value == Decimal("1000")

    gld = FORTS_INSTRUMENT_SPECS["GLDRUBF"]
    assert gld.point_value == Decimal("1")

    sber = get_instrument_spec("SBER")
    assert sber.asset_class == "moex_equity"
    assert sber.fee_model == "percent_notional"
    assert sber.point_value == Decimal("1")
    assert sber.leg_commission_rub(Decimal("100000.00"), 10) == Decimal("50.00")


def test_forts_replay_uses_point_value_and_fixed_contract_fee() -> None:
    t0 = datetime(2026, 12, 16, 7, 0, tzinfo=UTC)
    ctxs = [
        _make_ctx(
            0, t0, "IMOEXF", Timeframe.H1, "2000.0", "2005.0", "1995.0", "2000.0", atr="10.0"
        ),
        _make_ctx(
            1,
            t0 + timedelta(hours=1),
            "IMOEXF",
            Timeframe.H1,
            "2000.0",
            "2040.0",
            "1999.0",
            "2035.0",
            atr="10.0",
        ),
        _make_ctx(
            2,
            t0 + timedelta(hours=2),
            "IMOEXF",
            Timeframe.H1,
            "2035.0",
            "2040.0",
            "2030.0",
            "2035.0",
            atr="10.0",
        ),
    ]
    cfg = ReplayConfig(
        ticker="IMOEXF",
        timeframe=Timeframe.H1,
        initial_capital_rub=Decimal("500000.00"),
        risk_per_trade_pct=Decimal("1.00"),
        tp_atr_mult=Decimal("3.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=5,
        base_slippage_pct=ZERO,
    )
    res = run_strategy_replay(
        [],
        _OnceSignalStrategy({0}),
        cfg,
        use_gates=False,
        gate_config=GateConfig(base_spread_bps=Decimal("0.01")),
        contexts=ctxs,
    )
    assert res.asset_class == "forts_futures"
    assert res.fee_model == "fixed_rub_per_contract"
    assert res.trades_count == 1
    trade = res.trades[0]
    # IMOEXF point_value = 10, fixed fee = 3 RUB/contract/side -> 6 RUB round-trip per contract.
    assert trade.commission_rub == q2(Decimal(trade.lots) * Decimal("6.00"))
    # Exact accounting identity.
    assert res.final_equity_rub == q2(res.initial_capital_rub + res.net_pnl_rub)
    assert res.net_pnl_rub == q2(
        res.gross_pnl_rub - res.fees_rub - res.slippage_rub - res.funding_rub
    )


def test_overnight_gap_stop_fills_at_open_and_accrues_funding() -> None:
    day1 = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    day2 = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    ctxs = [
        _make_ctx(0, day1, "SBER", Timeframe.D1, "100.00", "101.00", "99.00", "100.00", atr="2.00"),
        _make_ctx(1, day2, "SBER", Timeframe.D1, "100.00", "102.00", "99.00", "101.00", atr="2.00"),
        # Opening gap well below SL (96.00): must fill at open=90.00 (+ slippage), NOT 96.00!
        _make_ctx(
            2,
            day2 + timedelta(days=1),
            "SBER",
            Timeframe.D1,
            "90.00",
            "95.00",
            "89.00",
            "92.00",
            atr="2.00",
        ),
    ]
    cfg = ReplayConfig(
        ticker="SBER",
        timeframe=Timeframe.D1,
        initial_capital_rub=Decimal("1000000.00"),
        risk_per_trade_pct=Decimal("1.00"),
        tp_atr_mult=Decimal("4.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=10,
        base_slippage_pct=ZERO,
        overnight_funding_bps_per_day=Decimal("5.00"),
    )
    res = run_strategy_replay(
        [],
        _OnceSignalStrategy({0}),
        cfg,
        use_gates=False,
        gate_config=GateConfig(base_spread_bps=Decimal("0.01")),
        contexts=ctxs,
    )
    assert res.allow_overnight is True
    assert res.trades_count == 1
    trade = res.trades[0]
    assert trade.exit_reason == "SL"
    # Honest gap fill: exit price near 90.00 (actually below 90 due to adverse slippage).
    assert trade.exit_price <= Decimal("90.00")
    assert trade.funding_cost_rub > ZERO
    assert res.funding_rub == trade.funding_cost_rub
    assert res.final_equity_rub == q2(res.initial_capital_rub + res.net_pnl_rub)
    assert res.net_pnl_rub == q2(
        res.gross_pnl_rub - res.fees_rub - res.slippage_rub - res.funding_rub
    )


def test_conservative_limit_fill_requires_one_price_step_through() -> None:
    t0 = datetime(2026, 12, 16, 7, 0, tzinfo=UTC)
    # Signal closes at 100.00; limit_offset_atr=0 -> limit_price=100.00; SBER price_step=0.01.
    # Bar 1 barely touches 100.00 -> MUST NOT FILL.
    ctxs_touch = [
        _make_ctx(0, t0, "SBER", Timeframe.H1, "99.50", "100.50", "99.00", "100.00", atr="1.00"),
        _make_ctx(
            1,
            t0 + timedelta(hours=1),
            "SBER",
            Timeframe.H1,
            "100.20",
            "101.00",
            "100.00",
            "100.80",
            atr="1.00",
        ),
    ]
    cfg = ReplayConfig(
        ticker="SBER",
        timeframe=Timeframe.H1,
        execution_mode="limit_pullback",
        limit_offset_atr=ZERO,
        tp_atr_mult=Decimal("2.0"),
        sl_atr_mult=Decimal("1.0"),
        time_exit_bars=5,
        base_slippage_pct=ZERO,
    )
    res_touch = run_strategy_replay(
        [], _OnceSignalStrategy({0}), cfg, use_gates=False, contexts=ctxs_touch
    )
    assert res_touch.trades_count == 0
    assert res_touch.unfilled_limit_orders == 1

    # Bar 1 trades through 100.00 - 0.01 = 99.99 -> FILLS conservatively!
    ctxs_cross = [
        _make_ctx(0, t0, "SBER", Timeframe.H1, "99.50", "100.50", "99.00", "100.00", atr="1.00"),
        _make_ctx(
            1,
            t0 + timedelta(hours=1),
            "SBER",
            Timeframe.H1,
            "100.20",
            "101.00",
            "99.99",
            "100.80",
            atr="1.00",
        ),
    ]
    res_cross = run_strategy_replay(
        [], _OnceSignalStrategy({0}), cfg, use_gates=False, contexts=ctxs_cross
    )
    assert res_cross.trades_count == 1
    assert res_cross.unfilled_limit_orders == 0
    assert res_cross.trades[0].entry_price == Decimal("100.00")


def test_market_store_4h_resampling_causal_msk_aligned(tmp_path: Path) -> None:
    store = MarketStore(tmp_path / "market")
    # 05:00..08:00 UTC = 08:00..11:00 MSK -> same 4h bucket [08:00..12:00 MSK) = 05:00 UTC.
    candles = [
        Candle(
            ticker="SBER",
            timeframe=Timeframe.H1,
            ts=datetime(2026, 12, 16, 5, 0, tzinfo=UTC),
            open=Decimal("100"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=Decimal("101"),
            volume=Decimal("10"),
        ),
        Candle(
            ticker="SBER",
            timeframe=Timeframe.H1,
            ts=datetime(2026, 12, 16, 6, 0, tzinfo=UTC),
            open=Decimal("101"),
            high=Decimal("105"),
            low=Decimal("100"),
            close=Decimal("104"),
            volume=Decimal("20"),
        ),
        Candle(
            ticker="SBER",
            timeframe=Timeframe.H1,
            ts=datetime(2026, 12, 16, 9, 0, tzinfo=UTC),  # 12:00 MSK -> next 4h bucket
            open=Decimal("104"),
            high=Decimal("106"),
            low=Decimal("103"),
            close=Decimal("105"),
            volume=Decimal("30"),
        ),
    ]
    store.upsert_candles(Timeframe.H1, candles)
    h4 = store.get_candles("SBER", Timeframe.H4, limit=10)
    assert len(h4) == 2
    assert h4[0].timeframe == Timeframe.H4
    assert h4[0].open == Decimal("100")
    assert h4[0].high == Decimal("105")
    assert h4[0].low == Decimal("99")
    assert h4[0].close == Decimal("104")
    assert h4[0].volume == Decimal("30")
    assert h4[1].open == Decimal("104")
    assert h4[1].volume == Decimal("30")


def test_candidate_ranking_prioritizes_live_oos_and_embargo_auto() -> None:
    def _cand(
        cid: str,
        *,
        passes_filters: bool,
        oos_trades: int,
        stress_2x_positive: bool,
        cost_dominated: bool,
        score: str,
    ) -> CandidateResult:
        return CandidateResult(
            candidate_id=cid,
            ticker="SBER",
            timeframe=Timeframe.H4,
            params=CandidateParams(
                strategy_id="orb_rvol",
                tp_atr_mult=Decimal("3.0"),
                sl_atr_mult=Decimal("1.5"),
                time_exit_bars=10,
            ),
            verdict="CANDIDATE_WATCH",
            verdict_reason_ru="test",
            composite_score=Decimal(score),
            passes_filters=passes_filters,
            oos_trades=oos_trades,
            stress_2x_positive=stress_2x_positive,
            cost_dominated=cost_dominated,
        )

    zero_trade = _cand(
        "c_zero",
        passes_filters=False,
        oos_trades=0,
        stress_2x_positive=False,
        cost_dominated=False,
        score="99.00",
    )
    active_cost_dom = _cand(
        "c_cost",
        passes_filters=False,
        oos_trades=10,
        stress_2x_positive=False,
        cost_dominated=True,
        score="10.00",
    )
    active_ok = _cand(
        "c_active",
        passes_filters=False,
        oos_trades=12,
        stress_2x_positive=True,
        cost_dominated=False,
        score="-5.00",
    )
    best_passed = _cand(
        "c_best",
        passes_filters=True,
        oos_trades=15,
        stress_2x_positive=True,
        cost_dominated=False,
        score="1.00",
    )
    ranked = sorted([zero_trade, active_cost_dom, active_ok, best_passed], key=candidate_rank_key)
    assert [c.candidate_id for c in ranked] == ["c_best", "c_active", "c_cost", "c_zero"]

    # Auto embargo for 1d/4h matches max_time_exit_bars (min 5), explicit is preserved.
    assert resolve_embargo_bars(Timeframe.D1, 10, 20, explicit=False) == 10
    assert resolve_embargo_bars(Timeframe.D1, 2, 20, explicit=False) == 5
    assert resolve_embargo_bars(Timeframe.H4, 24, 20, explicit=False) == 24
    assert resolve_embargo_bars(Timeframe.D1, 10, 20, explicit=True) == 20


def test_runner_loads_candidates_in_canonical_rank_order(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "state.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    sf = make_session_factory(engine)
    store = MarketStore(tmp_path / "market")
    service = BotRunnerService(session_factory=sf, market_store=store)
    now = utc_now()

    zero = CandidateResult(
        candidate_id="cand_zero",
        ticker="SBER",
        timeframe=Timeframe.H1,
        params=CandidateParams(
            strategy_id="orb_rvol",
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("1.5"),
            time_exit_bars=8,
        ),
        verdict="CANDIDATE_WATCH",
        verdict_reason_ru="0 trades",
        composite_score=Decimal("50.00"),
        passes_filters=False,
        oos_trades=0,
        stress_2x_positive=False,
        cost_dominated=False,
    )
    live = CandidateResult(
        candidate_id="cand_live",
        ticker="SBER",
        timeframe=Timeframe.H1,
        params=CandidateParams(
            strategy_id="orb_rvol",
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("1.5"),
            time_exit_bars=8,
        ),
        verdict="PROMOTED_SHADOW",
        verdict_reason_ru="live trades",
        composite_score=Decimal("5.00"),
        passes_filters=True,
        oos_trades=12,
        stress_2x_positive=True,
        cost_dominated=False,
    )
    with sf() as session:
        session.add(
            BotSearchRunRecord(
                id="search_rank_test",
                status="COMPLETED",
                request_json=BotSearchRequest().model_dump_json(),
                summary_json="{}",
                created_at=now,
            )
        )
        for c in (zero, live):
            session.add(
                BotCandidateRecord(
                    id=c.candidate_id,
                    run_id="search_rank_test",
                    strategy_id=c.params.strategy_id,
                    ticker=c.ticker,
                    timeframe=c.timeframe.value,
                    verdict=c.verdict,
                    composite_score=c.composite_score,
                    oos_net_pnl_rub=ZERO,
                    cost_dominated=c.cost_dominated,
                    oos_max_dd_pct=ZERO,
                    stability_pct=ZERO,
                    verdict_reason_ru=c.verdict_reason_ru,
                    payload_json=c.model_dump_json(),
                    passes_filters=c.passes_filters,
                    created_at=now,
                )
            )
        session.commit()

    loaded = service.get_search_run("search_rank_test")
    assert [row["candidate_id"] for row in loaded["candidates"]] == ["cand_live", "cand_zero"]
