"""MOEX top-20 liquid equities plus IMOEX index universe metadata."""

from __future__ import annotations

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

IMOEX_TICKER = "IMOEX"
ALL_UNIVERSE_TICKERS: tuple[str, ...] = (*MOEX_TOP20_TICKERS, IMOEX_TICKER)

DEFAULT_TICKER_META: dict[str, TickerMeta] = {
    "SBER": TickerMeta(ticker="SBER", name="Сбербанк", sector="Финансы", lot_size=10),
    "T": TickerMeta(ticker="T", name="Т-Технологии", sector="Финансы", lot_size=1),
    "LKOH": TickerMeta(ticker="LKOH", name="ЛУКОЙЛ", sector="Нефть и газ", lot_size=1),
    "GAZP": TickerMeta(ticker="GAZP", name="Газпром", sector="Нефть и газ", lot_size=10),
    "ROSN": TickerMeta(ticker="ROSN", name="Роснефть", sector="Нефть и газ", lot_size=1),
    "NVTK": TickerMeta(ticker="NVTK", name="НОВАТЭК", sector="Нефть и газ", lot_size=1),
    "YDEX": TickerMeta(ticker="YDEX", name="Яндекс", sector="IT и интернет", lot_size=1),
    "GMKN": TickerMeta(ticker="GMKN", name="Норникель", sector="Металлургия", lot_size=10),
    "PLZL": TickerMeta(ticker="PLZL", name="Полюс", sector="Золотодобыча", lot_size=1),
    "MOEX": TickerMeta(ticker="MOEX", name="Мосбиржа", sector="Финансы", lot_size=10),
    "VTBR": TickerMeta(ticker="VTBR", name="Банк ВТБ", sector="Финансы", lot_size=1),
    "TATN": TickerMeta(ticker="TATN", name="Татнефть", sector="Нефть и газ", lot_size=1),
    "CHMF": TickerMeta(ticker="CHMF", name="Северсталь", sector="Металлургия", lot_size=1),
    "NLMK": TickerMeta(ticker="NLMK", name="НЛМК", sector="Металлургия", lot_size=10),
    "MTSS": TickerMeta(ticker="MTSS", name="МТС", sector="Телеком", lot_size=10),
    "ALRS": TickerMeta(ticker="ALRS", name="АЛРОСА", sector="Добыча", lot_size=10),
    "AFLT": TickerMeta(ticker="AFLT", name="Аэрофлот", sector="Транспорт", lot_size=10),
    "PHOR": TickerMeta(ticker="PHOR", name="ФосАгро", sector="Химия", lot_size=1),
    "IRAO": TickerMeta(ticker="IRAO", name="Интер РАО", sector="Энергетика", lot_size=100),
    "SNGS": TickerMeta(ticker="SNGS", name="Сургутнефтегаз", sector="Нефть и газ", lot_size=100),
    "IMOEX": TickerMeta(
        ticker="IMOEX",
        name="Индекс МосБиржи",
        sector="Индекс",
        lot_size=1,
        board="SNDX",
        is_index=True,
    ),
}
