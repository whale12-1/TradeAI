from datetime import UTC, datetime
from decimal import Decimal

import pytest

from src.options.chain_service import OptionsChainService


def test_offline_options_chain_does_not_call_live_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject_fetch(_service: OptionsChainService) -> None:
        pytest.fail("offline options chain attempted a live fetch")

    monkeypatch.setattr(OptionsChainService, "_fetch_live_payload", reject_fetch)
    service = OptionsChainService(
        allow_live_fetch=False, clock=lambda: datetime(2026, 12, 29, 21, tzinfo=UTC)
    )
    chain = service.get_chain("Si")
    assert chain["source_status"] != "live"
    assert len(chain["rows"]) == 3
    assert len(chain["smile"]) == 3
    atm = chain["rows"][1]
    assert Decimal(atm["call"]["delta"]) > 0
    assert Decimal(atm["put"]["delta"]) < 0
