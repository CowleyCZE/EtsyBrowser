"""Odstranění chybné neověřené vazby na Etsy (bod 87).

Majitel 15. 12. 2026: na Etsy žádné drafty nejsou, v metadatech
zůstala ID smazaných draftů. Akce maže jen lokální evidenci
(metadata/registr/databáze), ověřenou vazbu odmítne.
"""

import json

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from gui import app as gui_app, core, products  # noqa: E402
from manager import db, listing_links  # noqa: E402
from src import jobs  # noqa: E402

SKU = "SP-261123-02-B"
FOLDER = f"{SKU}_BotanicalLineArtSet"
ETSY_ID = 4623569757


@pytest.fixture
def client(tmp_path, monkeypatch):
    manager = jobs.JobManager(history_path=tmp_path / "history.json",
                              log_dir=tmp_path / "logs")
    monkeypatch.setattr(jobs, "_manager", manager)
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    return TestClient(gui_app.app, base_url="http://127.0.0.1:8080")


def _setup(tmp_path, monkeypatch, verified=False):
    bundles = tmp_path / "Bundles"
    folder = bundles / FOLDER
    (folder / "03_Metadata").mkdir(parents=True)
    (folder / "02_Marketing_Assets").mkdir()
    meta = {"sku": SKU, "title": "Botanical Line Art Set",
            "pricing": {"currency": "EUR", "amount": 9.9},
            "etsy": {"listing_id": ETSY_ID, "state": "draft",
                     "url": f"https://www.etsy.com/listing/{ETSY_ID}",
                     "files_uploaded": True}}
    (folder / "03_Metadata" / "listing_data.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "data").mkdir()
    registry_path = tmp_path / "data" / "listing_registry.json"
    registry_path.write_text(json.dumps({"listings": {
        SKU: {"listing_id": ETSY_ID, "state": "draft"},
        "SP-OTHER": {"listing_id": 111, "state": "active"}}}),
        encoding="utf-8")
    monkeypatch.setattr(products, "KINDS", {
        "single": ("Single", tmp_path / "nic"),
        "bundle": ("Bundle", bundles)})
    monkeypatch.setattr(core, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    db.migrate(tmp_path / "manager.db")
    conn = db.connect(tmp_path / "manager.db")
    product_id = conn.execute(
        "INSERT INTO products (sku, product_folder_path, name, "
        "product_type) VALUES (?, ?, 'Botanical', 'bundle')",
        (SKU, str(folder))).lastrowid
    conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, url, state, "
        "link_verified_at, link_source) VALUES (?, ?, ?, 'draft', ?, ?)",
        (product_id, ETSY_ID, f"https://www.etsy.com/listing/{ETSY_ID}",
         "2026-12-15 02:10:00" if verified else None,
         "etsy_sync" if verified else "metadata_import"))
    conn.commit()
    conn.close()
    return folder, registry_path


def test_odstrani_neoverenou_vazbu_ze_vsech_zdroju(tmp_path, monkeypatch):
    folder, registry_path = _setup(tmp_path, monkeypatch)

    result = listing_links.remove_unverified_link(
        folder, sku=SKU, registry_path=registry_path,
        db_path=tmp_path / "manager.db")

    assert result["removed_ids"] == [str(ETSY_ID)]
    assert result["metadata"] and result["registry"] and result["database"]
    meta = json.loads((folder / "03_Metadata" / "listing_data.json")
                      .read_text(encoding="utf-8"))
    assert "listing_id" not in meta["etsy"]
    assert "state" not in meta["etsy"] and "url" not in meta["etsy"]
    backups = list((folder / "03_Metadata").glob("listing_data.json.bak-*"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8"))["etsy"][
        "listing_id"] == ETSY_ID
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    assert SKU not in registry["listings"]
    assert "SP-OTHER" in registry["listings"]  # cizí záznam zůstává
    conn = db.connect(tmp_path / "manager.db")
    try:
        row = conn.execute(
            "SELECT etsy_listing_id, url, link_verified_at, link_source "
            "FROM listings").fetchone()
        assert tuple(row) == (None, None, None, None)
        log = conn.execute(
            "SELECT actor, field, old_value, new_value FROM change_log"
        ).fetchall()
        assert [tuple(r) for r in log] == [
            ("owner", "etsy_listing_id", str(ETSY_ID), None)]
    finally:
        conn.close()
    detail = products.get_product("bundle", FOLDER)
    assert detail["status"] == "nový"
    assert detail["effective_listing_id"] is None
    assert detail["link_warning"] == ""


def test_overenou_vazbu_odmitne_bez_zmen(tmp_path, monkeypatch):
    folder, registry_path = _setup(tmp_path, monkeypatch, verified=True)
    before = (folder / "03_Metadata" / "listing_data.json").read_bytes()

    with pytest.raises(PermissionError, match="ověřená"):
        listing_links.remove_unverified_link(
            folder, sku=SKU, registry_path=registry_path,
            db_path=tmp_path / "manager.db")

    assert (folder / "03_Metadata" / "listing_data.json").read_bytes() == before
    assert not list((folder / "03_Metadata").glob("*.bak-*"))
    assert SKU in json.loads(registry_path.read_text(
        encoding="utf-8"))["listings"]


def test_bez_vazby_chyba(tmp_path, monkeypatch):
    folder, registry_path = _setup(tmp_path, monkeypatch)
    listing_links.remove_unverified_link(
        folder, sku=SKU, registry_path=registry_path,
        db_path=tmp_path / "manager.db")
    with pytest.raises(ValueError, match="není co odstranit"):
        listing_links.remove_unverified_link(
            folder, sku=SKU, registry_path=registry_path,
            db_path=tmp_path / "manager.db")


def test_gui_akce_vyzaduje_potvrzeni_a_odstrani(
        client, tmp_path, monkeypatch):
    folder, _registry = _setup(tmp_path, monkeypatch)
    url = f"/products/bundle/{FOLDER}/remove-unverified-link"

    page = client.get(f"/products/bundle/{FOLDER}")
    assert "Odstranit chybnou neověřenou vazbu" in page.text

    response = client.post(url, data={}, follow_redirects=False)
    assert response.status_code in (302, 303)
    meta = json.loads((folder / "03_Metadata" / "listing_data.json")
                      .read_text(encoding="utf-8"))
    assert meta["etsy"]["listing_id"] == ETSY_ID  # bez potvrzení nic

    response = client.post(url, data={"confirm": "on"},
                           follow_redirects=False)
    assert response.status_code in (302, 303)
    meta = json.loads((folder / "03_Metadata" / "listing_data.json")
                      .read_text(encoding="utf-8"))
    assert "listing_id" not in meta["etsy"]
    page = client.get(f"/products/bundle/{FOLDER}")
    assert "Odstranit chybnou neověřenou vazbu" not in page.text
    assert "Nahrát jako draft na Etsy" in page.text
