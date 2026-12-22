"""Offline testy Etapy 6: nové typy produktů, lokalizace, verze (51–56)."""

import pytest

from manager import audit, db, opportunities, product_types


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    # Bod 96: proof soubory musí existovat.
    proof_dir = tmp_path / "docs" / "licence"
    proof_dir.mkdir(parents=True)
    (proof_dir / "doklad.txt").write_text("doklad", encoding="utf-8")
    (proof_dir / "prvek-1.txt").write_text("doklad", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    yield connection
    connection.close()


def _product(conn, sku="SP-261212-001-S", name="Test"):
    cursor = conn.execute(
        "INSERT INTO products (sku, name) VALUES (?, ?)", (sku, name))
    conn.commit()
    return cursor.lastrowid


def _complete_all(conn, checklist_id):
    for item in product_types.readiness(conn, checklist_id)["items"]:
        product_types.complete_item(
            conn, checklist_id, item["item_key"], evidence="offline důkaz")


def _license(conn, product_id):
    product_types.add_license_evidence(
        conn, product_id, source="vlastní tvorba", license_name="vlastní dílo",
        proof_path="docs/licence/doklad.txt", allowed_use="komerční prodej na Etsy",
        covered_assets=["final.pdf"])


def test_pdf_planner_flow_research_score_approval_production_qc(conn):
    # Bod 51: tok výzkum → skóre → schválení → výroba → kontrola kvality.
    idea_id = opportunities.create_idea(conn, title="European Budget Planner 2027")
    scored = opportunities.score_idea(conn, idea_id, {
        "demand": 20, "competition": 15, "profit": 15,
        "trend": 10, "differentiation": 10, "effort": 4})
    assert scored["total"] == 74
    with pytest.raises(PermissionError):
        opportunities.transition_idea_to_production(conn, idea_id)
    approval_id = audit.request_approval(
        conn, approval_type="production", entity_type="product_ideas",
        entity_id=idea_id)
    audit.decide_approval(conn, approval_id, decision="approved", authority=audit.owner_authority())
    assert opportunities.transition_idea_to_production(conn, idea_id)["created"]

    product_id = _product(conn, name="Budget Planner")
    checklist_id = product_types.create_checklist(conn, product_id, "pdf_planner")
    assert product_types.create_checklist(conn, product_id, "pdf_planner") == checklist_id
    with pytest.raises(PermissionError):
        product_types.mark_ready(conn, checklist_id)
    _complete_all(conn, checklist_id)
    # Odškrtnutá položka 'license' nestačí: chybí evidence v licenses_assets.
    state = product_types.readiness(conn, checklist_id)
    assert not state["ready"]
    assert any("licenses_assets" in b for b in state["blockers"])
    with pytest.raises(PermissionError):
        product_types.mark_ready(conn, checklist_id)
    _license(conn, product_id)
    state = product_types.mark_ready(conn, checklist_id)
    assert state["ready"] and state["status"] == "ready"
    row = conn.execute(
        "SELECT product_type, production_status FROM products WHERE id = ?",
        (product_id,)).fetchone()
    assert tuple(row) == ("pdf_planner", "ready")


def test_canva_broken_access_link_blocks_readiness(conn):
    product_id = _product(conn)
    checklist_id = product_types.create_checklist(conn, product_id, "canva_template")
    _complete_all(conn, checklist_id)
    assert not product_types.readiness(conn, checklist_id)["ready"]  # bez odkazu
    product_types.record_access_link(
        conn, checklist_id, "https://example.invalid/sablona",
        ok=False, checked_at="2026-12-12", note="Odkaz vrací chybu.")
    state = product_types.readiness(conn, checklist_id)
    assert not state["ready"] and any("není funkční" in b for b in state["blockers"])
    with pytest.raises(PermissionError):
        product_types.mark_ready(conn, checklist_id)
    product_types.record_access_link(
        conn, checklist_id, "https://example.invalid/sablona-2",
        ok=True, checked_at="2026-12-12")
    # Ani šablona není ready bez skutečné licenční evidence.
    assert not product_types.readiness(conn, checklist_id)["ready"]
    _license(conn, product_id)
    assert product_types.mark_ready(conn, checklist_id)["ready"]


def test_graphic_elements_without_license_cannot_be_ready(conn):
    product_id = _product(conn)
    checklist_id = product_types.create_checklist(conn, product_id, "graphic_elements")
    _complete_all(conn, checklist_id)
    state = product_types.readiness(conn, checklist_id)
    assert not state["ready"]
    assert any("licenční evidence" in b for b in state["blockers"])
    with pytest.raises(PermissionError):
        product_types.mark_ready(conn, checklist_id)
    with pytest.raises(ValueError):  # neúplná evidence nevznikne
        product_types.add_license_evidence(
            conn, product_id, source="vlastní tvorba", license_name="",
            proof_path="", allowed_use="prodej")
    product_types.add_license_evidence(
        conn, product_id, source="vlastní tvorba", license_name="vlastní dílo",
        proof_path="docs/licence/prvek-1.txt", allowed_use="komerční prodej na Etsy",
        covered_assets=["prvek-1.png"])
    assert product_types.mark_ready(conn, checklist_id)["ready"]


def test_localization_gates(conn):
    product_id = _product(conn)
    cursor = conn.execute(
        "INSERT INTO listings (product_id, title, description, tags, language, "
        "price, currency) VALUES (?, 'Planner', 'Desc', 'a,b', 'en', 9.0, 'EUR')",
        (product_id,))
    conn.commit()
    listing_id = cursor.lastrowid
    de_id = product_types.create_localization(
        conn, listing_id, "de", title="Planer", description="Beschreibung", tags="a,b")
    with pytest.raises(PermissionError):  # bez lidské kontroly
        product_types.approve_localization(conn, de_id)
    product_types.record_human_review(
        conn, de_id, reviewed_by="owner",
        economics_note="Čistý příspěvek spočítán kalkulátorem bodu 38.")
    assert product_types.approve_localization(conn, de_id)["status"] == "approved"
    # Bod 55: fr/nl bez podkladu o poptávce se nezaloží.
    with pytest.raises(ValueError):
        product_types.create_localization(
            conn, listing_id, "fr", title="Planificateur",
            description="Description", tags="a")
    fr_id = product_types.create_localization(
        conn, listing_id, "fr", title="Planificateur", description="Description",
        tags="a", demand_evidence="Traffic_Analytics 2026-11: návštěvy z FR (zdroj export).")
    assert fr_id
    # Regionální varianta se normalizuje na primární subtag: fr-CA = fr,
    # takže brána poptávky platí i pro ni (nl-BE bez podkladu neprojde)
    # a záznam je tentýž jako pro 'fr'.
    with pytest.raises(ValueError, match="poptávce"):
        product_types.create_localization(
            conn, listing_id, "nl-BE", title="Planner",
            description="Beschrijving", tags="a")
    same_id = product_types.create_localization(
        conn, listing_id, "FR_ca", title="Planificateur",
        description="Description", tags="a")
    assert same_id == fr_id  # uložený podklad o poptávce zůstává
    language = conn.execute(
        "SELECT language FROM listing_localizations WHERE id = ?",
        (fr_id,)).fetchone()[0]
    assert language == "fr"
    # Whitelist jazyků a neprázdné tagy.
    with pytest.raises(ValueError, match="Nepodporovaný jazyk"):
        product_types.create_localization(
            conn, listing_id, "xx", title="T", description="D", tags="a")
    with pytest.raises(ValueError, match="Tagy"):
        product_types.create_localization(
            conn, listing_id, "de", title="Planer", description="Beschreibung",
            tags=" , ")


def test_listing_versions_and_restore(conn):
    product_id = _product(conn)
    cursor = conn.execute(
        "INSERT INTO listings (product_id, title, description, tags, language, "
        "price, currency) VALUES (?, 'Old', 'Desc', 'a', 'en', 9.0, 'EUR')",
        (product_id,))
    conn.commit()
    listing_id = cursor.lastrowid
    updated = product_types.update_listing_versioned(
        conn, listing_id, reason="Nový název po výzkumu.", title="New")
    assert updated["version"] == 2 and updated["title"] == "New"
    versions = product_types.list_listing_versions(conn, listing_id)
    assert [(v["version"], v["title"]) for v in versions] == [(1, "Old"), (2, "New")]
    restored = product_types.restore_listing_version(conn, listing_id, 1)
    assert restored["version"] == 3 and restored["title"] == "Old"
    assert restored["price"] == 9.0
    assert len(product_types.list_listing_versions(conn, listing_id)) == 3
    log = conn.execute(
        "SELECT COUNT(*) FROM change_log WHERE entity_type = 'listings' "
        "AND entity_id = ? AND field = 'version'", (listing_id,)).fetchone()[0]
    assert log == 2


def test_versioned_update_cannot_change_price_or_currency(conn):
    product_id = _product(conn)
    cursor = conn.execute(
        "INSERT INTO listings (product_id, title, description, tags, language, "
        "price, currency) VALUES (?, 'Old', 'Desc', 'a', 'en', 9.0, 'EUR')",
        (product_id,))
    conn.commit()
    listing_id = cursor.lastrowid
    # Cena/měna patří bráně price_change, verzování je odmítne beze změny.
    with pytest.raises(PermissionError, match="price_change"):
        product_types.update_listing_versioned(
            conn, listing_id, reason="Zdražení.", price=11.0)
    with pytest.raises(PermissionError, match="price_change"):
        product_types.update_listing_versioned(
            conn, listing_id, reason="Jiná měna.", currency="USD")
    with pytest.raises(ValueError, match="záporná"):
        product_types.update_listing_versioned(
            conn, listing_id, reason="Záporná cena.", price=-1.0)
    with pytest.raises(ValueError, match="prázdný"):
        product_types.update_listing_versioned(
            conn, listing_id, reason="Prázdný název.", title="  ")
    row = conn.execute(
        "SELECT title, price, currency, version FROM listings WHERE id = ?",
        (listing_id,)).fetchone()
    assert tuple(row) == ("Old", 9.0, "EUR", 1)
    # Návrat na starší verzi obnoví obsah, ale současnou cenu ponechá:
    # cena se mezitím změnila schválenou cestou (simulace přímým zápisem).
    product_types.update_listing_versioned(
        conn, listing_id, reason="Nový název.", title="New")
    conn.execute("UPDATE listings SET price = 11.0, currency = 'EUR' WHERE id = ?",
                 (listing_id,))
    conn.commit()
    restored = product_types.restore_listing_version(conn, listing_id, 1)
    assert restored["title"] == "Old"
    assert restored["price"] == 11.0  # ne 9.0 ze snímku verze 1
    assert restored["currency"] == "EUR"
    # Snímek bez jazyka (starší listing) návrat na verzi nezablokuje.
    cursor = conn.execute(
        "INSERT INTO listings (product_id, title, description, tags, price, "
        "currency) VALUES (?, 'Bez jazyka', 'Desc', 'a', 9.0, 'EUR')",
        (product_id,))
    conn.commit()
    legacy_id = cursor.lastrowid
    product_types.update_listing_versioned(
        conn, legacy_id, reason="Nový název.", title="Nový")
    assert product_types.restore_listing_version(
        conn, legacy_id, 1)["title"] == "Bez jazyka"
