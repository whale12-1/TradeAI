"""Offline unit tests for SQLite storage, DuckDB/Parquet store, and MOEX ISS parsing."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError, StatementError

from src.db.market_store import MarketStore
from src.db.sqlite import (
    BrokerProfile,
    PaperAccount,
    PaperPosition,
    PaperTrade,
    RiskSetting,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.models import Candle, Timeframe, compute_ema_series
from src.domain.universe import DEFAULT_TICKER_META
from src.market_data.moex import (
    MoexIssClient,
    parse_iss_candles,
    parse_iss_quotes,
    parse_iss_securities_meta,
)


def test_sqlite_schema_wal_exact_decimal_and_no_raw_token_column(tmp_path: Path) -> None:
    db_path = tmp_path / "tradecursor.db"
    engine = create_sqlite_engine(db_path)
    init_sqlite_db(engine)
    session_factory = make_session_factory(engine)

    with engine.connect() as conn:
        journal_mode: str = conn.execute(text("PRAGMA journal_mode")).scalar_one()
        foreign_keys: int = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
    assert str(journal_mode).lower() == "wal"
    assert foreign_keys == 1

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert {
        "paper_accounts",
        "paper_positions",
        "paper_trades",
        "risk_settings",
        "broker_profiles",
    }.issubset(tables)

    # Confirm broker_profiles stores only vault key reference, never a raw token column.
    broker_cols = {col["name"] for col in inspector.get_columns("broker_profiles")}
    assert "token_ref" in broker_cols
    assert "token" not in broker_cols
    assert "raw_token" not in broker_cols
    assert "api_token" not in broker_cols
    assert "secret" not in broker_cols

    with session_factory() as session:
        account = PaperAccount(
            id="paper-default",
            name="Paper Sandbox",
            currency="RUB",
            cash_rub=Decimal("1000000.00"),
            initial_cash_rub=Decimal("1000000.00"),
            commission_rate_pct=Decimal("0.05"),
        )
        pos = PaperPosition(
            account_id=account.id,
            ticker="SBER",
            quantity=100,
            lot_size=10,
            avg_price=Decimal("281.123456"),
        )
        trade = PaperTrade(
            account_id=account.id,
            ticker="SBER",
            side="buy",
            quantity=100,
            price=Decimal("281.123456"),
            commission_rub=Decimal("14.06"),
        )
        risk = RiskSetting(trading_halted=False, reason=None)
        profile = BrokerProfile(
            mode="tinvest_sandbox",
            label="T-Invest Sandbox",
            account_id="acc-123",
            token_ref="tinvest_sandbox_token",
            is_active=True,
        )
        session.add_all([account, pos, trade, risk, profile])
        session.commit()

    with session_factory() as session:
        loaded_pos = session.scalar(select(PaperPosition).where(PaperPosition.ticker == "SBER"))
        assert loaded_pos is not None
        assert isinstance(loaded_pos.avg_price, Decimal)
        assert loaded_pos.avg_price == Decimal("281.123456")

        raw_price: str = session.execute(
            text("SELECT avg_price FROM paper_positions WHERE ticker = 'SBER'")
        ).scalar_one()
        assert raw_price == "281.123456"

        # Unique constraint on (account_id, ticker)
        session.add(
            PaperPosition(
                account_id="paper-default",
                ticker="SBER",
                quantity=10,
                lot_size=10,
                avg_price=Decimal("282.00"),
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # ExactDecimal rejects raw Python float values.
        bad_float: Any = 7123.45
        session.add(
            PaperPosition(
                account_id="paper-default",
                ticker="LKOH",
                quantity=1,
                lot_size=1,
                avg_price=bad_float,
            )
        )
        with pytest.raises(StatementError) as exc_info:
            session.commit()
        assert isinstance(exc_info.value.orig, TypeError)
        session.rollback()

    engine.dispose()


def _make_daily_series(ticker: str, count: int, start_price: Decimal) -> list[Candle]:
    base_ts = datetime(2025, 1, 1, tzinfo=UTC)
    candles: list[Candle] = []
    for i in range(count):
        close = start_price + Decimal(i)
        candles.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=base_ts + timedelta(days=i),
                open=close - Decimal("0.50"),
                high=close + Decimal("1.00"),
                low=close - Decimal("1.00"),
                close=close,
                volume=Decimal(1000 + i),
            )
        )
    return candles


def test_market_store_missing_files_fallback(tmp_path: Path) -> None:
    store = MarketStore(tmp_path / "empty_market")
    assert store.get_candles("SBER", Timeframe.D1) == []
    assert store.get_latest_quotes_from_store() == {}
    stats = store.get_stats()
    assert stats["total_rows"] == 0
    assert stats["unique_tickers"] == 0
    assert stats["latest_ts"] is None


def test_market_store_upsert_dedupe_ema_and_quotes(tmp_path: Path) -> None:
    store = MarketStore(tmp_path / "market")
    sber = _make_daily_series("SBER", 60, Decimal("250.00"))
    lkoh = _make_daily_series("LKOH", 1, Decimal("7000.00"))

    inserted = store.upsert_candles(Timeframe.D1, [*sber, *lkoh])
    assert inserted == 61

    # Duplicate bar for SBER last day should overwrite existing close cleanly.
    updated_last = sber[-1].model_copy(update={"close": Decimal("320.00"), "volume": Decimal(9999)})
    store.upsert_candles(Timeframe.D1, [updated_last])

    all_sber = store.get_candles("sber", Timeframe.D1, limit=500)
    assert len(all_sber) == 60
    assert all_sber[-1].close == Decimal("320.00")
    assert all_sber[-1].volume == Decimal("9999")
    assert all_sber == sorted(all_sber, key=lambda c: c.ts)
    assert isinstance(all_sber[-1].close, Decimal)
    assert all_sber[18].ema20 is None
    assert all_sber[19].ema20 is not None
    assert all_sber[48].ema50 is None
    assert all_sber[49].ema50 is not None

    # EMA must be warmed over full history before trimming to limit.
    expected_ema20 = compute_ema_series([c.close for c in all_sber], 20)[-1]
    expected_ema50 = compute_ema_series([c.close for c in all_sber], 50)[-1]
    sliced = store.get_candles("SBER", Timeframe.D1, limit=5)
    assert len(sliced) == 5
    assert sliced[-1].ema20 == expected_ema20
    assert sliced[-1].ema50 == expected_ema50

    # start/end filter works as expected.
    mid_start = sber[10].ts
    mid_end = sber[14].ts
    ranged = store.get_candles("SBER", Timeframe.D1, limit=50, start=mid_start, end=mid_end)
    assert len(ranged) == 5
    assert ranged[0].ts == mid_start
    assert ranged[-1].ts == mid_end

    # Latest quotes window query computes exact Decimal change from last 2 daily bars.
    quotes = store.get_latest_quotes_from_store()
    assert set(quotes.keys()) == {"SBER", "LKOH"}
    sber_q = quotes["SBER"]
    assert sber_q.last_price == Decimal("320.00")
    assert sber_q.prev_close == Decimal("308.00")
    assert sber_q.change_abs == Decimal("12.00")
    assert sber_q.change_pct == Decimal("3.90")

    lkoh_q = quotes["LKOH"]
    assert lkoh_q.last_price == Decimal("7000.00")
    assert lkoh_q.prev_close is None
    assert lkoh_q.change_abs is None
    assert lkoh_q.change_pct is None

    # Store stats check.
    stats = store.get_stats()
    assert stats["rows_1d"] == 61
    assert stats["rows_1h"] == 0
    assert stats["total_rows"] == 61
    assert stats["unique_tickers"] == 2
    assert isinstance(stats["size_bytes_1d"], int) and stats["size_bytes_1d"] > 0


def test_parse_iss_candles_daily_hourly_and_index() -> None:
    d1_payload: dict[str, Any] = {
        "candles": {
            "columns": ["open", "close", "high", "low", "value", "volume", "begin", "end"],
            "data": [
                [
                    280.1,
                    281.5,
                    282.0,
                    279.8,
                    1000000.0,
                    4390,
                    "2026-01-12 00:00:00",
                    "2026-01-12 23:59:59",
                ],
                [
                    None,
                    282.0,
                    283.0,
                    280.0,
                    0,
                    0,
                    "2026-01-13 00:00:00",
                    "2026-01-13 23:59:59",
                ],
                [
                    278.0,
                    280.0,
                    280.5,
                    277.5,
                    900000.0,
                    None,
                    "2026-01-10 00:00:00",
                    "2026-01-10 23:59:59",
                ],
            ],
        }
    }
    parsed_d1 = parse_iss_candles(d1_payload, "sber", Timeframe.D1)
    assert len(parsed_d1) == 2
    assert parsed_d1[0].ts == datetime(2026, 1, 10, 0, 0, tzinfo=UTC)
    assert parsed_d1[0].volume == Decimal("0")
    assert parsed_d1[1].ticker == "SBER"
    assert parsed_d1[1].close == Decimal("281.50")
    assert isinstance(parsed_d1[1].open, Decimal)

    h1_payload: dict[str, Any] = {
        "candles": {
            "columns": ["open", "close", "high", "low", "value", "volume", "begin", "end"],
            "data": [
                [
                    2700.5,
                    2710.25,
                    2715.0,
                    2698.1,
                    50000000.0,
                    None,
                    "2026-01-12 10:00:00",
                    "2026-01-12 10:59:59",
                ]
            ],
        }
    }
    parsed_h1 = parse_iss_candles(h1_payload, "IMOEX", Timeframe.H1)
    assert len(parsed_h1) == 1
    # 10:00 MSK (UTC+3) -> 07:00 UTC
    assert parsed_h1[0].ts == datetime(2026, 1, 12, 7, 0, tzinfo=UTC)
    assert parsed_h1[0].volume == Decimal("0")


def test_parse_iss_quotes_and_metadata() -> None:
    tqbr_payload: dict[str, Any] = {
        "securities": {
            "columns": ["SECID", "SHORTNAME", "LOTSIZE", "PREVPRICE", "PREVLEGALCLOSEPRICE"],
            "data": [
                ["SBER", "Сбербанк", 10, 280.0, 280.0],
                ["T", "Т-Техно ао", 1, 3100.0, None],
            ],
        },
        "marketdata": {
            "columns": ["SECID", "LAST", "LCURRENTPRICE", "VOLTODAY", "VALTODAY", "SYSTIME"],
            "data": [
                ["SBER", 285.6, 285.5, 123456, 35000000, "2026-01-12 18:40:00"],
                ["T", None, 3131.0, 5000, 15600000, "2026-01-12 18:40:05"],
            ],
        },
    }
    meta_subset = {"SBER": DEFAULT_TICKER_META["SBER"], "T": DEFAULT_TICKER_META["T"]}
    quotes = parse_iss_quotes(tqbr_payload, meta_subset)
    assert quotes["SBER"].last_price == Decimal("285.60")
    assert quotes["SBER"].change_abs == Decimal("5.60")
    assert quotes["SBER"].change_pct == Decimal("2.00")
    assert quotes["SBER"].updated_at == datetime(2026, 1, 12, 15, 40, tzinfo=UTC)
    assert quotes["T"].last_price == Decimal("3131.00")
    assert quotes["T"].change_abs == Decimal("31.00")
    assert quotes["T"].change_pct == Decimal("1.00")

    sndx_payload: dict[str, Any] = {
        "securities": {
            "columns": ["SECID", "NAME"],
            "data": [["IMOEX", "Индекс МосБиржи"]],
        },
        "marketdata": {
            "columns": ["SECID", "CURRENTVALUE", "LASTVALUE", "VALTODAY", "SYSTIME"],
            "data": [["IMOEX", 2850.5, 2800.0, 999999999, "2026-01-12 18:50:00"]],
        },
    }
    idx_quotes = parse_iss_quotes(sndx_payload, {"IMOEX": DEFAULT_TICKER_META["IMOEX"]})
    assert idx_quotes["IMOEX"].is_index is True
    assert idx_quotes["IMOEX"].last_price == Decimal("2850.50")
    assert idx_quotes["IMOEX"].prev_close == Decimal("2800.00")
    assert idx_quotes["IMOEX"].change_abs == Decimal("50.50")
    assert idx_quotes["IMOEX"].volume == Decimal("999999999")

    meta_merged = parse_iss_securities_meta(
        {
            "securities": {
                "columns": ["SECID", "SHORTNAME", "LOTSIZE"],
                "data": [["SBER", "Сбербанк", 100], ["NEWCO", "Новая Комп", 5]],
            }
        }
    )
    assert meta_merged["SBER"].name == "Сбербанк"
    assert meta_merged["SBER"].lot_size == 100
    assert meta_merged["NEWCO"].lot_size == 5
    assert meta_merged["NEWCO"].name == "Новая Комп"


@pytest.mark.asyncio
async def test_moex_client_pagination_with_mock_transport() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        start = int(request.url.params.get("start", "0"))
        calls.append((request.url.path, str(start)))
        if start == 0:
            rows = [
                [
                    100 + i,
                    101 + i,
                    102 + i,
                    99 + i,
                    1000,
                    10,
                    (datetime(2024, 1, 1) + timedelta(days=i)).strftime("%Y-%m-%d 00:00:00"),
                    (datetime(2024, 1, 1) + timedelta(days=i)).strftime("%Y-%m-%d 23:59:59"),
                ]
                for i in range(500)
            ]
        else:
            rows = [
                [
                    600 + i,
                    601 + i,
                    602 + i,
                    599 + i,
                    1000,
                    10,
                    (datetime(2024, 1, 1) + timedelta(days=500 + i)).strftime("%Y-%m-%d 00:00:00"),
                    (datetime(2024, 1, 1) + timedelta(days=500 + i)).strftime("%Y-%m-%d 23:59:59"),
                ]
                for i in range(2)
            ]
        return httpx.Response(
            200,
            json={
                "candles": {
                    "columns": ["open", "close", "high", "low", "value", "volume", "begin", "end"],
                    "data": rows,
                }
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = MoexIssClient(client=http_client)
        candles = await client.fetch_candles(
            "SBER",
            Timeframe.D1,
            date(2024, 1, 1),
            date(2025, 6, 1),
        )
        assert len(candles) == 502
        assert calls == [
            ("/iss/engines/stock/markets/shares/boards/TQBR/securities/SBER/candles.json", "0"),
            ("/iss/engines/stock/markets/shares/boards/TQBR/securities/SBER/candles.json", "500"),
        ]

        # IMOEX routes to SNDX index endpoint.
        await client.fetch_candles("IMOEX", Timeframe.D1, date(2025, 1, 1), date(2025, 1, 5))
        assert calls[-1][0].endswith(
            "/engines/stock/markets/index/boards/SNDX/securities/IMOEX/candles.json"
        )
