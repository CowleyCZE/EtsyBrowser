"""Integrace bodů 132–134: MCP, GUI, migrace v14 a katalog."""

from collections import Counter

import pytest
from fastapi.testclient import TestClient

from gui import app as gui_app
from manager import db
from mcp_server import access, service_layer


@pytest.fixture
def manager_db(tmp_path, monkeypatch):
    path = tmp_path / "manager.db"
    monkeypatch.setenv("MANAGER_DB_PATH", str(path))
    monkeypatch.setenv("MCP_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    db.migrate(path)
    return path


def _product_listing(path):
    conn = db.connect(path)
    try:
        product_id = conn.execute(
            "INSERT INTO products (sku, name, product_type, "
            "production_status) VALUES ('SP-261224-01-S', 'Obraz', "
            "'single', 'ready')").lastrowid
        listing_id = conn.execute(
            "INSERT INTO listings (product_id, etsy_listing_id, title, "
            "price, currency, state) VALUES (?, 111, 'Obraz', 7.9, "
            "'EUR', 'active')", (product_id,)).lastrowid
        conn.commit()
        return product_id, listing_id
    finally:
        conn.close()


def test_migrace_v13_na_v14_zachova_data(tmp_path):
    path = tmp_path / "manager.db"
    migrations_13 = [item for item in db.MIGRATIONS if item[0] <= 13]
    assert db.migrate(path, migrations=migrations_13)["version_after"] == 13
    conn = db.connect(path)
    try:
        conn.execute(
            "INSERT INTO products (sku, name) VALUES ('SP-TEST', 'Test')")
        conn.commit()
    finally:
        conn.close()

    result = db.migrate(path)
    assert result["version_before"] == 13
    assert result["version_after"] == 15
    assert result["applied"] == [14, 15]
    conn = db.connect(path)
    try:
        assert conn.execute(
            "SELECT name FROM products WHERE sku = 'SP-TEST'"
        ).fetchone()[0] == "Test"
        columns = {row[1] for row in conn.execute(
            "PRAGMA table_info(listing_api_snapshots)")}
        assert {"etsy_listing_id", "snapshot_date", "captured_at",
                "views", "num_favorers", "state", "source"} <= columns
    finally:
        conn.close()


def test_mcp_seed_snapshoty_health_a_katalog(manager_db, monkeypatch):
    _product_listing(manager_db)

    preview = service_layer.call_tool(
        "manager_fee_rates_seed_cz", {"dry_run": True})
    assert preview.ok, preview.error
    assert preview.data["would_insert"] == 5
    seeded = service_layer.call_tool(
        "manager_fee_rates_seed_cz",
        {"dry_run": False, "idempotency_key": "seed-test"})
    assert seeded.ok, seeded.error
    assert seeded.data["inserted"] == 5
    calculation = service_layer.call_tool(
        "manager_price_calculate",
        {"price": 7.9, "country": "CZ", "fx_rates": {"USD": 0.9}})
    assert calculation.ok, calculation.error
    recommendation = service_layer.call_tool(
        "manager_price_recommendation",
        {"country": "CZ", "fx_rates": {"USD": 0.9}})
    assert recommendation.ok, recommendation.error

    snapshot_preview = service_layer.call_tool(
        "manager_listing_api_snapshots_collect", {"dry_run": True})
    assert snapshot_preview.ok, snapshot_preview.error
    assert snapshot_preview.data["local_active_count"] == 1
    assert snapshot_preview.data["confirm_token"]

    class FakeEtsyClient:
        @classmethod
        def from_env(cls):
            return cls()

        def get_shop_listings(self, state="active", limit=100, offset=0):
            assert state == "active"
            if offset:
                return []
            return [{"listing_id": 111, "title": "Obraz",
                     "state": "active", "views": 12,
                     "num_favorers": 3}]

    monkeypatch.setattr(
        "automation.etsy_api.EtsyClient", FakeEtsyClient)
    collected = service_layer.call_tool(
        "manager_listing_api_snapshots_collect",
        {"dry_run": False,
         "confirm_token": snapshot_preview.data["confirm_token"],
         "idempotency_key": "snapshot-test"})
    assert collected.ok, collected.error
    assert collected.data["inserted"] == 1
    assert collected.data["snapshots"][0]["listing_id"] == 1
    assert collected.data["snapshots"][0]["views"] == 12

    listed = service_layer.call_tool(
        "manager_listing_api_snapshots_list", {})
    assert listed.ok, listed.error
    assert listed.data["count"] == 1
    increments = service_layer.call_tool(
        "manager_listing_api_snapshots_increments", {})
    assert increments.ok, increments.error
    assert increments.data["count"] == 0

    health = service_layer.call_tool("manager_listing_health", {})
    assert health.ok, health.error
    assert health.data["automatic_actions"] is False
    assert health.data["summary"]["products"] == 1
    assert health.data["fee_rates"]["status"] == "ok"

    assert len(service_layer.TOOLS) == 249
    assert Counter(access.TOOL_RISK.values()) == {
        "R": 118, "W": 93, "X": 31, "D": 7}
    assert access.TOOL_RISK["manager_fee_rates_seed_cz"] == "W"
    assert access.TOOL_RISK[
        "manager_listing_api_snapshots_collect"] == "X"
    assert "manager_listing_api_snapshots_collect" in access.CONFIRM_TOOLS
    assert "manager_listing_api_snapshots_collect" in access.OPEN_WORLD_TOOLS


def test_gui_health_analytika_a_seed(manager_db, monkeypatch):
    _product_listing(manager_db)
    monkeypatch.setattr(
        "manager.cloud_backup_sync.backup_status",
        lambda: {"last_success_at": "2026-12-24T00:00:00Z",
                 "last_error": ""})
    client = TestClient(gui_app.app, base_url="http://127.0.0.1:8080")

    page = client.get("/manager/health")
    assert page.status_code == 200
    assert "Stav listingů a další krok" in page.text
    assert "Potvrzené poplatky CZ/EUR" in page.text
    assert "Nasadit potvrzené sazby" in page.text
    assert "Denní API snapshoty" in page.text

    response = client.post(
        "/manager/fee-rates/seed-cz", data={"confirm": "on"})
    assert response.status_code == 200
    assert "Seed poplatků hotový: vloženo 5" in response.text

    analytics = client.get("/manager/analytics")
    assert analytics.status_code == 200
    assert "Denní API snapshoty views/favorites" in analytics.text
    assert "Není to Etsy Stats návštěvnost" in analytics.text
    assert "Uložit dnešní API snapshot" in analytics.text
