"""Offline testy vylepšení 1–10 z kontroly 12. 12. 2026.

Schvalovací akce v GUI, spotřebování/expirace schválení, brány
v automation/, CSV import z GUI, CHECK constrainty a unikátní
indexy migrace v7, CSRF, migrace mimo GET a expirace tokenu
v monitoringu. Žádná síť, žádný živý Etsy.
"""

import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from gui import app as gui_app  # noqa: E402
from manager import audit, db, monitoring, opportunities  # noqa: E402


@pytest.fixture()
def conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    yield connection
    connection.close()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    return TestClient(gui_app.app, base_url="http://127.0.0.1:8080")


def _approved(conn, approval_type="deletion", entity_type="keywords",
              entity_id=1):
    approval_id = audit.request_approval(
        conn, approval_type=approval_type, entity_type=entity_type,
        entity_id=entity_id)
    audit.decide_approval(conn, approval_id, decision="approved", authority=audit.owner_authority())
    return approval_id


# --- Vylepšení 2: spotřebování a expirace všech schválení ---

def test_schvaleni_expiruje_po_30_dnech(conn):
    approval_id = _approved(conn)
    row = conn.execute(
        "SELECT expires_at FROM approvals WHERE id = ?",
        (approval_id,)).fetchone()
    assert row[0] is not None
    assert audit.has_approval(conn, approval_type="deletion",
                              entity_type="keywords", entity_id=1)
    conn.execute(
        "UPDATE approvals SET decided_at = datetime('now', '-31 days'), "
        "expires_at = datetime('now', '-1 day') WHERE id = ?",
        (approval_id,))
    conn.commit()
    assert not audit.has_approval(conn, approval_type="deletion",
                                  entity_type="keywords", entity_id=1)
    with pytest.raises(PermissionError):
        audit.consume_approval(
            conn, approval_id, actor="owner", entity_type="keywords",
            entity_id=1, field="deleted")


def test_schvaleni_je_jednorazove(conn):
    approval_id = _approved(conn)
    audit.consume_approval(
        conn, approval_id, actor="owner", entity_type="keywords",
        entity_id=1, field="deleted")
    assert conn.execute(
        "SELECT consumed_at FROM approvals WHERE id = ?",
        (approval_id,)).fetchone()[0] is not None
    assert not audit.has_approval(conn, approval_type="deletion",
                                  entity_type="keywords", entity_id=1)
    with pytest.raises(PermissionError):
        audit.consume_approval(
            conn, approval_id, actor="owner", entity_type="keywords",
            entity_id=1, field="deleted")


def test_vyroba_po_dokonceni_jobu_vyzaduje_nove_schvaleni(conn):
    idea_id = opportunities.create_idea(conn, title="Test výroby")
    _approved(conn, "production", "product_ideas", idea_id)
    first = opportunities.transition_idea_to_production(conn, idea_id)
    assert first["created"]
    # Idempotentní opakování s běžícím jobem projde bez schválení.
    assert opportunities.transition_idea_to_production(
        conn, idea_id)["created"] is False
    conn.execute("UPDATE jobs SET status = 'done' WHERE id = ?",
                 (first["job_id"],))
    conn.commit()
    with pytest.raises(PermissionError):
        opportunities.transition_idea_to_production(conn, idea_id)


def test_preskorovani_zneplatni_schvaleni_vyroby(conn):
    idea_id = opportunities.create_idea(conn, title="Pře-skórování")
    opportunities.score_idea(
        conn, idea_id, {n: w for n, w in opportunities.SCORE_WEIGHTS.items()})
    _approved(conn, "production", "product_ideas", idea_id)
    opportunities.score_idea(
        conn, idea_id, {n: 1 for n in opportunities.SCORE_WEIGHTS})
    assert not audit.has_approval(conn, approval_type="production",
                                  entity_type="product_ideas",
                                  entity_id=idea_id)
    with pytest.raises(PermissionError):
        opportunities.transition_idea_to_production(conn, idea_id)


# --- Vylepšení 5 a 6: migrace v7 z v6, záloha, data, CHECKy, indexy ---

def test_migrace_v7_z_v6_zachova_data_a_zalohuje(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path, migrations=db.MIGRATIONS[:6])
    conn = db.connect(path)
    conn.execute("INSERT INTO niches (name, country, language) "
                 "VALUES ('botanical', 'CZ', 'cs')")
    product_id = conn.execute(
        "INSERT INTO products (sku) VALUES ('SP-1')").lastrowid
    conn.execute(
        "INSERT INTO listings (product_id, price, currency) "
        "VALUES (?, 9.5, 'EUR')", (product_id,))
    conn.execute(
        "INSERT INTO approvals (approval_type, entity_type, entity_id, "
        "decision, decided_by, decided_at) VALUES ('publication', "
        "'listings', 1, 'approved', 'owner', datetime('now', '-40 days'))")
    conn.commit()
    conn.close()

    result = db.migrate(path)
    assert result["applied"] == [7, 8, 9, 10, 11, 12, 13, 14, 15]
    assert result["version_after"] == 15
    assert result["backup_path"] is not None

    conn = db.connect(path)
    try:
        assert conn.execute("SELECT name FROM niches").fetchone()[0] \
            == "botanical"
        assert conn.execute("SELECT price FROM listings").fetchone()[0] == 9.5
        # Staré schválení dostalo expiraci rozhodnuti + 30 dní (už pryč).
        assert not audit.has_approval(
            conn, approval_type="publication", entity_type="listings",
            entity_id=1)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # CHECK constrainty
        for sql in (
                "INSERT INTO listings (product_id, price) VALUES (1, -1)",
                "INSERT INTO product_ideas (title, score_total) "
                "VALUES ('x', 101)",
                "INSERT INTO traffic_analytics (period_start, period_end, "
                "visits) VALUES ('2026-01-02', '2026-01-01', 5)",
                "INSERT INTO fee_rates (fee_type, valid_from, valid_to) "
                "VALUES ('listing', '2026-02-01', '2026-01-01')",
                "INSERT INTO ai_recommendations (recommendation, confidence) "
                "VALUES ('x', 2)"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(sql)
            conn.rollback()
        # Unikátní indexy proti duplicitám (i s NULL listingem)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO niches (name, country, language) "
                "VALUES ('Botanical', 'CZ', 'cs')")
        conn.rollback()
        conn.execute(
            "INSERT INTO traffic_analytics (period_start, period_end, "
            "visits, source) VALUES ('2026-01-01', '2026-01-31', 5, 's')")
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO traffic_analytics (period_start, period_end, "
                "visits, source) VALUES ('2026-01-01', '2026-01-31', 6, 's')")
        conn.rollback()
    finally:
        conn.close()
    # Záloha je stále ve verzi 6 s původními daty.
    backup = db.connect(result["backup_path"])
    try:
        assert db.current_version(backup) == 6
        assert backup.execute("SELECT name FROM niches").fetchone()[0] \
            == "botanical"
    finally:
        backup.close()


# --- Vylepšení 1 a 4: schválení a CSV import v GUI ---

def test_gui_schvaleni_schvalit_a_zamitnout(client, tmp_path):
    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    first = audit.request_approval(
        conn, approval_type="production", entity_type="product_ideas",
        entity_id=1, note="návrh výroby")
    second = audit.request_approval(
        conn, approval_type="deletion", entity_type="products",
        entity_id=2)
    conn.close()

    page = client.get("/manager/approvals")
    assert page.status_code == 200
    assert "Výroba" in page.text and "návrh výroby" in page.text

    response = client.post(f"/manager/approvals/{first}/decide",
                           data={"decision": "approved", "note": "ok"},
                           follow_redirects=False)
    assert response.status_code == 303
    response = client.post(f"/manager/approvals/{second}/decide",
                           data={"decision": "rejected"},
                           follow_redirects=False)
    assert response.status_code == 303

    conn = db.connect(db_path)
    try:
        decisions = dict(conn.execute(
            "SELECT id, decision FROM approvals").fetchall())
        assert decisions == {first: "approved", second: "rejected"}
        assert conn.execute(
            "SELECT expires_at FROM approvals WHERE id = ?",
            (first,)).fetchone()[0] is not None
    finally:
        conn.close()
    assert "Žádné schválení nečeká" in client.get("/manager/approvals").text


def test_gui_import_csv_navstevnosti_a_objednavek(client, tmp_path):
    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    traffic = ("period_start,period_end,visits,views\n"
               "2026-11-01,2026-11-30,120,300\n")
    response = client.post(
        "/manager/analytics/import-traffic",
        files={"file": ("stats.csv", traffic, "text/csv")},
        data={"source": "etsy_stats_export"}, follow_redirects=False)
    assert response.status_code == 303
    orders = ("Order ID,Sale Date,Currency,Order Value,Item Name,Quantity,Price\n"
              "1001,2026-11-05,EUR,10.00,Obraz,1,10.00\n")
    response = client.post(
        "/manager/analytics/import-orders",
        files={"file": ("orders.csv", orders, "text/csv")},
        follow_redirects=False)
    assert response.status_code == 303
    conn = db.connect(db_path)
    try:
        assert conn.execute(
            "SELECT visits FROM traffic_analytics").fetchone()[0] == 120
        assert conn.execute(
            "SELECT gross_amount FROM orders").fetchone()[0] == 10.0
    finally:
        conn.close()
    bad = client.post(
        "/manager/analytics/import-traffic",
        files={"file": ("stats.txt", traffic, "text/plain")},
        follow_redirects=False)
    assert bad.status_code == 303
    assert "Vyber" in bad.headers["location"] or "msg=" in bad.headers["location"]


# --- Vylepšení 8: CSRF a migrace mimo GET ---

def test_csrf_post_bez_tokenu_odmitnut(client):
    client.get("/")  # nastaví cookie
    # Surový POST bez tokenu (obejde testovací wrapper hlavičkou prázdnou
    # a polem, které nesouhlasí s cookie).
    response = client.post(
        "/manager/approvals/1/decide",
        data={"decision": "approved", "csrf_token": "spatny"},
        headers={"x-csrf-token": ""}, follow_redirects=False)
    assert response.status_code == 403
    assert "CSRF" in response.text


def test_get_manager_nemigruje(client, tmp_path):
    db_path = tmp_path / "manager.db"
    db.migrate(db_path, migrations=db.MIGRATIONS[:6])
    response = client.get("/manager")
    assert response.status_code == 200
    conn = db.connect(db_path)
    try:
        assert db.current_version(conn) == 6  # GET migraci nespustil
    finally:
        conn.close()


# --- Vylepšení 3: brány ve výkonném jádře ---

def _etsy_client(monkeypatch, tmp_path):
    from automation.etsy_api import EtsyClient
    monkeypatch.setenv("MANAGER_DB_PATH", str(tmp_path / "manager.db"))
    client = EtsyClient.__new__(EtsyClient)
    client.shop_id = "123"
    calls = []

    def fake_request(method, url, timeout=None, **kwargs):
        calls.append((method, url, kwargs.get("data")))
        return SimpleNamespace(
            status_code=201 if method == "POST" else 200,
            text="{}", json=lambda: {"listing_id": 555})

    monkeypatch.setattr(client, "_request", fake_request)
    return client, calls


def _evidenced_listing(tmp_path, *, license_complete=True):
    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    product_id = conn.execute(
        "INSERT INTO products (sku) VALUES ('SP-1')").lastrowid
    listing_id = conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, price, currency, "
        "files_uploaded) VALUES (?, 999, 10.0, 'EUR', 1)",
        (product_id,)).lastrowid
    if license_complete:
        proof = tmp_path / "doklad.pdf"
        proof.write_bytes(b"doklad")
        conn.execute(
            "INSERT INTO licenses_assets (product_id, source, license, "
            "proof_path, allowed_use, covered_assets) VALUES (?, 'vlastní', "
            "'vlastní', ?, 'prodej na Etsy', '[\"final.jpg\"]')",
            (product_id, str(proof)))
    conn.commit()
    return conn, product_id, listing_id


def test_jadro_aktivace_evidovaneho_bez_schvaleni_blokuje(
        monkeypatch, tmp_path):
    conn, _pid, _lid = _evidenced_listing(tmp_path)
    conn.close()
    client, calls = _etsy_client(monkeypatch, tmp_path)
    assert client.update_listing_state("999", "active") is False
    assert calls == []  # API se vůbec nevolalo


def test_jadro_aktivace_se_schvalenim_spotrebuje(monkeypatch, tmp_path):
    conn, _pid, listing_id = _evidenced_listing(tmp_path)
    _approved(conn, "publication", "listings", listing_id)
    conn.close()
    client, calls = _etsy_client(monkeypatch, tmp_path)
    assert client.update_listing_state("999", "active") is True
    assert len(calls) == 1
    conn = db.connect(tmp_path / "manager.db")
    try:
        assert conn.execute(
            "SELECT state FROM listings WHERE id = ?",
            (listing_id,)).fetchone()[0] == "active"
        assert not audit.has_approval(
            conn, approval_type="publication", entity_type="listings",
            entity_id=listing_id)
    finally:
        conn.close()


def test_jadro_mazani_a_cena_evidovaneho_blokuji(monkeypatch, tmp_path):
    conn, _pid, _lid = _evidenced_listing(tmp_path)
    conn.close()
    client, calls = _etsy_client(monkeypatch, tmp_path)
    assert client.delete_draft_listing("999") is False
    assert client.update_listing("999", {"price": 12.0}) is False
    assert calls == []
    # Stejná cena a neevidovaný listing projdou (s varováním).
    assert client.update_listing("999", {"price": 10.0}) is True
    assert client.update_listing("888", {"price": 12.0}) is True


def test_jadro_draft_evidovaneho_bez_schvaleni_blokuje(
        monkeypatch, tmp_path):
    conn, _pid, _lid = _evidenced_listing(tmp_path)
    conn.close()
    client, calls = _etsy_client(monkeypatch, tmp_path)
    assert client.create_listing({"title": "x", "price": 9.9}, sku="SP-1") is None
    assert calls == []
    assert client.create_listing({"title": "x", "price": 9.9}, sku="SP-NEEVIDOVANY") == 555


# --- Vylepšení 10: expirace tokenu v monitoringu ---

def test_monitoring_token_expirace_bez_hodnot(tmp_path):
    token_file = tmp_path / "etsy_tokens.json"
    token_file.write_text(json.dumps({
        "access_token": "TAJNY-ACCESS",
        "refresh_token": "TAJNY-REFRESH",
        "expires_at_unix": time.time() - 60,
    }), encoding="utf-8")
    result = monitoring.run_monitoring(
        tmp_path / "neni.db", env={}, token_file=token_file)
    check = next(c for c in result["checks"] if c["name"] == "Etsy token")
    assert check["severity"] == "warn"
    assert "expiroval" in check["detail"]
    assert "TAJNY" not in json.dumps(result)

    token_file.write_text(json.dumps({
        "access_token": "TAJNY-ACCESS",
        "expires_at_unix": time.time() + 86400,
    }), encoding="utf-8")
    result = monitoring.run_monitoring(
        tmp_path / "neni.db", env={}, token_file=token_file)
    check = next(c for c in result["checks"] if c["name"] == "Etsy token")
    assert check["severity"] == "ok"
    assert "platí do" in check["detail"]


def test_csrf_formularove_pole_projde(client, tmp_path):
    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    approval_id = audit.request_approval(
        conn, approval_type="deletion", entity_type="products", entity_id=1)
    conn.close()
    client.get("/")
    token = client.cookies.get("csrf_token")
    assert token
    response = client.post(
        f"/manager/approvals/{approval_id}/decide",
        data={"decision": "approved", "csrf_token": token},
        headers={"x-csrf-token": ""}, follow_redirects=False)
    assert response.status_code == 303
