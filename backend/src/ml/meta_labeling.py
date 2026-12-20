"""Purged Walk-Forward ML Meta-Labeling (Stage 15B).

Invariants
----------
* Every feature in :func:`extract_meta_features` is strictly causal (computed from
  ``BarContext`` at bar ``<= idx`` and the emitted ``Signal``).
* Models and feature scalers are fit **strictly inside each train fold** on Triple-Barrier
  events whose exit timestamp is ``<= embargo_cutoff_ts`` (purged Walk-Forward).
* Although ``numpy`` / ``scipy`` / ``catboost`` operate in ``float64`` internally, every
  predicted probability is immediately quantized into ``Decimal("0.0001")`` at the boundary
  via :func:`quantize_proba_to_decimal` before entering the ``Decimal`` evaluator.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal

import numpy as np
from scipy.optimize import minimize

from src.bots.evaluator import GateConfig, ReplayConfig, _estimate_spread_bps, run_strategy_replay
from src.bots.strategies import BarContext, BotStrategy, Signal
from src.domain.models import ZERO, Timeframe, q4

MetaLabelMode = Literal["off", "meta_gate", "meta_sizing"]
MetaModelKind = Literal["l2_logistic", "shallow_catboost"]

META_FEATURE_NAMES: tuple[str, ...] = (
    "atr_pct_rank_60",
    "regime_trend_up",
    "regime_trend_down",
    "regime_choppy",
    "regime_stress",
    "spread_to_atr",
    "dist_ema20_atr",
    "dist_ema100_atr",
    "rvol",
    "rsi14",
    "signal_dir",
    "bb_kc_ratio",
    "weekday_norm",
    "session_is_main",
    "local_vol_20",
)

_MIN_CATBOOST_SAMPLES = 40
_MIN_CATBOOST_MINORITY = 5
_PROB_QUANT = Decimal("0.0001")
_ZERO_D = Decimal("0")
_HALF_D = Decimal("0.5")
_ONE_D = Decimal("1")
_SIZING_LOW = Decimal("0.45")
_SIZING_MID = Decimal("0.55")
_SIZING_HIGH = Decimal("0.65")
_SIZING_BOOST = Decimal("1.25")
_TEN_THOUSAND = Decimal("10000")
_EPS = 1e-8


def _to_float_safe(value: Decimal | None, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        out = float(value)
    except (ValueError, OverflowError):
        return default
    return out if np.isfinite(out) else default


def extract_meta_features(
    ctx: BarContext,
    signal: Signal,
    *,
    spread_bps: Decimal = _ZERO_D,
) -> tuple[float, ...]:
    """Extract strictly causal contextual features for a signal at bar ``ctx.idx``.

    Never reads future bars; only ``ctx`` (already prefix-invariant) and ``signal`` are used.
    """
    atr = ctx.atr
    close = ctx.bar.close
    spread_to_atr = 0.0
    if atr is not None and atr > ZERO and close > ZERO:
        atr_bps = atr / close * _TEN_THOUSAND
        if atr_bps > ZERO:
            spread_to_atr = _to_float_safe(spread_bps / atr_bps, 0.0)

    dist_ema20_atr = 0.0
    if atr is not None and atr > ZERO and ctx.ema20 is not None:
        dist_ema20_atr = _to_float_safe((close - ctx.ema20) / atr, 0.0)

    dist_ema100_atr = 0.0
    if atr is not None and atr > ZERO and ctx.ema100 is not None:
        dist_ema100_atr = _to_float_safe((close - ctx.ema100) / atr, 0.0)

    atr_rank = _to_float_safe(ctx.atr_pct_rank_60, 50.0) / 100.0
    rvol = min(10.0, max(0.0, _to_float_safe(ctx.rvol, 1.0)))
    rsi14 = _to_float_safe(ctx.rsi14, 50.0) / 100.0
    signal_dir = 1.0 if signal.direction == "LONG" else -1.0
    bb_kc_ratio = min(5.0, max(0.0, _to_float_safe(ctx.bb_kc_ratio, 1.0)))
    weekday_norm = float(ctx.ts.weekday()) / 6.0
    session_is_main = 1.0 if ctx.session == "main" else 0.0
    local_vol = min(1.0, max(0.0, _to_float_safe(ctx.local_vol_20, 0.0)))

    regime = ctx.regime_id
    return (
        atr_rank,
        1.0 if regime == "calm_trend_up" else 0.0,
        1.0 if regime == "calm_trend_down" else 0.0,
        1.0 if regime == "choppy_range" else 0.0,
        1.0 if regime == "high_vol_stress" else 0.0,
        min(5.0, max(0.0, spread_to_atr)),
        min(10.0, max(-10.0, dist_ema20_atr)),
        min(15.0, max(-15.0, dist_ema100_atr)),
        rvol,
        rsi14,
        signal_dir,
        bb_kc_ratio,
        weekday_norm,
        session_is_main,
        local_vol,
    )


def quantize_proba_to_decimal(prob: float) -> Decimal:
    """Strict ``float -> Decimal`` quantization boundary for ML probabilities (``q4``)."""
    if not np.isfinite(prob):
        return _HALF_D.quantize(_PROB_QUANT)
    clamped = min(1.0, max(0.0, float(prob)))
    try:
        dec = Decimal(f"{clamped:.8f}").quantize(_PROB_QUANT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return _HALF_D.quantize(_PROB_QUANT)
    if dec < _ZERO_D:
        return _ZERO_D.quantize(_PROB_QUANT)
    if dec > _ONE_D:
        return _ONE_D.quantize(_PROB_QUANT)
    return dec


def apply_meta_policy(
    prob: Decimal,
    mode: MetaLabelMode,
    *,
    min_prob: Decimal = _HALF_D,
) -> Decimal | None:
    """Map a quantized ML probability into a ``Decimal`` risk multiplier or ``None`` (skip).

    * ``off``: always ``Decimal("1")``
    * ``meta_gate``: ``Decimal("1")`` when ``prob >= min_prob``, else ``None``
    * ``meta_sizing``: ``None`` (< 0.45), ``0.5`` ([0.45, 0.55)),
      ``1.0`` ([0.55, 0.65)), ``1.25`` (>= 0.65).
    """
    if mode == "off":
        return _ONE_D
    if mode == "meta_gate":
        return _ONE_D if prob >= min_prob else None
    # meta_sizing
    if prob < _SIZING_LOW:
        return None
    if prob < _SIZING_MID:
        return _HALF_D
    if prob < _SIZING_HIGH:
        return _ONE_D
    return _SIZING_BOOST


def _sigmoid(z: np.ndarray) -> np.ndarray:
    z_clip = np.clip(z, -35.0, 35.0)
    return np.asarray(1.0 / (1.0 + np.exp(-z_clip)), dtype=np.float64)


class MetaLabelModel:
    """Fold-local regularized Meta-Label classifier (``l2_logistic`` or ``shallow_catboost``)."""

    def __init__(
        self,
        *,
        kind: MetaModelKind = "l2_logistic",
        l2_reg: float = 2.0,
        random_seed: int = 42,
    ) -> None:
        self.requested_kind: MetaModelKind = kind
        self.active_kind: str = kind
        self._l2_reg = max(0.01, float(l2_reg))
        self._random_seed = int(random_seed)
        self._mean: np.ndarray | None = None
        self._std: np.ndarray | None = None
        self._coef: np.ndarray | None = None
        self._intercept: float = 0.0
        self._constant_prob: float | None = 0.5
        self._catboost_model: object | None = None

    @property
    def is_fitted(self) -> bool:
        return (
            self._coef is not None
            or self._catboost_model is not None
            or self._constant_prob is not None
        )

    def fit(self, X: np.ndarray, y: np.ndarray) -> MetaLabelModel:
        """Fit scaler and model strictly on the supplied (purged) train fold."""
        features = np.asarray(X, dtype=np.float64)
        targets = np.asarray(y, dtype=np.float64).ravel()
        self._catboost_model = None
        self._coef = None
        self._constant_prob = None

        if features.ndim != 2 or len(features) == 0 or len(features) != len(targets):
            self.active_kind = "constant_prior"
            self._constant_prob = 0.5
            return self

        pos = int(np.sum(targets > 0.5))
        neg = len(targets) - pos
        base_rate = float(pos) / float(len(targets))
        if pos == 0 or neg == 0 or len(targets) < 6:
            self.active_kind = "constant_prior"
            self._constant_prob = base_rate
            return self

        if (
            self.requested_kind == "shallow_catboost"
            and len(targets) >= _MIN_CATBOOST_SAMPLES
            and min(pos, neg) >= _MIN_CATBOOST_MINORITY
        ):
            try:
                from catboost import CatBoostClassifier

                cb = CatBoostClassifier(
                    depth=2,
                    iterations=60,
                    learning_rate=0.05,
                    l2_leaf_reg=8.0,
                    random_seed=self._random_seed,
                    allow_writing_files=False,
                    verbose=False,
                    thread_count=2,
                )
                cb.fit(features, targets.astype(np.int32))
                self._catboost_model = cb
                self.active_kind = "shallow_catboost"
                return self
            except Exception:  # noqa: BLE001 - safe fallback to pure L2 logistic
                pass

        # Pure numpy/scipy L2-regularized logistic regression with fold-local StandardScaler.
        mean = np.mean(features, axis=0)
        std = np.std(features, axis=0)
        std = np.where(std > _EPS, std, 1.0)
        xs = (features - mean) / std
        n_samples, n_features = xs.shape
        reg = self._l2_reg

        def _loss_and_grad(params: np.ndarray) -> tuple[float, np.ndarray]:
            w = params[:n_features]
            b = float(params[n_features])
            logits = xs @ w + b
            probs = _sigmoid(logits)
            eps = 1e-12
            loss = -float(
                np.mean(targets * np.log(probs + eps) + (1.0 - targets) * np.log(1.0 - probs + eps))
            ) + 0.5 * (reg / float(n_samples)) * float(np.dot(w, w))
            diff = (probs - targets) / float(n_samples)
            grad_w = xs.T @ diff + (reg / float(n_samples)) * w
            grad_b = float(np.sum(diff))
            return loss, np.concatenate([grad_w, np.array([grad_b], dtype=np.float64)])

        init = np.zeros(n_features + 1, dtype=np.float64)
        init[n_features] = float(np.log((base_rate + 1e-4) / (1.0 - base_rate + 1e-4)))
        res = minimize(
            _loss_and_grad,
            init,
            jac=True,
            method="L-BFGS-B",
            options={"maxiter": 200},
        )
        self._mean = mean
        self._std = std
        self._coef = np.asarray(res.x[:n_features], dtype=np.float64)
        self._intercept = float(res.x[n_features])
        self.active_kind = "l2_logistic"
        return self

    def predict_proba_decimal(self, feature_row: Sequence[float]) -> Decimal:
        """Predict positive-class probability for one feature vector as quantized ``Decimal``."""
        if self._constant_prob is not None:
            return quantize_proba_to_decimal(self._constant_prob)
        row = np.asarray(feature_row, dtype=np.float64).reshape(1, -1)
        if self._catboost_model is not None:
            # CatBoostClassifier.predict_proba returns shape (1, 2).
            probs = self._catboost_model.predict_proba(row)  # type: ignore[attr-defined]
            return quantize_proba_to_decimal(float(probs[0][1]))
        if self._mean is not None and self._std is not None and self._coef is not None:
            xs = (row - self._mean) / self._std
            logit = float((xs @ self._coef).item() + self._intercept)
            prob = float(_sigmoid(np.array([logit], dtype=np.float64))[0])
            return quantize_proba_to_decimal(prob)
        return quantize_proba_to_decimal(0.5)

    def parameters_snapshot(self) -> tuple[tuple[float, ...], float, float | None]:
        """Return immutable numeric snapshot useful for zero-leakage unit tests."""
        if self._coef is None:
            return (), 0.0, self._constant_prob
        return tuple(float(v) for v in self._coef), float(self._intercept), None


@dataclass(frozen=True, slots=True)
class PurgedTrainSample:
    """Single purged Triple-Barrier training example strictly before embargo."""

    ticker: str
    entry_ts: datetime
    exit_ts: datetime
    features: tuple[float, ...]
    label: int
    pnl_r: Decimal


def collect_purged_train_events(
    train_contexts_by_ticker: dict[str, list[BarContext]],
    strategy: BotStrategy,
    replay_config_factory: Callable[[str], ReplayConfig],
    embargo_cutoff_ts: datetime,
    *,
    use_gates: bool = True,
    gate_config: GateConfig | None = None,
) -> tuple[list[PurgedTrainSample], int]:
    """Collect Triple-Barrier labeled train events and purge any overlapping embargo.

    Any trade whose ``exit_ts > embargo_cutoff_ts`` is strictly dropped (purged) so
    the meta-model never sees outcomes that spill into the embargo/test window.
    Returns ``(kept_samples, purged_count)``.
    """
    gates = gate_config or GateConfig()
    samples: list[PurgedTrainSample] = []
    purged_count = 0

    for ticker in sorted(train_contexts_by_ticker):
        ctxs = train_contexts_by_ticker[ticker]
        if len(ctxs) < 2:
            continue
        ctx_by_ts = {ctx.ts: ctx for ctx in ctxs}
        rcfg = replay_config_factory(ticker)
        replay = run_strategy_replay(
            [c.bar for c in ctxs],
            strategy,
            rcfg,
            use_gates=use_gates,
            gate_config=gates,
            contexts=ctxs,
        )
        for tr in replay.trades:
            entry_dt = datetime.fromisoformat(tr.entry_ts)
            exit_dt = datetime.fromisoformat(tr.exit_ts)
            if exit_dt > embargo_cutoff_ts:
                purged_count += 1
                continue
            sig_ctx = ctx_by_ts.get(entry_dt)
            if sig_ctx is None:
                continue
            sig = Signal(direction=tr.direction, reason=tr.entry_reason)
            spread_bps = _estimate_spread_bps(sig_ctx, gates)
            feats = extract_meta_features(sig_ctx, sig, spread_bps=spread_bps)
            label = 1 if tr.pnl_r > ZERO else 0
            samples.append(
                PurgedTrainSample(
                    ticker=ticker,
                    entry_ts=entry_dt,
                    exit_ts=exit_dt,
                    features=feats,
                    label=label,
                    pnl_r=q4(tr.pnl_r),
                )
            )
    return samples, purged_count


def train_meta_model_from_samples(
    samples: Sequence[PurgedTrainSample],
    *,
    kind: MetaModelKind = "l2_logistic",
    random_seed: int = 42,
) -> MetaLabelModel:
    """Fit a fold-local :class:`MetaLabelModel` on already-purged training samples."""
    model = MetaLabelModel(kind=kind, random_seed=random_seed)
    if not samples:
        return model.fit(np.empty((0, len(META_FEATURE_NAMES)), dtype=np.float64), np.empty(0))
    X = np.array([s.features for s in samples], dtype=np.float64)
    y = np.array([s.label for s in samples], dtype=np.float64)
    return model.fit(X, y)


def make_meta_policy_provider(
    model: MetaLabelModel,
    mode: MetaLabelMode,
    *,
    min_prob: Decimal = _HALF_D,
) -> Callable[[BarContext, Signal, Decimal], Decimal | None]:
    """Build a ``meta_policy_provider`` closure for :func:`run_portfolio_replay`."""

    def _provider(ctx: BarContext, signal: Signal, spread_bps: Decimal) -> Decimal | None:
        if mode == "off":
            return _ONE_D
        feats = extract_meta_features(ctx, signal, spread_bps=spread_bps)
        prob = model.predict_proba_decimal(feats)
        return apply_meta_policy(prob, mode, min_prob=min_prob)

    return _provider


def build_replay_config_for_ticker(
    ticker: str,
    timeframe: Timeframe,
    base: ReplayConfig,
    *,
    lot_size: int | None = None,
) -> ReplayConfig:
    """Helper cloning a base ReplayConfig for one ticker inside train-fold labeling."""
    payload = base.model_dump()
    payload["ticker"] = ticker
    payload["timeframe"] = timeframe
    if lot_size is not None and lot_size >= 1:
        payload["lot_size"] = lot_size
    return ReplayConfig.model_validate(payload)
