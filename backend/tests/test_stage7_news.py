"""Offline unit and integration tests for Stage 7 MOEX News Radar engine."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import Candle, Timeframe
from src.domain.universe import ALL_UNIVERSE_TICKERS
from src.news.classifier import classify_news, classify_with_optional_llm
from src.news.processor import (
    build_dedup_key,
    compute_similarity,
    extract_tickers,
    is_duplicate_news,
    normalize_text,
)
from src.news.sources import (
    BUILTIN_SOURCES,
    RawNewsItem,
    fetch_source,
    normalize_telegram_channel,
    parse_moex_sitenews_json,
    parse_rss_or_atom,
    parse_telegram_web_html,
    validate_news_source_url,
)
from src.services.news_radar import NewsItemView, NewsRadarService


def _make_service(
    *,
    market_store: MarketStore | None = None,
    on_new_item: object | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
    moex_base_url: str | None = None,
) -> NewsRadarService:
    engine = create_sqlite_engine(Path(":memory:"))
    init_sqlite_db(engine)
    factory = make_session_factory(engine)
    return NewsRadarService(
        factory,
        market_store=market_store,
        moex_base_url=moex_base_url,
        on_new_item=on_new_item,  # type: ignore[arg-type]
        http_transport=http_transport,
        resolve_dns_on_add=False,
    )


def test_parse_moex_sitenews_json() -> None:
    payload = {
        "sitenews": {
            "columns": ["id", "tag", "title", "published_at", "modified_at", "body"],
            "data": [
                [
                    123456,
                    "site",
                    "Сбербанк раскрыл <b>отчетность</b>",
                    "2026-04-01 12:30:00",
                    "2026-04-01 12:35:00",
                    "<p>Чистая прибыль выросла &amp; обновила рекорд.</p>",
                ],
                [
                    123457,
                    "site",
                    "",
                    "2026-04-01 12:40:00",
                    "2026-04-01 12:40:00",
                    "Empty title should be skipped",
                ],
            ],
        }
    }
    items = parse_moex_sitenews_json(payload, source_name="MOEX ISS")
    assert len(items) == 1
    item = items[0]
    assert item.title == "Сбербанк раскрыл отчетность"
    assert item.summary == "Чистая прибыль выросла & обновила рекорд."
    assert item.url == "https://www.moex.com/n123456"
    assert item.source_name == "MOEX ISS"
    # MSK 12:30:00 -> UTC 09:30:00
    assert item.ts_published_utc == datetime(2026, 4, 1, 9, 30, tzinfo=UTC)


def test_parse_rss2_and_strips_dtd() -> None:
    xml_text = """<?xml version="1.0" encoding="UTF-8"?>
    <!DOCTYPE rss [
      <!ENTITY xxe "evil">
    ]>
    <rss version="2.0">
      <channel>
        <title>ЦБ РФ</title>
        <item>
          <title>Банк России повысил ключевую ставку</title>
          <link>https://www.cbr.ru/press/PR/?file=123</link>
          <description><![CDATA[
            <p>Совет директоров принял решение &mdash; повысить ставку.</p>
          ]]></description>
          <pubDate>Wed, 01 Apr 2026 10:30:00 GMT</pubDate>
        </item>
      </channel>
    </rss>
    """
    items = parse_rss_or_atom(xml_text, source_name="ЦБ РФ")
    assert len(items) == 1
    assert items[0].title == "Банк России повысил ключевую ставку"
    assert "повысить ставку" in items[0].summary
    assert items[0].url == "https://www.cbr.ru/press/PR/?file=123"
    assert items[0].ts_published_utc == datetime(2026, 4, 1, 10, 30, tzinfo=UTC)


def test_parse_atom_feed() -> None:
    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>e-disclosure</title>
      <entry>
        <title>Полюс опубликовал отчетность МСФО</title>
        <link rel="self" href="https://www.e-disclosure.ru/self/1"/>
        <link rel="alternate" href="https://www.e-disclosure.ru/event/1"/>
        <summary type="html">&lt;b&gt;Рекордная&lt;/b&gt; выручка за год.</summary>
        <published>2026-04-01T14:15:00Z</published>
      </entry>
    </feed>
    """
    items = parse_rss_or_atom(atom_xml, source_name="ЦРКИ")
    assert len(items) == 1
    assert items[0].title == "Полюс опубликовал отчетность МСФО"
    assert items[0].summary == "Рекордная выручка за год."
    assert items[0].url == "https://www.e-disclosure.ru/event/1"
    assert items[0].ts_published_utc == datetime(2026, 4, 1, 14, 15, tzinfo=UTC)


def test_parse_telegram_web_html() -> None:
    html_text = """
    <html><body>
      <div class="tgme_widget_message_wrap">
        <div class="tgme_widget_message text_not_supported_wrap" data-post="market_pulse/42">
          <div class="tgme_widget_message_text js-message_text" dir="auto">
            Сбербанк рекомендовал дивиденды 35,2 руб. на акцию.<br/>Доходность выше ожиданий рынка.
          </div>
          <div class="tgme_widget_message_footer">
            <a class="tgme_widget_message_date" href="https://t.me/market_pulse/42">
              <time datetime="2026-04-01T15:00:00+03:00">15:00</time>
            </a>
          </div>
        </div>
      </div>
    </body></html>
    """
    items = parse_telegram_web_html(
        html_text, channel="market_pulse", source_name="t.me/market_pulse"
    )
    assert len(items) == 1
    assert items[0].title == "Сбербанк рекомендовал дивиденды 35,2 руб. на акцию."
    assert "Доходность выше ожиданий" in items[0].summary
    assert items[0].url == "https://t.me/market_pulse/42"
    assert items[0].ts_published_utc == datetime(2026, 4, 1, 12, 0, tzinfo=UTC)


def test_ssrf_validator_and_telegram_normalization() -> None:
    blocked_urls = [
        ("http://127.0.0.1/rss", "rss"),
        ("http://localhost/feed", "rss"),
        ("http://sub.localhost/feed", "rss"),
        ("http://192.168.1.1/rss", "rss"),
        ("http://169.254.169.254/latest/meta-data", "rss"),
        ("http://0.0.0.0/rss", "rss"),
        ("http://[::1]/rss", "rss"),
        ("file:///etc/passwd", "rss"),
        ("ftp://example.com/feed", "rss"),
        ("https://user:pass@example.com/rss", "rss"),
    ]
    for bad_url, stype in blocked_urls:
        with pytest.raises(ValueError):
            validate_news_source_url(bad_url, stype, resolve_dns=False)

    assert validate_news_source_url("https://example.com/rss", "rss", resolve_dns=False) == (
        "https://example.com/rss"
    )
    assert validate_news_source_url("t.me/durov", "telegram_web", resolve_dns=False) == (
        "https://t.me/s/durov"
    )
    assert validate_news_source_url("@market_pulse", "telegram_web", resolve_dns=False) == (
        "https://t.me/s/market_pulse"
    )
    slug, norm = normalize_telegram_channel("https://t.me/s/cbr_official")
    assert slug == "cbr_official"
    assert norm == "https://t.me/s/cbr_official"

    with pytest.raises(ValueError):
        normalize_telegram_channel("https://evil.example/channel")
    with pytest.raises(ValueError):
        normalize_telegram_channel("ab")


def test_ticker_alias_extraction_and_no_false_t_positive() -> None:
    assert "SBER" in extract_tickers("Сбербанк рекомендовал рекордные дивиденды")
    assert "T" in extract_tickers("Т-Технологии увеличили выручку по МСФО")
    assert "T" in extract_tickers("Т-Банк запустил новый сервис")
    assert "T" in extract_tickers("Аналитики повысили прогноз по $T")
    assert "PLZL" in extract_tickers("Полюс обновил максимум добычи золота")

    macro_tickers = extract_tickers("ЦБ РФ повысил ключевую ставку до 22%")
    assert "MACRO" in macro_tickers
    assert "IMOEXF" in macro_tickers

    # Must NOT match ordinary words containing letter T/Т.
    assert "T" not in extract_tickers("The market turned tighter today after report")
    assert "T" not in extract_tickers("Торги открылись в плюсе, тренд устойчивый")

    # Verify all 25 universe instruments have alias rules and match their cashtag.
    for ticker in ALL_UNIVERSE_TICKERS:
        extracted = extract_tickers(f"Обзор рынка: инструмент ${ticker} показал волатильность")
        assert ticker in extracted, f"Expected ticker {ticker} in {extracted}"


def test_normalization_similarity_and_dedup() -> None:
    raw_a = "Сбербанк рекомендовал дивиденды 35,2 руб.! https://t.me/sber/1 #SBER"
    raw_b = "Сбербанк рекомендовал дивиденды 35,2 руб. по итогам года!"
    norm_a = normalize_text(raw_a)
    assert "http" not in norm_a
    assert "#sber" not in norm_a
    assert compute_similarity(raw_a, raw_b) >= 0.55
    assert len(build_dedup_key(norm_a)) == 24

    ts = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)
    assert is_duplicate_news(
        "Сбербанк рекомендовал дивиденды 35,2 руб. на акцию",
        "Совет директоров рекомендовал рекордную выплату",
        ["SBER"],
        ts,
        "Сбербанк рекомендовал дивиденды 35,2 руб. на акцию",
        "Подробности решения наблюдательного совета Сбербанка",
        ["SBER"],
        ts + timedelta(minutes=25),
    )
    # Outside 6-hour window -> not duplicate.
    assert not is_duplicate_news(
        "Сбербанк рекомендовал дивиденды 35,2 руб. на акцию",
        "Выплата по итогам года",
        ["SBER"],
        ts,
        "Сбербанк рекомендовал дивиденды 35,2 руб. на акцию",
        "Выплата по итогам года",
        ["SBER"],
        ts + timedelta(hours=7),
    )


def test_classifier_accuracy_and_optional_llm() -> None:
    div_pos = classify_news("Сбербанк рекомендовал рекордные дивиденды 35,2 руб. на акцию")
    assert div_pos.category == "DIVIDENDS"
    assert div_pos.sentiment == "POSITIVE"
    assert div_pos.shock_level == "HIGH"
    assert div_pos.classified_by == "rules"
    assert div_pos.trigger_phrases

    div_cancel = classify_news("Совет директоров рекомендовал отменить дивиденды за год")
    assert div_cancel.category == "DIVIDENDS"
    assert div_cancel.sentiment == "NEGATIVE"
    assert div_cancel.shock_level == "HIGH"

    cbr_hike = classify_news("Банк России повысил ключевую ставку на фоне ускорения инфляции")
    assert cbr_hike.category == "CBR_MACRO"
    assert cbr_hike.sentiment == "NEGATIVE"
    assert cbr_hike.shock_level == "HIGH"

    cbr_cut = classify_news("ЦБ РФ снизил ключевую ставку на фоне замедления инфляции")
    assert cbr_cut.category == "CBR_MACRO"
    assert cbr_cut.sentiment == "POSITIVE"
    assert cbr_cut.shock_level == "HIGH"

    earnings = classify_news("Т-Технологии увеличили чистую прибыль по МСФО выше ожиданий")
    assert earnings.category == "EARNINGS"
    assert earnings.sentiment == "POSITIVE"

    sanctions = classify_news("OFAC ввел блокирующие санкции SDN против крупной компании")
    assert sanctions.category == "SANCTIONS_REG"
    assert sanctions.sentiment == "NEGATIVE"
    assert sanctions.shock_level == "HIGH"


async def test_classify_with_optional_llm_validation_and_fallback() -> None:
    async def good_llm(_prompt: str) -> str:
        return json.dumps(
            {
                "category": "EARNINGS",
                "sentiment": "POSITIVE",
                "impact_score": 76,
                "trigger_phrases": ["рекордная прибыль"],
            },
            ensure_ascii=False,
        )

    res = await classify_with_optional_llm("Сбербанк отчитался по МСФО", llm_caller=good_llm)
    assert res.classified_by == "llm"
    assert res.impact_score == 76
    assert res.shock_level == "HIGH"

    async def bad_llm(_prompt: str) -> str:
        return '{"category": "BUY_NOW", "sentiment": "BULLISH", "impact_score": 999}'

    fallback = await classify_with_optional_llm("ЦБ РФ повысил ключевую ставку", llm_caller=bad_llm)
    assert fallback.classified_by == "rules"
    assert fallback.category == "CBR_MACRO"
    assert fallback.sentiment == "NEGATIVE"


def test_dedup_three_reposts_keeps_earliest_timestamp() -> None:
    emitted: list[NewsItemView] = []
    svc = _make_service(on_new_item=emitted.append)
    base_ts = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)

    batch = [
        RawNewsItem(
            title="Газпром утвердил крупный контракт на поставку газа в Азию",
            summary="Долгосрочное соглашение подписано на 15 лет.",
            url="https://t.me/channel_a/10",
            source_name="t.me/channel_a",
            ts_published_utc=base_ts + timedelta(minutes=12),
        ),
        RawNewsItem(
            title="Газпром утвердил крупный контракт на поставку газа в Азию",
            summary="Долгосрочное соглашение подписано на 15 лет. Официальный релиз.",
            url="https://www.moex.com/n77777",
            source_name="MOEX ISS — Новости",
            ts_published_utc=base_ts,
        ),
        RawNewsItem(
            title="Газпром утвердил крупный контракт на поставку газа в Азию",
            summary="Долгосрочное соглашение подписано на 15 лет. #GAZP",
            url="https://www.e-disclosure.ru/event/77777",
            source_name="ЦРКИ e-disclosure.ru",
            ts_published_utc=base_ts + timedelta(minutes=5),
        ),
    ]
    stats = svc.ingest_raw_items(batch)
    assert stats["inserted"] == 1
    assert stats["merged_reposts"] == 2

    # Re-ingesting identical item from existing source must be idempotent.
    stats_again = svc.ingest_raw_items([batch[1]])
    assert stats_again["inserted"] == 0
    assert stats_again["merged_reposts"] == 0
    assert stats_again["skipped_existing"] == 1

    items = svc.list_news(ticker="GAZP")
    assert len(items) == 1
    item = items[0]
    assert item.repost_count == 3
    assert item.primary_source == "MOEX ISS — Новости"
    assert item.ts_published_utc == base_ts
    assert len(item.sources_list) == 3
    assert len(emitted) == 3


def test_source_crud_and_active_shock_range_markers(tmp_path: Path) -> None:
    store = MarketStore(tmp_path / "market")
    anchor = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)
    candles: list[Candle] = []
    for i in range(180):
        close = Decimal("300.00") + Decimal(i) * Decimal("0.10")
        candles.append(
            Candle(
                ticker="SBER",
                timeframe=Timeframe.M1,
                ts=anchor + timedelta(minutes=i),
                open=close,
                high=close + Decimal("0.05"),
                low=close - Decimal("0.05"),
                close=close,
                volume=Decimal("1000"),
            )
        )
    store.upsert_candles_1m(candles)

    emitted: list[NewsItemView] = []
    svc = _make_service(market_store=store, on_new_item=emitted.append)
    svc.ensure_builtin_sources()
    sources = svc.list_sources()
    assert len(sources) == len(BUILTIN_SOURCES)

    # Built-in source cannot be deleted.
    with pytest.raises(ValueError):
        svc.delete_source("moex-iss-news")

    # Add custom Telegram source, toggle, delete.
    custom = svc.add_source(name="Pulse", source_type="telegram_web", url="t.me/market_pulse")
    assert custom.url == "https://t.me/s/market_pulse"
    toggled = svc.toggle_source(custom.id, False)
    assert toggled.enabled is False
    svc.delete_source(custom.id)
    with pytest.raises(KeyError):
        svc.toggle_source(custom.id, True)

    # Reject SSRF on add_source.
    with pytest.raises(ValueError):
        svc.add_source(name="Evil", source_type="rss", url="http://127.0.0.1:8080/rss")

    # Seed demo news anchored near end of our candle window.
    demo_now = anchor + timedelta(minutes=175)
    seed_stats = svc.seed_demo_news(now_utc=demo_now)
    assert seed_stats["inserted"] >= 5
    assert seed_stats["merged_reposts"] == 2
    assert len(emitted) >= 7

    # Fresh SBER HIGH shock within last 30 min.
    shock = svc.get_active_shock("SBER", window_minutes=30, now_utc=demo_now)
    assert shock is not None
    assert shock.shock_level == "HIGH"
    assert shock.minutes_ago <= 15

    # MACRO shock should also trigger for IMOEXF.
    macro_shock = svc.get_active_shock("IMOEXF", window_minutes=30, now_utc=demo_now)
    assert macro_shock is not None
    assert macro_shock.shock_level == "HIGH"

    # Range query and chart markers (with computed real Decimal returns from DuckDB).
    in_range = svc.get_news_in_range(
        "SBER",
        anchor,
        demo_now,
        include_macro=True,
    )
    assert len(in_range) >= 2
    assert any(item.ret_5m_pct is not None for item in in_range)
    assert any(item.repost_count == 3 for item in in_range)

    markers = svc.get_chart_markers("SBER", from_ts=anchor, to_ts=demo_now)
    assert len(markers) >= 2
    assert markers == sorted(markers, key=lambda m: m.time_unix)
    assert any(m.ret_5m_pct is not None for m in markers)


async def test_fetch_source_and_refresh_now_mocked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sitenews.json"):
            return httpx.Response(
                200,
                json={
                    "sitenews": {
                        "columns": ["id", "title", "published_at"],
                        "data": [[555, "МОEX обновила правила торгов", "2026-04-01 11:00:00"]],
                    }
                },
            )
        if "cbr.ru" in request.url.host:
            return httpx.Response(
                200,
                text="""<rss version="2.0"><channel><item>
                  <title>ЦБ РФ снизил ключевую ставку</title>
                  <link>https://www.cbr.ru/press/1</link>
                  <pubDate>Wed, 01 Apr 2026 08:00:00 GMT</pubDate>
                </item></channel></rss>""",
            )
        return httpx.Response(503, text="Service unavailable")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        moex_items = await fetch_source(
            "moex_iss",
            "https://iss.moex.com/iss/sitenews.json",
            "MOEX ISS",
            client=client,
            moex_base_url="http://mock-moex.local/iss",
            resolve_dns=False,
        )
        assert len(moex_items) == 1
        assert moex_items[0].url == "https://www.moex.com/n555"

    svc = _make_service(
        http_transport=transport,
        moex_base_url="http://mock-moex.local/iss",
    )
    res = await svc.refresh_now()
    assert res["sources_checked"] == 3
    assert res["inserted"] == 2
    assert "edisclosure-rss" in res["errors"]
