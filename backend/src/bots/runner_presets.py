"""Idempotent sandbox preset builders for BotRunnerService (strictly blocked in tinvest_live).

Extracted from :mod:`src.bots.runner` in Stage 18A.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from src.bots.layers import ExitPolicy
from src.db.sqlite import utc_now
from src.domain.models import Timeframe


def deploy_sandbox_forts_preset(self: Any) -> dict[str, Any]:
    """Idempotently deploy the verified 1D FORTS fleet without duplicates.

    Stage 17A ablation-verified defaults:
    * ``max_cluster_risk_pct=1.25`` on all 3 bots (boosted Donchian daily_t 1.63 -> 1.97).
    * Smart Exit (BE +1.0R, Partial TP 50% @ +1.5R, Chandelier 2.5x ATR, Stagnation 12b)
      enabled ONLY on ``volatility_squeeze`` (daily_t 1.75 -> 2.17, Max DD 4.48% -> 3.17%).
    * ``dd_throttle_pct`` intentionally kept OFF (reduced OOS return/t-stat in ablation).
    """
    from src.bots.runner import (
        AutopilotBotCreateRequest,
    )

    forts_basket = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
    target_active_mode: Literal["SHADOW", "PAPER"] = (
        "SHADOW" if self._is_live_broker_mode() else "PAPER"
    )
    squeeze_smart_exit = ExitPolicy(
        breakeven_r=Decimal("1.0"),
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
    )
    preset_specs = [
        AutopilotBotCreateRequest(
            bot_id="forts_1d_vol_squeeze",
            name_ru="FORTS 1D Volatility Squeeze",
            strategy_id="volatility_squeeze",
            timeframe=Timeframe.D1,
            tickers=forts_basket,
            execution_mode="limit_pullback",
            risk_pct=Decimal("0.75"),
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.25"),
            exit_policy=squeeze_smart_exit,
            mode=target_active_mode,
        ),
        AutopilotBotCreateRequest(
            bot_id="forts_1d_donchian",
            name_ru="FORTS 1D Donchian Breakout",
            strategy_id="donchian_breakout",
            timeframe=Timeframe.D1,
            tickers=forts_basket,
            execution_mode="limit_pullback",
            risk_pct=Decimal("0.75"),
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.25"),
            mode=target_active_mode,
        ),
        AutopilotBotCreateRequest(
            bot_id="forts_1d_adaptive_swing",
            name_ru="FORTS 1D Adaptive Multi-Layer Swing",
            strategy_id="adaptive_multi_layer_swing",
            timeframe=Timeframe.D1,
            tickers=forts_basket,
            execution_mode="limit_pullback",
            risk_pct=Decimal("0.75"),
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.25"),
            mode=target_active_mode,
        ),
        AutopilotBotCreateRequest(
            bot_id="forts_1d_orchestrator",
            name_ru="FORTS 1D Composite Regime Orchestrator",
            strategy_id="composite_regime_orchestrator",
            timeframe=Timeframe.D1,
            tickers=forts_basket,
            execution_mode="limit_pullback",
            risk_pct=Decimal("0.50"),
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.25"),
            mode="SHADOW",
        ),
    ]
    deployed: list[dict[str, Any]] = []
    created_count = 0
    for spec in preset_specs:
        bot_payload, created = self._upsert_preset_bot(spec)
        deployed.append(bot_payload)
        if created:
            created_count += 1
    return {
        "preset": "sandbox-forts-1d",
        "created_count": created_count,
        "total_bots": len(deployed),
        "bots": deployed,
    }


def deploy_sandbox_equities_preset(self: Any) -> dict[str, Any]:
    """Idempotently deploy Stage 17C TQBR & FORTS Carry-Trend bots.

    Only ``forts_carry_trend`` passed ``PROMOTED_SHADOW`` in Experiment 2
    (``N=211``, ``S2x=+34 123 RUB``, ``DD=9.42%``, ``daily_t=1.75``, ``trade_t=2.24``),
    so it is eligible for ``PAPER`` (always ``SHADOW`` in ``tinvest_live``).
    ``tqbr_cross_sectional_momentum`` and ``tqbr_ibs_mean_reversion`` stay strictly
    in ``SHADOW`` (observation only).
    """
    from src.bots.runner import (
        AutopilotBotCreateRequest,
    )

    tqbr_common = [
        "SBER",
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
        "SNGS",
        "NLMK",
        "CHMF",
        "MTSS",
        "ALRS",
        "PHOR",
    ]
    forts_basket = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
    promoted_mode: Literal["SHADOW", "PAPER"] = "SHADOW" if self._is_live_broker_mode() else "PAPER"
    preset_specs = [
        AutopilotBotCreateRequest(
            bot_id="forts_1d_carry_trend",
            name_ru="FORTS 1D Carry-Trend (асимметр.)",
            strategy_id="forts_carry_trend",
            timeframe=Timeframe.D1,
            tickers=forts_basket,
            execution_mode="limit_pullback",
            risk_pct=Decimal("0.75"),
            tp_atr_mult=Decimal("3.5"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.25"),
            mode=promoted_mode,
        ),
        AutopilotBotCreateRequest(
            bot_id="tqbr_1d_xmom",
            name_ru="TQBR 1D X-Sectional Momentum",
            strategy_id="tqbr_cross_sectional_momentum",
            timeframe=Timeframe.D1,
            tickers=tqbr_common,
            execution_mode="market_open",
            risk_pct=Decimal("0.75"),
            tp_atr_mult=Decimal("4.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=20,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.50"),
            mode="SHADOW",
        ),
        AutopilotBotCreateRequest(
            bot_id="tqbr_1d_ibs_mr",
            name_ru="TQBR 1D IBS Mean-Reversion",
            strategy_id="tqbr_ibs_mean_reversion",
            timeframe=Timeframe.D1,
            tickers=tqbr_common,
            execution_mode="limit_pullback",
            risk_pct=Decimal("0.50"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=7,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.50"),
            mode="SHADOW",
        ),
    ]
    deployed: list[dict[str, Any]] = []
    created_count = 0
    for spec in preset_specs:
        bot_payload, created = self._upsert_preset_bot(spec)
        deployed.append(bot_payload)
        if created:
            created_count += 1
    return {
        "preset": "sandbox-equities",
        "created_count": created_count,
        "total_bots": len(deployed),
        "bots": deployed,
    }


def deploy_sandbox_pairs_preset(self: Any) -> dict[str, Any]:
    """Idempotently deploy Stage 17C/17D pairs stat-arb bots.

    Stage 17D honest quant audit demoted ``SBER/SBERP`` ``long_only_switch`` strictly
    to ``SHADOW``: 91.5% of gross P&L (+412k of +450k RUB) came from accidental long
    ``SBER`` market beta on rebound days, while pure spread alpha (+38.4k RUB) was
    smaller than round-trip costs (44.5k RUB). Market-neutral ``long_short`` with
    16%/yr stock borrow is deeply unprofitable. All three pairs stay in ``SHADOW``.
    """
    from src.bots.runner import (
        AutopilotBotCreateRequest,
    )

    preset_specs = [
        AutopilotBotCreateRequest(
            bot_id="pairs_sber_sberp",
            name_ru="Пары SBER/SBERP (Switch, SHADOW — beta audit)",
            strategy_id="pairs_zscore_reversion",
            timeframe=Timeframe.D1,
            tickers=["SBER", "SBERP"],
            execution_mode="market_open",
            risk_pct=Decimal("0.75"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.50"),
            mode="SHADOW",
        ),
        AutopilotBotCreateRequest(
            bot_id="pairs_sngs_sngsp",
            name_ru="Пары SNGS/SNGSP (Switch, SHADOW)",
            strategy_id="pairs_zscore_reversion",
            timeframe=Timeframe.D1,
            tickers=["SNGS", "SNGSP"],
            execution_mode="market_open",
            risk_pct=Decimal("0.50"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.00"),
            mode="SHADOW",
        ),
        AutopilotBotCreateRequest(
            bot_id="pairs_fx_usdrubf_cnyrubf",
            name_ru="Пары FX USDRUBF/CNYRUBF (SHADOW)",
            strategy_id="pairs_zscore_reversion",
            timeframe=Timeframe.D1,
            tickers=["USDRUBF", "CNYRUBF"],
            execution_mode="market_open",
            risk_pct=Decimal("0.50"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.00"),
            mode="SHADOW",
        ),
    ]
    deployed: list[dict[str, Any]] = []
    created_count = 0
    for spec in preset_specs:
        bot_payload, created = self._upsert_preset_bot(spec)
        deployed.append(bot_payload)
        if created:
            created_count += 1
    return {
        "preset": "sandbox-pairs",
        "created_count": created_count,
        "total_bots": len(deployed),
        "bots": deployed,
    }


def deploy_sandbox_commodities_preset(self: Any) -> dict[str, Any]:
    """Idempotently deploy Stage 17E/17F FORTS dated commodity futures bots in strict SHADOW.

    Hard-blocked in ``tinvest_live``. Per the honest Stage 17F benchmark on the 8-contract
    liquid basket (``BR/NG/SV/GD/PT/PD/CE/CC``, 0 bps daily funding + honest roll costs):
    * ``comm_vol_squeeze_1d`` reached ``CANDIDATE_WATCH`` (Stress 2x = +81.5k RUB,
      daily_t = 1.64, trade_t = 1.83, DD = 4.17%, r = +0.07 vs Core7 Trio);
    * ``comm_donchian_1d`` reached ``CANDIDATE_WATCH`` (Stress 2x = +43.6k RUB,
      daily_t = 1.16, trade_t = 1.45, r = +0.11);
    * ``comm_tsmom_cont_1d`` stayed positive in Stress 2x (+5.7k RUB, DD = 0.94%,
      daily_t = 0.86, r = +0.07).
    None cleared ``PROMOTED_SHADOW`` (daily_t >= 1.65 & trade_t >= 1.65), so all deploy
    strictly in ``SHADOW``.
    """
    from src.bots.runner import (
        AutopilotBotCreateRequest,
        BotBlockedError,
    )

    if self._is_live_broker_mode():
        raise BotBlockedError(
            "Пресет Товары FORTS (sandbox-commodities) заблокирован в режиме tinvest_live."
        )
    commodity_tickers = [
        "BR_CONT",
        "NG_CONT",
        "SV_CONT",
        "GD_CONT",
        "PT_CONT",
        "PD_CONT",
        "CE_CONT",
        "CC_CONT",
    ]
    smart_exit = ExitPolicy(
        breakeven_r=Decimal("1.2"),
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )
    preset_specs = [
        AutopilotBotCreateRequest(
            bot_id="comm_donchian_1d",
            name_ru="Товары Donchian+Cluster (SHADOW, WATCH)",
            strategy_id="donchian_breakout",
            timeframe=Timeframe.D1,
            tickers=commodity_tickers,
            execution_mode="market_open",
            risk_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("2.00"),
            exit_policy=smart_exit,
            mode="SHADOW",
        ),
        AutopilotBotCreateRequest(
            bot_id="comm_tsmom_cont_1d",
            name_ru="Товары TSMOM Continuous buf=35% (SHADOW)",
            strategy_id="forts_tsmom_continuous",
            timeframe=Timeframe.D1,
            tickers=commodity_tickers,
            execution_mode="market_open",
            risk_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("2.00"),
            mode="SHADOW",
        ),
        AutopilotBotCreateRequest(
            bot_id="comm_vol_squeeze_1d",
            name_ru="Товары Vol-Squeeze+SmartExit (SHADOW)",
            strategy_id="volatility_squeeze",
            timeframe=Timeframe.D1,
            tickers=commodity_tickers,
            execution_mode="market_open",
            risk_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("2.00"),
            exit_policy=smart_exit,
            mode="SHADOW",
        ),
    ]
    deployed: list[dict[str, Any]] = []
    created_count = 0
    for spec in preset_specs:
        bot_payload, created = self._upsert_preset_bot(spec)
        deployed.append(bot_payload)
        if created:
            created_count += 1
    return {
        "preset": "sandbox-commodities",
        "created_count": created_count,
        "total_bots": len(deployed),
        "bots": deployed,
    }


def deploy_sandbox_portable_alpha_preset(self: Any) -> dict[str, Any]:
    """Idempotently deploy Stage 17G 4-leg Stress-Hardened Portable Alpha fleet.

    Hard-blocked in ``tinvest_live`` (``AI-to-Money`` wall). Applies the honest
    Stage 17G benchmark verdicts:
    * ``pa_core_vol_squeeze_1d`` (``PROMOTED_SHADOW``: ``S2x=+191.7k``, ``DD=3.29%``,
      ``dt=2.41``, ``tt=3.22`` with ``min_atr_to_cost_ratio=4.0``) -> ``PAPER``
      in sandbox (strictly ``SHADOW`` in live).
    * ``pa_core_carry_trend_1d`` (``PROMOTED_SHADOW``: ``S2x=+83.1k``, ``dt=1.83``,
      ``tt=2.68`` with ``e2c=OFF``) -> ``PAPER`` in sandbox (strictly ``SHADOW`` in live).
    * ``pa_comm_vol_squeeze_1d`` (``CANDIDATE_WATCH``: ``dt=1.64 < 1.65``) -> ``SHADOW``.
    * ``pa_comm_donchian_1d`` (``CANDIDATE_WATCH``: ``dt=1.16 < 1.65``) -> ``SHADOW``.

    Configures portfolio risk to the winning Stage 17G settings:
    ``allocation_mode="risk_parity"``, ``VT=12%``, ``max_vol_scale=3.00``,
    ``cash_overlay_enabled=True`` (``LQDT 80%``).
    """
    from src.bots.runner import (
        AutopilotBotCreateRequest,
        AutopilotPortfolioRiskUpdateRequest,
        BotBlockedError,
    )

    if self._is_live_broker_mode():
        raise BotBlockedError(
            "Стена AI-to-Money: пресет Portable Alpha жёстко заблокирован в tinvest_live."
        )
    forts_basket = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
    commodity_basket = [
        "BR_CONT",
        "NG_CONT",
        "SV_CONT",
        "GD_CONT",
        "PT_CONT",
        "PD_CONT",
        "CE_CONT",
        "CC_CONT",
    ]
    smart_exit = ExitPolicy(
        breakeven_r=Decimal("1.2"),
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )
    promoted_mode: Literal["SHADOW", "PAPER"] = "SHADOW" if self._is_live_broker_mode() else "PAPER"
    preset_specs = [
        AutopilotBotCreateRequest(
            bot_id="pa_core_vol_squeeze_1d",
            name_ru="PA Core Vol-Squeeze+SE (E2C≥4)",
            strategy_id="volatility_squeeze",
            timeframe=Timeframe.D1,
            tickers=forts_basket,
            execution_mode="market_open",
            risk_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("2.50"),
            exit_policy=smart_exit,
            min_atr_to_cost_ratio=Decimal("4.00"),
            mode=promoted_mode,
        ),
        AutopilotBotCreateRequest(
            bot_id="pa_core_carry_trend_1d",
            name_ru="PA Core Carry-Trend+SE",
            strategy_id="forts_carry_trend",
            timeframe=Timeframe.D1,
            tickers=forts_basket,
            execution_mode="market_open",
            risk_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("2.50"),
            exit_policy=smart_exit,
            min_atr_to_cost_ratio=None,
            mode=promoted_mode,
        ),
        AutopilotBotCreateRequest(
            bot_id="pa_comm_vol_squeeze_1d",
            name_ru="PA Comm Vol-Squeeze 8B (SHADOW)",
            strategy_id="volatility_squeeze",
            timeframe=Timeframe.D1,
            tickers=commodity_basket,
            execution_mode="market_open",
            risk_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("2.50"),
            exit_policy=smart_exit,
            min_atr_to_cost_ratio=None,
            mode="SHADOW",
        ),
        AutopilotBotCreateRequest(
            bot_id="pa_comm_donchian_1d",
            name_ru="PA Comm Donchian 8B (SHADOW)",
            strategy_id="donchian_breakout",
            timeframe=Timeframe.D1,
            tickers=commodity_basket,
            execution_mode="market_open",
            risk_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("2.50"),
            exit_policy=smart_exit,
            min_atr_to_cost_ratio=None,
            mode="SHADOW",
        ),
    ]
    deployed: list[dict[str, Any]] = []
    created_count = 0
    for spec in preset_specs:
        bot_payload, created = self._upsert_preset_bot(spec)
        deployed.append(bot_payload)
        if created:
            created_count += 1

    # Persist winning Stage 17G portfolio risk defaults.
    self.update_portfolio_risk_config(
        AutopilotPortfolioRiskUpdateRequest(
            vol_target_enabled=True,
            target_annual_vol_pct=Decimal("12.00"),
            max_vol_scale=Decimal("3.00"),
            cash_overlay_enabled=True,
            cash_overlay_target_pct=Decimal("80.00"),
            allocation_mode="risk_parity",
        )
    )
    return {
        "preset": "sandbox-portable-alpha",
        "created_count": created_count,
        "total_bots": len(deployed),
        "allocation_mode": "risk_parity",
        "target_annual_vol_pct": "12.00",
        "max_vol_scale": "3.00",
        "bots": deployed,
    }


def deploy_sandbox_bonds_preset(self: Any) -> dict[str, Any]:
    """Idempotently deploy the liquid OFZ-PD ``bond_carry_rotation`` bot in safe SHADOW mode.

    Long-only over verified TQOB OFZ-PD issues plus ``RGBIF``. Defaults strictly to
    ``SHADOW`` until operator verifies Walk-Forward OOS promotion.
    """
    from src.bots.runner import (
        AutopilotBotCreateRequest,
    )

    bonds_basket = [
        "SU26238RMFS4",
        "SU26243RMFS4",
        "SU26244RMFS2",
        "SU26246RMFS7",
        "SU26247RMFS5",
        "SU26248RMFS3",
        "RGBIF",
    ]
    spec = AutopilotBotCreateRequest(
        bot_id="bonds_1d_carry_rotation",
        name_ru="ОФЗ 1D Carry + Rotation",
        strategy_id="bond_carry_rotation",
        timeframe=Timeframe.D1,
        tickers=bonds_basket,
        execution_mode="limit_pullback",
        risk_pct=Decimal("0.75"),
        tp_atr_mult=Decimal("4.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=40,
        ml_mode="off",
        max_cluster_risk_pct=Decimal("2.50"),
        mode="SHADOW",
    )
    bot_payload, created = self._upsert_preset_bot(spec)
    return {
        "preset": "sandbox-bonds",
        "created_count": 1 if created else 0,
        "total_bots": 1,
        "bots": [bot_payload],
    }


def deploy_sandbox_neo_intraday_preset(self: Any) -> dict[str, Any]:
    """Idempotently deploy SPBDMFUT neo-asset intraday bots in safe SHADOW mode.

    Stage 17A ablation showed negative OOS expectancy after realistic 6 bps spread
    on 1h/15m intraday neo-assets, so this preset strictly defaults to ``SHADOW``
    for live signal observation without auto-execution.
    """
    from src.bots.runner import (
        AutopilotBotCreateRequest,
    )

    neo_basket = [
        "TSLAPERPA",
        "NVDAPERPA",
        "AMDPERPA",
        "COINPERPA",
        "AAPLPERPA",
        "AMZNPERPA",
    ]
    neo_exit = ExitPolicy(
        breakeven_r=Decimal("1.0"),
        chandelier_atr_mult=Decimal("2.0"),
        force_eod_flat=True,
        eod_flat_time_msk="23:40",
    )
    preset_specs = [
        AutopilotBotCreateRequest(
            bot_id="neo_1h_intraday_momentum",
            name_ru="Neo 1H Intraday Momentum",
            strategy_id="neo_intraday_momentum",
            timeframe=Timeframe.H1,
            tickers=neo_basket,
            execution_mode="market_open",
            risk_pct=Decimal("0.50"),
            tp_atr_mult=Decimal("2.5"),
            sl_atr_mult=Decimal("1.5"),
            time_exit_bars=12,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.00"),
            exit_policy=neo_exit,
            force_eod_flat=True,
            mode="SHADOW",
        ),
    ]
    deployed: list[dict[str, Any]] = []
    created_count = 0
    for spec in preset_specs:
        bot_payload, created = self._upsert_preset_bot(spec)
        deployed.append(bot_payload)
        if created:
            created_count += 1
    return {
        "preset": "sandbox-neo-intraday",
        "created_count": created_count,
        "total_bots": len(deployed),
        "bots": deployed,
    }


def deploy_sandbox_global_macro_preset(self: Any) -> dict[str, Any]:
    """Idempotently deploy Stage 18A global macro continuous futures strictly in SHADOW.

    Hard-blocked in ``tinvest_live`` behind the ``AI-to-Money`` wall.
    """
    from src.bots.runner import (
        AutopilotBotCreateRequest,
        BotBlockedError,
    )

    if self._is_live_broker_mode():
        with self._session_factory() as session:
            self._log_drift_event(
                session,
                bot_id="autopilot",
                event_type="ai_to_money_blocked",
                severity="BLOCK",
                action="BLOCKED",
                previous_mode="SHADOW",
                new_mode="SHADOW",
                reason_ru=(
                    "Стена AI-to-Money: пресет Глобал (SHADOW) заблокирован в режиме tinvest_live."
                ),
                metrics={"preset": "sandbox-global-macro"},
                now=utc_now(),
            )
            session.commit()
        raise BotBlockedError(
            "Стена AI-to-Money: пресет sandbox-global-macro заблокирован в tinvest_live."
        )

    smart_exit = ExitPolicy(
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        breakeven_r=Decimal("1.2"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )
    global_eq = ["SF_CONT", "NA_CONT", "HS_CONT", "DX_CONT", "N2_CONT"]
    fx_g10 = ["ED_CONT", "JP_CONT", "GU_CONT", "UC_CONT"]
    ru_macro = ["RB_CONT", "MIX_CONT", "RI_CONT", "SI_CONT", "CR_CONT"]

    preset_specs = [
        AutopilotBotCreateRequest(
            bot_id="gm_global_eq_vol_squeeze_1d",
            name_ru="Global Equity Vol Squeeze 1D",
            strategy_id="volatility_squeeze",
            timeframe=Timeframe.D1,
            tickers=global_eq,
            execution_mode="market_open",
            risk_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("2.50"),
            exit_policy=smart_exit,
            min_atr_to_cost_ratio=Decimal("4.0"),
            mode="SHADOW",
        ),
        AutopilotBotCreateRequest(
            bot_id="gm_fx_g10_donchian_1d",
            name_ru="FX G10 Donchian 1D",
            strategy_id="donchian_breakout",
            timeframe=Timeframe.D1,
            tickers=fx_g10,
            execution_mode="market_open",
            risk_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("2.50"),
            exit_policy=smart_exit,
            min_atr_to_cost_ratio=Decimal("4.0"),
            mode="SHADOW",
        ),
        AutopilotBotCreateRequest(
            bot_id="gm_ru_macro_tsmom_1d",
            name_ru="RU Macro TSMOM 1D",
            strategy_id="forts_tsmom_continuous",
            timeframe=Timeframe.D1,
            tickers=ru_macro,
            execution_mode="market_open",
            risk_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("2.50"),
            exit_policy=smart_exit,
            mode="SHADOW",
        ),
    ]
    deployed: list[dict[str, Any]] = []
    created_count = 0
    for spec in preset_specs:
        bot_payload, created = self._upsert_preset_bot(spec)
        deployed.append(bot_payload)
        if created:
            created_count += 1
    return {
        "preset": "sandbox-global-macro",
        "created_count": created_count,
        "total_bots": len(deployed),
        "bots": deployed,
    }


def deploy_sandbox_tactical_near_term_preset(self: Any) -> dict[str, Any]:
    """Idempotently deploy Stage 26 verified anti-ruin tactical legs strictly in SHADOW.

    Hard-blocked in BOTH ``tinvest_live`` and ``tinvest_readonly`` (``AI-to-Money`` wall)
    and respects the global Kill Switch. Never modifies existing ``pa_*`` Portable Alpha
    bots or portfolio-level risk config. Only the 3 honestly surviving legs from the
    Stage 26 stress audit (``S2x > 0`` on both full & 365d, ``DD <= 6.0%``, not
    ``COST_DOMINATED``) are included; all stay ``SHADOW`` because ``DSR(222)=0.6289``.
    """
    from src.bots.runner import (
        AutopilotBotCreateRequest,
        BotBlockedError,
    )

    if self._is_live_broker_mode() or self._is_readonly_broker_mode():
        mode_name = "tinvest_live" if self._is_live_broker_mode() else "tinvest_readonly"
        with self._session_factory() as session:
            self._log_drift_event(
                session,
                bot_id="autopilot",
                event_type="ai_to_money_blocked",
                severity="BLOCK",
                action="BLOCKED",
                previous_mode="SHADOW",
                new_mode="SHADOW",
                reason_ru=(
                    f"Стена AI-to-Money: пресет Тактика (SHADOW) заблокирован в режиме {mode_name}."
                ),
                metrics={"preset": "sandbox-tactical-near-term", "broker_mode": mode_name},
                now=utc_now(),
            )
            session.commit()
        raise BotBlockedError(
            f"Стена AI-to-Money: пресет sandbox-tactical-near-term заблокирован в {mode_name}."
        )

    if self._is_global_kill_active():
        raise BotBlockedError(
            "Нельзя развернуть пресет Тактика (SHADOW) при активном глобальном Kill Switch."
        )

    forts_basket = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
    ru_macro_basket = ["RB_CONT", "MIX_CONT", "RI_CONT", "SI_CONT", "CR_CONT"]
    smart_exit = ExitPolicy(
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        breakeven_r=Decimal("1.2"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )
    preset_specs = [
        AutopilotBotCreateRequest(
            bot_id="tact_forts_vol_squeeze_1d",
            name_ru="Тактика FORTS Vol-Squeeze 1D (SHADOW · Анти-слив)",
            strategy_id="volatility_squeeze",
            timeframe=Timeframe.D1,
            tickers=forts_basket,
            execution_mode="market_open",
            risk_pct=Decimal("0.35"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.50"),
            dd_throttle_pct=Decimal("3.00"),
            daily_stop_limit_rub=Decimal("15000.00"),
            exit_policy=smart_exit,
            min_atr_to_cost_ratio=Decimal("4.00"),
            mode="SHADOW",
        ),
        AutopilotBotCreateRequest(
            bot_id="tact_forts_carry_trend_1d",
            name_ru="Тактика FORTS Carry-Trend 1D (SHADOW · Анти-слив)",
            strategy_id="forts_carry_trend",
            timeframe=Timeframe.D1,
            tickers=forts_basket,
            execution_mode="market_open",
            risk_pct=Decimal("0.35"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.50"),
            dd_throttle_pct=Decimal("3.00"),
            daily_stop_limit_rub=Decimal("15000.00"),
            exit_policy=smart_exit,
            min_atr_to_cost_ratio=Decimal("4.00"),
            mode="SHADOW",
        ),
        AutopilotBotCreateRequest(
            bot_id="tact_ru_macro_vol_squeeze_1d",
            name_ru="Тактика RU Macro Vol-Squeeze 1D (SHADOW · Анти-слив)",
            strategy_id="volatility_squeeze",
            timeframe=Timeframe.D1,
            tickers=ru_macro_basket,
            execution_mode="market_open",
            risk_pct=Decimal("0.35"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.50"),
            dd_throttle_pct=Decimal("3.00"),
            daily_stop_limit_rub=Decimal("15000.00"),
            exit_policy=smart_exit,
            min_atr_to_cost_ratio=Decimal("4.00"),
            mode="SHADOW",
        ),
    ]
    deployed: list[dict[str, Any]] = []
    created_count = 0
    for spec in preset_specs:
        bot_payload, created = self._upsert_preset_bot(spec)
        deployed.append(bot_payload)
        if created:
            created_count += 1
    return {
        "preset": "sandbox-tactical-near-term",
        "mode": "SHADOW",
        "created_count": created_count,
        "total_bots": len(deployed),
        "anti_ruin": {
            "risk_per_trade_pct": "0.35",
            "max_portfolio_heat_pct": "3.50",
            "max_cluster_risk_pct": "1.50",
            "daily_stop_limit_pct": "1.50",
            "loss_streak_pause": 3,
            "freeze_max_dd_pct": "5.00",
        },
        "bots": deployed,
    }


def deploy_sandbox_structural_alpha_preset(self: Any) -> dict[str, Any]:
    """Idempotently deploy Stage 27 surviving structural leg strictly in SHADOW.

    Hard-blocked in BOTH ``tinvest_live`` and ``tinvest_readonly`` (``AI-to-Money`` wall)
    and respects the global Kill Switch. Never modifies existing ``pa_*`` Portable Alpha
    or ``tact_*`` Stage 26 bots or portfolio-level risk config.

    Per the honest Stage 27 pre-registered 18-hypothesis audit, ONLY ``H07``
    (``FORTS_PERP:structural_perp_short_carry_trend``: ``N=199``, ``S2x=+16 118.30 RUB``,
    ``365d S2x=+30 477.31 RUB``, ``DD=6.98%``, ``WF=2/3``, funding ``-59%`` vs base)
    survived ``Stress 2x`` as a new non-option strategy. All other tested structural
    sleeves (``OFZ``/``VDO`` vs ``LQDT``, ``FX_G10``/``COMMODITIES``/``Neo`` dispersion,
    ``RGBIF``, and ``ROPD`` options) are honestly excluded and listed in ``excluded_sleeves``.
    """
    from src.bots.runner import (
        AutopilotBotCreateRequest,
        BotBlockedError,
    )

    if self._is_live_broker_mode() or self._is_readonly_broker_mode():
        mode_name = "tinvest_live" if self._is_live_broker_mode() else "tinvest_readonly"
        with self._session_factory() as session:
            self._log_drift_event(
                session,
                bot_id="autopilot",
                event_type="ai_to_money_blocked",
                severity="BLOCK",
                action="BLOCKED",
                previous_mode="SHADOW",
                new_mode="SHADOW",
                reason_ru=(
                    f"Стена AI-to-Money: пресет Структура (SHADOW) заблокирован в {mode_name}."
                ),
                metrics={"preset": "sandbox-structural-alpha", "broker_mode": mode_name},
                now=utc_now(),
            )
            session.commit()
        raise BotBlockedError(
            f"Стена AI-to-Money: пресет sandbox-structural-alpha заблокирован в {mode_name}."
        )

    if self._is_global_kill_active():
        raise BotBlockedError(
            "Нельзя развернуть пресет Структура (SHADOW) при активном глобальном Kill Switch."
        )

    forts_basket = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
    smart_exit = ExitPolicy(
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        breakeven_r=Decimal("1.2"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )
    preset_specs = [
        AutopilotBotCreateRequest(
            bot_id="struct_perp_short_carry_1d",
            name_ru="Структура FORTS Perp Short-Carry 1D (SHADOW)",
            strategy_id="structural_perp_short_carry_trend",
            timeframe=Timeframe.D1,
            tickers=forts_basket,
            execution_mode="market_open",
            risk_pct=Decimal("0.50"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("1.50"),
            dd_throttle_pct=Decimal("3.00"),
            daily_stop_limit_rub=Decimal("15000.00"),
            exit_policy=smart_exit,
            mode="SHADOW",
        ),
    ]
    deployed: list[dict[str, Any]] = []
    created_count = 0
    for spec in preset_specs:
        bot_payload, created = self._upsert_preset_bot(spec)
        deployed.append(bot_payload)
        if created:
            created_count += 1
    return {
        "preset": "sandbox-structural-alpha",
        "mode": "SHADOW",
        "created_count": created_count,
        "total_bots": len(deployed),
        "anti_ruin": {
            "risk_per_trade_pct": "0.50",
            "max_portfolio_heat_pct": "5.00",
            "max_cluster_risk_pct": "1.50",
            "daily_stop_limit_pct": "1.50",
            "dd_throttle_pct": "3.00",
            "min_go_buffer_pct": "15.00",
        },
        "excluded_sleeves": [
            "ofz_curve_rotation (below 100% LQDT 17.98% CAGR)",
            "ofz_rgbif_trend (REJECTED: STRESS2X_NEG -26,958 RUB)",
            "vdo_carry_shield (below 100% LQDT + survivorship bias caveat)",
            "xasset_fx_g10 (REJECTED: COST_DOMINATED, S2x -28,869 RUB)",
            "xasset_commodities (REJECTED: COST_DOMINATED, S2x -47,863 RUB)",
            "xasset_combined (REJECTED: DD_BREACH 9.35%, S2x -142,931 RUB)",
            "xasset_neo_crypto (REJECTED: LOW_SAMPLE N=1)",
            "ropd_options (execution_blocked=True, negative Stress 2x across all 9 runs)",
        ],
        "bots": deployed,
    }
