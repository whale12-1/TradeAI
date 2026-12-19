"""Train the CPU-only 1D-CNN autoencoder and build the MOEX analogue index.

Usage:
    cd backend
    uv run python -m scripts.train_ml_index
"""

from __future__ import annotations

import argparse
from pathlib import Path

from src.core.config import get_settings
from src.db.market_store import MarketStore
from src.ml.encoder import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_EMBEDDING_DIM,
    DEFAULT_EPOCHS,
    DEFAULT_LR,
    DEFAULT_SEED,
    train_and_build_index,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Train TradeCursor CPU 1D-CNN ML index")
    parser.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--lr", type=float, default=DEFAULT_LR)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--embedding-dim", type=int, default=DEFAULT_EMBEDDING_DIM)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--models-dir", type=Path, default=None)
    parser.add_argument("--market-dir", type=Path, default=None)
    args = parser.parse_args()

    settings = get_settings()
    market_dir = args.market_dir or settings.resolved_market_dir
    models_dir = args.models_dir or (settings.resolved_models_dir / "ml")

    store = MarketStore(market_dir)
    report = train_and_build_index(
        store,
        models_dir,
        epochs=args.epochs,
        batch_size=args.batch_size,
        lr=args.lr,
        seed=args.seed,
        embedding_dim=args.embedding_dim,
        num_threads=args.threads,
    )
    print(
        f"ML index trained on {report.device}: "
        f"samples={report.samples_count}, tickers={report.tickers_count}, "
        f"epochs={report.epochs}, dim={report.embedding_dim}, "
        f"final_loss={report.final_loss:.6f}, elapsed={report.elapsed_sec:.2f}s, "
        f"dir={report.models_dir}"
    )


if __name__ == "__main__":
    main()
