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

PREF_EQUITY_TICKERS: tuple[str, ...] = (
    "SBERP",
    "TATNP",
    "SNGSP",
)

LIQUID_EQUITIES_STAGE17C_TICKERS: tuple[str, ...] = (
    "SBER",
    "SBERP",
    "LKOH",
    "GAZP",
    "ROSN",
    "NVTK",
    "YDEX",
    "T",
    "GMKN",
    "PLZL",
    "MOEX",
    "VTBR",
    "TATN",
    "TATNP",
    "SNGS",
    "SNGSP",
    "NLMK",
    "CHMF",
    "MTSS",
    "ALRS",
    "PHOR",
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

LIQUID_OFZ_TICKERS: tuple[str, ...] = (
    "SU26238RMFS4",
    "SU26243RMFS4",
    "SU26244RMFS2",
    "SU26246RMFS7",
    "SU26247RMFS5",
    "SU26248RMFS3",
)

MONEY_MARKET_TICKERS: tuple[str, ...] = (
    "LQDT",
    "TMON",
)

LIQUID_BONDS_UNIVERSE_TICKERS: tuple[str, ...] = (
    *LIQUID_OFZ_TICKERS,
    *MONEY_MARKET_TICKERS,
)

COMMODITY_CONTINUOUS_TICKERS: tuple[str, ...] = (
    "BR_CONT",
    "NG_CONT",
    "SV_CONT",
    "GD_CONT",
    "PT_CONT",
    "PD_CONT",
    "CE_CONT",
    "CC_CONT",
)

GLOBAL_EQUITY_CONTINUOUS_TICKERS: tuple[str, ...] = (
    "SF_CONT",
    "NA_CONT",
    "HS_CONT",
    "DX_CONT",
    "N2_CONT",
)

FX_G10_CONTINUOUS_TICKERS: tuple[str, ...] = (
    "ED_CONT",
    "JP_CONT",
    "GU_CONT",
    "UC_CONT",
)

RU_MACRO_CONTINUOUS_TICKERS: tuple[str, ...] = (
    "RB_CONT",
    "MIX_CONT",
    "RI_CONT",
    "SI_CONT",
    "CR_CONT",
)

GLOBAL_MACRO_CONTINUOUS_TICKERS: tuple[str, ...] = (
    *GLOBAL_EQUITY_CONTINUOUS_TICKERS,
    *FX_G10_CONTINUOUS_TICKERS,
    *RU_MACRO_CONTINUOUS_TICKERS,
)

ALL_GLOBAL_CONTINUOUS_TICKERS: tuple[str, ...] = (
    *COMMODITY_CONTINUOUS_TICKERS,
    *GLOBAL_MACRO_CONTINUOUS_TICKERS,
)

EXTRA_ETF_TICKERS: tuple[str, ...] = (
    "TMOS",
    "SBMX",
    "SBGB",
    "GOLD",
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


def _ofz_bond(ticker: str, name: str) -> TickerMeta:
    return TickerMeta(
        ticker=ticker,
        name=name,
        sector="ОФЗ-ПД",
        lot_size=1,
        board="TQOB",
        engine="stock",
        market="bonds",
        asset_class="bond",
        short_allowed=False,
        default_commission_pct=Decimal("0.04"),
        is_index=False,
    )


def _money_market_etf(ticker: str, name: str) -> TickerMeta:
    return TickerMeta(
        ticker=ticker,
        name=name,
        sector="Денежный рынок",
        lot_size=1,
        board="TQTF",
        engine="stock",
        market="shares",
        asset_class="etf",
        short_allowed=False,
        default_commission_pct=Decimal("0.00"),
        is_index=False,
    )


LIQUID_BONDS_META: dict[str, TickerMeta] = {
    "RU000A107D58": _ofz_bond("RU000A107D58", "Сбербанк 001P-SBER46").model_copy(
        update={"board": "TQCB", "sector": "Корпоративные облигации"}
    ),
    "SU26238RMFS4": _ofz_bond("SU26238RMFS4", "ОФЗ 26238 (2041, 7.1%)"),
    "SU26243RMFS4": _ofz_bond("SU26243RMFS4", "ОФЗ 26243 (2038, 9.8%)"),
    "SU26244RMFS2": _ofz_bond("SU26244RMFS2", "ОФЗ 26244 (2034, 11.25%)"),
    "SU26246RMFS7": _ofz_bond("SU26246RMFS7", "ОФЗ 26246 (2036, 12.0%)"),
    "SU26247RMFS5": _ofz_bond("SU26247RMFS5", "ОФЗ 26247 (2039, 12.25%)"),
    "SU26248RMFS3": _ofz_bond("SU26248RMFS3", "ОФЗ 26248 (2040, 12.25%)"),
    "LQDT": _money_market_etf("LQDT", "ВИМ – Ликвидность"),
    "TMON": _money_market_etf("TMON", "Т-Капитал Денежный рынок"),
}


def _equity_etf(ticker: str, name: str, sector: str) -> TickerMeta:
    return TickerMeta(
        ticker=ticker,
        name=name,
        sector=sector,
        lot_size=1,
        board="TQTF",
        engine="stock",
        market="shares",
        asset_class="etf",
        short_allowed=False,
        default_commission_pct=Decimal("0.04"),
        is_index=False,
    )


ETF_UNIVERSE_META: dict[str, TickerMeta] = {
    "LQDT": LIQUID_BONDS_META["LQDT"],
    "TMON": LIQUID_BONDS_META["TMON"],
    "TMOS": _equity_etf("TMOS", "Т-Капитал Индекс МосБиржи", "БПИФ Акции РФ"),
    "SBMX": _equity_etf("SBMX", "Первая – Фонд Топ Российских акций", "БПИФ Акции РФ"),
    "SBGB": _equity_etf("SBGB", "Первая – Фонд Государственные облигации", "БПИФ ОФЗ"),
    "GOLD": _equity_etf("GOLD", "ВИМ – Золото", "БПИФ Золото"),
}

PREF_EQUITY_META: dict[str, TickerMeta] = {
    "SBERP": _stock("SBERP", "Сбербанк (прив.)", "Финансы", 10),
    "TATNP": _stock("TATNP", "Татнефть (прив.)", "Нефть и газ", 1),
    "SNGSP": _stock("SNGSP", "Сургутнефтегаз (прив.)", "Нефть и газ", 100),
}

COMMODITY_FUTURES_META: dict[str, TickerMeta] = {
    "BR_CONT": _forts_perp("BR_CONT", "Нефть Brent (срочн. склейка)"),
    "NG_CONT": _forts_perp("NG_CONT", "Природный газ HH (срочн. склейка)"),
    "SV_CONT": _forts_perp("SV_CONT", "Серебро (срочн. склейка)"),
    "GD_CONT": _forts_perp("GD_CONT", "Золото USD (срочн. склейка)"),
    "PT_CONT": _forts_perp("PT_CONT", "Платина USD (срочн. склейка)"),
    "PD_CONT": _forts_perp("PD_CONT", "Палладий USD (срочн. склейка)"),
    "CE_CONT": _forts_perp("CE_CONT", "Медь USD (срочн. склейка)"),
    "CC_CONT": _forts_perp("CC_CONT", "Какао RUB (срочн. склейка)"),
}

GLOBAL_FUTURES_META: dict[str, TickerMeta] = {
    "SF_CONT": _forts_perp("SF_CONT", "S&P 500 (срочн. склейка)"),
    "NA_CONT": _forts_perp("NA_CONT", "Nasdaq-100 (срочн. склейка)"),
    "HS_CONT": _forts_perp("HS_CONT", "Hang Seng (срочн. склейка)"),
    "DX_CONT": _forts_perp("DX_CONT", "DAX (срочн. склейка)"),
    "N2_CONT": _forts_perp("N2_CONT", "Nikkei 225 (срочн. склейка)"),
    "ED_CONT": _forts_perp("ED_CONT", "EUR/USD (срочн. склейка)"),
    "JP_CONT": _forts_perp("JP_CONT", "USD/JPY (срочн. склейка)"),
    "GU_CONT": _forts_perp("GU_CONT", "GBP/USD (срочн. склейка)"),
    "UC_CONT": _forts_perp("UC_CONT", "USD/CNY (срочн. склейка)"),
    "RB_CONT": _forts_perp("RB_CONT", "ОФЗ RGBI (срочн. склейка)"),
    "MIX_CONT": _forts_perp("MIX_CONT", "Индекс МосБиржи (срочн. склейка)"),
    "RI_CONT": _forts_perp("RI_CONT", "Индекс РТС (срочн. склейка)"),
    "SI_CONT": _forts_perp("SI_CONT", "USD/RUB (срочн. склейка)"),
    "CR_CONT": _forts_perp("CR_CONT", "CNY/RUB (срочн. склейка)"),
}


def get_ticker_meta(ticker: str) -> TickerMeta | None:
    """Return metadata for any stock, pref, FORTS, global/commodity, neo-asset, ETF, or bond."""
    symbol = ticker.upper().strip()
    if symbol == "CRH7":
        return _forts_perp(symbol, "CNY/RUB · Mar 2027")
    return (
        DEFAULT_TICKER_META.get(symbol)
        or PREF_EQUITY_META.get(symbol)
        or EXTENDED_FORTS_META.get(symbol)
        or COMMODITY_FUTURES_META.get(symbol)
        or GLOBAL_FUTURES_META.get(symbol)
        or NEO_PERP_META.get(symbol)
        or LIQUID_BONDS_META.get(symbol)
        or ETF_UNIVERSE_META.get(symbol)
    )
