"""MOEX top-20 liquid equities, FORTS perpetual futures, and IMOEX index metadata."""

from __future__ import annotations

from decimal import Decimal

from src.domain.models import TickerMeta

MOEX_TOP20_TICKERS: tuple[str, ...] = (
    "SBER",
    "T",
    "LKOH",
    "GAZP",
    "ROSN",
    "NVTK",
    "YDEX",
    "GMKN",
    "PLZL",
    "MOEX",
    "VTBR",
    "TATN",
    "CHMF",
    "NLMK",
    "MTSS",
    "ALRS",
    "AFLT",
    "PHOR",
    "IRAO",
    "SNGS",
)

FORTS_PERPETUAL_TICKERS: tuple[str, ...] = (
    "IMOEXF",
    "CNYRUBF",
    "USDRUBF",
    "GLDRUBF",
)

EXTENDED_FORTS_PERPETUAL_TICKERS: tuple[str, ...] = (
    *FORTS_PERPETUAL_TICKERS,
    "EURRUBF",
    "SBERF",
    "GAZPF",
)

STAGE17A_FORTS_EXTRA_TICKERS: tuple[str, ...] = (
    "BTCUSDF",
    "ETHUSDF",
    "SOLUSDF",
    "AMDF",
    "AMZNF",
    "TSLAF",
    "SP500F",
    "RGBIF",
)

EXTENDED_FORTS_STAGE17A_TICKERS: tuple[str, ...] = (
    *EXTENDED_FORTS_PERPETUAL_TICKERS,
    *STAGE17A_FORTS_EXTRA_TICKERS,
)

NEO_PERP_TICKERS: tuple[str, ...] = (
    "TSLAPERPA",
    "NVDAPERPA",
    "AMDPERPA",
    "COINPERPA",
    "AAPLPERPA",
    "AMZNPERPA",
)

IMOEX_TICKER = "IMOEX"
ALL_UNIVERSE_TICKERS: tuple[str, ...] = (
    *MOEX_TOP20_TICKERS,
    *FORTS_PERPETUAL_TICKERS,
    IMOEX_TICKER,
)

STOCK_COMMISSION_PCT = Decimal("0.05")
FORTS_COMMISSION_PCT = Decimal("0.01")
NEO_PERP_COMMISSION_PCT = Decimal("0.00")
INDEX_COMMISSION_PCT = Decimal("0")


def _stock(ticker: str, name: str, sector: str, lot_size: int) -> TickerMeta:
    return TickerMeta(
        ticker=ticker,
        name=name,
        sector=sector,
        lot_size=lot_size,
        board="TQBR",
        engine="stock",
        market="shares",
        asset_class="stock",
        short_allowed=False,
        default_commission_pct=STOCK_COMMISSION_PCT,
        is_index=False,
    )


def _forts_perp(ticker: str, name: str) -> TickerMeta:
    return TickerMeta(
        ticker=ticker,
        name=name,
        sector="Фьючерсы FORTS",
        lot_size=1,
        board="RFUD",
        engine="futures",
        market="forts",
        asset_class="futures",
        short_allowed=True,
        default_commission_pct=FORTS_COMMISSION_PCT,
        is_index=False,
    )


DEFAULT_TICKER_META: dict[str, TickerMeta] = {
    "SBER": _stock("SBER", "Сбербанк", "Финансы", 10),
    "T": _stock("T", "Т-Технологии", "Финансы", 1),
    "LKOH": _stock("LKOH", "ЛУКОЙЛ", "Нефть и газ", 1),
    "GAZP": _stock("GAZP", "Газпром", "Нефть и газ", 10),
    "ROSN": _stock("ROSN", "Роснефть", "Нефть и газ", 1),
    "NVTK": _stock("NVTK", "НОВАТЭК", "Нефть и газ", 1),
    "YDEX": _stock("YDEX", "Яндекс", "IT и интернет", 1),
    "GMKN": _stock("GMKN", "Норникель", "Металлургия", 10),
    "PLZL": _stock("PLZL", "Полюс", "Золотодобыча", 1),
    "MOEX": _stock("MOEX", "Мосбиржа", "Финансы", 10),
    "VTBR": _stock("VTBR", "Банк ВТБ", "Финансы", 1),
    "TATN": _stock("TATN", "Татнефть", "Нефть и газ", 1),
    "CHMF": _stock("CHMF", "Северсталь", "Металлургия", 1),
    "NLMK": _stock("NLMK", "НЛМК", "Металлургия", 10),
    "MTSS": _stock("MTSS", "МТС", "Телеком", 10),
    "ALRS": _stock("ALRS", "АЛРОСА", "Добыча", 10),
    "AFLT": _stock("AFLT", "Аэрофлот", "Транспорт", 10),
    "PHOR": _stock("PHOR", "ФосАгро", "Химия", 1),
    "IRAO": _stock("IRAO", "Интер РАО", "Энергетика", 100),
    "SNGS": _stock("SNGS", "Сургутнефтегаз", "Нефть и газ", 100),
    "IMOEXF": _forts_perp("IMOEXF", "Индекс МосБиржи (вечн.)"),
    "CNYRUBF": _forts_perp("CNYRUBF", "Юань/Рубль (вечн.)"),
    "USDRUBF": _forts_perp("USDRUBF", "Доллар/Рубль (вечн.)"),
    "GLDRUBF": _forts_perp("GLDRUBF", "Золото/Рубль (вечн.)"),
    "IMOEX": TickerMeta(
        ticker="IMOEX",
        name="Индекс МосБиржи",
        sector="Индекс",
        lot_size=1,
        board="SNDX",
        engine="stock",
        market="index",
        asset_class="index",
        short_allowed=False,
        default_commission_pct=INDEX_COMMISSION_PCT,
        is_index=True,
    ),
}


def _neo_perp(ticker: str, name: str) -> TickerMeta:
    return TickerMeta(
        ticker=ticker,
        name=name,
        sector="Неоактивы СПБ",
        lot_size=1,
        board="SPBDMFUT",
        engine="futures",
        market="forts",
        asset_class="futures",
        short_allowed=True,
        default_commission_pct=NEO_PERP_COMMISSION_PCT,
        is_index=False,
    )


EXTENDED_FORTS_META: dict[str, TickerMeta] = {
    "EURRUBF": _forts_perp("EURRUBF", "Евро/Рубль (вечн.)"),
    "SBERF": _forts_perp("SBERF", "Сбербанк (вечн.)"),
    "GAZPF": _forts_perp("GAZPF", "Газпром (вечн.)"),
    "BTCUSDF": _forts_perp("BTCUSDF", "Индекс Bitcoin (вечн.)"),
    "ETHUSDF": _forts_perp("ETHUSDF", "Индекс Ethereum (вечн.)"),
    "SOLUSDF": _forts_perp("SOLUSDF", "Индекс Solana (вечн.)"),
    "AMDF": _forts_perp("AMDF", "AMD (вечн.)"),
    "AMZNF": _forts_perp("AMZNF", "Amazon (вечн.)"),
    "TSLAF": _forts_perp("TSLAF", "Tesla (вечн.)"),
    "SP500F": _forts_perp("SP500F", "SPY ETF (вечн.)"),
    "RGBIF": _forts_perp("RGBIF", "Индекс ОФЗ RGBI (вечн.)"),
}

NEO_PERP_META: dict[str, TickerMeta] = {
    "TSLAPERPA": _neo_perp("TSLAPERPA", "Neo Tesla"),
    "NVDAPERPA": _neo_perp("NVDAPERPA", "Neo NVIDIA"),
    "AMDPERPA": _neo_perp("AMDPERPA", "Neo AMD"),
    "COINPERPA": _neo_perp("COINPERPA", "Neo Coinbase"),
    "AAPLPERPA": _neo_perp("AAPLPERPA", "Neo Apple"),
    "AMZNPERPA": _neo_perp("AMZNPERPA", "Neo Amazon"),
}


def get_ticker_meta(ticker: str) -> TickerMeta | None:
    """Return metadata for any default, extended FORTS perpetual, or neo-asset ticker."""
    symbol = ticker.upper().strip()
    return (
        DEFAULT_TICKER_META.get(symbol)
        or EXTENDED_FORTS_META.get(symbol)
        or NEO_PERP_META.get(symbol)
    )
