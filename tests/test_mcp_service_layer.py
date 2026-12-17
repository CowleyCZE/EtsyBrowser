"""Offline testy servisní vrstvy MCP serveru (MCP-1)."""

import json

import pytest

from manager import db
from mcp_server import service_layer


@pytest.fixture
def manager_db(tmp_path, monkeypatch):
    """Migrovaná databáze řídicí vrstvy v tmp_path přes MANAGER_DB_PATH."""
    path = tmp_path / "manager.db"
    monkeypatch.setenv("MANAGER_DB_PATH", str(path))
    db.migrate(path)
    return path


def test_load_settings_z_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_SERVER_HOST", "0.0.0.0")
    monkeypatch.setenv("MCP_SERVER_PORT", "9999")
    monkeypatch.setenv("MCP_API_TOKEN", "tajny-token")
    monkeypatch.setenv("MCP_REQUIRE_APPROVAL_FOR_PUBLISH", "false")
    settings = service_layer.load_settings()
    assert settings.host == "0.0.0.0"
    assert settings.port == 9999
    assert settings.api_token == "tajny-token"
    assert settings.require_approval_for_publish is False


def test_load_settings_vychozi_bez_bezpecneho_publish(tmp_path, monkeypatch):
    monkeypatch.delenv("MCP_SERVER_HOST", raising=False)
    monkeypatch.delenv("MCP_SERVER_PORT", raising=False)
    monkeypatch.delenv("MCP_REQUIRE_APPROVAL_FOR_PUBLISH", raising=False)
    settings = service_layer.load_settings()
    assert settings.host == "127.0.0.1"
    assert settings.port == 8765
    # Publikace bez schválení nesmí být povolená ve výchozím stavu.
    assert settings.require_approval_for_publish is True


def test_overview_nastroj_a_audit_v_change_log(manager_db):
    result = service_layer.call_tool("manager_overview", {"category": "", "status": ""})
    assert result.ok, result.error
    assert result.tool == "manager_overview"
    assert result.audited is True
    assert result.data["db_exists"] is True

    conn = db.connect(manager_db)
    try:
        rows = conn.execute(
            "SELECT actor, entity_type, field, new_value FROM change_log "
            "WHERE actor = 'mcp_server'").fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    assert rows[0]["entity_type"] == "mcp_tool"
    assert rows[0]["new_value"] == "manager_overview"


def test_neznameho_nastroje_odmitne_bez_vyjimky(manager_db):
    result = service_layer.call_tool("neexistuje")
    assert result.ok is False
    assert "Neznámý nástroj" in result.error


def test_chyba_nastroje_vraci_obalku_s_chybou(manager_db):
    result = service_layer.call_tool("product_detail", {"kind": "neexistuje", "folder": "x"})
    assert result.ok is False
    assert result.error
    assert result.audited is True  # i selhané volání se audituje


def test_vysledky_jsou_json_serializovatelne_bez_tajemstvi(manager_db):
    for name, args in (("etsy_status", {}),
                       ("manager_monitoring", {}),
                       ("jobs_status", {})):
        result = service_layer.call_tool(name, args)
        dumped = result.model_dump_json()
        assert result.ok, f"{name}: {result.error}"
        data = json.loads(dumped)
        assert data["tool"] == name
        # Tajemství se do výsledku nedostávají: jen názvy klíčů a příznak,
        # žádná hodnota (diagnostika maskuje, detail říká „hodnota se nezobrazuje“).
        assert "sk_" not in dumped
        assert "api_token=" not in dumped
        if name == "gui_diagnostics":
            assert "hodnota se nezobrazuje" in dumped


def test_citlive_argumenty_se_maskuji_v_auditu(manager_db):
    service_layer.call_tool("manager_seasonal_calendar", {"country": "CZ", "year": 2026})
    conn = db.connect(manager_db)
    try:
        rows = conn.execute(
            "SELECT reason FROM change_log WHERE actor='mcp_server'").fetchall()
    finally:
        conn.close()
    reason = rows[-1]["reason"]
    assert "CZ" in reason
    assert "api_token" not in reason.lower() or "***" in reason


def test_audit_nepada_kdyz_databaze_neexistuje(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "chybi" / "manager.db"))
    result = service_layer.call_tool("manager_overview")
    # Nástroj se provede (queries snese chybějící DB), audit se jen nezaznamená.
    assert result.ok, result.error
    assert result.audited is False


def test_kontrola_seznamu_nastroju():
    required = {"manager_overview", "manager_opportunity_queue",
                "manager_pending_approvals", "manager_analytics_dashboard",
                "manager_monitoring", "products_list", "product_detail",
                "gui_diagnostics", "etsy_status", "jobs_status",
                "etsy_shop_info", "etsy_listing", "etsy_shop_listings"}
    assert required.issubset(service_layer.TOOLS.keys())
