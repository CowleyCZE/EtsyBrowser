"""Integrace bodů 135–142: migrace v15, MCP registrace, GUI a brány."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from fastapi.testclient import TestClient

from gui.app import app
from manager import audit, autonomy, db, publication, scheduler
from mcp_server import access, service_layer

ROOT = Path(__file__).resolve().parent.parent


def test_migrace_v15_zalozi_tabulky_a_vypnute_vychozi(tmp_path):
    path = tmp_path / "manager.db"
    result = db.migrate(path)
    assert result["version_after"] == 15
    conn = db.connect(path)
    try:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {
            "autonomy_policies", "autonomy_decisions", "autonomy_state",
            "pipeline_runs", "pipeline_steps", "delivery_uploads",
            "scheduled_tasks", "scheduled_task_runs", "watchdog_events",
            "etsy_receipts", "etsy_receipt_transactions", "etsy_reviews",
            "order_issues", "listing_experiments", "fx_rates",
            "listing_media_operations",
        } <= tables
        policy = autonomy.get_policy(conn)
        assert policy["usable"] is False
        assert policy["policy"]["enabled"] is False
        assert policy["policy"]["auto_publish"] is False
        scheduler.ensure_default_tasks(conn)
        assert all(not task["enabled"]
                   for task in scheduler.list_tasks(conn))
    finally:
        conn.close()


def test_mcp_registrace_pocty_a_bez_aktivace_politiky():
    assert len(service_layer.TOOLS) == 246
    assert Counter(access.TOOL_RISK.values()) == {
        "R": 116, "W": 92, "X": 31, "D": 7}
    assert len(access.tools_for_scope("write")) == 239
    assert "manager_autonomy_policy_activate" not in service_layer.TOOLS
    assert "manager_autonomy_kill_switch_release" not in service_layer.TOOLS
    catalog = json.loads(
        (ROOT / "docs/mcp-tool-catalog.json").read_text(encoding="utf-8"))
    assert {entry["name"] for entry in catalog["tools"]} == set(
        service_layer.TOOLS)


def test_gui_autonomy_stranka_a_routy(tmp_path, monkeypatch):
    path = tmp_path / "manager.db"
    db.migrate(path)
    monkeypatch.setenv("MANAGER_DB_PATH", str(path))
    routes = {route.path for route in app.routes}
    assert "/manager/autonomy" in routes
    assert "/manager/autonomy/policy/{policy_id}/activate" in routes
    client = TestClient(app, base_url="http://127.0.0.1")
    response = client.get("/manager/autonomy")
    assert response.status_code == 200
    assert "Autonomie a provoz" in response.text
    assert "kill switch" in response.text.lower()


def test_publikacni_brana_uzna_jen_platne_rozhodnuti_politiky(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = db.connect(path)
    try:
        conn.execute(
            "INSERT INTO products (id, sku, name) VALUES (1, 'SKU-1', 'Test')")
        conn.execute(
            "INSERT INTO listings (id, product_id, title, price, currency) "
            "VALUES (1, 1, 'Test', 7.9, 'EUR')")
        conn.commit()
        assert publication.autonomy_allow(conn, 1, "publish") is None

        policy = autonomy.validate_policy({
            "enabled": True,
            "auto_publish": True,
            "allowed_actions": ["publish"],
            "allowed_categories": ["wall art"],
            "allowed_themes": ["botanical"],
            "daily_neuron_cap": 8000,
            "weekly_neuron_cap": 56000,
            "financial_cap_eur": 0,
            "price_min_eur": 1,
            "price_max_eur": 20,
            "price_max_change_percent": 10,
            "min_opportunity_score": 0,
            "min_margin_percent": 0,
            "min_qc_score": 0,
        })
        proposed = autonomy.propose_policy(conn, policy)
        autonomy.activate_policy(
            conn, proposed["policy_id"], authority=audit.owner_authority())
        evaluation = autonomy.evaluate(
            conn, "publish",
            {"category": "wall art", "theme": "botanical", "price": 7.9,
             "license_complete": True, "delivery_verified": True,
             "ai_disclosure": True, "blockers": [], "opportunity_score": 90,
             "margin_percent": 50, "qc_score": 90},
            entity_type="listings", entity_id=1)
        assert evaluation["decision"] == "allow"
        autonomy.record_policy_approval(conn, 1, evaluation)
        assert publication.autonomy_allow(conn, 1, "publish") is not None
        # Rozhodnutí politiky není falešné schválení majitele.
        assert conn.execute(
            "SELECT COUNT(*) FROM approvals").fetchone()[0] == 0

        autonomy.engage_kill_switch(conn, "test", actor="muse")
        assert publication.autonomy_allow(conn, 1, "publish") is None
    finally:
        conn.close()


def test_media_delete_dry_run_nevydava_confirm_token():
    # Destruktivní mazání vyžaduje owner/admin; dry-run nesmí tvrdit
    # ready ani vydat použitelný confirm_token (politika nestačí).
    preview = service_layer.call_tool(
        "manager_listing_media_operation",
        {"operation": "delete_image", "etsy_listing_id": 4647407078,
         "target_id": 123, "dry_run": True})
    assert preview.ok, preview.error
    assert preview.data["ready"] is False
    assert preview.data["blockers"]
    assert preview.data["plan"]["requires_owner"] is True
    assert "confirm_token" not in preview.data

    # Nedestruktivní operace token z dry-runu dál dostane.
    rerank = service_layer.call_tool(
        "manager_listing_media_operation",
        {"operation": "rerank_image", "etsy_listing_id": 4647407078,
         "target_id": 123, "rank": 2, "dry_run": True})
    assert rerank.ok, rerank.error
    assert rerank.data["ready"] is True
    assert rerank.data["confirm_token"]


def test_scheduler_setup_je_bezpecny_dry_run():
    script = (ROOT / "deploy/scheduler-setup.sh").read_text(encoding="utf-8")
    assert "--dry-run" in script
    assert "timer je vypnutý" in script
    assert (ROOT / "deploy/etsybrowser-scheduler.timer").exists()
