"""Compact CPU-only PyTorch 1D-CNN autoencoder and embedding index."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F  # noqa: N812
from torch.utils.data import DataLoader, TensorDataset

from src.db.market_store import MarketStore
from src.domain.models import Candle, Timeframe
from src.domain.universe import IMOEX_TICKER
from src.ml.features import (
    FEATURE_CHANNELS,
    WINDOW_SIZE,
    candles_to_arrays,
    extract_all_windows,
)

DEFAULT_EMBEDDING_DIM = 32
DEFAULT_EPOCHS = 8
DEFAULT_BATCH_SIZE = 256
DEFAULT_LR = 1e-3
DEFAULT_SEED = 42
CPU_DEVICE = torch.device("cpu")

ENCODER_FILENAME = "encoder.pt"
INDEX_FILENAME = "index.npz"
META_FILENAME = "meta.json"
INDEX_VERSION = 1


def configure_cpu_threads(max_threads: int = 4) -> None:
    """Cap PyTorch CPU threads safely without touching CUDA."""
    threads = max(1, int(max_threads))
    try:
        current = torch.get_num_threads()
        if current > threads:
            torch.set_num_threads(threads)
    except RuntimeError:
        # PyTorch forbids changing thread counts after parallel pools initialize.
        pass


class WindowAutoencoder(nn.Module):
    """Lightweight 1D-CNN autoencoder producing L2-normalized 32-d window embeddings."""

    def __init__(
        self,
        in_channels: int = FEATURE_CHANNELS,
        window_size: int = WINDOW_SIZE,
        embedding_dim: int = DEFAULT_EMBEDDING_DIM,
    ) -> None:
        super().__init__()
        if window_size != WINDOW_SIZE:
            raise ValueError(f"WindowAutoencoder expects window_size={WINDOW_SIZE}")
        self.in_channels = in_channels
        self.window_size = window_size
        self.embedding_dim = embedding_dim

        self.conv_encoder = nn.Sequential(
            nn.Conv1d(in_channels, 24, kernel_size=3, padding=1),
            nn.GELU(),
            nn.Conv1d(24, 32, kernel_size=3, stride=2, padding=1),
            nn.GELU(),
            nn.Conv1d(32, 32, kernel_size=3, stride=2, padding=1),
            nn.GELU(),
        )
        self.to_embedding = nn.Sequential(
            nn.Flatten(),
            nn.Linear(32 * 5, embedding_dim),
            nn.LayerNorm(embedding_dim),
        )
        self.from_embedding = nn.Sequential(
            nn.Linear(embedding_dim, 32 * 5),
            nn.GELU(),
        )
        self.conv_decoder = nn.Sequential(
            nn.ConvTranspose1d(32, 32, kernel_size=4, stride=2, padding=1),
            nn.GELU(),
            nn.ConvTranspose1d(32, 24, kernel_size=4, stride=2, padding=1),
            nn.GELU(),
            nn.Conv1d(24, in_channels, kernel_size=3, padding=1),
        )

    def encode(self, x: torch.Tensor) -> torch.Tensor:
        """Return L2-normalized embedding tensor ``(B, embedding_dim)`` on CPU."""
        h = self.conv_encoder(x.to(CPU_DEVICE))
        z = self.to_embedding(h)
        return F.normalize(z, p=2, dim=-1)

    def decode(self, z: torch.Tensor) -> torch.Tensor:
        h = self.from_embedding(z.to(CPU_DEVICE)).view(-1, 32, 5)
        out: torch.Tensor = self.conv_decoder(h)
        return out

    def forward(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        z = self.encode(x)
        recon = self.decode(z)
        return recon, z


@dataclass(frozen=True)
class MlIndexBundle:
    """Loaded trained encoder and precomputed embedding index."""

    model: WindowAutoencoder
    tickers: np.ndarray
    dates: np.ndarray
    bar_indices: np.ndarray
    embeddings: np.ndarray
    summaries: np.ndarray
    vol_atr_pct: np.ndarray
    meta: dict[str, Any]
    artifact_mtime_ns: int
    date_ordinals: np.ndarray | None = None


def compute_date_ordinals(dates: Sequence[str] | np.ndarray) -> np.ndarray:
    """Parse ISO ``YYYY-MM-DD`` dates into int32 ordinal array once for fast filtering."""
    n = len(dates)
    out = np.zeros(n, dtype=np.int32)
    for idx in range(n):
        raw = str(dates[idx])
        try:
            out[idx] = date.fromisoformat(raw[:10]).toordinal()
        except ValueError:
            out[idx] = 0
    return out


@dataclass(frozen=True)
class MlTrainingReport:
    """Summary returned after CPU training and index build."""

    models_dir: Path
    samples_count: int
    tickers_count: int
    epochs: int
    embedding_dim: int
    final_loss: float
    elapsed_sec: float
    device: str


def encode_tensors_cpu(
    model: WindowAutoencoder,
    tensors: np.ndarray,
    *,
    batch_size: int = 512,
) -> np.ndarray:
    """Run batched CPU inference to produce L2-normalized embeddings."""
    if len(tensors) == 0:
        return np.empty((0, model.embedding_dim), dtype=np.float32)

    model.eval()
    model.to(CPU_DEVICE)
    outputs: list[np.ndarray] = []
    with torch.no_grad():
        for start in range(0, len(tensors), max(1, batch_size)):
            chunk = torch.from_numpy(
                np.ascontiguousarray(tensors[start : start + batch_size], dtype=np.float32)
            )
            emb = model.encode(chunk).numpy().astype(np.float32)
            outputs.append(emb)
    return np.concatenate(outputs, axis=0)


def train_encoder(
    tensors: np.ndarray,
    *,
    epochs: int = DEFAULT_EPOCHS,
    batch_size: int = DEFAULT_BATCH_SIZE,
    lr: float = DEFAULT_LR,
    seed: int = DEFAULT_SEED,
    embedding_dim: int = DEFAULT_EMBEDDING_DIM,
    num_threads: int = 4,
    epoch_callback: Callable[[int, int, float], None] | None = None,
) -> tuple[WindowAutoencoder, float]:
    """Train ``WindowAutoencoder`` deterministically on CPU using MSE loss."""
    if len(tensors) == 0:
        raise ValueError("Cannot train ML encoder on empty window dataset")

    configure_cpu_threads(num_threads)
    torch.manual_seed(seed)
    np.random.seed(seed)

    in_channels = int(tensors.shape[1])
    window_size = int(tensors.shape[2])
    model = WindowAutoencoder(
        in_channels=in_channels,
        window_size=window_size,
        embedding_dim=embedding_dim,
    ).to(CPU_DEVICE)
    model.train()

    x_tensor = torch.from_numpy(np.ascontiguousarray(tensors, dtype=np.float32))
    dataset = TensorDataset(x_tensor)
    generator = torch.Generator(device="cpu").manual_seed(seed)
    eff_batch = min(max(1, batch_size), len(tensors))
    loader = DataLoader(
        dataset,
        batch_size=eff_batch,
        shuffle=True,
        generator=generator,
        drop_last=False,
    )

    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    criterion = nn.MSELoss()

    final_loss = 0.0
    total_epochs = max(1, epochs)
    for epoch_idx in range(total_epochs):
        total_loss = 0.0
        total_items = 0
        for (batch_x,) in loader:
            optimizer.zero_grad(set_to_none=True)
            recon, _z = model(batch_x)
            loss = criterion(recon, batch_x)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=2.0)
            optimizer.step()
            bs = int(batch_x.shape[0])
            total_loss += float(loss.item()) * bs
            total_items += bs
        final_loss = total_loss / float(max(1, total_items))
        if epoch_callback is not None:
            epoch_callback(epoch_idx + 1, total_epochs, final_loss)

    model.eval()
    return model, final_loss


def _atomic_replace(tmp_path: Path, target: Path) -> None:
    try:
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def save_ml_index(
    models_dir: Path,
    *,
    model: WindowAutoencoder,
    tickers: Sequence[str],
    dates: Sequence[str],
    bar_indices: np.ndarray,
    embeddings: np.ndarray,
    summaries: np.ndarray,
    vol_atr_pct: np.ndarray,
    meta: dict[str, Any],
) -> None:
    """Persist encoder weights, normalized index arrays, and metadata atomically."""
    models_dir.mkdir(parents=True, exist_ok=True)
    suffix = uuid4().hex

    encoder_tmp = models_dir / f".{ENCODER_FILENAME}.{suffix}.tmp"
    index_tmp = models_dir / f".{INDEX_FILENAME}.{suffix}.tmp"
    meta_tmp = models_dir / f".{META_FILENAME}.{suffix}.tmp"

    ticker_width = max((len(t) for t in tickers), default=1)
    date_width = max((len(d) for d in dates), default=10)
    tickers_arr = np.asarray(list(tickers), dtype=f"<U{ticker_width}")
    dates_arr = np.asarray(list(dates), dtype=f"<U{date_width}")

    try:
        state_cpu = {k: v.detach().cpu() for k, v in model.state_dict().items()}
        torch.save(state_cpu, encoder_tmp)

        with index_tmp.open("wb") as handle:
            np.savez_compressed(
                handle,
                tickers=tickers_arr,
                dates=dates_arr,
                bar_indices=np.asarray(bar_indices, dtype=np.int32),
                embeddings=np.asarray(embeddings, dtype=np.float32),
                summaries=np.asarray(summaries, dtype=np.float32),
                vol_atr_pct=np.asarray(vol_atr_pct, dtype=np.float32),
            )

        meta_tmp.write_text(
            json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        encoder_tmp.unlink(missing_ok=True)
        index_tmp.unlink(missing_ok=True)
        meta_tmp.unlink(missing_ok=True)
        raise

    _atomic_replace(encoder_tmp, models_dir / ENCODER_FILENAME)
    _atomic_replace(index_tmp, models_dir / INDEX_FILENAME)
    _atomic_replace(meta_tmp, models_dir / META_FILENAME)


def get_artifact_mtime_ns(models_dir: Path) -> int | None:
    """Return max mtime_ns across required artifacts, or None if incomplete."""
    paths = [
        models_dir / ENCODER_FILENAME,
        models_dir / INDEX_FILENAME,
        models_dir / META_FILENAME,
    ]
    mtimes: list[int] = []
    for path in paths:
        if not path.is_file():
            return None
        mtimes.append(path.stat().st_mtime_ns)
    return max(mtimes)


def load_ml_index(models_dir: Path) -> MlIndexBundle | None:
    """Load saved CPU encoder + index bundle, returning None on missing/invalid files."""
    mtime_ns = get_artifact_mtime_ns(models_dir)
    if mtime_ns is None:
        return None

    try:
        meta = json.loads((models_dir / META_FILENAME).read_text(encoding="utf-8"))
        in_channels = int(meta.get("in_channels", FEATURE_CHANNELS))
        window_size = int(meta.get("window_size", WINDOW_SIZE))
        embedding_dim = int(meta.get("embedding_dim", DEFAULT_EMBEDDING_DIM))

        model = WindowAutoencoder(
            in_channels=in_channels,
            window_size=window_size,
            embedding_dim=embedding_dim,
        ).to(CPU_DEVICE)
        state = torch.load(
            models_dir / ENCODER_FILENAME,
            map_location=CPU_DEVICE,
            weights_only=True,
        )
        model.load_state_dict(state)
        model.eval()

        with np.load(models_dir / INDEX_FILENAME, allow_pickle=False) as data:
            tickers = np.asarray(data["tickers"])
            dates = np.asarray(data["dates"])
            bar_indices = np.asarray(data["bar_indices"], dtype=np.int32)
            embeddings = np.asarray(data["embeddings"], dtype=np.float32)
            summaries = np.asarray(data["summaries"], dtype=np.float32)
            vol_atr_pct = np.asarray(data["vol_atr_pct"], dtype=np.float32)

        if len(tickers) == 0 or embeddings.shape[0] != len(tickers):
            return None
        if embeddings.shape[1] != embedding_dim:
            return None

        # Pre-normalize embeddings row-wise as C-contiguous float32 for fast cosine matmul.
        norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
        safe_norms = np.where(norms > 1e-8, norms, 1.0)
        embeddings = np.ascontiguousarray(embeddings / safe_norms, dtype=np.float32)
        date_ordinals = compute_date_ordinals(dates)

        return MlIndexBundle(
            model=model,
            tickers=tickers,
            dates=dates,
            bar_indices=bar_indices,
            embeddings=embeddings,
            summaries=summaries,
            vol_atr_pct=vol_atr_pct,
            meta=meta,
            artifact_mtime_ns=mtime_ns,
            date_ordinals=date_ordinals,
        )
    except Exception:  # noqa: BLE001
        return None


def collect_store_candles(market_store: MarketStore) -> dict[str, list[Candle]]:
    """Fetch full daily candle history for all tickers present in ``MarketStore``."""
    get_all = getattr(market_store, "get_all_candles", None)
    if callable(get_all):
        loaded: dict[str, list[Candle]] = get_all(Timeframe.D1, include_ema=False)
        return {ticker.upper(): series for ticker, series in loaded.items() if series}

    quotes = market_store.get_latest_quotes_from_store()
    candles_by_ticker: dict[str, list[Candle]] = {}
    for ticker in sorted(quotes.keys()):
        series = market_store.get_candles(ticker, Timeframe.D1, limit=10_000)
        if series:
            candles_by_ticker[ticker.upper()] = series
    return candles_by_ticker


def train_and_build_index(
    market_store: MarketStore,
    models_dir: Path,
    *,
    epochs: int = DEFAULT_EPOCHS,
    batch_size: int = DEFAULT_BATCH_SIZE,
    lr: float = DEFAULT_LR,
    seed: int = DEFAULT_SEED,
    embedding_dim: int = DEFAULT_EMBEDDING_DIM,
    num_threads: int = 4,
    stride: int = 1,
    progress_callback: Callable[[str, int, str], None] | None = None,
) -> MlTrainingReport:
    """Train the CPU 1D-CNN autoencoder over MOEX 1D candles and save the index."""
    t0 = time.perf_counter()
    if progress_callback is not None:
        progress_callback("extracting", 5, "Загрузка дневных свечей и расчёт окон признаков...")
    candles_by_ticker = collect_store_candles(market_store)
    imoex_candles = candles_by_ticker.get(IMOEX_TICKER)

    all_tensors: list[np.ndarray] = []
    all_summaries: list[np.ndarray] = []
    all_tickers: list[str] = []
    all_dates: list[str] = []
    all_bar_indices: list[np.ndarray] = []
    all_vols: list[np.ndarray] = []
    used_tickers = 0

    for ticker, candles in sorted(candles_by_ticker.items()):
        arrays = candles_to_arrays(candles)
        tensors, summaries, end_indices, vol_atr = extract_all_windows(
            arrays,
            imoex_candles,
            window_size=WINDOW_SIZE,
            stride=stride,
        )
        if len(tensors) == 0:
            continue
        used_tickers += 1
        all_tensors.append(tensors)
        all_summaries.append(summaries)
        all_bar_indices.append(end_indices)
        all_vols.append(vol_atr)
        all_tickers.extend([ticker] * len(tensors))
        all_dates.extend([arrays.dates[int(idx)] for idx in end_indices])

    if not all_tensors:
        raise ValueError("No eligible daily candle windows found in MarketStore for ML training")

    tensors_np = np.concatenate(all_tensors, axis=0)
    summaries_np = np.concatenate(all_summaries, axis=0)
    bar_indices_np = np.concatenate(all_bar_indices, axis=0)
    vols_np = np.concatenate(all_vols, axis=0)

    def _on_epoch(done: int, total: int, loss: float) -> None:
        if progress_callback is not None:
            pct = 15 + int((done / float(max(1, total))) * 60)
            progress_callback(
                "training",
                pct,
                f"Обучение CPU 1D-CNN: эпоха {done}/{total} (loss={loss:.5f})",
            )

    if progress_callback is not None:
        progress_callback("training", 15, f"Обучение CPU 1D-CNN ({len(tensors_np)} окон)...")
    model, final_loss = train_encoder(
        tensors_np,
        epochs=epochs,
        batch_size=batch_size,
        lr=lr,
        seed=seed,
        embedding_dim=embedding_dim,
        num_threads=num_threads,
        epoch_callback=_on_epoch,
    )
    if progress_callback is not None:
        progress_callback("encoding", 80, "Кодирование эмбеддингов и построение индекса...")
    embeddings_np = encode_tensors_cpu(model, tensors_np, batch_size=max(batch_size, 512))

    elapsed = time.perf_counter() - t0
    meta: dict[str, Any] = {
        "version": INDEX_VERSION,
        "mode": "cnn_embedding",
        "device": "cpu",
        "in_channels": int(tensors_np.shape[1]),
        "window_size": int(tensors_np.shape[2]),
        "embedding_dim": int(embedding_dim),
        "samples_count": int(len(tensors_np)),
        "tickers_count": used_tickers,
        "epochs": int(epochs),
        "batch_size": int(batch_size),
        "seed": int(seed),
        "final_loss": round(final_loss, 6),
        "elapsed_sec": round(elapsed, 2),
        "trained_at": datetime.now(UTC).isoformat(),
    }

    if progress_callback is not None:
        progress_callback("saving", 92, "Атомарное сохранение encoder.pt и index.npz...")
    save_ml_index(
        models_dir,
        model=model,
        tickers=all_tickers,
        dates=all_dates,
        bar_indices=bar_indices_np,
        embeddings=embeddings_np,
        summaries=summaries_np,
        vol_atr_pct=vols_np,
        meta=meta,
    )
    if progress_callback is not None:
        progress_callback(
            "completed",
            100,
            f"Индекс обновлён: {len(tensors_np)} окон, {used_tickers} тикеров ({elapsed:.1f} с).",
        )

    return MlTrainingReport(
        models_dir=models_dir,
        samples_count=int(len(tensors_np)),
        tickers_count=used_tickers,
        epochs=int(epochs),
        embedding_dim=int(embedding_dim),
        final_loss=round(final_loss, 6),
        elapsed_sec=round(elapsed, 2),
        device="cpu",
    )
