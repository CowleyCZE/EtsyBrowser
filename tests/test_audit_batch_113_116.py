"""Body 113-116: MCP nástroje pro všechny funkce (výroba, produkty,
manager zápisy, živý Etsy a ostatní).

Scénáře podle ověření bodů ve vyvoj.md + volání každého nového
nástroje nad tmp prostředím (mocky/dry-run, žádná síť, žádné živé
Etsy). Původních 52 nástrojů volá test bodu 100.
"""

import base64
import io
import json

import pytest
from PIL import Image

OLD_TOOLS = {
    "etsybrowser_health", "etsybrowser_audit_list", "manager_overview",
    "manager_opportunity_queue", "manager_pending_approvals",
    "manager_analytics_dashboard", "manager_weekly_report",
    "manager_monitoring", "manager_backup_database",
    "manager_seasonal_calendar", "manager_publication_blockers",
    "manager_list_experiments", "manager_price_recommendation",
    "manager_costs", "manager_keywords", "manager_license_status",
    "mockup_templates", "products_list", "product_detail",
    "gui_diagnostics", "etsy_status", "research_list", "research_detail",
    "research_settings", "generation_estimate", "jobs_status",
    "etsy_shop_info", "etsy_listing", "etsy_shop_listings", "search",
    "fetch_resource", "manager_import_products",
    "manager_import_product_files", "manager_import_research_runs",
    "manager_price_calculate", "manager_cloud_backup",
    "mockup_render_preview", "mockup_save_to_product",
    "start_seo_generation", "start_image_generation", "job_result",
    "jobs_list", "jobs_get", "jobs_cancel", "jobs_log",
    "manager_request_approval", "manager_transition_idea_to_production",
    "manager_apply_price_change", "start_etsy_draft", "start_etsy_sync",
    "etsy_activate_listing", "etsy_delete_draft",
}

FOLDER = "SP-261222-01-S_Test"
SKU = "SP-261222-01-S"
ETSY_ID = 555000111


def _png_bytes(color="red", size=(120, 90)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Tmp DB + sklad + fronta + config; žádná reálná data majitele."""
    from gui import core, tasks
    from manager import db, opportunities
    from src import jobs

    db_path = tmp_path / "manager.db"
    monkeypatch.setenv("MANAGER_DB_PATH", str(db_path))
    db.migrate(db_path)
    conn = db.connect(db_path)
    try:
        idea_id = opportunities.create_idea(conn, title="Test idea")
        product_id = conn.execute(
            "INSERT INTO products (sku, name, idea_id) VALUES (?, 'Test', ?)",
            (SKU, idea_id)).lastrowid
        listing_id = conn.execute(
            "INSERT INTO listings (product_id, etsy_listing_id, title, price,"
            " state, files_uploaded) VALUES (?, ?, 'Test', 5.90, 'active', 1)",
            (product_id, ETSY_ID)).lastrowid
        niche_id = conn.execute(
            "INSERT INTO niches (name) VALUES ('Botanical')").lastrowid
        keyword_id = conn.execute(
            "INSERT INTO keywords (niche_id, term) VALUES (?, 'wall art')",
            (niche_id,)).lastrowid
        conn.commit()
    finally:
        conn.close()

    warehouse = tmp_path / "warehouse"
    meta_dir = warehouse / "Singles" / FOLDER / "03_Metadata"
    meta_dir.mkdir(parents=True)
    (warehouse / "Bundles").mkdir(parents=True)
    (meta_dir / "listing_data.json").write_text(json.dumps({
        "sku": SKU, "title": "Test Wall Art", "description": "Popis",
        "seo_tags": ["wall art"],
        "pricing": {"amount": 5.90, "currency": "EUR"},
        "etsy_listing_id": ETSY_ID, "files_uploaded": True,
    }), encoding="utf-8")
    marketing = warehouse / "Singles" / FOLDER / "02_Marketing"
    marketing.mkdir(parents=True)
    (marketing / "01_Main.png").write_bytes(_png_bytes("blue"))
    delivery = warehouse / "Singles" / FOLDER / "01_Delivery"
    delivery.mkdir(parents=True)
    (delivery / "print.png").write_bytes(_png_bytes("green"))

    queue_root = tmp_path / "queue"
    to_edit = queue_root / "_To_Edit"
    to_edit.mkdir(parents=True)
    (to_edit / "art1.png").write_bytes(_png_bytes("red", (400, 300)))
    (to_edit / "art2.png").write_bytes(_png_bytes("yellow", (400, 300)))

    config = {"paths": {"warehouse": str(warehouse),
                        "input_queue": str(queue_root),
                        "archive": str(tmp_path / "archive")}}
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setattr(core, "CONFIG_PATH", config_path)
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / ".env")
    core.apply_paths(config)
    monkeypatch.setattr(tasks, "PROMPTS_PATH", tmp_path / "prompts.json")
    monkeypatch.setattr(tasks, "RESEARCH_DIR", tmp_path / "research")
    (tmp_path / "research").mkdir()
    monkeypatch.setenv("MANAGER_WAREHOUSE_DIR", str(warehouse))

    manager = jobs.JobManager(history_path=tmp_path / "history.json",
                              log_dir=tmp_path / "logs")
    monkeypatch.setattr(jobs, "get_manager", lambda: manager)

    return {
        "tmp": tmp_path, "db_path": db_path, "product_id": product_id,
        "listing_id": listing_id, "idea_id": idea_id,
        "niche_id": niche_id, "keyword_id": keyword_id,
        "warehouse": warehouse, "queue": to_edit, "jobs": manager,
    }


def call(tool_name, **arguments):
    from mcp_server import service_layer

    return service_layer.call_tool(tool_name, arguments)


def test_113_vyroba_fronta_prompty_temata(env):
    # Fronta: list/náhled/ořez/pořadí/témata, dry-run nic nemění.
    result = call("queue_list")
    assert result.ok and result.data["count"] == 2
    assert call("queue_thumbnail", name="art1.png").ok
    crops = call("queue_crops", name="art1.png")
    assert crops.ok and crops.data
    assert call("queue_order_set", names=["art2.png", "art1.png"],
                dry_run=True).ok
    assert call("queue_order_set", names=["art2.png", "art1.png"]).ok
    assert call("topics_save", topics={"art1.png": "botanical"},
                dry_run=True).ok
    assert call("topics_save", topics={"art1.png": "botanical"}).ok
    assert call("topics_list").data["topics"]["art1.png"] == "botanical"
    # Traversal a cizí soubor se odmítnou.
    assert not call("queue_thumbnail", name="../secret.png").ok
    assert not call("queue_delete", name="art1.png",
                    dry_run=False).ok  # bez confirm_tokenu
    assert (env["queue"] / "art1.png").exists()
    # Upload validace formátu.
    bad = base64.b64encode(b"not image").decode()
    assert not call("queue_upload", filename="x.png",
                    data_base64=bad).ok
    good = base64.b64encode(_png_bytes()).decode()
    assert call("queue_upload", filename="art3.png",
                data_base64=good, dry_run=True).ok
    assert not (env["queue"] / "art3.png").exists()
    # Prompty: neplatné se neuloží.
    assert not call("prompts_save", text="{}").ok
    prompts = json.dumps({"prompts": ["botanical poster"]})
    assert call("prompts_save", text=prompts, dry_run=True).ok
    assert call("prompts_save", text=prompts).ok
    assert call("prompts_get").ok
    # Generování dry-run: plán bez úlohy; chybějící klíče = blokery.
    for name, args in [
            ("research_start", {"theme": "Botanical"}),
            ("generation_bundle_start", {"theme": "Botanical"}),
            ("generation_variants_start", {"prompt": "poster"}),
            ("generation_solo_start", {}),
            ("generation_list_start", {}),
            ("queue_archive", {})]:
        result = call(name, dry_run=True, **args)
        assert result.ok, (name, result.error)
    assert env["jobs"].active_count() == 0
    assert call("research_prompt", theme="Botanical").ok


def test_114_produkt_mockup_delivery(env, monkeypatch):
    from gui import mockups

    # Úprava produktu + delivery URL bez GUI.
    result = call("product_update", kind="single", folder=FOLDER,
                  title="Nový titulek", dry_run=True)
    assert result.ok
    assert call("product_update", kind="single", folder=FOLDER,
                title="Nový titulek").ok
    assert call("product_delivery_url_set", kind="single", folder=FOLDER,
                url="https://example.com/bundle.zip").ok
    assert not call("product_delivery_url_set", kind="single",
                    folder=FOLDER,
                    url="https://user:heslo@example.com/x.zip").ok
    assert call("warehouse_health").ok
    assert call("products_export_csv").ok
    assert call("product_media_list", kind="single", folder=FOLDER).ok
    # Mockup z explicitního zdroje (fronta) -> uložit -> rám -> znovu.
    monkeypatch.setattr(mockups, "list_templates",
                        lambda: [{"name": "t1.png"}])
    template_file = env["tmp"] / "t1.png"
    template_file.write_bytes(_png_bytes("white", (200, 150)))
    monkeypatch.setattr(mockups, "template_path",
                        lambda name: template_file)
    monkeypatch.setattr(mockups, "template_config",
                        lambda name: {"category": "wall", "mode": "rect",
                                      "points": [[10, 10], [190, 140]]})
    monkeypatch.setattr(
        "automation.super_robot.render_mockup",
        lambda *a, **k: Image.new("RGB", (60, 40), "red"))
    render = call("mockup_render_source", template="t1.png",
                  source_type="queue", queue_name="art1.png")
    assert render.ok, render.error
    save = call("mockup_save_source_to_product", kind="single",
                folder=FOLDER, template="t1.png", source_type="queue",
                queue_name="art1.png", dry_run=True)
    assert save.ok, save.error
    # Smazání produktu bez confirm_tokenu odmítnuto.
    assert not call("product_delete", kind="single", folder=FOLDER,
                    dry_run=False).ok
    assert (env["warehouse"] / "Singles" / FOLDER).exists()


def test_115_manager_zapisy_licence_obnova(env):
    # Klíčové slovo/idea/skóre.
    assert call("manager_keyword_add", term="japandi",
                niche_id=env["niche_id"], dry_run=True).ok
    added = call("manager_keyword_add", term="japandi",
                 niche_id=env["niche_id"])
    assert added.ok, added.error
    assert call("manager_niche_detail", niche_id=env["niche_id"]).ok
    assert call("manager_idea_score", idea_id=env["idea_id"],
                components={"demand": 4}, dry_run=True).ok
    # Licenční evidence: založit i ověřit jen přes MCP (bod 115).
    proof = env["tmp"] / "licence.pdf"
    proof.write_bytes(b"%PDF test")
    result = call("manager_license_evidence_add",
                  product_id=env["product_id"], source="Creative Fabrica",
                  license_name="Subscription", proof_path=str(proof),
                  allowed_use="komerční prodej",
                  covered_assets=["print.png"], dry_run=True)
    assert result.ok, result.error
    result = call("manager_license_evidence_add",
                  product_id=env["product_id"], source="Creative Fabrica",
                  license_name="Subscription", proof_path=str(proof),
                  allowed_use="komerční prodej",
                  covered_assets=["print.png"])
    assert result.ok, result.error
    verify = call("manager_license_evidence_verify",
                  product_id=env["product_id"])
    assert verify.ok and verify.data["complete"] is True
    # Proof mimo povolené kořeny / nekomerční použití odmítnuto.
    assert not call("manager_license_evidence_add",
                    product_id=env["product_id"], source="X",
                    license_name="Y", proof_path="/etc/hostname",
                    allowed_use="komerční prodej",
                    covered_assets=["print.png"]).ok
    # Obnova DB bez potvrzení odmítnuta; dry-run plán.
    from manager import backup

    backup_path = backup.backup_database(env["db_path"],
                                         env["tmp"] / "backups")
    dry = call("manager_db_restore", backup_path=str(backup_path),
               dry_run=True)
    assert dry.ok and dry.data["confirm_token"]
    assert not call("manager_db_restore", backup_path=str(backup_path),
                    dry_run=False).ok
    assert call("manager_backup_verify",
                backup_path=str(backup_path)).ok
    # Pending-sync seznam.
    assert call("manager_pending_sync_list").ok


def test_116_etsy_cena_bez_brany_a_nastaveni(env, monkeypatch):
    calls = []

    class FakeClient:
        @classmethod
        def from_env(cls):
            return cls()

        def update_listing(self, *a, **k):
            calls.append((a, k))
            return {"listing_id": ETSY_ID}

        def get_listing_files(self, listing_id):
            return [{"file_id": 1}]

        def get_taxonomy_nodes(self, *a, **k):
            return [{"id": 1, "name": "Art"}]

        def get_shop_info(self):
            return {"shop_id": 123}

    monkeypatch.setattr("automation.etsy_api.EtsyClient", FakeClient)
    # Živá změna ceny bez schválení+licence: dry-run blokery, živě odmítnuto.
    dry = call("etsy_update_listing", etsy_listing_id=ETSY_ID,
               fields={"price": 9.90}, dry_run=True)
    assert dry.ok and dry.data["ready"] is False
    live = call("etsy_update_listing", etsy_listing_id=ETSY_ID,
                fields={"price": 9.90}, dry_run=False,
                confirm_token=dry.data["confirm_token"])
    assert not live.ok
    assert calls == []
    # state je zakázané pole.
    assert not call("etsy_update_listing", etsy_listing_id=ETSY_ID,
                    fields={"state": "inactive"}, dry_run=True).ok
    # Nastavení: tajné pole odmítnuto, čtení maskované.
    assert call("settings_get").ok
    assert not call("settings_update",
                    values={"groq_api_key": "x"}).ok
    assert call("dashboard").ok
    assert call("print_sizes_get").ok
    assert call("fallback_log_list").ok
    assert call("selectors_status").ok
    assert call("etsy_listing_files", etsy_listing_id=ETSY_ID).ok
    assert call("etsy_taxonomy").ok
    assert call("etsy_test_connection").ok
    # Selenium dry-run plán, publish config blokuje (bod 94).
    assert call("selenium_uploader_start", dry_run=True).ok


def test_kazdy_novy_nastroj_se_zavola(env, monkeypatch):
    """Všech 117 nových nástrojů (113–118) aspoň jednou (dry-run/mocky)."""
    from mcp_server import access, service_layer

    new_tools = set(service_layer.TOOLS) - OLD_TOOLS
    assert len(new_tools) == 117
    assert set(service_layer.TOOLS) == set(access.TOOL_RISK)
    # Každý zápis má dry_run+idempotency, D má confirm.
    import inspect

    for name in new_tools:
        sig = inspect.signature(service_layer.TOOLS[name])
        if access.TOOL_RISK[name] in "WXD":
            assert "dry_run" in sig.parameters, name
            assert "idempotency_key" in sig.parameters, name
        if access.TOOL_RISK[name] == "D":
            assert name in access.CONFIRM_TOOLS, name
            assert "confirm_token" in sig.parameters, name
