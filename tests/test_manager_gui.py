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
