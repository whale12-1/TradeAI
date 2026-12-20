"""Stage 10 trading-bot contour built on top of the thin Core."""

from src.bots.evaluator import (
    GateConfig,
    ReplayConfig,
    ReplayOutcome,
    StrategyReplayResult,
    evaluate_strategy_pair,
    run_strategy_replay,
)
from src.bots.runner import BotBlockedError, BotNotFoundError, BotReplayRequest, BotRunnerService
from src.bots.strategies import (
    BOT_STRATEGY_IDS,
    STRATEGIES,
    STRATEGIES_BY_ID,
    BarContext,
    BotStrategy,
    Signal,
    build_bar_contexts,
    list_bot_strategies,
)

__all__ = [
    "BOT_STRATEGY_IDS",
    "STRATEGIES",
    "STRATEGIES_BY_ID",
    "BarContext",
    "BotBlockedError",
    "BotNotFoundError",
    "BotReplayRequest",
    "BotRunnerService",
    "BotStrategy",
    "GateConfig",
    "ReplayConfig",
    "ReplayOutcome",
    "Signal",
    "StrategyReplayResult",
    "build_bar_contexts",
    "evaluate_strategy_pair",
    "list_bot_strategies",
    "run_strategy_replay",
]
