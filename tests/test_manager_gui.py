"""Offline testy přehledu řídicí vrstvy v GUI (bod 26)."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from gui import app as gui_app  # noqa: E402
from manager import db, importer  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    return TestClient(gui_app.app, base_url="http://127.0.0.1:8080")


def test_manager_bez_databaze(client):
    response = client.get("/manager")
    assert response.status_code == 200
    assert "zatím neexistuje" in response.text


def test_manager_import_z_gui_zalozi_databazi(client, tmp_path, monkeypatch):
    """Import skladu/výzkumů musí jít spustit z GUI, jinak DB nevznikne."""
    from gui import app as gui_app_module
    from gui import core, tasks

    warehouse = tmp_path / "02_Warehouse"
    meta = warehouse / "Singles" / "SP-261212-01-S_Botanical" / "03_Metadata"
    meta.mkdir(parents=True)
    (meta / "listing_data.json").write_text(
        '{"sku": "SP-261212-01-S", "title": "Botanical Wall Art"}',
        encoding="utf-8")
    (warehouse / "Bundles").mkdir(parents=True)
    # Produkt bez metadat se má ohlásit jako nesrovnalost, ne shodit import.
    (warehouse / "Singles" / "SP-261212-02-S_BezMetadat").mkdir(parents=True)
    research = tmp_path / "research"
    research.mkdir()
    (research / "261212-120000-vyzkum.json").write_text(
        '{"bundle_theme": "Botanical", "data_source": "test"}',
        encoding="utf-8")
    monkeypatch.setattr(core, "WAREHOUSE_DIR", warehouse)
    monkeypatch.setattr(tasks, "RESEARCH_DIR", research)
    assert gui_app_module.core is core

    page = client.get("/manager")
    assert "Importovat sklad a výzkumy" in page.text

    response = client.post("/manager/import")
    assert response.status_code == 200
    assert "Výsledek importu" in response.text
    assert "Botanical Wall Art" in response.text
    assert "Produktů: 2" in response.text
    assert "missing_listing_data" in response.text
    assert (tmp_path / "manager.db").is_file()

    # Opakovaný import je idempotentní: žádné duplicity produktů.
    again = client.post("/manager/import")
    assert again.status_code == 200
    assert "Produktů: 2" in again.text
    assert "aktualizováno 2" in again.text


def test_manager_prehled_a_filtry(client, tmp_path):
    warehouse = tmp_path / "02_Warehouse"
    for kind, folder, title in [
        ("Singles", "SP-261212-01-S_Botanical", "Botanical Wall Art"),
        ("Bundles", "SP-261212-02-B_Set", "Bundle Set"),
    ]:
        path = warehouse / kind / folder / "03_Metadata"
        path.mkdir(parents=True)
        (path / "listing_data.json").write_text(
            '{"sku": "%s", "title": "%s", "pricing": {"currency": "EUR", "amount": 5.9}}'
            % (folder.split("_")[0], title), encoding="utf-8")
    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    try:
        importer.import_products(conn, warehouse)
    finally:
        conn.close()

    response = client.get("/manager")
    assert response.status_code == 200
    assert "Botanical Wall Art" in response.text and "Bundle Set" in response.text
    assert "Produktů: 2" in response.text

    only_bundle = client.get("/manager", params={"category": "bundle"})
    assert "Bundle Set" in only_bundle.text and "Botanical" not in only_bundle.text

    wrong_period = client.get("/manager", params={"period": "2020-01"})
    assert "Žádné produkty" in wrong_period.text


def test_manager_fronta_prilezitosti(client, tmp_path):
    """Bod 33: fronta příležitostí v GUI seřazená podle skóre."""
    from manager import opportunities as opp

    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    try:
        low = opp.create_idea(conn, title="Slabá příležitost")
        high = opp.create_idea(conn, title="Silná příležitost")
        opp.seed_test_product_ideas(conn)
        opp.score_idea(conn, low, {n: 1 for n in opp.SCORE_WEIGHTS})
        opp.score_idea(conn, high, {n: w for n, w in opp.SCORE_WEIGHTS.items()})
    finally:
        conn.close()

    response = client.get("/manager/opportunities")
    assert response.status_code == 200
    assert response.text.index("Silná příležitost") < response.text.index("Slabá příležitost")
    assert "European Budget Planner 2027" in response.text
    assert "neznámé" in response.text


def test_manager_poskozena_databaze_srozumitelna_chyba(client, tmp_path):
    (tmp_path / "manager.db").write_bytes(b"tohle neni sqlite" * 10)
    for path in ("/manager", "/manager/opportunities",
                 "/manager/analytics", "/manager/monitoring"):
        response = client.get(path)
        assert response.status_code == 200, (path, response.text[:300])
        assert "poškozen" in response.text, path
        # žádný text výjimky ani 500 stránka
        assert "DatabaseError" not in response.text
        assert "file is not a database" not in response.text


def test_manager_validace_obdobi(client, tmp_path):
    db.migrate(tmp_path / "manager.db")
    response = client.get("/manager", params={"period": "2026-13"})
    assert response.status_code == 200
    assert "platný měsíc" in response.text

    response = client.get("/manager", params={"period": "prosinec"})
    assert "YYYY-MM" in response.text

    response = client.get("/manager/analytics", params={
        "period_start": "2026-12-10", "period_end": "2026-12-01"})
    assert response.status_code == 200
    assert "Začátek období je po jeho konci" in response.text

    response = client.get("/manager/analytics", params={
        "period_start": "10.12.2026", "period_end": "2026-12-20"})
    assert "YYYY-MM-DD" in response.text

    response = client.get("/manager/analytics", params={
        "period_start": "2026-12-01"})
    assert "Vyplň obě data" in response.text


def _gate_setup(client, tmp_path, monkeypatch):
    """Produkt ve skladu + záznam v DB (mapování přes složku/SKU)."""
    import json
    from types import SimpleNamespace

    from gui import products as products_mod
    from manager import audit

    folder = "SP-261212-01-S_Botanical"
    base = tmp_path / "singles"
    product_path = base / folder
    (product_path / "03_Metadata").mkdir(parents=True)
    (product_path / "03_Metadata" / "listing_data.json").write_text(
        json.dumps({"sku": "SP-261212-01-S", "title": "Botanical",
                    "etsy": {"listing_id": 4242}}), encoding="utf-8")
    monkeypatch.setitem(products_mod.KINDS, "single", ("Single", base))
    monkeypatch.setitem(products_mod.KINDS, "bundle",
                        ("Bundle", tmp_path / "bundles"))

    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    product_id = conn.execute(
        "INSERT INTO products (sku, product_folder_path, name) "
        "VALUES ('SP-261212-01-S', ?, 'Botanical')",
        (str(product_path),)).lastrowid
    # Vazba ověřená synchronizací, aby test mířil na publikační
    # bránu, ne na blokaci neověřené vazby.
    listing_id = conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, title, price, "
        "currency, files_uploaded, link_verified_at, link_source) "
        "VALUES (?, 4242, 'Botanical', 9.9, 'EUR', 1, "
        "datetime('now'), 'etsy_sync')", (product_id,)).lastrowid
    conn.commit()
    conn.close()

    started = []
    monkeypatch.setattr(
        gui_app, "_start_job",
        lambda name, func, args=(): started.append(name)
        or SimpleNamespace(id="test-job"))
    return folder, product_path, product_id, listing_id, started, audit


def test_gui_aktivace_vyzaduje_publikacni_branou(client, tmp_path, monkeypatch):
    folder, _path, product_id, listing_id, started, audit = _gate_setup(
        client, tmp_path, monkeypatch)
    url = f"/products/single/{folder}/activate"

    # Samotný checkbox nestačí: chybí licence i schválení.
    response = client.post(url, data={"confirm": "on"},
                           follow_redirects=False)
    assert response.status_code == 303
    assert "/jobs/" not in response.headers["location"]
    assert started == []
    page = client.get(response.headers["location"])
    assert "publikační bránou" in page.text

    # Úplná licenční evidence + schválení publikace = brána projde.
    conn = db.connect(tmp_path / "manager.db")
    proof = _path / "doklady" / "licence.pdf"
    proof.parent.mkdir(parents=True, exist_ok=True)
    proof.write_bytes(b"doklad")
    conn.execute(
        "INSERT INTO licenses_assets "
        "(product_id, source, license, proof_path, allowed_use, "
        "covered_assets) VALUES (?, 'vlastní tvorba', 'vlastní', "
        "'doklady/licence.pdf', 'prodej na Etsy', '[\"final.jpg\"]')",
        (product_id,))
    conn.commit()
    approval_id = audit.request_approval(
        conn, approval_type="publication", entity_type="listings",
        entity_id=listing_id)
    audit.decide_approval(conn, approval_id, decision="approved", authority=audit.owner_authority())
    conn.close()

    response = client.post(url, data={"confirm": "on"},
                           follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/jobs/test-job"
    assert len(started) == 1


def test_gui_aktivace_bez_databaze_odmitnuta(client, tmp_path, monkeypatch):
    folder, _path, _pid, _lid, started, _audit = _gate_setup(
        client, tmp_path, monkeypatch)
    (tmp_path / "manager.db").unlink()
    response = client.post(f"/products/single/{folder}/activate",
                           data={"confirm": "on"}, follow_redirects=False)
    assert response.status_code == 303
    assert started == []
    page = client.get(response.headers["location"])
    # Bez databáze vazbu nic neověřilo: aktivace se odmítne jako
    # neověřená vazba dřív, než by se řešila publikační brána.
    assert "neověřená vazba na Etsy" in page.text


def test_gui_mazani_evidovaneho_produktu_vyzaduje_schvaleni(
        client, tmp_path, monkeypatch):
    folder, product_path, product_id, _lid, _started, audit = _gate_setup(
        client, tmp_path, monkeypatch)
    url = f"/products/single/{folder}/delete"

    response = client.post(url, data={"confirm": "on"},
                           follow_redirects=False)
    assert response.status_code == 303
    assert product_path.exists()
    page = client.get(response.headers["location"])
    assert "chybí platné schválení mazání" in page.text

    conn = db.connect(tmp_path / "manager.db")
    approval_id = audit.request_approval(
        conn, approval_type="deletion", entity_type="products",
        entity_id=product_id)
    audit.decide_approval(conn, approval_id, decision="approved", authority=audit.owner_authority())
    conn.close()

    response = client.post(url, data={"confirm": "on"},
                           follow_redirects=False)
    assert response.status_code == 303
    assert not product_path.exists()
