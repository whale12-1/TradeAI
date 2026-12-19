"""CPU-only PyTorch diagnostic scaffold (Stage 1).

Enforces the architectural invariant that ML diagnostics stay on CPU threads
and never compete with the single local LLM slot on 32 GB unified DDR5 hardware.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MlDiagnosticsStatus:
    stage: int
    device: str
    torch_available: bool
    torch_version: str | None
    ready: bool
    note: str


def get_ml_status() -> MlDiagnosticsStatus:
    """Inspect PyTorch availability strictly on CPU without initializing CUDA."""
    try:
        import torch

        return MlDiagnosticsStatus(
            stage=3,
            device="cpu",
            torch_available=True,
            torch_version=str(torch.__version__),
            ready=False,
            note="CPU-only PyTorch scaffold verified; regime & volatility models land in Stage 3.",
        )
    except Exception:  # noqa: BLE001
        return MlDiagnosticsStatus(
            stage=3,
            device="cpu",
            torch_available=False,
            torch_version=None,
            ready=False,
            note="PyTorch unavailable in current environment.",
        )
