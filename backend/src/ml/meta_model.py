"""Local personal Meta-Model (CatBoost preferred, HistGradientBoosting fallback).

Predicts personalized probability of a profitable trade strictly from causal entry-time
market and behavioral features. Trained chronologically (80/20 split, zero shuffling).
"""

from __future__ import annotations

import json
import logging
import math
import pickle
import threading
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import numpy as np

from src.domain.models import ZERO, q2

logger = logging.getLogger(__name__)

MIN_TRAIN_TRADES = 30
STRONG_THRESHOLD_PCT = 58.0
WEAK_THRESHOLD_PCT = 42.0
FILTER_PROB_THRESHOLD = 0.50
TOP_BUCKET_THRESHOLD = 0.55

FEATURE_ORDER: tuple[str, ...] = (
    "session_phase",
    "hour_msk",
    "weekday",
    "asset_class",
    "side",
    "rvol_at_entry",
    "vwap_dist_pct",
    "ema20_dist_pct",
    "market_regime",
    "minutes_since_prev_trade",
    "prev_losses_streak",
    "trades_today_before",
    "commission_to_gross_ratio",
)

CAT_FEATURES: tuple[str, ...] = (
    "session_phase",
    "asset_class",
    "side",
    "market_regime",
)

CAT_FEATURE_INDICES: list[int] = [FEATURE_ORDER.index(k) for k in CAT_FEATURES]

CAT_VOCABS: dict[str, tuple[str, ...]] = {
    "session_phase": (
        "MORNING",
        "MAIN_OPEN_90M",
        "MAIN_MID",
        "MAIN_CLOSE",
        "EVENING",
        "WEEKEND",
    ),
    "asset_class": ("stock", "futures", "etf", "bond", "index"),
    "side": ("LONG", "SHORT"),
    "market_regime": (
        "calm_trend_up",
        "calm_trend_down",
        "choppy_range",
        "high_vol_stress",
        "unknown",
    ),
}

NUMERIC_DEFAULTS: dict[str, float] = {
    "hour_msk": 13.0,
    "weekday": 2.0,
    "rvol_at_entry": 1.0,
    "vwap_dist_pct": 0.0,
    "ema20_dist_pct": 0.0,
    "minutes_since_prev_trade": 180.0,
    "prev_losses_streak": 0.0,
    "trades_today_before": 1.0,
    "commission_to_gross_ratio": 0.10,
}

# Detect installed gradient boosting engine once at import time.
_CATBOOST_AVAILABLE = False
_SKLEARN_AVAILABLE = False
_CatBoostClassifier: Any = None
_CatBoostPool: Any = None
_HistGradientBoostingClassifier: Any = None

try:
    from catboost import CatBoostClassifier as _CBC
    from catboost import Pool as _CBPool

    _CatBoostClassifier = _CBC
    _CatBoostPool = _CBPool
    _CATBOOST_AVAILABLE = True
except Exception:  # noqa: BLE001
    _CATBOOST_AVAILABLE = False

try:
    from sklearn.ensemble import HistGradientBoostingClassifier as _HGBC

    _HistGradientBoostingClassifier = _HGBC
    _SKLEARN_AVAILABLE = True
except Exception:  # noqa: BLE001
    _SKLEARN_AVAILABLE = False


def detect_engine() -> Literal["catboost", "hist_gradient_boosting"]:
    """Return active gradient boosting backend preferring CatBoost."""
    if _CATBOOST_AVAILABLE:
        return "catboost"
    if _SKLEARN_AVAILABLE:
        return "hist_gradient_boosting"
    raise RuntimeError("Ни catboost, ни scikit-learn не установлены. Выполните `uv add catboost`.")


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def _safe_float(raw: Any, default: float) -> float:
    if raw is None or raw == "":
        return default
    try:
        val = float(raw)
        return val if math.isfinite(val) else default
    except (TypeError, ValueError):
        return default


def _norm_cat(key: str, raw: Any) -> str:
    vocab = CAT_VOCABS[key]
    if raw is None:
        return vocab[0]
    text = str(raw).strip()
    if key in ("session_phase", "side"):
        text = text.upper()
        if text == "BUY":
            text = "LONG"
        elif text == "SELL":
            text = "SHORT"
    else:
        text = text.lower()
    if text in vocab:
        return text
    return "unknown" if "unknown" in vocab else vocab[0]


def _extract_feature_row(raw: dict[str, Any]) -> list[Any]:
    row: list[Any] = []
    for key in FEATURE_ORDER:
        if key in CAT_VOCABS:
            row.append(_norm_cat(key, raw.get(key)))
        else:
            row.append(_safe_float(raw.get(key), NUMERIC_DEFAULTS[key]))
    return row


def _encode_numeric_matrix(rows: list[list[Any]]) -> np.ndarray:
    """Encode mixed cat+numeric rows into a float64 matrix for sklearn HGB."""
    mat = np.zeros((len(rows), len(FEATURE_ORDER)), dtype=np.float64)
    for i, row in enumerate(rows):
        for j, key in enumerate(FEATURE_ORDER):
            if key in CAT_VOCABS:
                vocab = CAT_VOCABS[key]
                val = str(row[j])
                mat[i, j] = float(vocab.index(val)) if val in vocab else 0.0
            else:
                mat[i, j] = float(row[j])
    return mat


def _compute_roc_auc(y_true: np.ndarray, y_prob: np.ndarray) -> float | None:
    """Compute exact ROC-AUC via rank statistics (safe for ties and single-class inputs)."""
    n = len(y_true)
    if n < 2:
        return None
    pos = int(np.sum(y_true == 1))
    neg = n - pos
    if pos == 0 or neg == 0:
        return None

    order = np.argsort(y_prob, kind="mergesort")
    sorted_probs = y_prob[order]
    ranks = np.empty(n, dtype=np.float64)
    i = 0
    while i < n:
        j = i + 1
        while j < n and sorted_probs[j] == sorted_probs[i]:
            j += 1
        avg_rank = 0.5 * (i + 1 + j)
        ranks[order[i:j]] = avg_rank
        i = j

    pos_rank_sum = float(np.sum(ranks[y_true == 1]))
    auc = (pos_rank_sum - pos * (pos + 1) / 2.0) / (pos * neg)
    return round(float(max(0.0, min(1.0, auc))), 4)


def _format_factor_label_ru(key: str, raw_features: dict[str, Any]) -> str:
    """Produce a clear, human-readable Russian factor label tailored to the input value."""
    if key == "session_phase":
        phase = _norm_cat("session_phase", raw_features.get("session_phase"))
        mapping = {
            "MAIN_OPEN_90M": "Открытие основной сессии",
            "MAIN_MID": "Середина основной сессии",
            "MAIN_CLOSE": "Закрытие основной сессии",
            "EVENING": "Тонкая вечерняя сессия",
            "MORNING": "Утренняя сессия",
            "WEEKEND": "Сессия выходного дня",
        }
        return mapping.get(phase, "Фаза торговой сессии")
    if key == "minutes_since_prev_trade":
        mins = _safe_float(raw_features.get("minutes_since_prev_trade"), 180.0)
        streak = int(_safe_float(raw_features.get("prev_losses_streak"), 0.0))
        if mins < 15.0 and streak >= 1:
            return "Повторный вход < 15 мин после убытка"
        if mins < 15.0:
            return "Быстрый повторный вход (< 15 мин)"
        return "Пауза после прошлой сделки"
    if key == "prev_losses_streak":
        streak = int(_safe_float(raw_features.get("prev_losses_streak"), 0.0))
        if streak >= 2:
            return f"Серия убытков ({streak} подряд)"
        if streak == 1:
            return "Предыдущая сделка убыточна"
        return "Без серии убытков"
    if key == "rvol_at_entry":
        rvol = _safe_float(raw_features.get("rvol_at_entry"), 1.0)
        if rvol >= 1.5:
            return f"Повышенный RVOL ({rvol:.1f}x)"
        if rvol <= 0.7:
            return f"Низкий RVOL ({rvol:.1f}x)"
        return "Относительный объём (RVOL)"
    if key == "vwap_dist_pct":
        dist = _safe_float(raw_features.get("vwap_dist_pct"), 0.0)
        if abs(dist) >= 1.0:
            return f"Далеко от VWAP ({dist:+.1f}%)"
        return "Дистанция до VWAP"
    if key == "ema20_dist_pct":
        dist = _safe_float(raw_features.get("ema20_dist_pct"), 0.0)
        if abs(dist) >= 2.0:
            return f"Отклонение от EMA20 ({dist:+.1f}%)"
        return "Положение относительно EMA20"
    if key == "commission_to_gross_ratio":
        ratio = _safe_float(raw_features.get("commission_to_gross_ratio"), 0.1)
        if ratio >= 0.35:
            return "Высокая доля комиссии"
        return "Комиссионная нагрузка"
    if key == "trades_today_before":
        cnt = int(_safe_float(raw_features.get("trades_today_before"), 0.0))
        if cnt >= 6:
            return f"Переторговка ({cnt} сделок за день)"
        return "Активность за день"
    if key == "hour_msk":
        hour = int(_safe_float(raw_features.get("hour_msk"), 13.0))
        return f"Час входа ({hour:02d}:00 МСК)"
    if key == "weekday":
        days = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
        wd = max(0, min(6, int(_safe_float(raw_features.get("weekday"), 0.0))))
        return f"День недели ({days[wd]})"
    if key == "market_regime":
        regime = _norm_cat("market_regime", raw_features.get("market_regime"))
        mapping = {
            "calm_trend_up": "Режим: спокойный рост",
            "calm_trend_down": "Режим: нисходящий тренд",
            "choppy_range": "Режим: нервный боковик",
            "high_vol_stress": "Режим: стрессовая волатильность",
        }
        return mapping.get(regime, "Рыночный режим")
    if key == "asset_class":
        ac = _norm_cat("asset_class", raw_features.get("asset_class"))
        return "Фьючерсы FORTS" if ac == "futures" else "Акции MOEX"
    if key == "side":
        sd = _norm_cat("side", raw_features.get("side"))
        return "Направление: шорт" if sd == "SHORT" else "Направление: лонг"
    return key


def _verdict_from_prob(win_prob_pct: float) -> Literal["STRONG", "NEUTRAL", "WEAK"]:
    if win_prob_pct >= STRONG_THRESHOLD_PCT:
        return "STRONG"
    if win_prob_pct >= WEAK_THRESHOLD_PCT:
        return "NEUTRAL"
    return "WEAK"


class PersonalMetaModel:
    """Thread-safe personal gradient-boosted Meta-Model with RAM cache and Shapley attribution."""

    def __init__(self, models_dir: Path | None = None) -> None:
        self._models_dir = models_dir or (Path("data") / "models" / "ml")
        self._lock = threading.RLock()
        self._engine: Literal["catboost", "hist_gradient_boosting"] = detect_engine()
        self._model: Any = None
        self._meta: dict[str, Any] = {}
        self._baseline_row: list[Any] = [
            CAT_VOCABS[k][0] if k in CAT_VOCABS else NUMERIC_DEFAULTS[k] for k in FEATURE_ORDER
        ]
        self._baseline_numeric: np.ndarray = _encode_numeric_matrix([self._baseline_row])[0]
        logger.info("PersonalMetaModel active engine: %s", self._engine)
        self._try_load_cached()

    @property
    def engine(self) -> str:
        return str(self._meta.get("engine") or self._engine)

    @property
    def models_dir(self) -> Path:
        return self._models_dir

    @property
    def meta_path(self) -> Path:
        return self._models_dir / "personal_meta_meta.json"

    @property
    def is_trained(self) -> bool:
        with self._lock:
            return self._model is not None

    def get_metadata(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._meta)

    def _model_file_for(self, engine: str) -> Path:
        ext = "cbm" if engine == "catboost" else "pkl"
        return self._models_dir / f"personal_meta.{ext}"

    def _try_load_cached(self) -> None:
        meta_path = self.meta_path
        if not meta_path.exists():
            return
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            saved_engine = str(meta.get("engine") or self._engine)
            model_path = self._model_file_for(saved_engine)
            if not model_path.exists():
                return

            if saved_engine == "catboost" and _CATBOOST_AVAILABLE:
                model = _CatBoostClassifier()
                model.load_model(str(model_path))
            elif saved_engine == "hist_gradient_boosting" and _SKLEARN_AVAILABLE:
                with model_path.open("rb") as fh:
                    model = pickle.load(fh)
            else:
                return

            with self._lock:
                self._model = model
                self._meta = meta
                if (
                    "baseline_row" in meta
                    and isinstance(meta["baseline_row"], list)
                    and len(meta["baseline_row"]) == len(FEATURE_ORDER)
                ):
                    self._baseline_row = meta["baseline_row"]
                    self._baseline_numeric = _encode_numeric_matrix([self._baseline_row])[0]
            logger.info("PersonalMetaModel loaded from %s (%s)", model_path, saved_engine)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to load cached PersonalMetaModel: %s", exc)

    def _compute_baseline_row(self, rows: list[list[Any]]) -> list[Any]:
        baseline: list[Any] = []
        for j, key in enumerate(FEATURE_ORDER):
            if key in CAT_VOCABS:
                counts: dict[str, int] = {}
                for r in rows:
                    val = str(r[j])
                    counts[val] = counts.get(val, 0) + 1
                mode_val = (
                    max(counts.items(), key=lambda item: item[1])[0]
                    if counts
                    else CAT_VOCABS[key][0]
                )
                baseline.append(mode_val)
            else:
                vals = [float(r[j]) for r in rows]
                baseline.append(float(np.median(vals)) if vals else NUMERIC_DEFAULTS[key])
        return baseline

    def train(self, trades: list[Any]) -> dict[str, Any]:
        """Train chronologically (80/20 split by entry_ts) on closed trades."""
        n = len(trades)
        if n < MIN_TRAIN_TRADES:
            return {
                "status": "not_enough_trades",
                "trades_count": n,
                "min_trades": MIN_TRAIN_TRADES,
                "engine": self._engine,
                "message_ru": (
                    f"Недостаточно закрытых сделок для обучения "
                    f"({n} из минимум {MIN_TRAIN_TRADES})."
                ),
            }

        # Strict chronological ordering — NO shuffling, NO future leakage.
        ordered = sorted(trades, key=lambda t: (t.entry_ts, t.exit_ts, t.ticker))
        split_idx = max(1, min(n - 1, int(n * 0.8)))

        rows: list[list[Any]] = []
        labels: list[int] = []
        pnls: list[Decimal] = []

        for trade in ordered:
            feats = dict(trade.features) if isinstance(trade.features, dict) else {}
            feats.setdefault("asset_class", trade.asset_class)
            feats.setdefault("side", trade.side)
            rows.append(_extract_feature_row(feats))
            pnl_dec = (
                trade.net_pnl_rub
                if isinstance(trade.net_pnl_rub, Decimal)
                else Decimal(str(trade.net_pnl_rub))
            )
            pnls.append(q2(pnl_dec))
            labels.append(1 if pnl_dec > ZERO else 0)

        train_rows = rows[:split_idx]
        val_rows = rows[split_idx:]
        y_train = np.array(labels[:split_idx], dtype=np.int32)
        y_val = np.array(labels[split_idx:], dtype=np.int32)
        val_pnls = pnls[split_idx:]

        if len(set(y_train.tolist())) < 2:
            return {
                "status": "not_enough_trades",
                "trades_count": n,
                "min_trades": MIN_TRAIN_TRADES,
                "engine": self._engine,
                "message_ru": (
                    "В обучающей выборке только один класс исходов "
                    "(все сделки в плюс или все в минус)."
                ),
            }

        baseline_row = self._compute_baseline_row(train_rows)
        t0 = time.perf_counter()

        if self._engine == "catboost":
            train_pool = _CatBoostPool(train_rows, y_train, cat_features=CAT_FEATURE_INDICES)
            val_pool = _CatBoostPool(val_rows, y_val, cat_features=CAT_FEATURE_INDICES)
            model = _CatBoostClassifier(
                iterations=220,
                depth=4,
                learning_rate=0.05,
                l2_leaf_reg=5.0,
                loss_function="Logloss",
                eval_metric="AUC",
                random_seed=42,
                thread_count=4,
                verbose=False,
                allow_writing_files=False,
            )
            model.fit(train_pool, eval_set=val_pool, verbose=False)
            val_probs = np.asarray(model.predict_proba(val_pool)[:, 1], dtype=np.float64)
        else:
            x_train_num = _encode_numeric_matrix(train_rows)
            x_val_num = _encode_numeric_matrix(val_rows)
            model = _HistGradientBoostingClassifier(
                max_iter=150,
                max_depth=4,
                learning_rate=0.06,
                min_samples_leaf=8,
                l2_regularization=1.0,
                categorical_features=CAT_FEATURE_INDICES,
                random_state=42,
            )
            model.fit(x_train_num, y_train)
            val_probs = np.asarray(model.predict_proba(x_val_num)[:, 1], dtype=np.float64)

        train_time_ms = int(round((time.perf_counter() - t0) * 1000.0))

        val_auc = _compute_roc_auc(y_val, val_probs)
        val_preds = (val_probs >= FILTER_PROB_THRESHOLD).astype(np.int32)
        val_accuracy = round(float(np.mean(val_preds == y_val)), 4)

        top_mask = val_probs >= TOP_BUCKET_THRESHOLD
        if int(np.sum(top_mask)) > 0:
            val_precision_top = round(float(np.mean(y_val[top_mask] == 1)), 4)
        else:
            val_precision_top = None

        val_pnl_baseline = q2(sum(val_pnls, ZERO))
        val_pnl_filtered = q2(
            sum(
                (
                    pnl
                    for pnl, prob in zip(val_pnls, val_probs, strict=True)
                    if prob >= FILTER_PROB_THRESHOLD
                ),
                ZERO,
            )
        )
        val_pnl_saved = q2(val_pnl_filtered - val_pnl_baseline)

        train_max_entry = ordered[split_idx - 1].entry_ts.astimezone(UTC).isoformat()
        val_min_entry = ordered[split_idx].entry_ts.astimezone(UTC).isoformat()

        self._models_dir.mkdir(parents=True, exist_ok=True)
        model_path = self._model_file_for(self._engine)
        if self._engine == "catboost":
            model.save_model(str(model_path))
        else:
            with model_path.open("wb") as fh:
                pickle.dump(model, fh)

        trained_at = datetime.now(tz=UTC).isoformat()
        metadata: dict[str, Any] = {
            "status": "trained",
            "engine": self._engine,
            "trades_count": n,
            "train_count": len(train_rows),
            "val_count": len(val_rows),
            "train_time_ms": train_time_ms,
            "val_auc": val_auc,
            "val_accuracy": val_accuracy,
            "val_precision_top_bucket": val_precision_top,
            "val_pnl_baseline_rub": format(val_pnl_baseline, "f"),
            "val_pnl_filtered_rub": format(val_pnl_filtered, "f"),
            "val_pnl_saved_rub": format(val_pnl_saved, "f"),
            "split_train_max_entry_ts": train_max_entry,
            "split_val_min_entry_ts": val_min_entry,
            "feature_order": list(FEATURE_ORDER),
            "baseline_row": baseline_row,
            "model_path": str(model_path),
            "trained_at": trained_at,
        }
        self.meta_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        with self._lock:
            self._model = model
            self._meta = metadata
            self._baseline_row = baseline_row
            self._baseline_numeric = _encode_numeric_matrix([baseline_row])[0]

        logger.info(
            "PersonalMetaModel trained (%s): n=%d (train=%d val=%d) in %dms auc=%s saved=%s",
            self._engine,
            n,
            len(train_rows),
            len(val_rows),
            train_time_ms,
            val_auc,
            format(val_pnl_saved, "f"),
        )
        return metadata

    def predict_trade_edge(self, features: dict[str, Any]) -> dict[str, Any] | None:
        """Predict win probability (%) and top-4 Russian feature contributions in pp."""
        with self._lock:
            model = self._model
            engine = str(self._meta.get("engine") or self._engine)
            baseline_numeric = self._baseline_numeric.copy()

        if model is None:
            return None

        row = _extract_feature_row(features)

        if engine == "catboost":
            pool = _CatBoostPool([row], cat_features=CAT_FEATURE_INDICES)
            prob = float(model.predict_proba(pool)[0, 1])
            shap_matrix = np.asarray(
                model.get_feature_importance(pool, type="ShapValues"),
                dtype=np.float64,
            )
            shap_vals = shap_matrix[0, :-1]
            base_margin = float(shap_matrix[0, -1])
            total_margin = base_margin + float(np.sum(shap_vals))
            full_prob = _sigmoid(total_margin)
            contributions: list[tuple[str, float]] = []
            for j, key in enumerate(FEATURE_ORDER):
                # Exact marginal impact in percentage points of removing feature j's SHAP term.
                without_j = _sigmoid(total_margin - float(shap_vals[j]))
                delta_pp = round((full_prob - without_j) * 100.0, 1)
                contributions.append((key, delta_pp))
        else:
            x_num = _encode_numeric_matrix([row])[0]
            batch = np.tile(x_num, (len(FEATURE_ORDER) + 1, 1))
            for j in range(len(FEATURE_ORDER)):
                batch[j + 1, j] = baseline_numeric[j]
            probs = np.asarray(model.predict_proba(batch)[:, 1], dtype=np.float64)
            prob = float(probs[0])
            contributions = []
            for j, key in enumerate(FEATURE_ORDER):
                delta_pp = round((prob - float(probs[j + 1])) * 100.0, 1)
                contributions.append((key, delta_pp))

        win_prob_pct = round(max(0.0, min(100.0, prob * 100.0)), 1)
        verdict = _verdict_from_prob(win_prob_pct)

        contributions.sort(key=lambda item: (-abs(item[1]), item[0]))
        top_factors = [
            {
                "key": key,
                "label": _format_factor_label_ru(key, features),
                "contribution_pp": delta_pp,
            }
            for key, delta_pp in contributions[:4]
        ]

        return {
            "win_prob_pct": win_prob_pct,
            "verdict": verdict,
            "engine": engine,
            "top_factors": top_factors,
        }
