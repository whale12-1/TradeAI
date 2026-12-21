"""Stage 18B isolated options package (Black-76/BS pricing, strategies, ROPD chain, IV radar)."""

from src.options.pricing import (
    OptionGreeks,
    OptionPricingResult,
    PricingModel,
    price_option,
    solve_implied_volatility,
)
from src.options.strategy import (
    STRATEGY_PRESETS,
    OptionLeg,
    OptionStrategyAnalysis,
    OptionStrategyPresetInfo,
    PayoffPoint,
    UnderlyingLeg,
    analyze_option_strategy,
    build_option_strategy_preset,
)

__all__ = [
    "OptionGreeks",
    "OptionLeg",
    "OptionPricingResult",
    "OptionStrategyAnalysis",
    "OptionStrategyPresetInfo",
    "PayoffPoint",
    "PricingModel",
    "STRATEGY_PRESETS",
    "UnderlyingLeg",
    "analyze_option_strategy",
    "build_option_strategy_preset",
    "price_option",
    "solve_implied_volatility",
]
