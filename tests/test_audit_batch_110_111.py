"""Testy bodů 110/111: scopes, fail-closed auth, confirm, audit, health.

Offline: žádná síť, živé Etsy se nemockuje ani nevolá (dry-run a
odmítnutí bran stačí). Klíče v testech jsou falešné hodnoty.
"""

import asyncio
import json
import pathlib

import pytest

pytest.importorskip("fastmcp")

from fastapi.testclient import TestClient  # noqa: E402

from mcp_server import access, service_layer  # noqa: E402
from mcp_server import server as mcp_server_mod  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture
def scoped_client(tmp_path, monkeypatch):
    """Server se třemi klíči read/write/admin a DB v tmp_path."""
    from manager import db

    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    monkeypatch.delenv("MCP_API_TOKEN", raising=False)
    monkeypatch.setenv("MCP_READ_KEY", "test-read")
    monkeypatch.setenv("MCP_WRITE_KEY", "test-write")
    monkeypatch.setenv("MCP_ADMIN_KEY", "test-admin")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "testserver,notebook.example.ts.net")
    db.migrate(tmp_path / "manager.db")
    app = mcp_server_mod.create_app()
    with TestClient(app) as client:
        yield client


def _auth(key):
    return {"Authorization": f"Bearer {key}"}


# --- 110: autentizace a scopes -------------------------------------------

def test_401_bez_klice_a_se_spatnym_klicem(scoped_client):
    anon = scoped_client.post("/api/v1/manager_overview", json={})
    assert anon.status_code == 401
    bad = scoped_client.post("/api/v1/manager_overview", json={},
                             headers=_auth("spatny"))
    assert bad.status_code == 401
    empty = scoped_client.post("/api/v1/manager_overview", json={},
                               headers=_auth(""))
    assert empty.status_code == 401


def test_403_nedostatecny_scope(scoped_client):
    # Read klíč nesmí volat W ani D nástroj.
    w = scoped_client.post("/api/v1/manager_backup_database",
                           json={"arguments": {"dry_run": True}},
                           headers=_auth("test-read"))
    assert w.status_code == 403
    d = scoped_client.post(
        "/api/v1/etsy_delete_draft",
        json={"arguments": {"etsy_listing_id": 1, "dry_run": True}},
        headers=_auth("test-write"))
    assert d.status_code == 403
    # Read nástroj s read klíčem projde, W s write klíčem projde.
    r = scoped_client.post("/api/v1/manager_overview", json={},
                           headers=_auth("test-read"))
    assert r.status_code == 200 and r.json()["ok"] is True
    w_ok = scoped_client.post("/api/v1/manager_backup_database",
                              json={"arguments": {"dry_run": True}},
                              headers=_auth("test-write"))
    assert w_ok.status_code == 200 and w_ok.json()["ok"] is True


def test_docs_a_openapi_jen_admin(scoped_client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert scoped_client.get(path).status_code == 401
        assert scoped_client.get(
            path, headers=_auth("test-write")).status_code == 403
        assert scoped_client.get(
            path, headers=_auth("test-admin")).status_code == 200


def test_host_a_origin_allowlist(scoped_client):
    bad_host = scoped_client.post(
        "/api/v1/manager_overview", json={},
        headers={**_auth("test-read"), "Host": "zly.example.com"})
    assert bad_host.status_code == 403
    good_host = scoped_client.post(
        "/api/v1/manager_overview", json={},
        headers={**_auth("test-read"),
                 "Host": "notebook.example.ts.net"})
    assert good_host.status_code == 200
    bad_origin = scoped_client.post(
        "/api/v1/manager_overview", json={},
        headers={**_auth("test-read"), "Origin": "https://zly.example.com"})
    assert bad_origin.status_code == 403


def test_limit_tela(scoped_client):
    # Limit musí pojmout base64 plného 1MiB chunku file_upload_chunk.
    assert mcp_server_mod.MAX_BODY_BYTES >= (1024 * 1024 // 3 + 1) * 4 + 4096
    big = {"arguments": {"query": "x" * (mcp_server_mod.MAX_BODY_BYTES + 10)}}
    response = scoped_client.post("/api/v1/search", json=big,
                                  headers=_auth("test-read"))
    assert response.status_code == 413


def test_legacy_token_je_write_nikdy_admin(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    monkeypatch.setenv("MCP_API_TOKEN", "legacy")
    for var in ("MCP_READ_KEY", "MCP_WRITE_KEY", "MCP_ADMIN_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "testserver")
    app = mcp_server_mod.create_app()
    with TestClient(app) as client:
        ok = client.post("/api/v1/manager_backup_database",
                         json={"arguments": {"dry_run": True}},
                         headers=_auth("legacy"))
        assert ok.status_code == 200
        denied = client.post(
            "/api/v1/etsy_delete_draft",
            json={"arguments": {"etsy_listing_id": 1, "dry_run": True}},
            headers=_auth("legacy"))
        assert denied.status_code == 403


def test_neautentizovany_lokalni_rezim_jen_vyslovne(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    for var in ("MCP_API_TOKEN", "MCP_READ_KEY", "MCP_WRITE_KEY",
                "MCP_ADMIN_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "testserver")
    monkeypatch.setenv("MCP_ALLOW_UNAUTHENTICATED_LOCAL", "1")
    monkeypatch.setenv("MCP_SERVER_HOST", "127.0.0.1")
    app = mcp_server_mod.create_app()
    with TestClient(app) as client:
        response = client.post("/api/v1/manager_overview", json={})
        assert response.status_code == 200
    # S ne-loopback bindem server odmítne start.
    monkeypatch.setenv("MCP_SERVER_HOST", "0.0.0.0")
    with pytest.raises(SystemExit):
        mcp_server_mod.run_http()


def test_tools_list_filtruje_podle_scope(monkeypatch):
    """FastMCP middleware: write scope nevidí D nástroj, admin ano."""
    monkeypatch.setenv("MCP_WRITE_KEY", "test-write")
    monkeypatch.setenv("MCP_ADMIN_KEY", "test-admin")
    monkeypatch.delenv("MCP_API_TOKEN", raising=False)
    settings = service_layer.load_settings()
    mcp = mcp_server_mod.build_mcp(settings)

    async def list_names(scope):
        from fastmcp import Client

        token = access.current_scope.set(scope)
        try:
            # Middleware čte hlavičky; bez HTTP requestu padá na
            # contextvar scope nastavený HTTP middleware.
            async with Client(mcp) as client:
                tools = await client.list_tools()
            return {tool.name for tool in tools}
        finally:
            access.current_scope.reset(token)

    write_names = asyncio.run(list_names("write"))
    assert "etsy_delete_draft" not in write_names
    assert "etsybrowser_health" in write_names
    assert len(write_names) == 164  # R+W+X, D jen admin (body 113-118)
    admin_names = asyncio.run(list_names("admin"))
    assert "etsy_delete_draft" in admin_names
    assert len(admin_names) == 171
    read_names = asyncio.run(list_names("read"))
    assert all(access.TOOL_RISK[name] == "R" for name in read_names)


def test_anotace_pravdive():
    delete = access.annotations_for("etsy_delete_draft")
    assert delete["destructiveHint"] is True
    assert delete["readOnlyHint"] is False
    assert delete["openWorldHint"] is True
    health = access.annotations_for("etsybrowser_health")
    assert health["readOnlyHint"] is True
    assert health["destructiveHint"] is False


# --- 110: dvoufázové potvrzení a idempotence ------------------------------

def _seed_listing(db_path, etsy_id=1234567890):
    from manager import db

    conn = db.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO products (sku, name, product_type, "
            "production_status) VALUES ('SP-TEST', 'Test', 'single', "
            "'ready')")
        product_id = conn.execute(
            "SELECT id FROM products WHERE sku = 'SP-TEST'").fetchone()[0]
        conn.execute(
            "INSERT INTO listings (product_id, etsy_listing_id, title, "
            "state) VALUES (?, ?, 'Test', 'draft')",
            (product_id, etsy_id))
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def manager_db(tmp_path, monkeypatch):
    from manager import db

    path = tmp_path / "manager.db"
    monkeypatch.setenv("MANAGER_DB_PATH", str(path))
    db.migrate(path)
    return path


def test_zive_bez_confirm_tokenu_odmitne(manager_db):
    _seed_listing(manager_db)
    result = service_layer.call_tool(
        "etsy_delete_draft",
        {"etsy_listing_id": 1234567890, "dry_run": False})
    assert result.ok is False
    assert "confirm_token" in result.error


def test_confirm_token_zamena_argumentu_a_jednorazovost(manager_db):
    _seed_listing(manager_db)
    preview = service_layer.call_tool(
        "etsy_delete_draft",
        {"etsy_listing_id": 1234567890, "dry_run": True})
    assert preview.ok, preview.error
    token = preview.data["confirm_token"]
    # Záměna argumentů token zneplatní (a spotřebuje).
    swapped = service_layer.call_tool(
        "etsy_delete_draft",
        {"etsy_listing_id": 999, "dry_run": False,
         "confirm_token": token})
    assert swapped.ok is False
    assert "confirm_token" in swapped.error
    # Tentýž token podruhé neprojde ani se správnými argumenty.
    replay = service_layer.call_tool(
        "etsy_delete_draft",
        {"etsy_listing_id": 1234567890, "dry_run": False,
         "confirm_token": token})
    assert replay.ok is False
    assert "confirm_token" in replay.error


def test_confirm_token_expirace(manager_db, monkeypatch):
    _seed_listing(manager_db)
    preview = service_layer.call_tool(
        "etsy_delete_draft",
        {"etsy_listing_id": 1234567890, "dry_run": True})
    token = preview.data["confirm_token"]
    # Posuneme expiraci do minulosti.
    access._confirm_tokens[token]["expires"] = 0
    result = service_layer.call_tool(
        "etsy_delete_draft",
        {"etsy_listing_id": 1234567890, "dry_run": False,
         "confirm_token": token})
    assert result.ok is False
    assert "confirm_token" in result.error


def test_mazani_bez_brany_odmitne_i_pri_env_false(manager_db, monkeypatch):
    """MCP_REQUIRE_APPROVAL_FOR_PUBLISH=false bránu nevypne (bod 110)."""
    monkeypatch.setenv("MCP_REQUIRE_APPROVAL_FOR_PUBLISH", "false")
    _seed_listing(manager_db)
    preview = service_layer.call_tool(
        "etsy_delete_draft",
        {"etsy_listing_id": 1234567890, "dry_run": True})
    assert preview.data["deletion_approval"] is False
    result = service_layer.call_tool(
        "etsy_delete_draft",
        {"etsy_listing_id": 1234567890, "dry_run": False,
         "confirm_token": preview.data["confirm_token"]})
    assert result.ok is False
    assert "mazání" in result.error.lower() or \
        "schválen" in result.error.lower()


def test_idempotency_replay_a_zamena(manager_db, tmp_path):
    first = service_layer.call_tool(
        "manager_request_approval",
        {"approval_type": "publication", "entity_type": "listings",
         "entity_id": 1, "idempotency_key": "test-key-1"})
    assert first.ok, first.error
    second = service_layer.call_tool(
        "manager_request_approval",
        {"approval_type": "publication", "entity_type": "listings",
         "entity_id": 1, "idempotency_key": "test-key-1"})
    assert second.ok, second.error
    assert second.data["approval_id"] == first.data["approval_id"]
    assert second.data["idempotent_replay"] is True
    swapped = service_layer.call_tool(
        "manager_request_approval",
        {"approval_type": "deletion", "entity_type": "listings",
         "entity_id": 2, "idempotency_key": "test-key-1"})
    assert swapped.ok is False
    assert "idempotency_key" in swapped.error


def test_dry_run_zapisu_nic_nemeni(manager_db):
    result = service_layer.call_tool(
        "manager_request_approval",
        {"approval_type": "publication", "entity_type": "listings",
         "entity_id": 1, "dry_run": True})
    assert result.ok, result.error
    assert result.data["dry_run"] is True
    pending = service_layer.call_tool("manager_pending_approvals")
    assert pending.ok
    assert pending.data["approvals"] == []


# --- 110: audit ------------------------------------------------------------

def test_audit_strukturovany_a_cteci_nastroj(manager_db):
    service_layer.call_tool("manager_overview")
    service_layer.call_tool(
        "manager_request_approval",
        {"approval_type": "publication", "entity_type": "listings",
         "entity_id": 1, "note": "tajny-token-123"})
    result = service_layer.call_tool("etsybrowser_audit_list",
                                     {"cursor": 0, "limit": 50})
    assert result.ok, result.error
    records = result.data["records"]
    assert records
    phases = {(r["tool"], r["phase"]) for r in records}
    assert ("manager_request_approval", "started") in phases
    assert ("manager_request_approval", "completed") in phases
    for record in records:
        assert {"ts", "tool", "risk", "scope", "phase", "args"} <= \
            set(record)
    # Kurzor posouvá čtení.
    tail = service_layer.call_tool(
        "etsybrowser_audit_list",
        {"cursor": result.data["cursor"], "limit": 50})
    # Za kurzorem je jen záznam samotného čtení auditu.
    assert all(r["tool"] == "etsybrowser_audit_list"
               for r in tail.data["records"])


def test_audit_maskuje_vnorene_hodnoty():
    masked = access.mask_value(
        "config", {"api_key": "skryte", "nested": {"password": "x"},
                   "title": "viditelne"})
    assert masked["api_key"] == "***"
    assert masked["nested"]["password"] == "***"
    assert masked["title"] == "viditelne"


def test_audit_fail_closed_u_zapisu(manager_db, monkeypatch, tmp_path):
    """Když audit nelze zapsat, W akce se neprovede."""
    blocker = tmp_path / "soubor-misto-slozky"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("MCP_AUDIT_PATH", str(blocker / "audit.jsonl"))
    result = service_layer.call_tool(
        "manager_request_approval",
        {"approval_type": "publication", "entity_type": "listings",
         "entity_id": 1})
    assert result.ok is False
    assert "Audit" in result.error
    assert result.audited is False


# --- 111: health a katalog --------------------------------------------------

def test_health_bez_tajemstvi(manager_db, monkeypatch):
    monkeypatch.setenv("MCP_WRITE_KEY", "test-write")
    result = service_layer.call_tool("etsybrowser_health")
    assert result.ok, result.error
    data = result.data
    for field in ("commit", "uptime_seconds", "scope", "db", "gui",
                  "etsy_token_configured", "disk", "jobs", "gates",
                  "keys_configured"):
        assert field in data, field
    assert data["db"]["exists"] is True
    assert data["db"]["schema_version"] is not None
    assert data["db"]["integrity"] == "ok"
    assert data["gates"]["approval_gates_enforced"] is True
    assert data["gates"]["env_bypass_possible"] is False
    assert data["keys_configured"]["write"] is True
    assert "test-write" not in json.dumps(data)


def test_katalog_sedi_s_registrem():
    catalog = json.loads(
        (ROOT / "docs" / "mcp-tool-catalog.json").read_text(
            encoding="utf-8"))
    entries = {entry["name"]: entry for entry in catalog["tools"]}
    assert set(entries) == set(service_layer.TOOLS)
    assert set(entries) == set(access.TOOL_RISK)
    for name, entry in entries.items():
        assert entry["risk"] == access.TOOL_RISK[name], name
        expected_scopes = sorted(
            scope for scope, risks in access.SCOPE_RISK.items()
            if entry["risk"] in risks)
        assert entry["scopes"] == expected_scopes, name
    # D nástroj je jen pro admin.
    assert entries["etsy_delete_draft"]["scopes"] == ["admin"]
    assert entries["etsy_delete_draft"]["confirm_required"] is True


def test_scope_vynuceni_v_servisni_vrstve(manager_db):
    """I přímé volání se scope write D nástroj odmítne."""
    token = access.current_scope.set("write")
    try:
        result = service_layer.call_tool(
            "etsy_delete_draft",
            {"etsy_listing_id": 1, "dry_run": True})
    finally:
        access.current_scope.reset(token)
    assert result.ok is False
    assert "oprávnění" in result.error
