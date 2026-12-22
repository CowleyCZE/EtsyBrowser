"""Akceptační a bezpečnostní testy řídicí vrstvy (body 62–68).

Celý tok offline: výzkum → skóre → schválení → výroba → draft (mock,
jen lokální záznam) → měření. Žádné živé API; conftest blokuje síť.
"""

import re
import socket
from pathlib import Path

import pytest

from manager import analytics, audit, db, opportunities as opp, product_types, publication

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def conn(tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "doklad.txt").write_text("doklad", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    yield connection
    connection.close()


def test_sit_je_v_testech_blokovana():
    with pytest.raises((OSError, RuntimeError)):
        socket.create_connection(("example.com", 443), timeout=1)


def test_akceptacni_tok_vyzkum_skore_schvaleni_vyroba_draft_mereni(conn):
    # Výzkum: klíčové slovo + nika + snapshot konkurence.
    niche_id = opp.add_niche(conn, name="evropské plánovače")
    keyword_id = opp.add_keyword(
        conn, term="budget planner europe", search_volume=900, competition=200,
        source="test", measured_at="2026-12-12", info_type="measured")
    opp.link_keyword_to_niche(conn, keyword_id, niche_id)
    opp.import_competitor_snapshots(conn, [
        {"shop": "A", "title": "Planner", "price": 12.0, "currency": "EUR",
         "url": "https://example.invalid/1", "reviews": 10},
    ], snapshot_at="2026-12-12")

    # Skóre a brána výroby bez schválení.
    idea_id = opp.create_idea(conn, title="European Budget Planner 2027",
                              niche_id=niche_id)
    scored = opp.score_idea(conn, idea_id, {
        "demand": {"points": 20, "evidence": "test", "info_type": "measured"},
        "competition": 15, "profit": 15, "trend": 10,
        "differentiation": 10, "effort": 4})
    assert scored["total"] == 74
    with pytest.raises(PermissionError):
        opp.transition_idea_to_production(conn, idea_id)

    approval_id = audit.request_approval(
        conn, approval_type="production", entity_type="product_ideas",
        entity_id=idea_id)
    audit.decide_approval(conn, approval_id, decision="approved", authority=audit.owner_authority())
    result = opp.transition_idea_to_production(conn, idea_id)
    again = opp.transition_idea_to_production(conn, idea_id)
    assert result["created"] is True and again["created"] is False
    assert result["job_id"] == again["job_id"]
    jobs = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    assert jobs == 1  # idempotence: druhá úloha výroby nevznikla

    # Výroba (mock) → produkt + draft listing, publikační brána drží.
    product_id = conn.execute(
        "INSERT INTO products (sku, name, idea_id, production_status) "
        "VALUES ('SP-261212-001-S', 'Planner', ?, 'completed')",
        (idea_id,)).lastrowid
    listing_id = conn.execute(
        "INSERT INTO listings (product_id, title, price, currency, state, "
        "files_uploaded) VALUES (?, 'Planner', 12.0, 'EUR', 'draft', 1)",
        (product_id,)).lastrowid
    conn.commit()
    with pytest.raises(PermissionError):
        publication.mark_listing_published(conn, listing_id)
    product_types.add_license_evidence(
        conn, product_id, source="vlastní tvorba", license_name="vlastní",
        proof_path="docs/doklad.txt", allowed_use="prodej na Etsy",
        covered_assets=["planner.pdf"])
    with pytest.raises(PermissionError):  # stále chybí schválení publikace
        publication.mark_listing_published(conn, listing_id)
    pub_id = audit.request_approval(
        conn, approval_type="publication", entity_type="listings",
        entity_id=listing_id)
    audit.decide_approval(conn, pub_id, decision="approved", authority=audit.owner_authority())
    published = publication.mark_listing_published(conn, listing_id)
    assert published["state"] == "published"

    # Měření: import objednávky a návštěvnosti je idempotentní.
    order = [{"receipt_id": 1, "order_date": "2026-12-12", "currency": "EUR",
              "gross_amount": 12.0,
              "items": [{"etsy_listing_id": None, "sku": "SP-261212-001-S",
                         "quantity": 1, "price": 12.0}]}]
    analytics.import_orders(conn, order)
    analytics.import_orders(conn, order)
    traffic = [{"listing_id": listing_id, "period_start": "2026-12-01",
                "period_end": "2026-12-31", "visits": 100, "views": 150}]
    analytics.import_traffic(conn, traffic, source="test")
    analytics.import_traffic(conn, traffic, source="test")
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
    kpi = analytics.kpi_dashboard(conn, "2026-12-01", "2026-12-31")
    assert kpi["orders"] == 1


def test_migrace_z_v1_na_aktualni_se_zalohou_a_datami(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path, migrations=db.MIGRATIONS[:1])
    conn = db.connect(path)
    conn.execute("INSERT INTO products (sku, name) VALUES ('SP-1', 'A')")
    conn.commit()
    conn.close()
    result = db.migrate(path)
    assert result["backup_path"] is not None
    assert Path(result["backup_path"]).exists()
    conn = db.connect(path)
    assert db.current_version(conn) == db.MIGRATIONS[-1][0]
    assert conn.execute("SELECT name FROM products").fetchone()[0] == "A"
    conn.close()


def test_zadne_tajemstvi_v_sledovanych_souborech():
    pattern = re.compile(
        r"(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|"
        r"-----BEGIN (RSA |EC )?PRIVATE KEY-----)")
    offenders = []
    for folder in ("manager", "gui", "automation", "src", "docs"):
        for path in (ROOT / folder).rglob("*"):
            if path.is_file() and path.suffix in (".py", ".md", ".json", ".html"):
                if pattern.search(path.read_text(encoding="utf-8", errors="ignore")):
                    offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []
