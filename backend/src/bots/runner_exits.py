"""Pure 1R lot sizing and live server-stop/exit lifecycle helpers for BotRunnerService.

Extracted from :mod:`src.bots.runner` in Stage 18A.
"""

from __future__ import annotations

import contextlib
import json
import logging
import uuid
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from src.bots.layers import ExitPolicy, is_at_or_after_eod_msk
from src.bots.runner_telemetry import _fmt_dec
from src.bots.strategies import BarContext
from src.brokers.base import OrderRequest, StopOrderRequest
from src.db.bot_store import BotConfigRecord
from src.domain.instruments import InstrumentSpec, get_instrument_spec
from src.domain.models import ZERO, OrderSide

logger = logging.getLogger(__name__)


def compute_one_r_lots(
    equity_rub: Decimal,
    risk_pct: Decimal,
    entry_price: Decimal,
    stop_loss: Decimal,
    spec: InstrumentSpec,
    *,
    ml_size_mult: Decimal = Decimal("1"),
    vol_scale: Decimal = Decimal("1"),
    max_vol_scale: Decimal = Decimal("2.50"),
    min_lots: int = 1,
) -> int:
    """Compute exact ``Decimal`` 1R position size in lots (``ROUND_FLOOR``).

    Single source of truth shared by ``runner.py`` and ``app.py`` matching
    ``evaluator.py`` sizing via ``spec.unit_multiplier`` (``lot_size * point_value``).
    For bond specs quoted in ``%`` of par, ``step_price / price_step`` converts
    percentage-point moves directly into RUB per bond.
    """
    if equity_rub <= ZERO or risk_pct <= ZERO or entry_price <= ZERO:
        return min_lots
    sl_dist = abs(entry_price - stop_loss)
    if sl_dist <= ZERO:
        return min_lots
    unit_mult = spec.unit_multiplier
    if unit_mult <= ZERO:
        return min_lots
    risk_per_lot = sl_dist * unit_mult
    if risk_per_lot <= ZERO:
        return min_lots
    clamped_vol = max(ZERO, min(max_vol_scale, vol_scale))
    effective_mult = max(ZERO, ml_size_mult) * clamped_vol
    risk_budget = equity_rub * (risk_pct / Decimal("100")) * effective_mult
    raw_lots = int((risk_budget / risk_per_lot).to_integral_value(rounding=ROUND_FLOOR))
    # Ensure notional/margin sanity when capital is available.
    if spec.initial_margin_rub is not None and spec.initial_margin_rub > ZERO:
        max_margin_lots = int(
            (equity_rub * Decimal("0.80") / spec.initial_margin_rub).to_integral_value(
                rounding=ROUND_FLOOR
            )
        )
        raw_lots = min(raw_lots, max_margin_lots)
    return (
        max(min_lots, raw_lots)
        if raw_lots >= min_lots
        else (0 if effective_mult <= ZERO else min_lots)
    )


async def replace_server_stop_safely(
    self: Any,
    *,
    bot_id: str,
    ticker: str,
    is_long: bool,
    lots: int,
    new_stop_price: Decimal,
    old_stop_order_id: str | None,
) -> str | None:
    """Replace a ``BROKER_SERVER`` stop without leaving the position unprotected.

    Invariant: ALWAYS place the new stop FIRST, confirm success, and ONLY THEN
    cancel the old stop order. Returns the new ``stop_order_id`` on success, or
    ``old_stop_order_id`` unchanged if placement fails.
    """
    broker = self._get_broker_adapter()
    if broker is None or lots <= 0:
        return old_stop_order_id
    post_stop = getattr(broker, "post_stop_order", None)
    if not callable(post_stop):
        return old_stop_order_id
    spec = get_instrument_spec(ticker)
    stop_px = self._quantize_for_ticker(ticker, new_stop_price)
    offset = spec.price_step * Decimal("2")
    limit_px = max(spec.price_step, stop_px - offset) if is_long else (stop_px + offset)
    try:
        stop_res = await post_stop(
            StopOrderRequest(
                ticker=ticker,
                side=OrderSide.SELL if is_long else OrderSide.BUY,
                lots=lots,
                stop_order_type="STOP_LIMIT",
                stop_price=stop_px,
                price=limit_px,
                client_order_id=f"botstop:{bot_id}:{uuid.uuid4().hex[:8]}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Safe stop replacement aborted for %s/%s (keeping old stop %s): %s",
            bot_id,
            ticker,
            old_stop_order_id,
            exc,
        )
        return old_stop_order_id
    new_stop_id = getattr(stop_res, "stop_order_id", None)
    if not new_stop_id:
        return old_stop_order_id
    if old_stop_order_id and old_stop_order_id != new_stop_id:
        cancel_stop = getattr(broker, "cancel_stop_order", None)
        if callable(cancel_stop):
            try:
                await cancel_stop(old_stop_order_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to cancel old stop %s after placing %s: %s",
                    old_stop_order_id,
                    new_stop_id,
                    exc,
                )
    return str(new_stop_id)


async def submit_reduce_only_close(
    self: Any,
    *,
    bot_id: str,
    ticker: str,
    is_long: bool,
    lots: int,
    reason: str,
) -> bool:
    """Close ``lots`` on the active sandbox/paper broker strictly reduce-only."""
    if self._is_live_broker_mode() or self._is_readonly_broker_mode():
        return False
    broker = self._get_broker_adapter()
    if broker is None or lots <= 0:
        return False
    place_order = getattr(broker, "place_order", None)
    if not callable(place_order):
        return False
    try:
        await place_order(
            OrderRequest(
                ticker=ticker,
                side=OrderSide.SELL if is_long else OrderSide.BUY,
                order_type="MARKET",
                lots=lots,
                client_order_id=f"botexit:{bot_id}:{uuid.uuid4().hex[:8]}",
                reduce_only=True,
            )
        )
        logger.info("Bot %s closed %d lots of %s (%s)", bot_id, lots, ticker, reason)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Reduce-only exit failed for %s/%s: %s", bot_id, ticker, exc)
        return False


async def manage_pending_limit_live(
    self: Any,
    *,
    bot_id: str,
    cfg_row: BotConfigRecord,
    pos_data: dict[str, Any],
    last_ctx: BarContext,
    effective_now: datetime,
) -> bool:
    """Track a working ``limit_pullback`` order; return True while still pending."""
    broker = self._get_broker_adapter()
    ticker = str(pos_data.get("ticker") or "").upper()
    broker_order_id = pos_data.get("broker_order_id")
    ttl_bars = int(pos_data.get("ttl_bars") or 1)
    bars_waited = int(pos_data.get("bars_waited") or 0)
    last_bar_ts = pos_data.get("last_bar_ts")
    cur_bar_ts = last_ctx.ts.isoformat()
    if last_bar_ts != cur_bar_ts:
        bars_waited += 1
        pos_data["bars_waited"] = bars_waited
        pos_data["last_bar_ts"] = cur_bar_ts

    # Check if the broker already filled the position.
    if broker is not None:
        try:
            portfolio = await broker.get_portfolio()
            pos_obj = next(
                (
                    p
                    for p in getattr(portfolio, "positions", [])
                    if str(p.ticker).upper() == ticker and p.lots > 0
                ),
                None,
            )
            if pos_obj is not None:
                is_long = str(pos_data.get("direction") or "LONG") == "LONG"
                sl_raw = pos_data.get("stop_loss")
                new_stop_id: str | None = pos_data.get("broker_stop_order_id")
                if sl_raw and not new_stop_id:
                    new_stop_id = await self._replace_server_stop_safely(
                        bot_id=bot_id,
                        ticker=ticker,
                        is_long=is_long,
                        lots=int(pos_obj.lots),
                        new_stop_price=Decimal(str(sl_raw)),
                        old_stop_order_id=None,
                    )
                pos_data["status"] = "OPEN"
                pos_data["lots"] = int(pos_obj.lots)
                pos_data["bars_held"] = 0
                pos_data["partial_tp_taken"] = False
                pos_data["broker_stop_order_id"] = new_stop_id
                pos_data["high_watermark"] = pos_data.get("entry_price")
                pos_data["low_watermark"] = pos_data.get("entry_price")
                with self._session_factory() as session:
                    cfg_upd = session.get(BotConfigRecord, bot_id)
                    if cfg_upd is not None:
                        cfg_upd.broker_stop_order_id = new_stop_id
                        cfg_upd.open_position_json = json.dumps(pos_data, ensure_ascii=False)
                        cfg_upd.updated_at = effective_now
                        session.commit()
                return False
        except Exception as exc:  # noqa: BLE001
            logger.debug("Pending limit fill check failed for %s: %s", bot_id, exc)

    # Cancel if TTL expired.
    if bars_waited >= ttl_bars:
        if broker is not None and broker_order_id:
            cancel_fn = getattr(broker, "cancel_order", None)
            if callable(cancel_fn):
                with contextlib.suppress(Exception):
                    await cancel_fn(str(broker_order_id))
        with self._session_factory() as session:
            cfg_upd = session.get(BotConfigRecord, bot_id)
            if cfg_upd is not None:
                cfg_upd.open_position_json = None
                cfg_upd.broker_stop_order_id = None
                cfg_upd.updated_at = effective_now
                self._log_drift_event(
                    session,
                    bot_id=bot_id,
                    event_type="LIMIT_TTL_CANCELLED",
                    severity="INFO",
                    action="CANCELLED",
                    previous_mode=None,
                    new_mode=None,
                    reason_ru=(
                        f"limit_pullback заявка {broker_order_id or ticker} отменена "
                        f"по TTL ({bars_waited}/{ttl_bars} баров)."
                    ),
                    metrics={"ticker": ticker, "bars_waited": bars_waited},
                    now=effective_now,
                )
                session.commit()
        return False

    with self._session_factory() as session:
        cfg_upd = session.get(BotConfigRecord, bot_id)
        if cfg_upd is not None:
            cfg_upd.open_position_json = json.dumps(pos_data, ensure_ascii=False)
            cfg_upd.updated_at = effective_now
            session.commit()
    return True


def _safe_dec(raw: Any, default: Decimal = ZERO) -> Decimal:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        val = Decimal(str(raw))
        return val if val.is_finite() else default
    except Exception:  # noqa: BLE001
        return default


def _safe_int(raw: Any, default: int = 0) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        return int(raw)
    except (ValueError, TypeError):
        return default


async def manage_open_position_live(
    self: Any,
    *,
    bot_id: str,
    cfg_row: BotConfigRecord,
    pos_data: dict[str, Any],
    last_ctx: BarContext,
    effective_now: datetime,
) -> None:
    """Apply live ``ExitPolicy`` rules to an open bot position on each closed bar/cycle."""
    if self._is_live_broker_mode() or self._is_readonly_broker_mode():
        return
    ticker = str(pos_data.get("ticker") or "").upper()
    if not ticker or ticker != last_ctx.ticker.upper():
        return
    policy = ExitPolicy()
    if cfg_row.exit_policy_json and cfg_row.exit_policy_json.strip() not in ("", "{}"):
        with contextlib.suppress(ValueError):
            policy = ExitPolicy.model_validate_json(cfg_row.exit_policy_json)
    if cfg_row.force_eod_flat and not policy.force_eod_flat:
        policy = policy.model_copy(update={"force_eod_flat": True})
    if not policy.has_any_active():
        return

    is_long = str(pos_data.get("direction") or "LONG") == "LONG"
    entry_px = _safe_dec(pos_data.get("entry_price"))
    cur_sl = _safe_dec(pos_data.get("stop_loss"))
    open_lots = _safe_int(pos_data.get("lots"), 0)
    if open_lots <= 0:
        logger.debug(
            "Skipping ExitPolicy for %s/%s: non-positive lots=%s", bot_id, ticker, open_lots
        )
        return
    risk_per_unit = _safe_dec(pos_data.get("risk_per_unit"))
    if risk_per_unit <= ZERO and entry_px > ZERO and cur_sl > ZERO:
        risk_per_unit = abs(entry_px - cur_sl)
        pos_data["risk_per_unit"] = _fmt_dec(risk_per_unit)
    if entry_px <= ZERO or risk_per_unit <= ZERO:
        return

    cur_close = last_ctx.bar.close
    prev_high = _safe_dec(pos_data.get("high_watermark"), entry_px)
    prev_low = _safe_dec(pos_data.get("low_watermark"), entry_px)
    high_wm = max(prev_high, last_ctx.bar.high)
    low_wm = min(prev_low, last_ctx.bar.low)
    pos_data["high_watermark"] = _fmt_dec(high_wm)
    pos_data["low_watermark"] = _fmt_dec(low_wm)

    cur_bar_ts = last_ctx.ts.isoformat()
    bars_held = int(pos_data.get("bars_held") or 0)
    if pos_data.get("last_bar_ts") != cur_bar_ts:
        bars_held += 1
        pos_data["bars_held"] = bars_held
        pos_data["last_bar_ts"] = cur_bar_ts

    # 1. EOD Flat check (uses real MSK timestamp)
    if policy.force_eod_flat and is_at_or_after_eod_msk(effective_now, policy.eod_flat_time_msk):
        closed = await self._submit_reduce_only_close(
            bot_id=bot_id,
            ticker=ticker,
            is_long=is_long,
            lots=open_lots,
            reason="EOD_FLAT",
        )
        if closed:
            old_stop = cfg_row.broker_stop_order_id or pos_data.get("broker_stop_order_id")
            broker = self._get_broker_adapter()
            if old_stop and broker is not None:
                cancel_stop = getattr(broker, "cancel_stop_order", None)
                if callable(cancel_stop):
                    try:
                        await cancel_stop(str(old_stop))
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Cancel stop failed on EOD_FLAT for %s: %s", bot_id, exc)
            with self._session_factory() as session:
                cfg_upd = session.get(BotConfigRecord, bot_id)
                if cfg_upd is not None:
                    cfg_upd.open_position_json = None
                    cfg_upd.broker_stop_order_id = None
                    cfg_upd.updated_at = effective_now
                    session.commit()
        return

    # 2. Stagnation exit
    unrealized_r = (
        ((cur_close - entry_px) / risk_per_unit)
        if is_long
        else ((entry_px - cur_close) / risk_per_unit)
    )
    if (
        policy.stagnation_bars is not None
        and bars_held >= policy.stagnation_bars
        and unrealized_r < policy.stagnation_min_r
    ):
        closed = await self._submit_reduce_only_close(
            bot_id=bot_id,
            ticker=ticker,
            is_long=is_long,
            lots=open_lots,
            reason="STAGNATION",
        )
        if closed:
            old_stop = cfg_row.broker_stop_order_id or pos_data.get("broker_stop_order_id")
            broker = self._get_broker_adapter()
            if old_stop and broker is not None:
                cancel_stop = getattr(broker, "cancel_stop_order", None)
                if callable(cancel_stop):
                    try:
                        await cancel_stop(str(old_stop))
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Cancel stop failed on EOD_FLAT for %s: %s", bot_id, exc)
            with self._session_factory() as session:
                cfg_upd = session.get(BotConfigRecord, bot_id)
                if cfg_upd is not None:
                    cfg_upd.open_position_json = None
                    cfg_upd.broker_stop_order_id = None
                    cfg_upd.updated_at = effective_now
                    session.commit()
        return

    # 3. Partial TP (only when open_lots >= 2 and not yet taken)
    old_stop_id = cfg_row.broker_stop_order_id or pos_data.get("broker_stop_order_id")
    new_stop_id = old_stop_id
    changed = False
    if (
        policy.partial_tp_r is not None
        and not bool(pos_data.get("partial_tp_taken", False))
        and open_lots >= 2
    ):
        fav_px = high_wm if is_long else low_wm
        fav_r = (
            ((fav_px - entry_px) / risk_per_unit)
            if is_long
            else ((entry_px - fav_px) / risk_per_unit)
        )
        if fav_r >= policy.partial_tp_r:
            close_lots = int(
                (Decimal(open_lots) * policy.partial_tp_fraction).to_integral_value(
                    rounding=ROUND_FLOOR
                )
            )
            close_lots = max(1, min(open_lots - 1, close_lots))
            if await self._submit_reduce_only_close(
                bot_id=bot_id,
                ticker=ticker,
                is_long=is_long,
                lots=close_lots,
                reason="PARTIAL_TP",
            ):
                open_lots -= close_lots
                pos_data["lots"] = open_lots
                pos_data["partial_tp_taken"] = True
                changed = True
                if cur_sl > ZERO:
                    new_stop_id = await self._replace_server_stop_safely(
                        bot_id=bot_id,
                        ticker=ticker,
                        is_long=is_long,
                        lots=open_lots,
                        new_stop_price=cur_sl,
                        old_stop_order_id=str(old_stop_id) if old_stop_id else None,
                    )
                    old_stop_id = new_stop_id

    # 4. Breakeven + Chandelier trailing stop ratchet (strictly toward profit)
    target_sl = cur_sl
    fav_px = high_wm if is_long else low_wm
    fav_r = (
        ((fav_px - entry_px) / risk_per_unit) if is_long else ((entry_px - fav_px) / risk_per_unit)
    )
    if policy.breakeven_r is not None and fav_r >= policy.breakeven_r:
        fee_buf = policy.breakeven_fee_buffer_bps / Decimal("10000")
        be_px = (
            entry_px * (Decimal("1") + fee_buf) if is_long else entry_px * (Decimal("1") - fee_buf)
        )
        be_px = self._quantize_for_ticker(ticker, be_px)
        if (is_long and be_px > target_sl) or (
            not is_long and (target_sl <= ZERO or be_px < target_sl)
        ):
            target_sl = be_px
    if policy.chandelier_atr_mult is not None and last_ctx.atr is not None and last_ctx.atr > ZERO:
        cand_sl = (
            high_wm - policy.chandelier_atr_mult * last_ctx.atr
            if is_long
            else low_wm + policy.chandelier_atr_mult * last_ctx.atr
        )
        cand_sl = self._quantize_for_ticker(ticker, max(Decimal("0.0001"), cand_sl))
        if (is_long and cand_sl > target_sl) or (
            not is_long and (target_sl <= ZERO or cand_sl < target_sl)
        ):
            target_sl = cand_sl

    if target_sl != cur_sl and target_sl > ZERO:
        new_stop_id = await self._replace_server_stop_safely(
            bot_id=bot_id,
            ticker=ticker,
            is_long=is_long,
            lots=open_lots,
            new_stop_price=target_sl,
            old_stop_order_id=str(old_stop_id) if old_stop_id else None,
        )
        if new_stop_id != old_stop_id or self._get_broker_adapter() is None:
            pos_data["stop_loss"] = _fmt_dec(target_sl)
            pos_data["broker_stop_order_id"] = new_stop_id
            changed = True

    if changed or prev_high != high_wm or prev_low != low_wm:
        with self._session_factory() as session:
            cfg_upd = session.get(BotConfigRecord, bot_id)
            if cfg_upd is not None:
                cfg_upd.broker_stop_order_id = new_stop_id
                cfg_upd.open_position_json = json.dumps(pos_data, ensure_ascii=False)
                cfg_upd.updated_at = effective_now
                session.commit()
