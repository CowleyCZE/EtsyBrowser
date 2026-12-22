"""Offline testy dávky bodů 96–99 a 102–103 (audit 22. 12. 2026).

Licenční brána ověřuje obsah, retry nevytváří duplicitní drafty,
tokeny se obnovují pod zámkem, cesty/heslo jsou ošetřené, GUI a MCP
sdílejí cesty skladu a MCP aktivace/dry-run jdou stejnou cestou jako
GUI. Žádná síť (conftest ji blokuje), žádné živé Etsy.
"""

import json
import os
import stat
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from manager import audit, db, publication


# --- pomocné ---

def _evidenced(tmp_path, *, proof_exists=True, allowed_use="prodej na Etsy",
               covered='["final.jpg"]', files_uploaded=1, price=9.9,
               final_files=(), checklist=False):
    """Produkt+listing+licence v DB; vrací (conn, product_id, listing_id)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    proof = tmp_path / "doklad.pdf"
    if proof_exists:
        proof.write_bytes(b"doklad")
    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    product_id = conn.execute(
        "INSERT INTO products (sku, product_folder_path) VALUES ('SP-1', ?)",
        (str(tmp_path),)).lastrowid
    listing_id = conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, price, currency, "
        "files_uploaded, link_verified_at) VALUES (?, 999, ?, 'EUR', ?, "
        "datetime('now'))", (product_id, price, files_uploaded)).lastrowid
    conn.execute(
        "INSERT INTO licenses_assets (product_id, source, license, "
        "proof_path, allowed_use, covered_assets) VALUES (?, 'vlastní', "
        "'vlastní', ?, ?, ?)",
        (product_id, str(proof), allowed_use, covered))
    for name in final_files:
        conn.execute(
            "INSERT INTO product_files (product_id, file_name, path, "
            "is_final) VALUES (?, ?, ?, 1)", (product_id, name, name))
    if checklist:
        from manager import product_types
        product_types.create_checklist(conn, product_id, "pdf_planner")
    approval_id = audit.request_approval(
        conn, approval_type="publication", entity_type="listings",
        entity_id=listing_id)
    audit.decide_approval(conn, approval_id, decision="approved",
                          authority=audit.owner_authority())
    conn.commit()
    return conn, product_id, listing_id


# --- bod 96: licenční brána ověřuje obsah ---

def test_96_neexistujici_proof_blokuje(tmp_path):
    conn, _pid, listing_id = _evidenced(tmp_path, proof_exists=False)
    try:
        blockers = publication.publication_blockers(conn, listing_id)
        assert any("proof" in b or "doklad" in b for b in blockers)
        with pytest.raises(PermissionError):
            publication.assert_can_publish(conn, listing_id)
    finally:
        conn.close()


@pytest.mark.parametrize("allowed_use", [
    "nekomerční použití", "osobní použití", "prodej", "x", ""])
def test_96_nepovolene_allowed_use_blokuje(tmp_path, allowed_use):
    conn, _pid, listing_id = _evidenced(tmp_path, allowed_use=allowed_use)
    try:
        assert publication.publication_blockers(conn, listing_id)
    finally:
        conn.close()


def test_96_doklad_bez_vazby_a_nekryty_soubor_blokuji(tmp_path):
    conn, _pid, listing_id = _evidenced(tmp_path, covered=None)
    try:
        blockers = publication.publication_blockers(conn, listing_id)
        assert any("covered_assets" in b or "vázaný" in b for b in blockers)
    finally:
        conn.close()
    conn, _pid, listing_id = _evidenced(
        tmp_path / "b", final_files=("final.jpg", "druhy.jpg"))
    try:
        blockers = publication.publication_blockers(conn, listing_id)
        assert any("druhy.jpg" in b for b in blockers)
    finally:
        conn.close()


@pytest.mark.parametrize("kwargs,needle", [
    ({"files_uploaded": 0}, "digitální soubory"),
    ({"files_uploaded": None}, "digitální soubory"),
    ({"price": None}, "cena"),
    ({"price": 0.1}, "cena"),
    ({"checklist": True}, "readiness"),
])
def test_96_soubory_cena_readiness_blokuji(tmp_path, kwargs, needle):
    conn, _pid, listing_id = _evidenced(tmp_path, **kwargs)
    try:
        blockers = publication.publication_blockers(conn, listing_id)
        assert any(needle in b for b in blockers), blockers
    finally:
        conn.close()


def test_96_uplna_evidence_projde(tmp_path):
    conn, _pid, listing_id = _evidenced(
        tmp_path, final_files=("final.jpg",))
    try:
        assert publication.publication_blockers(conn, listing_id) == []
    finally:
        conn.close()


# --- bod 97: retry a duplicitní drafty ---

def _client(tmp_path):
    from automation.etsy_api import EtsyClient
    token_file = tmp_path / "tokens.json"
    token_file.write_text(json.dumps({
        "access_token": "stary", "refresh_token": "refresh",
        "expires_at_unix": time.time() + 3600}), encoding="utf-8")
    return EtsyClient("klic", "123", token_file=token_file)


def _response(status, payload=None):
    return SimpleNamespace(status_code=status, text="{}",
                           headers={}, ok=status < 400,
                           json=lambda: payload or {})


def test_97_post_5xx_se_neopakuje_get_a_429_ano(tmp_path, monkeypatch):
    from automation import etsy_api
    client = _client(tmp_path)
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append(method)
        if len(calls) == 1:
            return _response(500)
        return _response(200)

    monkeypatch.setattr(etsy_api.requests, "request", fake_request)
    monkeypatch.setattr(etsy_api.time, "sleep", lambda _s: None)
    assert client._request("POST", "https://x").status_code == 500
    assert calls == ["POST"]  # ne-idempotentní POST se neopakuje
    calls.clear()
    assert client._request("GET", "https://x").status_code == 200
    assert calls == ["GET", "GET"]  # bezpečná metoda se opakuje
    calls.clear()
    statuses = iter([429, 201])
    monkeypatch.setattr(
        etsy_api.requests, "request",
        lambda method, url, **kw: (calls.append(method),
                                   _response(next(statuses)))[1])
    assert client._request("POST", "https://x").status_code == 201
    assert calls == ["POST", "POST"]  # 429 = odmítnuto před zpracováním


def test_97_create_500_po_vytvoreni_dohleda_jeden_draft(
        tmp_path, monkeypatch):
    client = _client(tmp_path)
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    posts = []
    monkeypatch.setattr(
        client, "_request",
        lambda method, url, **kw: (posts.append(method),
                                   _response(500))[1])
    monkeypatch.setattr(
        client, "get_shop_listings",
        lambda state="draft", **kw: [{"listing_id": 777,
                                "sku": ["SP-261212-01-S"],
                                "title": "Obraz"}])
    result = client.create_listing(
        {"title": "Obraz", "price": 9.9}, sku="SP-261212-01-S")
    assert result == 777
    assert posts == ["POST"]  # právě jeden pokus o vytvoření


def test_97_create_500_bez_dohledani_hlasi_nejistotu(
        tmp_path, monkeypatch):
    client = _client(tmp_path)
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    monkeypatch.setattr(client, "_request",
                        lambda method, url, **kw: _response(500))
    monkeypatch.setattr(client, "get_shop_listings",
                        lambda state="draft", **kw: [])
    assert client.create_listing(
        {"title": "Obraz", "price": 9.9}, sku="SP-261212-01-S") is None


def test_97_nevalidni_payload_bez_http(tmp_path, monkeypatch):
    client = _client(tmp_path)
    monkeypatch.setattr(
        client, "_request",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("nevalidní data nesmí volat HTTP")))
    assert client.create_listing({"title": "x", "price": 0.1}) is None
    assert client.create_listing({"title": "", "price": 9.9}) is None
    assert client.create_listing(
        {"title": "x", "price": 9.9, "tags": ["a"] * 14}) is None


def _product_dir(tmp_path, meta_extra=None):
    folder = tmp_path / "SP-261212-01-S_Obraz"
    (folder / "01_Delivery_Files").mkdir(parents=True)
    (folder / "02_Marketing_Assets").mkdir()
    (folder / "03_Metadata").mkdir()
    (folder / "01_Delivery_Files" / "obraz.zip").write_bytes(b"zip")
    (folder / "04_Delivery").mkdir()
    (folder / "04_Delivery" / "obraz.zip").write_bytes(b"zip")
    (folder / "02_Marketing_Assets" / "mockup.jpg").write_bytes(b"img")
    meta = {"sku": "SP-261212-01-S", "title": "Obraz",
            "description": "Popis", "seo_tags": ["wall art"],
            "pricing": {"base_price": 9.9, "amount": 9.9}}
    meta.update(meta_extra or {})
    (folder / "03_Metadata" / "listing_data.json").write_text(
        json.dumps(meta), encoding="utf-8")
    return folder


def test_97_selhaný_obrazek_false_a_needs_completion(
        tmp_path, monkeypatch):
    from automation import super_robot as sr
    folder = _product_dir(tmp_path)
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    monkeypatch.setattr(sr, "DATA_DIR", str(tmp_path / "data"))
    fake = SimpleNamespace(
        create_listing=lambda payload, sku=None: 555,
        upload_listing_file=lambda *a, **kw: True,
        upload_listing_image=lambda *a, **kw: False)
    monkeypatch.setattr(sr.EtsyClient, "from_env",
                        classmethod(lambda cls: fake))
    monkeypatch.setattr(sr, "ETSY_SHOP_ID", "123")
    monkeypatch.setattr(sr, "resolve_taxonomy_id", lambda client: 1)
    monkeypatch.setattr(sr, "build_delivery_zips",
                        lambda product_dir, sku: ["obraz.zip"])
    monkeypatch.setattr(sr, "build_listing_payload",
                        lambda data, taxonomy_id: {"title": "Obraz"})
    assert sr.publish_to_etsy(str(folder)) is False
    meta = json.loads((folder / "03_Metadata" / "listing_data.json")
                      .read_text(encoding="utf-8"))
    assert meta["etsy"]["listing_id"] == 555
    assert meta["etsy"]["needs_completion"] is True
    assert meta["etsy"]["files_uploaded"] is True


def test_97_incomplete_bundle_stop_bez_klienta(tmp_path, monkeypatch):
    from automation import super_robot as sr
    folder = _product_dir(tmp_path, {"incomplete": True})
    monkeypatch.setattr(
        sr.EtsyClient, "from_env",
        classmethod(lambda cls: (_ for _ in ()).throw(
            AssertionError("incomplete bundle nesmí volat Etsy"))))
    assert sr.publish_to_etsy(str(folder)) is False
    assert sr.validate_draft_metadata(
        {"sku": "SP-1", "title": "x", "seo_tags": ["a"],
         "pricing": {"base_price": 0.1}}, folder)


# --- bod 98: tokeny pod zámkem ---

def test_98_dva_soubezne_refreshe_jedno_volani(tmp_path, monkeypatch):
    from automation import etsy_api
    token_file = tmp_path / "tokens.json"
    token_file.write_text(json.dumps({
        "access_token": "stary", "refresh_token": "refresh",
        "expires_at_unix": time.time() - 60}), encoding="utf-8")
    calls = []

    def fake_post(url, **kwargs):
        calls.append(url)
        time.sleep(0.2)
        return SimpleNamespace(
            ok=True, status_code=200, text="{}",
            json=lambda: {"access_token": "novy",
                          "refresh_token": "novy-refresh",
                          "expires_in": 3600})

    monkeypatch.setattr(etsy_api.requests, "post", fake_post)
    clients = [etsy_api.EtsyClient("klic", "123", token_file=token_file)
               for _ in range(2)]
    threads = [threading.Thread(target=c.refresh_access_token)
               for c in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(calls) == 1
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert not list(tmp_path.glob("*.tmp-*"))


def test_98_force_obnovi_cerstvy_token_a_prava_tmp(tmp_path, monkeypatch):
    from automation import etsy_api
    client = _client(tmp_path)
    calls = []
    monkeypatch.setattr(
        etsy_api.requests, "post",
        lambda url, **kw: (calls.append(url), SimpleNamespace(
            ok=True, status_code=200, text="{}",
            json=lambda: {"access_token": "novy",
                          "refresh_token": "r2", "expires_in": 3600}))[1])
    client.refresh_access_token()  # čerstvý token: bez volání
    assert calls == []
    client.refresh_access_token(force=True)
    assert len(calls) == 1
    # tmp soubor vzniká rovnou s právy 0600 (kontrola helperu).
    target = tmp_path / "tajne.json"
    etsy_api._atomic_write_private(target, "{}")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_98_oauth_save_tokens_prava(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "get_etsy_token",
        Path(__file__).resolve().parents[1] / "oauth" / "get_etsy_token.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    target = tmp_path / "etsy_tokens.json"
    monkeypatch.setattr(module, "TOKEN_FILE", target)
    module.save_tokens({"access_token": "x", "refresh_token": "y",
                        "expires_in": 3600}, "123", "listings_r")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert json.loads(target.read_text(encoding="utf-8"))["access_token"] == "x"


# --- bod 99: path traversal a heslo ---

def test_99_archive_traversal_odmitnuto(tmp_path, monkeypatch):
    from automation import super_robot as sr
    queue = tmp_path / "queue"
    queue.mkdir()
    outside = tmp_path / "venku.txt"
    outside.write_text("tajne", encoding="utf-8")
    monkeypatch.setattr(sr, "SOLO_INPUT_DIR", str(queue))
    monkeypatch.setattr(sr, "ARCHIVE_ROOT_DIR", str(tmp_path / "archive"))
    with pytest.raises(ValueError):
        sr.archive_queue_file("../venku.txt")
    assert outside.read_text(encoding="utf-8") == "tajne"
    (queue / "obraz.png").write_bytes(b"img")
    archived = sr.archive_queue_file("obraz.png")
    assert Path(archived).is_file()
    assert not (queue / "obraz.png").exists()


def test_99_purpose_a_screenshot_sanitizovany(tmp_path, monkeypatch):
    from PIL import Image

    from automation import super_robot as sr
    from src import logger as src_logger
    monkeypatch.setattr(
        sr, "generate_image",
        lambda *a, **kw: (Image.new("RGB", (10, 10)),
                          {"seed": kw.get("seed", 1), "model": "test"}))
    variants = sr.generate_image_variants(
        "hrad", n=2, output_dir=str(tmp_path / "out"),
        purpose="../../zlo")
    assert variants
    for variant in variants:
        assert Path(variant["path"]).parent == tmp_path / "out"
        assert ".." not in Path(variant["path"]).name
    shot = src_logger.log_error_screenshot(
        SimpleNamespace(save_screenshot=lambda p: Path(p).write_bytes(b"x")),
        "../../zlo", log_dir=str(tmp_path / "logs"))
    assert Path(shot).parent == tmp_path / "logs"


def test_99_screenshot_retence_a_mimo_cloud(tmp_path, monkeypatch):
    from manager import cloud_backup
    from src import logger as src_logger
    shots = tmp_path / "logs"
    shots.mkdir(parents=True)
    old = shots / "error_stary_20200101_000000.png"
    old.write_bytes(b"x")
    os.utime(old, (time.time() - 30 * 86400,) * 2)
    src_logger.log_error_screenshot(
        SimpleNamespace(save_screenshot=lambda p: Path(p).write_bytes(b"x")),
        "chyba", log_dir=str(tmp_path / "logs"))
    assert not old.exists()
    assert cloud_backup._is_forbidden(
        Path("logs/screenshots/error_chyba.png"))
    assert cloud_backup._is_forbidden(Path("error_chyba.png"))


def test_99_cizi_login_url_odmitnuta_pred_heslem(monkeypatch):
    from src import uploader
    assert uploader.validate_etsy_url(
        "https://www.etsy.com/signin", "login_url")
    for bad in ("https://zlo.example/signin", "http://www.etsy.com/signin",
                "https://www.etsy.com.zlo.example/signin",
                "https://user:heslo@www.etsy.com/signin"):
        with pytest.raises(ValueError):
            uploader.validate_etsy_url(bad, "login_url")
    typed = []
    instance = uploader.EtsyUploader.__new__(uploader.EtsyUploader)
    instance.config = {"login_url": "https://zlo.example/signin",
                       "email": "a@b.cz", "password": "tajne"}
    instance.driver = SimpleNamespace(
        get=lambda url: typed.append(("get", url)),
        find_elements=lambda *a, **kw: [])
    assert instance.login() is False
    assert typed == []  # cizí stránka se ani neotevřela, heslo se nepsalo


# --- bod 102: jednotné cesty GUI/MCP ---

def _custom_paths(tmp_path, monkeypatch):
    """Config s vlastními cestami; GUI i MCP je vidí bez restartu."""
    from gui import core, products as gui_products
    warehouse = tmp_path / "muj-sklad"
    folder = warehouse / "Singles" / "SP-261212-01-S_Obraz"
    (folder / "03_Metadata").mkdir(parents=True)
    (folder / "03_Metadata" / "listing_data.json").write_text(
        json.dumps({"sku": "SP-261212-01-S", "title": "Obraz"}),
        encoding="utf-8")
    (warehouse / "Bundles").mkdir(parents=True)
    queue = tmp_path / "fronta" / "_To_Edit"
    queue.mkdir(parents=True)
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"paths": {
        "warehouse": str(warehouse),
        "input_queue": str(tmp_path / "fronta")}}),
        encoding="utf-8")
    # Výchozí stav jako po startu procesu.
    monkeypatch.setattr(core, "CONFIG_PATH", config)
    monkeypatch.setattr(core, "_applied_paths", None)
    monkeypatch.setattr(core, "WAREHOUSE_DIR",
                        core.PROJECT_ROOT / "automation" / "02_Warehouse")
    monkeypatch.setattr(core, "SINGLES_DIR",
                        core.WAREHOUSE_DIR / "Singles")
    monkeypatch.setattr(core, "BUNDLES_DIR",
                        core.WAREHOUSE_DIR / "Bundles")
    monkeypatch.setattr(
        core, "TO_EDIT_DIR",
        core.PROJECT_ROOT / "automation" / "00_Input_Queue" / "_To_Edit")
    monkeypatch.setattr(core, "ARCHIVE_DIR",
                        core.PROJECT_ROOT / "automation" / "03_Archive")
    monkeypatch.setattr(gui_products, "_KINDS_SYNCED", None)
    return warehouse, queue


def test_102_vlastni_cesty_bez_restartu_gui_dashboard_mcp(
        tmp_path, monkeypatch):
    from gui import core, products as gui_products
    from mcp_server import service_layer
    warehouse, queue = _custom_paths(tmp_path, monkeypatch)
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    core.refresh_paths()
    assert core.WAREHOUSE_DIR == warehouse
    assert core.TO_EDIT_DIR == queue
    assert [p["sku"] for p in gui_products.list_products()] == [
        "SP-261212-01-S"]
    assert core.dashboard_data()["singles"] == 1
    result = service_layer.call_tool("products_list", {})
    assert result.ok, result.error
    assert [p["sku"] for p in result.data] == ["SP-261212-01-S"]


def test_102_mcp_import_na_prazdnem_prostredi_zalozi_db(
        tmp_path, monkeypatch):
    from mcp_server import service_layer
    _custom_paths(tmp_path, monkeypatch)
    db_path = tmp_path / "manager.db"
    monkeypatch.setenv("MANAGER_DB_PATH", str(db_path))
    assert not db_path.exists()
    result = service_layer.call_tool("manager_import_products", {})
    assert result.ok, result.error
    assert db_path.is_file()
    assert result.data["created"] == 1


def test_102_cteci_nastroj_bez_db_nic_nezaklada(tmp_path, monkeypatch):
    from mcp_server import service_layer
    db_path = tmp_path / "manager.db"
    monkeypatch.setenv("MANAGER_DB_PATH", str(db_path))
    result = service_layer.call_tool(
        "manager_weekly_report",
        {"period_start": "2026-12-14", "period_end": "2026-12-20"})
    assert result.ok is False
    assert "import" in result.error.lower()
    assert not db_path.exists()


def test_102_cesta_mimo_povolene_koreny_odmitnuta(tmp_path, monkeypatch):
    from mcp_server import service_layer
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    result = service_layer.call_tool(
        "manager_import_products", {"warehouse_root": "/etc"})
    assert result.ok is False
    assert "povolené kořeny" in result.error


# --- bod 103: MCP aktivace a dry-run jako GUI ---

def _activation_setup(tmp_path, monkeypatch, *, files_uploaded=True):
    from gui import products as gui_products
    conn, _pid, _lid = _evidenced(
        tmp_path, files_uploaded=1 if files_uploaded else 0)
    conn.close()
    folder = _product_dir(tmp_path / "sklad", {"etsy": {
        "listing_id": 999, "files_uploaded": files_uploaded,
        "state": "draft"}})
    conn = db.connect(tmp_path / "manager.db")
    conn.execute(
        "UPDATE products SET sku = 'SP-261212-01-S', "
        "product_folder_path = ?", (str(folder),))
    conn.commit()
    conn.close()
    monkeypatch.setitem(gui_products.KINDS, "single",
                        ("Single", tmp_path / "sklad"))
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    return folder


def test_103_files_uploaded_false_aktivaci_odmitne(tmp_path, monkeypatch):
    from automation import super_robot as sr
    from mcp_server import service_layer
    _activation_setup(tmp_path, monkeypatch, files_uploaded=False)
    monkeypatch.setattr(
        sr.EtsyClient, "from_env",
        classmethod(lambda cls: (_ for _ in ()).throw(
            AssertionError("aktivace bez souborů nesmí volat Etsy"))))
    dry = service_layer.call_tool(
        "etsy_activate_listing", {"etsy_listing_id": 999, "dry_run": True})
    assert dry.ok and dry.data["ready"] is False
    assert any("digitální soubory" in b for b in dry.data["blockers"])
    live = service_layer.call_tool(
        "etsy_activate_listing", {"etsy_listing_id": 999, "dry_run": False})
    assert live.ok is False


def test_103_po_aktivaci_metadata_i_db_active(tmp_path, monkeypatch):
    from automation import super_robot as sr
    from mcp_server import service_layer
    folder = _activation_setup(tmp_path, monkeypatch, files_uploaded=True)
    monkeypatch.setattr(sr, "DATA_DIR", str(tmp_path / "data"))
    fake = SimpleNamespace(
        update_listing_state=lambda listing_id, state: True)
    monkeypatch.setattr(sr.EtsyClient, "from_env",
                        classmethod(lambda cls: fake))
    preview = service_layer.call_tool(
        "etsy_activate_listing", {"etsy_listing_id": 999, "dry_run": True})
    assert preview.ok, preview.error
    result = service_layer.call_tool(
        "etsy_activate_listing",
        {"etsy_listing_id": 999, "dry_run": False,
         "confirm_token": preview.data["confirm_token"]})
    assert result.ok, result.error
    assert result.data["state"] == "active"
    assert result.data["metadata_state"] == "active"
    meta = json.loads((folder / "03_Metadata" / "listing_data.json")
                      .read_text(encoding="utf-8"))
    assert meta["etsy"]["state"] == "active"
    conn = db.connect(tmp_path / "manager.db")
    try:
        assert conn.execute(
            "SELECT state FROM listings WHERE etsy_listing_id = 999"
        ).fetchone()[0] == "active"
    finally:
        conn.close()


def test_103_dry_run_draftu_vraci_blokery_bez_ulohy(tmp_path, monkeypatch):
    from gui import products as gui_products
    from mcp_server import service_layer
    from src import jobs
    folder = _product_dir(tmp_path / "sklad", {"incomplete": True})
    monkeypatch.setitem(gui_products.KINDS, "single",
                        ("Single", tmp_path / "sklad"))
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    before = {job["id"] for job in jobs.get_manager().list(50)}
    result = service_layer.call_tool(
        "start_etsy_draft",
        {"kind": "single", "folder": folder.name, "dry_run": True})
    assert result.ok, result.error
    assert result.data["ready"] is False
    assert result.data["job"] is None
    assert any("neúplný" in b for b in result.data["blockers"])
    assert {job["id"] for job in jobs.get_manager().list(50)} == before
