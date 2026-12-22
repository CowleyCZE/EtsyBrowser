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


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Testy nikdy nevolají síť (živé Etsy/Groq/Pollinations API).

    Blokuje se i DNS překlad (getaddrinfo) a connect_ex, aby žádná
    cesta nemohla síť oslovit ani nepřímo.
    """
    import socket

    def _blocked(*args, **kwargs):
        raise OSError("Síť je v testech zakázaná (offline strategie, bod 62).")

    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)


@pytest.fixture(autouse=True)
def csrf_token_for_test_client(monkeypatch):
    """TestClient POSTy posílají CSRF token jako prohlížeč (cookie+pole).

    Bez toho by CSRF middleware GUI všechny POST testy odmítl; testy
    samotné ochrany si token mažou/posílají špatný výslovně.
    """
    from fastapi.testclient import TestClient

    original_post = TestClient.post

    def post_with_csrf(self, url, *args, **kwargs):
        if not self.cookies.get("csrf_token"):
            self.get("/")
        token = self.cookies.get("csrf_token")
        if token:
            headers = dict(kwargs.get("headers") or {})
            headers.setdefault("x-csrf-token", token)
            kwargs["headers"] = headers
        return original_post(self, url, *args, **kwargs)

    monkeypatch.setattr(TestClient, "post", post_with_csrf)


@pytest.fixture(autouse=True)
def no_real_local_evidence(monkeypatch, tmp_path):
    """Brány (bod 95) nesmí v testech vidět reálný sklad/registr majitele."""
    monkeypatch.setenv("MANAGER_WAREHOUSE_DIR", str(tmp_path / "warehouse"))
    monkeypatch.setenv("MANAGER_LISTING_REGISTRY_PATH",
                       str(tmp_path / "listing_registry.json"))
    monkeypatch.setenv("ETSYBROWSER_BACKUP_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("ETSYBROWSER_BACKUP_EXPORT_DIR",
                       str(tmp_path / "cloud-export"))
    monkeypatch.setenv("ETSYBROWSER_BACKUP_STATE_PATH",
                       str(tmp_path / "cloud-backup-state.json"))
    monkeypatch.setenv("ETSYBROWSER_BACKUP_PUBLIC_KEY",
                       str(tmp_path / "cloud-backup-public-key.pem"))


@pytest.fixture(autouse=True)
def mcp_audit_in_tmp(monkeypatch, tmp_path):
    """MCP audit/idempotence (bod 110) v testech jen do tmp_path."""
    monkeypatch.setenv("MCP_AUDIT_PATH", str(tmp_path / "mcp_audit.jsonl"))
    monkeypatch.setenv("MCP_IDEMPOTENCY_PATH",
                       str(tmp_path / "mcp_idempotency.json"))
