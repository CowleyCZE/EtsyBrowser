"""Neověřené vazby na Etsy a sjednocení stavů sklad/import/sync.

Regrese z importu majitele 14. 12. 2026: pět produktů mělo v
listing_data.json sekvenční etsy.listing_id, import je prezentoval
jako skutečné vazby včetně URL a sklad u produktu bez ID v
metadatech nabízel nahrání draftu, ačkoli vazbu znala databáze.
"""

import json

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from gui import app as gui_app, core, products, sync  # noqa: E402
from manager import db, importer, listing_links, queries  # noqa: E402
from src import jobs  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    manager = jobs.JobManager(history_path=tmp_path / "history.json",
                              log_dir=tmp_path / "logs")
    monkeypatch.setattr(jobs, "_manager", manager)
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    return TestClient(gui_app.app, base_url="http://127.0.0.1:8080")


def _product(root, kind, folder, data):
    path = root / kind / folder
    (path / "03_Metadata").mkdir(parents=True)
    (path / "03_Metadata" / "listing_data.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    return db.connect(path)


def test_migrace_v8_oznaci_existujici_vazby_jako_neoverene(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path, migrations=db.MIGRATIONS[:7])
    conn = db.connect(path)
    product_id = conn.execute(
        "INSERT INTO products (sku) VALUES ('SP-1')").lastrowid
    conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, url, state) "
        "VALUES (?, 123, 'https://www.etsy.com/listing/123', 'draft')",
        (product_id,))
    conn.commit()
    conn.close()

    result = db.migrate(path)
    assert result["applied"] == [8, 9, 10, 11, 12, 13, 14, 15]
    conn = db.connect(path)
    try:
        row = conn.execute(
            "SELECT url, link_verified_at, link_source FROM listings"
        ).fetchone()
        assert tuple(row) == (None, None, "metadata_import")
    finally:
        conn.close()


def test_import_sekvencnich_id_hlasi_neoverene_vazby(tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    (warehouse / "Bundles").mkdir(parents=True)
    for index in range(5):
        sku = f"SP-261123-0{index + 1}-S"
        _product(warehouse, "Singles", f"{sku}_Produkt{index}", {
            "sku": sku, "title": f"Produkt {index}",
            "pricing": {"currency": "EUR", "amount": 5.9},
            "etsy": {"listing_id": 700001 + index, "state": "draft"},
        })
    conn = _conn(tmp_path)
    try:
        report = importer.import_products(conn, warehouse)
        kinds = [issue["kind"] for issue in report["issues"]]
        assert kinds.count("unverified_etsy_link") == 5
        assert kinds.count("suspicious_sequential_listing_ids") == 1
        rows = conn.execute(
            "SELECT url, link_verified_at, link_source FROM listings"
        ).fetchall()
        assert len(rows) == 5
        assert all(tuple(row) == (None, None, "metadata_import")
                   for row in rows)
    finally:
        conn.close()


def test_import_ponechava_overenou_vazbu_a_zmena_id_ji_rusi(tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    (warehouse / "Bundles").mkdir(parents=True)
    folder = _product(warehouse, "Singles", "SP-261212-01-S_X", {
        "sku": "SP-261212-01-S", "title": "X",
        "etsy": {"listing_id": 4242, "state": "draft"}})
    conn = _conn(tmp_path)
    try:
        importer.import_products(conn, warehouse)
        assert listing_links.mark_link_verified(conn, 4242, "etsy_sync")
        conn.commit()
        report = importer.import_products(conn, warehouse)
        assert not [i for i in report["issues"]
                    if i["kind"] == "unverified_etsy_link"]
        row = conn.execute(
            "SELECT url, link_verified_at, link_source FROM listings"
        ).fetchone()
        assert row[0] == "https://www.etsy.com/listing/4242"
        assert row[1] and row[2] == "etsy_sync"

        data = {"sku": "SP-261212-01-S", "title": "X",
                "etsy": {"listing_id": 5555, "state": "draft"}}
        (folder / "03_Metadata" / "listing_data.json").write_text(
            json.dumps(data), encoding="utf-8")
        report = importer.import_products(conn, warehouse)
        assert [i["kind"] for i in report["issues"]] == [
            "unverified_etsy_link"]
        row = conn.execute(
            "SELECT etsy_listing_id, url, link_verified_at, link_source "
            "FROM listings").fetchone()
        assert tuple(row) == (5555, None, None, "metadata_import")
    finally:
        conn.close()


def test_sequential_runs():
    assert listing_links.sequential_runs([3, 1, 2, 9, 10]) == [[1, 2, 3]]
    assert listing_links.sequential_runs([1, 2, 4, 5]) == []
    assert listing_links.sequential_runs([5, 5, 6, 7, 8]) == [[5, 6, 7, 8]]


def test_manager_prehled_zobrazi_neoverenou_vazbu_bez_url(tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    (warehouse / "Bundles").mkdir(parents=True)
    _product(warehouse, "Singles", "SP-261212-01-S_X", {
        "sku": "SP-261212-01-S", "title": "X",
        "etsy": {"listing_id": 4242, "state": "draft"}})
    conn = _conn(tmp_path)
    importer.import_products(conn, warehouse)
    conn.close()

    data = queries.overview(db_path=tmp_path / "manager.db")
    product = data["products"][0]
    assert product["link_warning"] == listing_links.UNVERIFIED_WARNING
    assert product["url"] is None
    assert data["counts"]["unverified_links"] == 1


def _db_only_product(tmp_path, monkeypatch):
    """Produkt bez ID v metadatech, vazba jen v databázi (Melník)."""
    singles = tmp_path / "Singles"
    folder = _product(tmp_path, "Singles", "SP-261123-02-S_Melnik", {
        "sku": "SP-261123-02-S", "title": "Melnik Castle",
        "pricing": {"currency": "EUR", "amount": 5.9}})
    (folder / "02_Marketing_Assets").mkdir()
    (folder / "02_Marketing_Assets" / "a.jpg").write_bytes(b"x")
    monkeypatch.setattr(products, "KINDS", {
        "single": ("Single", singles), "bundle": ("Bundle", tmp_path / "nic")})
    monkeypatch.setattr(core, "PROJECT_ROOT", tmp_path)  # bez registru
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    conn = _conn(tmp_path)
    product_id = conn.execute(
        "INSERT INTO products (sku, product_folder_path, name, "
        "product_type) VALUES ('SP-261123-02-S', ?, 'Melnik Castle', "
        "'single')", (str(folder),)).lastrowid
    conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, state, "
        "link_source) VALUES (?, 700001, 'draft', 'metadata_import')",
        (product_id,))
    conn.commit()
    conn.close()
    return folder


def test_sklad_a_detail_db_vazba_neni_novy(tmp_path, monkeypatch):
    _db_only_product(tmp_path, monkeypatch)

    items = products.list_products()
    assert items[0]["status"] == core.MISMATCH_DB_REGISTRY
    assert items[0]["effective_listing_id"] == 700001
    assert items[0]["link_warning"] == core.UNVERIFIED_LINK_WARNING

    detail = products.get_product("single", "SP-261123-02-S_Melnik")
    assert detail["status"] == core.MISMATCH_DB_REGISTRY
    assert detail["db_listing_id"] == 700001
    assert detail["link_warning"] == core.UNVERIFIED_LINK_WARNING

    health = products.health_report()
    assert any("jen v databázi/registru" in issue
               for item in health for issue in item["issues"])


def test_nahrani_draftu_blokuje_i_db_vazba(client, tmp_path, monkeypatch):
    _db_only_product(tmp_path, monkeypatch)
    started = []
    monkeypatch.setattr(gui_app, "_start_job",
                        lambda *args: started.append(args))

    page = client.get("/products/single/SP-261123-02-S_Melnik")
    assert "Neověřená vazba na Etsy" in page.text
    assert "Nahrát jako draft na Etsy" not in page.text

    response = client.post(
        "/products/single/SP-261123-02-S_Melnik/publish",
        follow_redirects=False)
    assert response.status_code in (302, 303)
    assert not started  # úloha nahrání se nespustila


def test_sync_overi_nalezenou_a_zrusi_nenalezenou_vazbu(
        tmp_path, monkeypatch):
    singles = tmp_path / "Singles"
    found = _product(tmp_path, "Singles", "SP-261212-01-S_X", {
        "sku": "SP-261212-01-S", "title": "X",
        "pricing": {"amount": 5.9}})  # ID jen v databázi
    _product(tmp_path, "Singles", "SP-261212-02-S_Y", {
        "sku": "SP-261212-02-S", "title": "Y",
        "pricing": {"amount": 5.9},
        "etsy": {"listing_id": 222, "state": "draft"}})
    monkeypatch.setattr(sync.products, "KINDS", {
        "single": ("Single", singles), "bundle": ("Bundle", tmp_path / "nic")})
    monkeypatch.setattr(sync, "REPORT_PATH", tmp_path / "report.json")
    monkeypatch.setattr(core, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    conn = _conn(tmp_path)
    for sku, etsy_id, verified in (("SP-261212-01-S", 111, None),
                                   ("SP-261212-02-S", 222, "2026-12-01")):
        product_id = conn.execute(
            "INSERT INTO products (sku, product_type) VALUES (?, 'single')",
            (sku,)).lastrowid
        conn.execute(
            "INSERT INTO listings (product_id, etsy_listing_id, state, "
            "link_verified_at, link_source) VALUES (?, ?, 'draft', ?, ?)",
            (product_id, etsy_id, verified,
             "etsy_sync" if verified else "metadata_import"))
    conn.commit()
    conn.close()

    class Fake:
        def get_shop_listings(self, state="active", limit=100, offset=0):
            if state == "draft":
                return [{"listing_id": 111, "title": "X", "state": "draft",
                         "price": {"amount": 590, "divisor": 100,
                                   "currency_code": "EUR"}}]
            return []

    report = sync.run_sync(Fake())
    assert report["verified_links"] == ["111"]
    assert report["unverified_links"] == ["222"]
    # Nalezená vazba se obnovila i do metadat produktu.
    meta = json.loads((found / "03_Metadata" / "listing_data.json")
                      .read_text(encoding="utf-8"))
    assert meta["etsy"]["listing_id"] == 111

    conn = db.connect(tmp_path / "manager.db")
    try:
        rows = {row[0]: tuple(row[1:]) for row in conn.execute(
            "SELECT etsy_listing_id, url, link_verified_at, link_source "
            "FROM listings")}
    finally:
        conn.close()
    assert rows[111][0] == "https://www.etsy.com/listing/111"
    assert rows[111][1] and rows[111][2] == "etsy_sync"
    assert rows[222] == (None, None, "metadata_import")


def test_sync_castecne_selani_nerusi_overeni(tmp_path, monkeypatch):
    singles = tmp_path / "Singles"
    _product(tmp_path, "Singles", "SP-261212-01-S_X", {
        "sku": "SP-261212-01-S", "title": "X",
        "etsy": {"listing_id": 111, "state": "draft"}})
    monkeypatch.setattr(sync.products, "KINDS", {
        "single": ("Single", singles), "bundle": ("Bundle", tmp_path / "nic")})
    monkeypatch.setattr(sync, "REPORT_PATH", tmp_path / "report.json")
    monkeypatch.setattr(core, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    conn = _conn(tmp_path)
    product_id = conn.execute(
        "INSERT INTO products (sku) VALUES ('SP-261212-01-S')").lastrowid
    conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, state, "
        "link_verified_at, link_source) VALUES (?, 111, 'draft', "
        "datetime('now'), 'etsy_sync')", (product_id,))
    conn.commit()
    conn.close()

    class Fake:
        def get_shop_listings(self, state="active", limit=100, offset=0):
            return None if state == "draft" else []

    report = sync.run_sync(Fake())
    assert report["incomplete"] and report["unverified_links"] == []
    conn = db.connect(tmp_path / "manager.db")
    try:
        assert conn.execute(
            "SELECT link_verified_at FROM listings").fetchone()[0]
    finally:
        conn.close()


def test_record_api_upload_overi_vazbu(tmp_path):
    conn = _conn(tmp_path)
    try:
        conn.execute("INSERT INTO products (sku) VALUES ('SP-1')")
        assert listing_links.record_api_upload(conn, "SP-1", 999)
        conn.commit()
        row = conn.execute(
            "SELECT etsy_listing_id, url, state, link_verified_at, "
            "link_source FROM listings").fetchone()
        assert row[0] == 999 and row[2] == "draft"
        assert row[3] and row[4] == "api_upload"
        assert not listing_links.record_api_upload(conn, "SP-NENI", 1000)
    finally:
        conn.close()
