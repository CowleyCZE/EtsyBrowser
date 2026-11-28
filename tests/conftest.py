import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture(autouse=True)
def no_real_etsy_market_calls(monkeypatch):
    """Testy nikdy nevolají skutečné Etsy API (klíč z .env by jinak spustil síťové dotazy průzkumu trhu)."""
    from automation import market_research

    monkeypatch.setattr(market_research.EtsyMarketClient, "from_env", classmethod(lambda cls: None))
