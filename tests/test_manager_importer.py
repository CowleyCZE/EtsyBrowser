"""Offline testy importu produktů do řídicí vrstvy (bod 23)."""

import json

from manager import db, importer


def _product(root, kind, folder, data=None):
    path = root / kind / folder
    (path / "03_Metadata").mkdir(parents=True)
    if data is not None:
        (path / "03_Metadata" / "listing_data.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    return db.connect(path)


def test_import_produktu_a_listingu(tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    _product(warehouse, "Singles", "SP-261212-01-S_Botanical", {
        "sku": "SP-261212-01-S", "title": "Botanical Wall Art",
        "description_generated": "Popis", "seo_tags": ["botanical", "wall art"],
        "pricing": {"currency": "EUR", "amount": 5.9},
        "etsy": {"listing_id": 123, "state": "draft", "files_uploaded": True},
    })
    _product(warehouse, "Bundles", "SP-261212-02-B_Set", {
        "sku": "SP-261212-02-B", "title": "Set of 5", "seo_tags": [],
        "pricing": {"currency": "EUR", "amount": 9.9}, "incomplete": True,
    })
    conn = _conn(tmp_path)
    try:
        report = importer.import_products(conn, warehouse)
        assert report["created"] == 2 and report["updated"] == 0
        rows = conn.execute(
            "SELECT sku, product_type, production_status FROM products ORDER BY sku").fetchall()
        assert [tuple(r) for r in rows] == [
            ("SP-261212-01-S", "single", "ready_for_listing"),
            ("SP-261212-02-B", "bundle", "quality_check"),
        ]
        listing = conn.execute(
            "SELECT etsy_listing_id, title, price, currency, state FROM listings").fetchone()
        assert tuple(listing) == (123, "Botanical Wall Art", 5.9, "EUR", "draft")
    finally:
        conn.close()


def test_import_je_idempotentni_a_aktualizuje(tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    folder = _product(warehouse, "Singles", "SP-261212-01-S_Botanical", {
        "sku": "SP-261212-01-S", "title": "Původní", "pricing": {"amount": 5.9},
    })
    (warehouse / "Bundles").mkdir(parents=True)
    conn = _conn(tmp_path)
    try:
        importer.import_products(conn, warehouse)
        data = {"sku": "SP-261212-01-S", "title": "Nový název",
                "pricing": {"currency": "EUR", "amount": 7.5},
                "etsy": {"listing_id": 999, "state": "active"}}
        (folder / "03_Metadata" / "listing_data.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report = importer.import_products(conn, warehouse)
        assert report["created"] == 0 and report["updated"] == 1
        assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 1
        row = conn.execute(
            "SELECT p.name, p.production_status, l.price, l.state FROM products p "
            "JOIN listings l ON l.product_id = p.id").fetchone()
        assert tuple(row) == ("Nový název", "published", 7.5, "active")
    finally:
        conn.close()


def test_import_hlasi_nesrovnalosti_a_nic_nemaze(tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    _product(warehouse, "Singles", "SP-261212-01-S_BezMetadat", None)
    bad = _product(warehouse, "Singles", "SP-261212-02-S_Poskodeny", None)
    (bad / "03_Metadata" / "listing_data.json").write_text("{neplatny json", encoding="utf-8")
    _product(warehouse, "Singles", "SP-261212-03-S_JineSku", {"sku": "SP-999999-99-S"})
    _product(warehouse, "Singles", "nahodna_slozka", {"sku": "X"})
    conn = _conn(tmp_path)
    try:
        report = importer.import_products(conn, warehouse)
        kinds = {issue["kind"] for issue in report["issues"]}
        assert {"missing_listing_data", "corrupt_listing_data", "sku_mismatch",
                "invalid_folder_name", "missing_directory"} <= kinds
        assert report["created"] == 3 and report["skipped"] == 1
        # Zdrojové složky zůstávají nedotčené.
        assert (warehouse / "Singles" / "nahodna_slozka").is_dir()
        assert (bad / "03_Metadata" / "listing_data.json").is_file()
    finally:
        conn.close()


def test_import_souboru_produktu(tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    folder = _product(warehouse, "Singles", "SP-261212-01-S_Botanical", {
        "sku": "SP-261212-01-S", "title": "Botanical"})
    (warehouse / "Bundles").mkdir(parents=True)
    (folder / "00_Master_Source.png").write_bytes(b"master")
    (folder / "01_Print_Files").mkdir()
    (folder / "01_Print_Files" / "SP-261212-01-S_ISO-A1.jpg").write_bytes(b"print-data")
    (folder / "02_Marketing_Assets").mkdir()
    (folder / "02_Marketing_Assets" / "01_Main_Thumbnail_v2.jpg").write_bytes(b"thumb")
    (folder / "04_Delivery").mkdir()
    (folder / "04_Delivery" / "Part1.zip").write_bytes(b"zip")
    conn = _conn(tmp_path)
    try:
        importer.import_products(conn, warehouse)
        report = importer.import_product_files(conn, warehouse)
        assert report["created"] == 5  # včetně listing_data.json
        rows = conn.execute(
            "SELECT file_type, is_final, version, size_bytes FROM product_files "
            "ORDER BY path").fetchall()
        kinds = {r[0] for r in rows}
        assert kinds == {"master", "print", "marketing", "metadata", "delivery"}
        by_kind = {r[0]: r for r in rows}
        assert by_kind["print"][1] == 1 and by_kind["delivery"][1] == 1
        assert by_kind["master"][1] == 0 and by_kind["marketing"][2] == "2"
        assert by_kind["print"][3] == len(b"print-data")
        # Idempotence a hlášení chybějícího souboru bez mazání záznamu.
        report2 = importer.import_product_files(conn, warehouse)
        assert report2["created"] == 0 and report2["updated"] == 5
        (folder / "04_Delivery" / "Part1.zip").unlink()
        report3 = importer.import_product_files(conn, warehouse)
        assert any(i["kind"] == "file_missing_on_disk" for i in report3["issues"])
        assert conn.execute("SELECT COUNT(*) FROM product_files").fetchone()[0] == 5
    finally:
        conn.close()


def test_import_vyzkumu(tmp_path):
    folder = tmp_path / "research"
    folder.mkdir()
    (folder / "261212-101500-botanical.json").write_text(json.dumps({
        "bundle_theme": "Botanical wall art", "data_source": "etsy_api",
        "researched_at": "2026-12-12", "confidence": "medium",
        "recommended_price": 9.9, "recommended_image_count": 5,
        "currency": "EUR", "keywords": ["botanical"],
    }, ensure_ascii=False), encoding="utf-8")
    (folder / "261211-090000-bez-zdroje.json").write_text(json.dumps({
        "bundle_theme": "Abstract"}), encoding="utf-8")
    (folder / "poskodeny.json").write_text("{chyba", encoding="utf-8")
    conn = _conn(tmp_path)
    try:
        report = importer.import_research_runs(conn, folder)
        assert report["created"] == 2 and report["skipped"] == 1
        rows = conn.execute(
            "SELECT query, source, run_at FROM research_runs ORDER BY run_at").fetchall()
        assert tuple(rows[0]) == ("Abstract", "file_import", "2026-12-11 09:00:00")
        assert tuple(rows[1]) == ("Botanical wall art", "etsy_api", "2026-12-12")
        params = json.loads(conn.execute(
            "SELECT parameters FROM research_runs WHERE query LIKE 'Botanical%'").fetchone()[0])
        assert params["recommended_price"] == 9.9 and params["keywords"] == ["botanical"]
        report2 = importer.import_research_runs(conn, folder)
        assert report2["created"] == 0 and report2["updated"] == 2
        assert conn.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0] == 2
    finally:
        conn.close()


def _rewrite(folder, data):
    (folder / "03_Metadata" / "listing_data.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_import_neprepise_cenu_a_stav_rizene_branami(tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    folder = _product(warehouse, "Singles", "SP-261212-01-S_Botanical", {
        "sku": "SP-261212-01-S", "title": "Botanical",
        "pricing": {"currency": "EUR", "amount": 5.9},
        "etsy": {"listing_id": 123, "state": "draft"},
    })
    (warehouse / "Bundles").mkdir(parents=True)
    conn = _conn(tmp_path)
    try:
        importer.import_products(conn, warehouse)
        listing_id = conn.execute("SELECT id FROM listings").fetchone()[0]
        # Cena i publikace prošly branami: schválená změna ceny a stav
        # published z publikační brány (záznamy jako pricing/publication).
        conn.execute(
            "INSERT INTO approvals (approval_type, entity_type, entity_id, "
            "decision) VALUES ('price_change', 'listings', ?, 'approved')",
            (listing_id,))
        conn.execute(
            "INSERT INTO change_log (actor, entity_type, entity_id, field, "
            "old_value, new_value) VALUES ('owner', 'listings', ?, 'price', "
            "'5.9', '11.0')", (listing_id,))
        conn.execute(
            "UPDATE listings SET price = 11.0, state = 'published' WHERE id = ?",
            (listing_id,))
        conn.commit()
        # Další import se starou cenou a stavem draft nesmí tiše přepsat.
        _rewrite(folder, {
            "sku": "SP-261212-01-S", "title": "Botanical nový název",
            "pricing": {"currency": "EUR", "amount": 5.9},
            "etsy": {"listing_id": 123, "state": "draft"},
        })
        report = importer.import_products(conn, warehouse)
        kinds = {issue["kind"] for issue in report["issues"]}
        assert {"listing_price_conflict", "listing_state_conflict"} <= kinds
        row = conn.execute(
            "SELECT l.title, l.price, l.state, p.production_status "
            "FROM listings l JOIN products p ON p.id = l.product_id").fetchone()
        # Metadata se aktualizovala, cena/stav řízené branami zůstaly.
        assert tuple(row) == ("Botanical nový název", 11.0, "published", "published")
    finally:
        conn.close()


def test_import_odmitne_zapornou_cenu(tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    folder = _product(warehouse, "Singles", "SP-261212-01-S_Botanical", {
        "sku": "SP-261212-01-S", "title": "Botanical",
        "pricing": {"currency": "EUR", "amount": -5.0},
        "etsy": {"state": "draft"},
    })
    (warehouse / "Bundles").mkdir(parents=True)
    conn = _conn(tmp_path)
    try:
        report = importer.import_products(conn, warehouse)
        assert any(i["kind"] == "negative_price" for i in report["issues"])
        assert conn.execute("SELECT price FROM listings").fetchone()[0] is None
        # Platná cena se naimportuje a další záporná ji nepřepíše.
        _rewrite(folder, {
            "sku": "SP-261212-01-S", "title": "Botanical",
            "pricing": {"currency": "EUR", "amount": 7.5},
            "etsy": {"state": "draft"},
        })
        importer.import_products(conn, warehouse)
        assert conn.execute("SELECT price FROM listings").fetchone()[0] == 7.5
        _rewrite(folder, {
            "sku": "SP-261212-01-S", "title": "Botanical",
            "pricing": {"currency": "USD", "amount": -1.0},
            "etsy": {"state": "draft"},
        })
        report = importer.import_products(conn, warehouse)
        assert any(i["kind"] == "negative_price" for i in report["issues"])
        row = conn.execute("SELECT price, currency FROM listings").fetchone()
        assert tuple(row) == (7.5, "EUR")
    finally:
        conn.close()


def test_import_bez_ceny_a_stavu_existujici_hodnoty_nemaze(tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    folder = _product(warehouse, "Singles", "SP-261212-01-S_Botanical", {
        "sku": "SP-261212-01-S", "title": "Botanical",
        "pricing": {"currency": "EUR", "amount": 5.9},
        "etsy": {"listing_id": 123, "state": "active"},
    })
    (warehouse / "Bundles").mkdir(parents=True)
    conn = _conn(tmp_path)
    try:
        importer.import_products(conn, warehouse)
        _rewrite(folder, {"sku": "SP-261212-01-S", "title": "Botanical 2"})
        importer.import_products(conn, warehouse)
        row = conn.execute(
            "SELECT title, price, currency, state FROM listings").fetchone()
        assert tuple(row) == ("Botanical 2", 5.9, "EUR", "active")
    finally:
        conn.close()
