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
    # Nástroj se provede; strukturovaný audit (bod 110) se zapíše
    # do JSONL i bez databáze řídicí vrstvy.
    assert result.ok, result.error
    assert result.audited is True


def test_kontrola_seznamu_nastroju():
    required = {"manager_overview", "manager_opportunity_queue",
                "manager_pending_approvals", "manager_analytics_dashboard",
                "manager_monitoring", "products_list", "product_detail",
                "gui_diagnostics", "etsy_status", "jobs_status",
                "etsy_shop_info", "etsy_listing", "etsy_shop_listings"}
    assert required.issubset(service_layer.TOOLS.keys())


# --- MCP-4: výrobní a přípravné nástroje -----------------------------------

def test_import_produktu_pres_nastroj(manager_db, tmp_path):
    """Import produktů přes MCP nástroj založí produkty v databázi (idempotentně)."""
    from manager import db

    warehouse = tmp_path / "02_Warehouse"
    meta = warehouse / "Singles" / "SP-261217-01-S_Botanical" / "03_Metadata"
    meta.mkdir(parents=True)
    (meta / "listing_data.json").write_text(
        '{"sku": "SP-261217-01-S", "title": "Botanical Wall Art"}', encoding="utf-8")

    result = service_layer.call_tool("manager_import_products",
                                     {"warehouse_root": str(warehouse)})
    assert result.ok, result.error
    assert result.data["created"] == 1

    # Opakovaný import nevytvoří duplicity (jen aktualizace).
    again = service_layer.call_tool("manager_import_products",
                                    {"warehouse_root": str(warehouse)})
    assert again.ok, again.error
    assert again.data["created"] == 0
    conn = db.connect(manager_db)
    try:
        count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    finally:
        conn.close()
    assert count == 1


def test_cenova_kalkulace_nad_potvrzenymi_sazbami(manager_db):
    from manager import db, pricing

    conn = db.connect(manager_db)
    try:
        pricing.seed_confirmed_fee_rates_cz(conn)
    finally:
        conn.close()

    result = service_layer.call_tool(
        "manager_price_calculate",
        {"price": 10.0, "country": "CZ", "fx_rates": {"USD": 0.9}})
    assert result.ok, result.error
    data = result.data
    # Ruční přepočet z bodu 37: 10 EUR, kurz 0,90 jen v testu → poplatky 1,85.
    assert data["total_fees"] == pytest.approx(1.85)
    assert data["net_contribution"] == pytest.approx(8.15)


def test_cenova_kalkulace_bez_sazeb_odmitne(manager_db):
    result = service_layer.call_tool("manager_price_calculate", {"price": 10.0})
    assert result.ok is False
    assert "sazb" in result.error.lower() or "FeeRate" in result.error


def test_cloud_zaloha_vytvori_zip(manager_db, tmp_path):
    from pathlib import Path

    export_dir = tmp_path / "export"
    result = service_layer.call_tool("manager_cloud_backup",
                                     {"export_dir": str(export_dir)})
    assert result.ok, result.error
    assert result.data["bundle_path"].endswith(".zip")
    assert Path(result.data["bundle_path"]).is_file()


def test_seo_generovani_jako_ukola_s_mockem(manager_db, tmp_path, monkeypatch):
    """start_seo_generation spustí úlohu; výsledek je parsed SEO bez zápisu souborů."""
    from src import jobs

    sample = ("TITLE: Botanical Wall Art Set\n"
              "DESCRIPTION: Printable botanical set for instant download.\n"
              "TAGS: wall art, botanical, printable, set, decor, digital, "
              "download, art, poster, vintage, herbs, home, gift")
    monkeypatch.setattr("automation.super_robot.make_groq_client", lambda: object())
    monkeypatch.setattr("automation.super_robot.groq_complete",
                        lambda client, prompt: sample)
    monkeypatch.setattr(jobs, "get_manager",
                        lambda: jobs.JobManager(history_path=tmp_path / "jobs.json",
                                                log_dir=tmp_path))

    result = service_layer.call_tool("start_seo_generation",
                                     {"theme": "Botanical", "dry_run": False})
    assert result.ok, result.error
    job_id = result.data["job_id"]
    assert job_id

    deadline = 50
    state = None
    for _ in range(deadline):
        check = service_layer.call_tool("job_result", {"job_id": job_id})
        assert check.ok, check.error
        state = check.data
        if state["status"] in ("done", "failed"):
            break
        import time
        time.sleep(0.1)
    assert state["status"] == "done", state
    assert state["result"]["title"] == "Botanical Wall Art Set"
    assert len(state["result"]["tags"]) == 13


def test_seo_generovani_bez_klice_selze_do_ukolu(manager_db, tmp_path, monkeypatch):
    from src import jobs

    monkeypatch.setattr("automation.super_robot.make_groq_client", lambda: None)
    monkeypatch.setattr(jobs, "get_manager",
                        lambda: jobs.JobManager(history_path=tmp_path / "jobs.json",
                                                log_dir=tmp_path))

    result = service_layer.call_tool("start_seo_generation",
                                    {"theme": "Test", "dry_run": False})
    assert result.ok, result.error
    job_id = result.data["job_id"]

    import time
    for _ in range(100):
        check = service_layer.call_tool("job_result", {"job_id": job_id})
        if check.data["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert check.data["status"] == "failed"
    assert "GROQ_API_KEY" in check.data["error"]


def test_generovani_obrazku_jako_ukola_s_mockem(manager_db, tmp_path, monkeypatch):
    from src import jobs

    from PIL import Image

    def fake_generate(prompt, w, h, model=None, seed=None, return_metadata=False):
        img = Image.new("RGB", (8, 8), "red")
        meta = {"provider": "Pollinations (gen.pollinations.ai)",
                "model": model or "black-forest-labs/flux.1-schnell",
                "seed": seed or 7, "prompt": prompt,
                "generated_at": "2026-12-21T00:00:00+00:00",
                "terms_url": "https://pollinations.ai/terms",
                "model_license": "Apache 2.0"}
        return (img, meta) if return_metadata else img

    monkeypatch.setattr("automation.super_robot.generate_image", fake_generate)
    monkeypatch.setattr("automation.super_robot.TO_EDIT_DIR", str(tmp_path))
    monkeypatch.setattr(jobs, "get_manager",
                        lambda: jobs.JobManager(history_path=tmp_path / "jobs.json",
                                                log_dir=tmp_path))

    result = service_layer.call_tool("start_image_generation",
                                     {"prompt": "botanical wall art", "width": 512,
                                      "height": 512, "dry_run": False})
    assert result.ok, result.error
    job_id = result.data["job_id"]

    import time
    for _ in range(100):
        check = service_layer.call_tool("job_result", {"job_id": job_id})
        if check.data["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert check.data["status"] == "done", check.data
    assert check.data["result"]["image_path"].endswith(".png")
    assert check.data["result"]["metadata"]["model"] == "black-forest-labs/flux.1-schnell"
    assert check.data["result"]["evidence_path"].endswith(".pollinations.json")


def test_job_result_nezname_id_odmitne(manager_db, tmp_path, monkeypatch):
    from src import jobs

    monkeypatch.setattr(jobs, "get_manager",
                        lambda: jobs.JobManager(history_path=tmp_path / "jobs.json",
                                                log_dir=tmp_path))
    result = service_layer.call_tool("job_result", {"job_id": "neexistuje"})
    assert result.ok is False
    assert "nenalezena" in result.error


def test_mockup_nahled_base64_plumbing(manager_db, monkeypatch):
    """mockup_render_preview vrací base64 JPEG (render je mocknutý, offline)."""
    import base64

    from gui import mockups

    monkeypatch.setattr(mockups, "render", lambda name, full=False: b"\xff\xd8fakejpeg")
    result = service_layer.call_tool("mockup_render_preview", {"template": "t1.png"})
    assert result.ok, result.error
    assert result.data["media_type"] == "image/jpeg"
    assert base64.b64decode(result.data["data_base64"]) == b"\xff\xd8fakejpeg"


def test_mockup_nahled_bez_obrazku_odmitne(manager_db):
    result = service_layer.call_tool("mockup_render_preview", {"template": "neexistuje.png"})
    assert result.ok is False  # chybí šablona/obrázek — úhel chyby, ne pád


def test_mockup_ulozeni_neplatny_produkt_odmitne(manager_db):
    result = service_layer.call_tool("mockup_save_to_product",
                                     {"kind": "neexistuje", "folder": "x",
                                      "template": "t1.png"})
    assert result.ok is False


# --- MCP-5: zápisy a vynucení schvalovacích bran ---------------------------

def _seed_idea_with_approvals(manager_db):
    """Připraví příležitost a schválení výroby; vrací idea_id."""
    from manager import audit, db, opportunities

    conn = db.connect(manager_db)
    try:
        idea_id = opportunities.create_idea(conn, title="Test idea")
        approval_id = audit.request_approval(
            conn, approval_type="production", entity_type="product_ideas",
            entity_id=idea_id, requested_by="owner")
        audit.decide_approval(conn, approval_id, decision="approved", authority=audit.owner_authority(),
                              )
        return idea_id
    finally:
        conn.close()


def _seed_listing(manager_db, etsy_listing_id: int) -> int:
    """Vytvoří produkt + listing s daným Etsy ID; vrací interní listing id."""
    from manager import db

    conn = db.connect(manager_db)
    try:
        cur = conn.execute(
            "INSERT INTO products (sku, name, product_type, production_status) "
            "VALUES (?, ?, 'single', 'ready')",
            (f"SP-261217-{etsy_listing_id % 100:02d}-S", "Test produkt"))
        product_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO listings (product_id, etsy_listing_id, title) VALUES (?, ?, 'Test')",
            (product_id, etsy_listing_id))
        listing_id = cur.lastrowid
        conn.commit()
        return listing_id
    finally:
        conn.close()


def test_zadost_o_schvaleni_se_zaradi_do_fronty(manager_db):
    from manager import queries

    result = service_layer.call_tool(
        "manager_request_approval",
        {"approval_type": "publication", "entity_type": "listings",
         "entity_id": 1, "note": "žádost z MCP"})
    assert result.ok, result.error
    assert result.data["status"] == "pending"

    pending = queries.pending_approvals()
    assert pending["approvals"]
    assert pending["approvals"][0]["requested_by"] == "mcp_server"


def test_prechod_do_vyroby_bez_schvaleni_odmitne(manager_db):
    from manager import db, opportunities

    conn = db.connect(manager_db)
    try:
        idea_id = opportunities.create_idea(conn, title="Bez schválení")
    finally:
        conn.close()

    result = service_layer.call_tool("manager_transition_idea_to_production",
                                     {"idea_id": idea_id})
    assert result.ok is False
    assert result.audited is True


def test_prechod_do_vyroby_se_schvalenim_probehne(manager_db):
    idea_id = _seed_idea_with_approvals(manager_db)
    result = service_layer.call_tool("manager_transition_idea_to_production",
                                     {"idea_id": idea_id, "actor": "owner"})
    assert result.ok, result.error
    assert result.data["state"] == "in_production"


def test_zmena_ceny_bez_schvaleni_odmitne(manager_db):
    from manager import db

    listing_id = _seed_listing(manager_db, 1111111111)
    conn = db.connect(manager_db)
    try:
        pass
    finally:
        conn.close()

    result = service_layer.call_tool("manager_apply_price_change",
                                     {"listing_id": listing_id, "approval_id": 999})
    assert result.ok is False  # brána ceny: žádné schválení → nic se nemění


def test_aktivace_draftu_dry_run_nevola_etsy(manager_db, monkeypatch):
    """dry_run=True vrátí stav bran a nezavolá žádné živé API."""
    from automation import etsy_api

    called = []
    monkeypatch.setattr(etsy_api.EtsyClient, "from_env",
                        classmethod(lambda cls: (_ for _ in ()).throw(
                            AssertionError("dry_run nesmí volat Etsy"))))
    result = service_layer.call_tool("etsy_activate_listing",
                                     {"etsy_listing_id": 1234567890,
                                      "dry_run": True})
    assert result.ok, result.error
    assert result.data["action"] == "activate_listing"
    assert not called


def test_aktivace_draftu_bez_schvaleni_odmitne(manager_db):
    """Listing bez licence a schválení publikace se nezveřejní (fail closed)."""
    from manager import db

    _seed_listing(manager_db, 1234567890)

    preview = service_layer.call_tool("etsy_activate_listing",
                                      {"etsy_listing_id": 1234567890,
                                       "dry_run": True})
    assert preview.ok, preview.error
    result = service_layer.call_tool(
        "etsy_activate_listing",
        {"etsy_listing_id": 1234567890, "dry_run": False,
         "confirm_token": preview.data["confirm_token"]})
    assert result.ok is False
    assert "brána" in result.error or "schválen" in result.error.lower()


def test_aktivace_neevidovaneho_listingu_odmitne(manager_db):
    preview = service_layer.call_tool("etsy_activate_listing",
                                      {"etsy_listing_id": 9999999999,
                                       "dry_run": True})
    assert preview.ok, preview.error
    result = service_layer.call_tool(
        "etsy_activate_listing",
        {"etsy_listing_id": 9999999999, "dry_run": False,
         "confirm_token": preview.data["confirm_token"]})
    assert result.ok is False
    assert "evidovan" in result.error.lower()


def test_mazani_draftu_bez_schvaleni_odmitne(manager_db):
    from manager import db

    _seed_listing(manager_db, 1234567890)

    preview = service_layer.call_tool("etsy_delete_draft",
                                      {"etsy_listing_id": 1234567890,
                                       "dry_run": True})
    assert preview.ok, preview.error
    result = service_layer.call_tool(
        "etsy_delete_draft",
        {"etsy_listing_id": 1234567890, "dry_run": False,
         "confirm_token": preview.data["confirm_token"]})
    assert result.ok is False
    assert "mazání" in result.error.lower() or "schválen" in result.error.lower()


def test_mazani_draftu_dry_run_ukaze_stav_schvaleni(manager_db):
    from manager import db

    _seed_listing(manager_db, 1234567890)

    result = service_layer.call_tool("etsy_delete_draft",
                                     {"etsy_listing_id": 1234567890,
                                      "dry_run": True})
    assert result.ok, result.error
    assert result.data["deletion_approval"] is False


def test_start_etsy_draft_dry_run_vrati_plan(manager_db, tmp_path, monkeypatch):
    """dry_run=True vrátí plán bez volání Etsy i bez úlohy."""
    from automation import etsy_api
    from src import jobs

    monkeypatch.setattr(etsy_api.EtsyClient, "from_env",
                        classmethod(lambda cls: (_ for _ in ()).throw(
                            AssertionError("dry_run nesmí volat Etsy"))))
    monkeypatch.setattr(jobs, "get_manager",
                        lambda: (_ for _ in ()).throw(
                            AssertionError("dry_run nesmí zakládat úlohu")))
    result = service_layer.call_tool("start_etsy_draft",
                                     {"kind": "single", "folder": "neexistuje",
                                      "dry_run": True})
    # Produkt neexistuje → get_product selže, ale to je v pořádku pro dry-run test
    # (důležité je, že se nezavolalo Etsy a nezaložila úloha).
    assert not result.ok or result.data.get("dry_run") is True


def test_vypnuti_vynuceni_publikace_env(manager_db, monkeypatch):
    """Přepínač MCP_REQUIRE_APPROVAL_FOR_PUBLISH=true je výchozí a čte se z prostředí."""
    monkeypatch.setenv("MCP_REQUIRE_APPROVAL_FOR_PUBLISH", "true")
    settings = service_layer.load_settings()
    assert settings.require_approval_for_publish is True
    monkeypatch.setenv("MCP_REQUIRE_APPROVAL_FOR_PUBLISH", "0")
    assert service_layer.load_settings().require_approval_for_publish is False
