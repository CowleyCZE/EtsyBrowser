"""Regresní testy dávky bodů 92–95 a 100–101 (audit 22. 12. 2026).

Vše offline: Etsy/AI volání jsou mockovaná, databáze i sklad jsou
v tmp_path. Testy ověřují přesně ověření bodů ve vyvoj.md.
"""

import csv
import importlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Bod 92: debug skripty bez klíče v kódu, gitleaks v CI
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("module_name,env_name", [
    ("automation.debug_gemini_curl", "GEMINI_GEN_API_KEY"),
    ("automation.debug_pollinations", "POLLINATIONS_API_KEY"),
])
def test_debug_skript_import_nic_nespousti_a_bez_klice_konci_1(
        module_name, env_name, monkeypatch):
    monkeypatch.delenv(env_name, raising=False)
    module = importlib.import_module(module_name)
    importlib.reload(module)  # import nesmí nic volat ani psát soubory
    # load_dotenv nesmí v testu načíst reálný .env majitele.
    monkeypatch.setattr(module, "load_dotenv", lambda *a, **k: False)
    monkeypatch.delenv(env_name, raising=False)
    assert module.main() == 1
    source = Path(module.__file__).read_text(encoding="utf-8")
    assert "verify=False" not in source
    assert "verify=True" in source
    assert '__name__ == "__main__"' in source


def test_grep_vzoru_klicu_v_pracovnim_stromu_je_cisty():
    pattern = re.compile(
        r"(x-api-key|api_key|client_secret|access_token)\s*[:=]\s*"
        r"[\"'][A-Za-z0-9_\-]{16,}[\"']", re.IGNORECASE)
    allowed = ("your-", "example", "placeholder", "test-", "fake-")
    hits = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in (".py", ".json", ".toml", ".yml", ".yaml"):
            continue
        if any(part in (".git", "venv", "__pycache__") for part in path.parts):
            continue
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            match = pattern.search(line)
            if match and not any(word in line.lower() for word in allowed):
                hits.append(f"{path.relative_to(ROOT)}: {line.strip()[:80]}")
    assert hits == []


def test_gitleaks_je_v_ci_s_fingerprint_allowlistem():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "secret-scan" in ci
    assert "gitleaks" in ci
    assert "fetch-depth: 0" in ci  # sken i historie
    config = (ROOT / ".gitleaks.toml").read_text(encoding="utf-8")
    assert "hardcoded-api-key-assignment" in config
    ignore = (ROOT / ".gitleaksignore").read_text(encoding="utf-8")
    # Historické nálezy jsou přesné fingerprinty s komentářem (bod 91),
    # ne plošná výjimka na soubor/cestu.
    fingerprints = [line for line in ignore.splitlines()
                    if line.strip() and not line.strip().startswith("#")]
    assert fingerprints
    assert all(":" in line for line in fingerprints)
    assert "91" in ignore


# ---------------------------------------------------------------------------
# Bod 93: kalibrační server odstraněn, GUI editor dál funguje
# ---------------------------------------------------------------------------

def test_kalibracni_server_v_kodu_neni():
    for path in (ROOT / "automation").glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "run_config_server" not in source, path
        assert "save_config" not in source, path
    robot = (ROOT / "automation" / "super_robot.py").read_text(encoding="utf-8")
    assert "0.0.0.0" not in robot
    assert "/mockups/editor" in robot  # menu odkazuje na GUI editor


def test_gui_editor_sablon_dal_funguje(tmp_path, monkeypatch):
    from gui import mockups

    templates_file = tmp_path / "mockup_templates.json"
    templates_file.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(mockups, "TEMPLATES_JSON", templates_file, raising=False)
    # Editor funkce existují a validují vstup (detail kryje test_gui*).
    assert callable(mockups.save_template_config)
    assert callable(mockups.remove_template_config)
    assert callable(mockups.editor_points)


# ---------------------------------------------------------------------------
# Bod 94: Selenium jen draft, CSV state=draft
# ---------------------------------------------------------------------------

def test_selenium_publish_true_odmitnuto_pred_driverem(tmp_path, monkeypatch):
    from src import uploader

    with pytest.raises(ValueError, match="publish_listings"):
        uploader.check_publish_config({"publish_listings": True})
    uploader.check_publish_config({"publish_listings": False})
    uploader.check_publish_config({})

    # run_single_upload musí odmítnout dřív, než sáhne na CSV/driver/login.
    monkeypatch.setattr(
        uploader, "create_driver",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("driver se nesmí spustit")))
    fake = uploader.EtsyUploader.__new__(uploader.EtsyUploader)
    fake.config = {"publish_listings": True}
    assert uploader.run_single_upload(
        fake, str(tmp_path / "chybi.csv"), 1) == 1
    with pytest.raises(ValueError, match="publish_listings"):
        fake.run_bulk_upload(str(tmp_path / "chybi.csv"), dry_run=True)


def test_fill_csv_vychozi_state_je_draft(tmp_path):
    from src import fill_csv

    assert fill_csv.DEFAULT_VALUES["state"] == "draft"
    output = tmp_path / "etsy.csv"
    fill_csv.generate_etsy_csv(
        [{"title": "Test", "description": "Popis", "price": "5.90",
          "state": "active"}], str(output))
    rows = list(csv.DictReader(output.open(encoding="utf-8")))
    assert rows[0]["state"] == "draft"  # ani vstupní active se nepřenese


# ---------------------------------------------------------------------------
# Bod 95: fail-closed brány Etsy API + decide jen majitel přes GUI autoritu
# ---------------------------------------------------------------------------

def _etsy_client(monkeypatch):
    from automation import etsy_api

    client = etsy_api.EtsyClient.__new__(etsy_api.EtsyClient)
    client.shop_id = "123"
    calls = []

    class FakeResponse:
        status_code = 201
        text = "{}"

        def json(self):
            return {"listing_id": 555000111}

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return FakeResponse()

    monkeypatch.setattr(client, "_request", fake_request)
    return client, calls


def _manager_db(tmp_path, monkeypatch):
    from manager import db

    path = tmp_path / "manager.db"
    monkeypatch.setenv("MANAGER_DB_PATH", str(path))
    db.migrate(path)
    return path


def _seed_product(db_path, sku="SP-261222-01-S", etsy_listing_id=555000111,
                  idea=False):
    from manager import db, opportunities

    conn = db.connect(db_path)
    try:
        idea_id = opportunities.create_idea(conn, title="Test") if idea else None
        product_id = conn.execute(
            "INSERT INTO products (sku, name, idea_id) VALUES (?, 'Test', ?)",
            (sku, idea_id)).lastrowid
        listing_id = conn.execute(
            "INSERT INTO listings (product_id, etsy_listing_id, title, price) "
            "VALUES (?, ?, 'Test', 5.90)", (product_id, etsy_listing_id)).lastrowid
        conn.commit()
        return product_id, listing_id, idea_id
    finally:
        conn.close()


def _approve(db_path, approval_type, entity_type, entity_id):
    from manager import audit, db

    conn = db.connect(db_path)
    try:
        approval_id = audit.request_approval(
            conn, approval_type=approval_type, entity_type=entity_type,
            entity_id=entity_id, requested_by="ai")
        audit.decide_approval(conn, approval_id, decision="approved",
                              authority=audit.owner_authority())
        return approval_id
    finally:
        conn.close()


_VALID = {"title": "Test", "description": "Popis", "price": 5.90,
          "quantity": 999, "who_made": "i_did", "when_made": "2020_2026",
          "taxonomy_id": 1, "type": "download"}


def test_create_bez_sku_se_state_a_s_neznamym_polem_odmitne(
        tmp_path, monkeypatch):
    _manager_db(tmp_path, monkeypatch)
    client, calls = _etsy_client(monkeypatch)
    assert client.create_listing(dict(_VALID)) is None            # bez SKU
    assert client.create_listing(dict(_VALID, sku="")) is None    # prázdné
    assert client.create_listing(
        dict(_VALID, state="active"), sku="SP-1") is None        # state
    assert client.create_listing(
        dict(_VALID, state="draft"), sku="SP-1") is None         # i draft
    assert client.create_listing(
        dict(_VALID, neznamy_klic=1), sku="SP-1") is None        # whitelist
    assert client.create_listing(
        dict(_VALID, sku="SP-JINY"), sku="SP-1") is None         # konflikt
    assert calls == []  # žádné HTTP


def test_create_evidovany_bez_schvaleni_blokuje_se_schvalenim_projide(
        tmp_path, monkeypatch):
    db_path = _manager_db(tmp_path, monkeypatch)
    _product_id, listing_id, _idea = _seed_product(db_path)
    client, calls = _etsy_client(monkeypatch)
    assert client.create_listing(dict(_VALID), sku="SP-261222-01-S") is None
    assert calls == []
    _approve(db_path, "publication", "listings", listing_id)
    data = dict(_VALID, sku="SP-261222-01-S")
    assert client.create_listing(data) == 555000111
    assert "sku" not in calls[0][2]["data"]     # SKU se na Etsy neposílá
    assert data["sku"] == "SP-261222-01-S"      # vstup se nemutuje


def test_create_bez_db_ale_se_skladem_nebo_registrem_blokuje(
        tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "chybi.db"))
    client, calls = _etsy_client(monkeypatch)
    # Sklad z conftest fixture (MANAGER_WAREHOUSE_DIR v tmp_path).
    folder = tmp_path / "warehouse" / "Singles" / "SP-261222-01-S_Test"
    folder.mkdir(parents=True)
    assert client.create_listing(dict(_VALID), sku="SP-261222-01-S") is None
    assert not (tmp_path / "chybi.db").exists()  # DB se nezaložila
    # Registr jako evidence.
    folder.rmdir()
    (tmp_path / "listing_registry.json").write_text(
        json.dumps({"listings": {"SP-261222-01-S": {"listing_id": 1}}}),
        encoding="utf-8")
    assert client.create_listing(dict(_VALID), sku="SP-261222-01-S") is None
    assert calls == []
    # Zcela neevidovaný produkt bez DB projde s varováním (žádná evidence).
    (tmp_path / "listing_registry.json").unlink()
    assert client.create_listing(dict(_VALID), sku="SP-NOVY") == 555000111


def test_upload_brana_tok_create_upload_a_po_publikaci(
        tmp_path, monkeypatch):
    db_path = _manager_db(tmp_path, monkeypatch)
    _product_id, listing_id, idea_id = _seed_product(db_path, idea=True)
    client, calls = _etsy_client(monkeypatch)
    image = tmp_path / "nahled.jpg"
    image.write_bytes(b"\xff\xd8fake")
    # Bez schválení upload neprojde a soubor se ani nečte přes HTTP.
    assert client.upload_listing_image(
        "555000111", str(image), sku="SP-261222-01-S") is False
    assert calls == []
    # Schválení výroby: create i opakovaný upload projdou (nespotřebovává se).
    _approve(db_path, "production", "product_ideas", idea_id)
    assert client.create_listing(dict(_VALID), sku="SP-261222-01-S")
    assert client.upload_listing_image(
        "555000111", str(image), sku="SP-261222-01-S") is True
    assert client.upload_listing_image(
        "555000111", str(image), sku="SP-261222-01-S") is True
    # Nesoulad SKU vs. vlastník listingu blokuje.
    assert client.upload_listing_image(
        "555000111", str(image), sku="SP-JINY") is False
    # Po spotřebování schválení publikací další upload vyžaduje nové.
    from manager import audit, db
    conn = db.connect(db_path)
    try:
        approval_id = audit.available_approval(
            conn, approval_type="production", entity_type="product_ideas",
            entity_id=idea_id)
        audit.consume_approval(
            conn, approval_id, actor="owner", entity_type="product_ideas",
            entity_id=idea_id, field="state", new_value="active")
    finally:
        conn.close()
    before = len(calls)
    assert client.upload_listing_image(
        "555000111", str(image), sku="SP-261222-01-S") is False
    assert len(calls) == before


def test_upload_bez_db_se_skladem_blokuje(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "chybi.db"))
    folder = tmp_path / "warehouse" / "Singles" / "SP-261222-01-S_Test"
    folder.mkdir(parents=True)
    client, calls = _etsy_client(monkeypatch)
    image = tmp_path / "nahled.jpg"
    image.write_bytes(b"x")
    assert client.upload_listing_image(
        "555000111", str(image), sku="SP-261222-01-S") is False
    assert client.upload_listing_file(
        "555000111", str(image), sku="SP-261222-01-S") is False
    assert calls == []


def test_decide_jen_s_autoritou_majitele_a_soubezne_prave_jednou(
        tmp_path, monkeypatch):
    from manager import audit, db

    db_path = _manager_db(tmp_path, monkeypatch)
    conn = db.connect(db_path)
    try:
        approval_id = audit.request_approval(
            conn, approval_type="publication", entity_type="listings",
            entity_id=1, requested_by="ai")
    finally:
        conn.close()

    for bad in (None, "owner", "ai"):
        conn = db.connect(db_path)
        try:
            with pytest.raises(PermissionError):
                audit.decide_approval(conn, approval_id, decision="approved",
                                      authority=bad)
        finally:
            conn.close()
    conn = db.connect(db_path)
    try:
        with pytest.raises(TypeError):
            audit.decide_approval(conn, approval_id, decision="approved",
                                  decided_by="owner",
                                  authority=audit.owner_authority())
        with pytest.raises(PermissionError):
            audit.OwnerAuthority(object())
    finally:
        conn.close()

    def decide():
        c = db.connect(db_path)
        try:
            audit.decide_approval(c, approval_id, decision="approved",
                                  authority=audit.owner_authority())
            return "ok"
        except ValueError:
            return "uz-rozhodnuto"
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _i: decide(), range(4)))
    assert results.count("ok") == 1
    assert results.count("uz-rozhodnuto") == 3

    # MCP/AI cesta decide neexistuje.
    from mcp_server import service_layer
    assert not any("decide" in name or "approve" in name
                   for name in service_layer.TOOLS)


def test_mcp_zapis_bez_db_nezalozi_soubor(tmp_path, monkeypatch):
    from mcp_server import service_layer

    db_path = tmp_path / "chybi" / "manager.db"
    monkeypatch.setenv("MANAGER_DB_PATH", str(db_path))
    result = service_layer.call_tool(
        "manager_request_approval",
        {"approval_type": "publication", "entity_type": "listings",
         "entity_id": 1})
    assert result.ok is False
    assert not db_path.exists()
    result = service_layer.call_tool(
        "start_etsy_draft", {"kind": "single", "folder": "neexistuje",
                             "dry_run": False})
    assert result.ok is False
    assert not db_path.exists()


# ---------------------------------------------------------------------------
# Bod 101: sdílené úlohy dvou managerů (GUI+MCP) nad SQLite
# ---------------------------------------------------------------------------

def _job_manager(tmp_path):
    from src import jobs

    return jobs.JobManager(history_path=tmp_path / "history.json",
                           log_dir=tmp_path / "logs")


def _wait_status(manager, job_id, states, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        job = manager.get(job_id)
        if job is not None and job.status in states:
            return job
        time.sleep(0.02)
    raise AssertionError(f"úloha {job_id} nedosáhla {states}")


def test_dva_managery_viditelnost_serializace_cancel_historie(tmp_path):
    from src import jobs, progress

    gui = _job_manager(tmp_path)
    mcp = _job_manager(tmp_path)
    release = threading.Event()
    order = []

    def slow():
        order.append("start-gui")
        release.wait(10)
        order.append("end-gui")
        print("hotovo z GUI úlohy")
        return {"vysledek": 42}

    def second():
        order.append("start-mcp")
        return ["strukturovany", "vysledek"]

    first = gui.submit("GUI úloha", slow)
    _wait_status(mcp, first.id, (jobs.RUNNING,))
    # Viditelnost napříč: MCP manager vidí GUI úlohu živě.
    assert any(item["id"] == first.id and item["status"] == jobs.RUNNING
               for item in mcp.list())
    assert len(first.id.rsplit("-", 1)[1]) == 12  # delší job_id

    queued = mcp.submit("MCP úloha", second)
    time.sleep(0.4)
    assert order == ["start-gui"]  # serializace napříč managery/procesy
    assert gui.get(queued.id).status == jobs.QUEUED

    release.set()
    done_first = _wait_status(mcp, first.id, (jobs.DONE,))
    assert done_first.result == {"vysledek": 42}  # strukturovaný JSON
    done_second = _wait_status(gui, queued.id, (jobs.DONE,))
    assert done_second.result == ["strukturovany", "vysledek"]
    assert order == ["start-gui", "end-gui", "start-mcp"]
    # Log cizí úlohy jde přečíst ze sdíleného souboru.
    log = mcp.get(first.id).to_dict(with_log=True)["log"]
    assert any("hotovo z GUI úlohy" in line for line in log)

    # Cancel běžící úlohy z druhého managera.
    started = threading.Event()

    def loop():
        started.set()
        for _ in range(1000):
            progress.check_cancel()
            time.sleep(0.01)

    running = gui.submit("běžící", loop)
    assert started.wait(10)
    assert mcp.cancel(running.id) is True
    _wait_status(gui, running.id, (jobs.CANCELLED,))

    # Historie po „restartu obou procesů“ (nové managery) je kompletní.
    gui2 = _job_manager(tmp_path)
    mcp2 = _job_manager(tmp_path)
    ids_gui = {item["id"] for item in gui2.list()}
    ids_mcp = {item["id"] for item in mcp2.list()}
    assert {first.id, queued.id, running.id} <= ids_gui
    assert ids_gui == ids_mcp
    history = json.loads((tmp_path / "history.json").read_text(encoding="utf-8"))
    assert {first.id, queued.id, running.id} <= {item["id"] for item in history}


def test_migrace_historie_z_json_bez_ztraty(tmp_path):
    from src import jobs

    legacy = [{
        "id": "legacy-1", "name": "stará úloha", "status": "done",
        "progress": 100, "message": "", "error": None, "result": "ok",
        "created": time.time() - 100, "started": time.time() - 90,
        "finished": time.time() - 80,
    }, {
        "id": "legacy-2", "name": "přerušená", "status": "running",
        "progress": 10, "message": "", "error": None, "result": None,
        "created": time.time() - 50, "started": time.time() - 40,
        "finished": None,
    }]
    (tmp_path / "history.json").write_text(
        json.dumps(legacy), encoding="utf-8")
    manager = _job_manager(tmp_path)
    items = {item["id"]: item for item in manager.list()}
    assert items["legacy-1"]["status"] == jobs.DONE
    assert items["legacy-1"]["result"] == "ok"
    assert items["legacy-2"]["status"] == jobs.FAILED
    # Druhý manager historii neztratí ani nezduplikuje.
    assert len(_job_manager(tmp_path).list()) == 2


def test_timeout_a_oznaceni_zaseknute_ulohy(tmp_path):
    from src import jobs, progress

    manager = _job_manager(tmp_path)

    def loop():
        for _ in range(1000):
            progress.check_cancel()
            time.sleep(0.01)

    job = manager.submit("timeout", loop, timeout_seconds=0.3)
    done = _wait_status(manager, job.id, (jobs.FAILED,))
    assert "časový limit" in (done.error or "")

    # Zaseknutá: running s dávným heartbeatem se označí stuck.
    stuck = jobs.Job("stuck-1", "zaseknutá", tmp_path / "logs")
    stuck.status = jobs.RUNNING
    stuck.heartbeat = time.time() - jobs.STUCK_HEARTBEAT_SECONDS - 10
    assert stuck.to_dict()["stuck"] is True


def test_retence_logu_maze_stare_ne_aktivni(tmp_path):
    import os

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    old = log_dir / "stary.log"
    old.write_text("x", encoding="utf-8")
    old_time = time.time() - 40 * 86400
    os.utime(old, (old_time, old_time))
    fresh = log_dir / "novy.log"
    fresh.write_text("x", encoding="utf-8")
    _job_manager(tmp_path)
    assert not old.exists()
    assert fresh.exists()


# ---------------------------------------------------------------------------
# Bod 100: experimenty, resources/fetch bez obálek, všechny MCP nástroje
# ---------------------------------------------------------------------------

def test_manager_list_experiments_vraci_experimenty(tmp_path, monkeypatch):
    from manager import db
    from mcp_server import service_layer

    db_path = _manager_db(tmp_path, monkeypatch)
    _product_id, listing_id, _idea = _seed_product(db_path)
    conn = db.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO experiments (listing_id, hypothesis, status) "
            "VALUES (?, 'Nový titulek zvýší CTR', 'running')", (listing_id,))
        conn.commit()
    finally:
        conn.close()
    result = service_layer.call_tool("manager_list_experiments", {})
    assert result.ok, result.error
    assert result.data["experiments"][0]["hypothesis"].startswith("Nový titulek")
    filtered = service_layer.call_tool(
        "manager_list_experiments", {"status": "closed"})
    assert filtered.ok and filtered.data["experiments"] == []


def test_fetch_resource_vraci_data_bez_vnorene_obalky(tmp_path, monkeypatch):
    from gui import products, tasks
    from mcp_server import service_layer

    _manager_db(tmp_path, monkeypatch)
    monkeypatch.setattr(products, "list_products", lambda **k: [
        {"kind": "single", "folder": "SP-1_Test", "sku": "SP-1",
         "title": "Test", "status": "draft"}])
    monkeypatch.setattr(products, "get_product", lambda kind, folder: {
        "kind": kind, "folder": folder, "sku": "SP-1", "title": "Test"})
    monkeypatch.setattr(tasks, "get_research", lambda rid: {
        "id": rid, "theme": "Botanical"})
    product = service_layer.call_tool(
        "fetch_resource",
        {"uri": "etsybrowser://product/single/SP-1_Test"})
    assert product.ok, product.error
    assert product.data["content"] == {
        "kind": "single", "folder": "SP-1_Test", "sku": "SP-1",
        "title": "Test"}
    assert "ok" not in product.data["content"]
    research = service_layer.call_tool(
        "fetch_resource", {"uri": "etsybrowser://research/r1"})
    assert research.ok, research.error
    assert research.data["content"] == {"id": "r1", "theme": "Botanical"}


def test_mcp_resources_pres_server_vrstvu_bez_obalek(tmp_path, monkeypatch):
    """Resources přes skutečnou FastMCP vrstvu vrací čistá data (bod 100)."""
    import asyncio

    pytest.importorskip("fastmcp")
    from fastmcp import Client

    from gui import products
    from mcp_server import server as server_mod
    from src import jobs

    _manager_db(tmp_path, monkeypatch)
    monkeypatch.setattr(products, "list_products", lambda **k: [
        {"kind": "single", "folder": "SP-1_Test", "sku": "SP-1",
         "title": "Test", "status": "draft"}])
    monkeypatch.setattr(products, "get_product", lambda kind, folder: {
        "kind": kind, "folder": folder, "sku": "SP-1", "title": "Test"})
    manager = _job_manager(tmp_path)
    job = manager.submit("resource úloha", lambda: {"ok": True})
    _wait_status(manager, job.id, (jobs.DONE,))
    monkeypatch.setattr(jobs, "get_manager", lambda: manager)

    async def read_all():
        mcp = server_mod.build_mcp()
        async with Client(mcp) as client:
            catalog = await client.read_resource(
                "etsybrowser://products/catalog")
            history = await client.read_resource(
                "etsybrowser://jobs/history")
            overview = await client.read_resource(
                "etsybrowser://analytics/overview")
            tools = await client.list_tools()
            fetched = await client.call_tool(
                "fetch_resource",
                {"uri": "etsybrowser://product/single/SP-1_Test"})
        return catalog, history, overview, tools, fetched

    catalog, history, overview, tools, fetched = asyncio.run(read_all())

    def payload(contents):
        first = contents[0]
        text = getattr(first, "text", None)
        return json.loads(text) if text else first

    catalog_data = payload(catalog)
    assert isinstance(catalog_data, list)
    assert catalog_data[0]["sku"] == "SP-1"
    assert "ok" not in catalog_data[0] or catalog_data[0].get("tool") is None
    history_data = payload(history)
    assert isinstance(history_data, list)
    assert any(item["id"] == job.id for item in history_data)
    overview_data = payload(overview)
    assert isinstance(overview_data, dict)
    assert "db_exists" in overview_data
    assert {tool.name for tool in tools} >= {
        "jobs_list", "jobs_get", "jobs_cancel", "jobs_log",
        "manager_list_experiments"}
    fetched_text = fetched.content[0].text
    fetched_data = json.loads(fetched_text)
    # Servisní obálka nástroje je v pořádku; uvnitř nesmí být další obálka.
    inner = fetched_data.get("data", fetched_data)
    assert inner["content"]["sku"] == "SP-1"
    assert "ok" not in inner["content"]


def test_kazdy_mcp_nastroj_se_zavola_nad_testovaci_db(tmp_path, monkeypatch):
    """Bod 100: každý nástroj v TOOLS aspoň jednou projde (offline mocky).

    Cíl je odhalit signaturní chyby typu chybějící conn; živé/externí
    nástroje běží nad mocky nebo dry-run, zápisy jen do tmp_path.
    """
    from PIL import Image

    from gui import core, diagnostics, mockups, products, tasks
    from manager import audit, db, pricing
    from mcp_server import service_layer
    from src import jobs

    db_path = _manager_db(tmp_path, monkeypatch)
    product_id, listing_id, idea_id = _seed_product(db_path, idea=True)
    _approve(db_path, "production", "product_ideas", idea_id)
    conn = db.connect(db_path)
    try:
        pricing.seed_confirmed_fee_rates_cz(conn)
        conn.execute(
            "INSERT INTO experiments (listing_id, hypothesis, status) "
            "VALUES (?, 'Hypotéza', 'running')", (listing_id,))
        niche_id = conn.execute(
            "INSERT INTO niches (name) VALUES ('Botanical')").lastrowid
        conn.execute(
            "INSERT INTO keywords (niche_id, term) VALUES (?, 'wall art')",
            (niche_id,))
        conn.commit()
        proposal = pricing.propose_price(
            conn, listing_id=listing_id, new_price=6.90, country="CZ",
            fx_rates={"USD": 0.9})
        price_approval_id = proposal["approval_id"]
        audit.decide_approval(conn, price_approval_id, decision="approved",
                              authority=audit.owner_authority())
    finally:
        conn.close()

    # Sklad produktu v tmp (GUI KINDS + core vazby bez reálných cest).
    warehouse = tmp_path / "warehouse"
    folder_name = "SP-261222-01-S_Test"
    meta_dir = warehouse / "Singles" / folder_name / "03_Metadata"
    meta_dir.mkdir(parents=True)
    (warehouse / "Bundles").mkdir(parents=True)
    (meta_dir / "listing_data.json").write_text(json.dumps({
        "sku": "SP-261222-01-S", "title": "Test Wall Art",
        "description_generated": "Popis", "seo_tags": ["wall art"],
        "pricing": {"amount": 5.90, "currency": "EUR"},
    }), encoding="utf-8")
    monkeypatch.setattr(products, "KINDS", {
        "single": ("Single", warehouse / "Singles"),
        "bundle": ("Bundle", warehouse / "Bundles")})
    monkeypatch.setattr(core, "db_links", lambda: {})
    monkeypatch.setattr(core, "registry_listing_id", lambda sku: None)
    monkeypatch.setattr(core, "token_status", lambda: {"present": False})

    # GUI vrstva bez sítě/reálných cest.
    monkeypatch.setattr(diagnostics, "run_checks",
                        lambda network=False: [{"name": "test", "ok": True}])
    monkeypatch.setattr(mockups, "list_templates",
                        lambda: [{"name": "t1.png"}])
    monkeypatch.setattr(mockups, "render",
                        lambda name, full=False: b"\xff\xd8fakejpeg")
    monkeypatch.setattr(mockups, "save_to_product",
                        lambda kind, folder, template: "01_Mockup_t1.jpg")
    monkeypatch.setattr(tasks, "etsy_data_available", lambda: False)
    monkeypatch.setattr(tasks, "list_researches", lambda limit=8: [
        {"id": "r1", "theme": "Botanical", "title": "Botanical"}])
    monkeypatch.setattr(tasks, "get_research",
                        lambda rid: {"id": rid, "theme": "Botanical"})
    monkeypatch.setattr(tasks, "research_settings", lambda: {"price": 5.90})
    monkeypatch.setattr(tasks, "generation_estimate",
                        lambda **k: {"images": k.get("image_count", 5)})
    monkeypatch.setattr(tasks, "sync_listings", lambda: "sync ok")

    # Sdílená fronta úloh v tmp + předem hotová úloha pro job nástroje.
    manager = _job_manager(tmp_path)
    seed_job = manager.submit("seed úloha", lambda: {"seed": True})
    _wait_status(manager, seed_job.id, (jobs.DONE,))
    monkeypatch.setattr(jobs, "get_manager", lambda: manager)

    # AI generování mocknuté.
    monkeypatch.setattr("automation.super_robot.make_groq_client",
                        lambda: object())
    monkeypatch.setattr(
        "automation.super_robot.groq_complete",
        lambda client, prompt: (
            "TITLE: Botanical\nDESCRIPTION: Popis.\n"
            "TAGS: a, b, c, d, e, f, g, h, i, j, k, l, m"))
    monkeypatch.setattr(
        "automation.super_robot.generate_image",
        lambda prompt, w, h, model=None, seed=None, return_metadata=False: (
            Image.new("RGB", (8, 8), "red"),
            {"seed": seed or 7, "model": model or "flux-schnell",
             "prompt": prompt}))
    monkeypatch.setattr("automation.super_robot.TO_EDIT_DIR", str(tmp_path))

    # Živý Etsy jen mock.
    class FakeEtsyClient:
        @classmethod
        def from_env(cls):
            return cls()

        def get_shop_info(self):
            return {"shop_id": 123, "shop_name": "TestShop"}

        def get_listing(self, listing_id):
            return {"listing_id": int(listing_id), "state": "draft"}

        def get_shop_listings(self, state="active", limit=50, offset=0):
            return [{"listing_id": 555000111, "state": state}]

    monkeypatch.setattr("automation.etsy_api.EtsyClient", FakeEtsyClient)

    research_dir = tmp_path / "research"
    research_dir.mkdir()
    (research_dir / "r1.json").write_text(json.dumps({
        "bundle_theme": "Botanical", "data_source": "test",
        "run_at": "2026-12-22T00:00:00"}), encoding="utf-8")

    calls = {
        "etsybrowser_health": {},
        "etsybrowser_audit_list": {},
        "manager_overview": {},
        "manager_opportunity_queue": {},
        "manager_pending_approvals": {},
        "manager_analytics_dashboard": {},
        "manager_weekly_report": {"period_start": "2026-12-15",
                                  "period_end": "2026-12-22"},
        "manager_monitoring": {},
        "manager_backup_database": {},
        "manager_seasonal_calendar": {"country": "CZ", "year": 2026},
        "manager_publication_blockers": {"listing_id": listing_id},
        "manager_list_experiments": {},
        "manager_price_recommendation": {"country": "CZ",
                                         "fx_rates": {"USD": 0.9}},
        "manager_costs": {"product_id": product_id},
        "manager_keywords": {"niche_id": niche_id},
        "manager_license_status": {"product_id": product_id},
        "mockup_templates": {},
        "products_list": {},
        "product_detail": {"kind": "single", "folder": folder_name},
        "gui_diagnostics": {},
        "etsy_status": {},
        "research_list": {},
        "research_detail": {"research_id": "r1"},
        "research_settings": {},
        "generation_estimate": {},
        "jobs_status": {},
        "etsy_shop_info": {},
        "etsy_listing": {"listing_id": 555000111},
        "etsy_shop_listings": {},
        "search": {"query": "Test"},
        "fetch_resource": {
            "uri": f"etsybrowser://product/single/{folder_name}"},
        "manager_import_products": {"warehouse_root": str(warehouse)},
        "manager_import_product_files": {"warehouse_root": str(warehouse)},
        "manager_import_research_runs": {"directory": str(research_dir)},
        "manager_price_calculate": {"price": 10.0, "country": "CZ",
                                    "fx_rates": {"USD": 0.9}},
        "manager_cloud_backup": {"export_dir": str(tmp_path / "export")},
        "mockup_render_preview": {"template": "t1.png"},
        "mockup_save_to_product": {"kind": "single", "folder": folder_name,
                                   "template": "t1.png"},
        "start_seo_generation": {"theme": "Botanical"},
        "start_image_generation": {"prompt": "botanical", "width": 64,
                                   "height": 64},
        "job_result": {"job_id": seed_job.id},
        "jobs_list": {},
        "jobs_get": {"job_id": seed_job.id},
        "jobs_cancel": {"job_id": seed_job.id},
        "jobs_log": {"job_id": seed_job.id},
        "manager_request_approval": {
            "approval_type": "publication", "entity_type": "listings",
            "entity_id": listing_id, "note": "all-tools test"},
        "manager_transition_idea_to_production": {"idea_id": idea_id},
        "manager_apply_price_change": {"listing_id": listing_id,
                                       "approval_id": price_approval_id},
        "start_etsy_draft": {"kind": "single", "folder": folder_name,
                             "dry_run": True},
        "start_etsy_sync": {},
        "etsy_activate_listing": {"etsy_listing_id": 555000111,
                                  "dry_run": True},
        "etsy_delete_draft": {"etsy_listing_id": 555000111, "dry_run": True},
    }
    # Původních 52 nástrojů; nové nástroje bodů 113-116 volá
    # tests/test_audit_batch_113_116.py (spolu pokrytí všech nástrojů).
    assert set(calls) <= set(service_layer.TOOLS)
    assert len(calls) == 52
    failures = {}
    for name, arguments in calls.items():
        result = service_layer.call_tool(name, arguments)
        if not result.ok:
            failures[name] = result.error
        else:
            json.dumps(result.data, ensure_ascii=False, default=str)
    assert failures == {}
    # Úlohy z generování/syncu doběhnou nad mocky.
    deadline = time.time() + 15
    while time.time() < deadline and manager.active_count():
        time.sleep(0.05)
    assert manager.active_count() == 0
