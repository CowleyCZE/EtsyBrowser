"""Offline testy hybridního MCP + OpenAPI serveru (MCP-2)."""

import pytest

pytest.importorskip("fastmcp")

from fastapi.testclient import TestClient  # noqa: E402

from mcp_server import server as mcp_server_mod  # noqa: E402
from mcp_server import service_layer  # noqa: E402


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    """Server s tokenem a databází řídicí vrstvy v tmp_path."""
    from manager import db

    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    monkeypatch.setenv("MCP_API_TOKEN", "test-token")
    db.migrate(tmp_path / "manager.db")
    app = mcp_server_mod.create_app()
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer test-token"
        yield client


@pytest.fixture
def app_client_no_token(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    monkeypatch.delenv("MCP_API_TOKEN", raising=False)
    app = mcp_server_mod.create_app()
    with TestClient(app) as client:
        yield client


def test_health_bez_autentizace(app_client):
    # /health funguje i s tokenem nastaveným, ale bez hlavičky:
    anon = app_client.__class__(app_client.app)
    response = anon.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["mcp_path"] == "/mcp"
    assert data["auth"] is True
    assert data["tools"] == len(service_layer.TOOLS)


def test_api_v1_vyzaduje_bearer_token(app_client):
    anon = app_client.__class__(app_client.app)
    response = anon.post("/api/v1/manager_overview", json={"arguments": {}})
    assert response.status_code == 401

    ok = app_client.post("/api/v1/manager_overview", json={"arguments": {}})
    assert ok.status_code == 200
    assert ok.json()["ok"] is True


def test_api_v1_zavola_nastroj_s_argumenty(app_client):
    response = app_client.post(
        "/api/v1/manager_seasonal_calendar",
        json={"arguments": {"country": "CZ", "year": 2026}})
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["data"]["country"] == "CZ"


def test_neznamy_nastroj_vraci_404(app_client):
    response = app_client.post("/api/v1/neexistuje", json={"arguments": {}})
    assert response.status_code == 404


def test_openapi_obsahuje_api_v1(app_client):
    response = app_client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/health" in paths
    assert "/api/v1/{tool_name}" in paths


def test_mcp_endpoint_je_pripojeny(app_client):
    mounts = [getattr(route, "path", "") for route in app_client.app.routes
              if hasattr(route, "app")]
    assert "" in mounts  # mount MCP pod-aplikace na kořeni
    # Endpoint odpovídá (bez MCP handshake vrací chybu protokolu, ne 404).
    response = app_client.post("/mcp", json={})
    assert response.status_code != 404


def test_bez_tokenu_server_bez_autentizace(app_client_no_token):
    response = app_client_no_token.post("/api/v1/manager_overview", json={})
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_vysledky_rest_bez_tajemstvi(app_client):
    response = app_client.get("/health")
    assert "token" not in response.text.lower() or '"auth": true' in response.text
    assert "test-token" not in response.text


def test_watchdog_mcp_health_offline(monkeypatch):
    """Dohled /health ve watchdogu: offline s fake fetchem, bez síťového volání."""
    from gui import watchdog

    class FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    status = watchdog.mcp_health_status(fetch=lambda req: FakeResp())
    assert status["ok"] is True

    def broken(req):
        raise OSError("spadlo")

    status = watchdog.mcp_health_status(fetch=broken)
    assert status["ok"] is False
    assert "OSError" in status["detail"] or "spadlo" in status["detail"]


# --- MCP-3: search/fetch a resources --------------------------------------

def test_search_najde_nastroj_podle_jmena(app_client):
    response = app_client.post("/api/v1/search",
                               json={"arguments": {"query": "overview"}})
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    hits = data["data"]
    assert hits
    assert all(set(h) == {"type", "id", "title", "snippet"} for h in hits)
    assert any(h["type"] == "tool" and h["id"] == "tool:manager_overview"
               for h in hits)


def test_search_prazdny_dotaz_vraci_prazdno(app_client):
    response = app_client.post("/api/v1/search", json={"arguments": {"query": "  "}})
    assert response.status_code == 200
    assert response.json()["data"] == []


def test_fetch_pravidla_vrati_text_bez_tajemstvi(app_client):
    response = app_client.post(
        "/api/v1/fetch_resource",
        json={"arguments": {"uri": "etsybrowser://rules/pravidla"}})
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    content = data["data"]["content"]
    assert "SKU" in content
    assert "api_key" not in content.lower()
    assert "ETSY_PASSWORD" not in content


def test_fetch_nezname_uri_odmitne(app_client):
    response = app_client.post(
        "/api/v1/fetch_resource",
        json={"arguments": {"uri": "etsybrowser://neexistuje"}})
    assert response.status_code == 200
    assert response.json()["ok"] is False


def test_fetch_katalog_nastroju(app_client):
    response = app_client.post(
        "/api/v1/fetch_resource",
        json={"arguments": {"uri": "etsybrowser://tools/catalog"}})
    assert response.status_code == 200
    content = response.json()["data"]["content"]
    names = {entry["name"] for entry in content}
    assert {"search", "fetch_resource", "manager_overview"}.issubset(names)


def test_mcp_resources_jsou_registrovane():
    """MCP Resources pravidel, katalogu, úloh a analytiky existují (MCP-3)."""
    import asyncio

    mcp = mcp_server_mod.build_mcp()
    for uri in ("etsybrowser://rules/pravidla",
                "etsybrowser://products/catalog",
                "etsybrowser://jobs/history",
                "etsybrowser://analytics/overview"):
        resource = asyncio.run(mcp.get_resource(uri))
        assert resource is not None, uri
    search_tool = asyncio.run(mcp.get_tool("search"))
    fetch_tool = asyncio.run(mcp.get_tool("fetch_resource"))
    assert search_tool.annotations.read_only_hint is True
    assert fetch_tool.annotations.read_only_hint is True
