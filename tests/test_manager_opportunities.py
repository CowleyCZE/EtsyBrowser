"""Offline testy Opportunity Engine (body 29–36)."""

import pytest

from manager import audit, db, opportunities as opp


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    yield connection
    connection.close()


# Bod 29: klíčová slova
def test_klicove_slovo_namerene_vyzaduje_zdroj_a_datum(conn):
    with pytest.raises(ValueError):
        opp.add_keyword(conn, term="budget planner", search_volume=1200,
                        info_type="measured")
    keyword_id = opp.add_keyword(
        conn, term="budget planner", language="en", country="DE",
        search_volume=1200, competition=340, source="Etsy Marketplace Insights",
        period="30 dní", measured_at="2026-12-12", info_type="measured")
    rows = opp.list_keywords(conn)
    assert rows[0]["id"] == keyword_id
    assert rows[0]["search_volume"] == 1200
    # Idempotence: stejné měření nevytvoří duplicitu.
    again = opp.add_keyword(
        conn, term="budget planner", language="en", country="DE",
        search_volume=1300, competition=340, source="Etsy Marketplace Insights",
        period="30 dní", measured_at="2026-12-12", info_type="measured")
    assert again == keyword_id
    assert len(opp.list_keywords(conn)) == 1
    assert opp.list_keywords(conn)[0]["search_volume"] == 1300


def test_klicove_slovo_bez_dat_je_neznamy_a_crud(conn):
    keyword_id = opp.add_keyword(conn, term="wildflower wedding")
    assert opp.list_keywords(conn)[0]["info_type"] == "unknown"
    with pytest.raises(ValueError):
        opp.update_keyword(conn, keyword_id, search_volume=10)  # bez zdroje/data
    opp.update_keyword(conn, keyword_id, category="wedding")
    assert opp.list_keywords(conn)[0]["category"] == "wedding"
    # Smazání vyžaduje schválení majitele (brána deletion).
    with pytest.raises(PermissionError):
        opp.delete_keyword(conn, keyword_id)
    approval_id = audit.request_approval(
        conn, approval_type="deletion", entity_type="keywords",
        entity_id=keyword_id)
    audit.decide_approval(conn, approval_id, decision="approved", authority=audit.owner_authority())
    opp.delete_keyword(conn, keyword_id, approval_id=approval_id)
    assert opp.list_keywords(conn) == []


# Bod 30: niky a vazby
def test_nika_vazby_na_slova_a_vyzkumy(conn):
    niche_id = opp.add_niche(conn, name="budget planners DE", country="DE",
                             language="de", category="pdf_planner")
    keyword_id = opp.add_keyword(conn, term="budget planer", language="de", country="DE")
    opp.link_keyword_to_niche(conn, keyword_id, niche_id)
    cursor = conn.execute(
        "INSERT INTO research_runs (query, source, run_at) VALUES (?, ?, ?)",
        ("budget planner", "file_import", "2026-12-12 10:00:00"))
    conn.commit()
    opp.link_research_run_to_niche(conn, cursor.lastrowid, niche_id)
    detail = opp.niche_detail(conn, niche_id)
    assert [k["term"] for k in detail["keywords"]] == ["budget planer"]
    assert len(detail["research_runs"]) == 1


# Bod 31: snapshoty konkurence
def _listing(price_amount, snapshot_shop="PlannerShop"):
    return {
        "listing_id": 123,
        "title": "Budget Planner Printable",
        "url": "https://www.etsy.com/listing/123",
        "price": {"amount": price_amount, "divisor": 100, "currency_code": "EUR"},
        "num_reviews": 42,
        "tags": ["budget planner", "printable"],
        "shop_name": snapshot_shop,
    }


def test_snapshoty_konkurence_a_historie_ceny(conn):
    first = opp.import_competitor_snapshots(
        conn, {"listings": [_listing(990)]}, snapshot_at="2026-12-01")
    assert first == {"created": 1, "skipped": 0, "competitors": 1}
    # Opakovaný import téhož snapshotu je idempotentní.
    again = opp.import_competitor_snapshots(
        conn, [_listing(990)], snapshot_at="2026-12-01")
    assert again["created"] == 0 and again["skipped"] == 1
    # Nový snapshot založí historický záznam s novou cenou.
    opp.import_competitor_snapshots(conn, [_listing(790)], snapshot_at="2026-12-12")
    history = opp.competitor_price_history(conn, "https://www.etsy.com/listing/123")
    assert [h["price"] for h in history] == [9.9, 7.9]
    assert history[0]["shop_name"] == "PlannerShop"
    assert history[0]["reviews_count"] == 42


# Bod 32: bodovací model
def test_skore_100_bodu_s_podklady(conn):
    idea_id = opp.create_idea(conn, title="Testovací příležitost")
    result = opp.score_idea(conn, idea_id, {
        "demand": {"points": 20, "evidence": "hledanost 1200/30 dní",
                   "info_type": "measured"},
        "competition": 15, "profit": 16, "trend": 10,
        "differentiation": 12, "effort": 4,
    })
    assert result["total"] == 77
    assert result["band"] == "druhá vlna"
    assert result["unknown"] == []
    row = conn.execute(
        "SELECT score_total, score_evidence FROM product_ideas WHERE id = ?",
        (idea_id,)).fetchone()
    assert row[0] == 77 and "hledanost" in row[1]
    with pytest.raises(ValueError):
        opp.score_idea(conn, idea_id, {"demand": 26})  # nad váhu složky


def test_skore_neznamy_vstup_nema_celkove_skore(conn):
    idea_id = opp.create_idea(conn, title="Bez dat")
    result = opp.score_idea(conn, idea_id, {"demand": None, "competition": 10})
    assert result["total"] is None
    assert set(result["unknown"]) == {
        "demand", "profit", "trend", "differentiation", "effort"}
    assert result["band"] == "chybí data"


# Body 33–34: fronta a brána výroby
def test_fronta_serazena_podle_skore_a_brana_vyroby(conn):
    low = opp.create_idea(conn, title="Slabá")
    high = opp.create_idea(conn, title="Silná")
    unknown = opp.create_idea(conn, title="Neznámá")
    full = {name: weight // 2 for name, weight in opp.SCORE_WEIGHTS.items()}
    opp.score_idea(conn, low, full)
    opp.score_idea(conn, high, {name: weight for name, weight in opp.SCORE_WEIGHTS.items()})
    opp.score_idea(conn, unknown, {})
    queue = opp.list_opportunity_queue(conn)
    assert [i["title"] for i in queue] == ["Silná", "Slabá", "Neznámá"]
    assert queue[-1]["score_total"] is None

    # Bez schválení majitele výroba neběží a stav se nemění.
    with pytest.raises(PermissionError):
        opp.transition_idea_to_production(conn, high)
    status = conn.execute(
        "SELECT status FROM product_ideas WHERE id = ?", (high,)).fetchone()[0]
    assert status == "idea"

    approval_id = audit.request_approval(
        conn, approval_type="production", entity_type="product_ideas", entity_id=high)
    audit.decide_approval(conn, approval_id, decision="approved", authority=audit.owner_authority())
    result = opp.transition_idea_to_production(conn, high)
    assert result["created"] is True
    status = conn.execute(
        "SELECT status FROM product_ideas WHERE id = ?", (high,)).fetchone()[0]
    assert status == "in_production"
    # Opakovaný převod nevytvoří druhou úlohu.
    assert opp.transition_idea_to_production(conn, high)["created"] is False


# Bod 35: AI doporučení
def test_ai_doporuceni_bez_podkladu_je_hypoteza(conn):
    rec_id = opp.add_ai_recommendation(
        conn, recommendation="Zkusit německou lokalizaci", area="seo",
        info_type="measured", confidence=0.4)
    row = conn.execute(
        "SELECT info_type, confidence FROM ai_recommendations WHERE id = ?",
        (rec_id,)).fetchone()
    assert row[0] == "hypothesis"  # bez podkladů nelze tvrdit měření
    assert row[1] == 0.4
    with pytest.raises(ValueError):
        opp.add_ai_recommendation(conn, recommendation="x", confidence=2)


# Bod 36: čtyři testovací produkty
def test_seed_testovacich_produktu_bez_vymyslenych_dat(conn):
    result = opp.seed_test_product_ideas(conn)
    assert len(result["created"]) == 4
    queue = opp.list_opportunity_queue(conn)
    titles = {i["title"] for i in queue}
    assert titles == {
        "European Budget Planner 2027", "Wedding Planner Bundle",
        "Small Business Manager", "Wildflower Wedding Canva Kit"}
    for item in queue:
        assert item["score_total"] is None
        assert set(item["unknown"]) == set(opp.SCORE_WEIGHTS)
    # Idempotence: druhý seed nic nevytvoří.
    again = opp.seed_test_product_ideas(conn)
    assert again["created"] == [] and len(again["existing"]) == 4


# --- Opravy: brány a validace ---

def test_create_idea_nesmi_zalozit_in_production(conn):
    with pytest.raises(PermissionError):
        opp.create_idea(conn, title="Rovnou do výroby", status="in_production")
    assert opp.list_opportunity_queue(conn) == []


def test_update_keyword_validace(conn):
    keyword_id = opp.add_keyword(conn, term="wildflower wedding")
    for fields in ({"term": "  "}, {"term": ""},
                   {"search_volume": -1, "source": "x",
                    "measured_at": "2026-12-12"},
                   {"competition": float("nan"), "source": "x",
                    "measured_at": "2026-12-12"},
                   {"neznamy_sloupec": 1}):
        with pytest.raises(ValueError):
            opp.update_keyword(conn, keyword_id, **fields)
    assert opp.list_keywords(conn)[0]["term"] == "wildflower wedding"


def test_delete_keyword_vyzaduje_schvaleni_a_audit(conn):
    keyword_id = opp.add_keyword(conn, term="ke smazání")
    with pytest.raises(PermissionError):
        opp.delete_keyword(conn, keyword_id)
    assert len(opp.list_keywords(conn)) == 1
    approval_id = audit.request_approval(
        conn, approval_type="deletion", entity_type="keywords",
        entity_id=keyword_id)
    audit.decide_approval(conn, approval_id, decision="approved", authority=audit.owner_authority())
    opp.delete_keyword(conn, keyword_id)
    assert opp.list_keywords(conn) == []
    log = conn.execute(
        "SELECT field, old_value, approval_id FROM change_log "
        "WHERE entity_type = 'keywords' AND field = 'deleted'").fetchall()
    assert [tuple(r) for r in log] == [("deleted", "ke smazání", approval_id)]


def test_snapshot_mena_velka_pismena_a_zaporna_cena(conn):
    listing = _listing(990)
    listing["price"] = {"amount": 990, "divisor": 100, "currency_code": "eur"}
    report = opp.import_competitor_snapshots(
        conn, [listing], snapshot_at="2026-12-01")
    assert report["created"] == 1
    row = conn.execute("SELECT price, currency FROM competitor_listings").fetchone()
    assert tuple(row) == (9.9, "EUR")
    negative = _listing(-500)
    negative["url"] = "https://www.etsy.com/listing/456"
    report = opp.import_competitor_snapshots(
        conn, [negative], snapshot_at="2026-12-02")
    assert report["created"] == 0 and report["skipped"] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM competitor_listings WHERE price < 0"
    ).fetchone()[0] == 0
