"""Built-in plugin: OFZ / corporate / VDO bond spread monitor over the 14% key rate."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from src.plugins.sdk import PluginContext, PluginMeta

META = PluginMeta(
    id="bond_keyrate_spread",
    name="Bond Key-Rate Spread",
    version="1.0.0",
    author="TradeCursor",
    description=(
        "Сканирует загруженные выпуски ОФЗ / корпоративных / ВДО облигаций, "
        "выделяет бумаги со спредом > +250 б.п. к КС 14% и достаточной ликвидностью."
    ),
    target_assets=("bond",),
    permissions=("read_market", "screener_column"),
)

KEY_RATE_PCT = Decimal("14.00")
MIN_SPREAD_BPS = 250
HIGH_SPREAD_BPS = 400
MIN_TURNOVER_RUB = Decimal("1000000")
_HUNDRED = Decimal("100")


def _dec(raw: Any, default: Decimal = Decimal("0")) -> Decimal:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        value = Decimal(str(raw).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return default
    return value if value.is_finite() else default


def _spread_bps(bond: dict[str, Any]) -> int:
    raw_spread = bond.get("spread_to_key_rate_bps")
    if raw_spread is not None and not isinstance(raw_spread, bool):
        try:
            return int(Decimal(str(raw_spread).strip()))
        except (InvalidOperation, ValueError):
            pass
    ytm_pct = _dec(bond.get("ytm_pct"))
    return int(((ytm_pct - KEY_RATE_PCT) * _HUNDRED).quantize(Decimal("1"), ROUND_HALF_UP))


def run(ctx: PluginContext, ticker: str = "SBER") -> None:
    """Scan loaded bonds and mark liquid issues with > +250 bps spread to 14% key rate."""
    _ = ticker
    bonds = ctx.get_bonds()
    if not bonds:
        ctx.log("Список облигаций пуст — сканирование спредов к КС 14% пропущено.")
        return

    candidates: list[tuple[int, Decimal, Decimal, str, str]] = []
    processed = 0

    for bond in bonds:
        secid = str(bond.get("secid") or bond.get("ticker") or "").strip().upper()
        if not secid:
            continue
        processed += 1
        spread = _spread_bps(bond)
        turnover = _dec(bond.get("turnover_rub"))
        ytm_pct = _dec(bond.get("ytm_pct"))
        name = str(bond.get("short_name") or bond.get("name") or secid).strip()

        if spread > MIN_SPREAD_BPS and turnover >= MIN_TURNOVER_RUB:
            tone = "positive" if spread >= HIGH_SPREAD_BPS else "info"
            ctx.set_screener_badge(secid, "Спред КС", f"+{spread} б.п.", tone=tone)
            candidates.append((spread, ytm_pct, turnover, secid, name))
        elif processed <= 40:
            ctx.set_screener_badge(secid, "Спред КС", f"{spread:+d} б.п.", tone="neutral")

    candidates.sort(key=lambda item: (item[0], item[2]), reverse=True)
    ctx.log(
        f"Просканировано облигаций: {processed}. "
        f"Выпусков со спредом > +{MIN_SPREAD_BPS} б.п. и оборотом ≥ 1 млн ₽: {len(candidates)}."
    )
    for rank, (spread, ytm_pct, turnover, secid, name) in enumerate(candidates[:5], start=1):
        turnover_mln = (turnover / Decimal("1000000")).quantize(Decimal("0.1"), ROUND_HALF_UP)
        ctx.log(
            f"#{rank} {secid} ({name}): YTM={ytm_pct:.2f}%, "
            f"спред={spread:+d} б.п., оборот={turnover_mln} млн ₽."
        )
