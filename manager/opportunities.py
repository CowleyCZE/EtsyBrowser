"""Opportunity Engine řídicí vrstvy (body 29–36).

Evidence klíčových slov a mikro-nik, snapshoty konkurence, bodovací
model 100 bodů, fronta příležitostí, schvalovací brána výroby a
evidence AI doporučení. Chybějící vstupy se označují jako neznámé —
nikdy se nevymýšlí hledanost, konkurence ani ceny.
"""

from __future__ import annotations

import json
import math
import sqlite3

from manager.text import clean_text as _clean
from manager import audit
from manager.db import INFO_TYPES

SCORE_WEIGHTS = {
    "demand": 25,
    "competition": 20,
    "profit": 20,
    "trend": 15,
    "differentiation": 15,
    "effort": 5,
}
_SCORE_COLUMNS = {name: f"score_{name}" for name in SCORE_WEIGHTS}




def _validate_keyword_numbers(search_volume, competition) -> None:
    for label, value in (("hledanost", search_volume),
                         ("konkurence", competition)):
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or value < 0:
            raise ValueError(
                f"{label} musí být nezáporné konečné číslo, ne {value!r}.")


# --- Bod 29: evidence klíčových slov -------------------------------------

def add_keyword(conn: sqlite3.Connection, *, term: str, language: str = "en",
                country: str | None = None, category: str | None = None,
                search_volume: float | None = None, competition: float | None = None,
                source: str | None = None, period: str | None = None,
                measured_at: str | None = None, info_type: str = "unknown",
                niche_id: int | None = None) -> int:
    """Přidá/aktualizuje klíčové slovo; naměřený údaj vyžaduje zdroj a datum."""
    term = _clean(term)
    if not term:
        raise ValueError("Klíčové slovo nesmí být prázdné.")
    if info_type not in INFO_TYPES:
        raise ValueError(f"Neznámý typ informace: {info_type}")
    _validate_keyword_numbers(search_volume, competition)
    has_measurement = search_volume is not None or competition is not None
    if (info_type == "measured" or has_measurement) and not (_clean(source) and _clean(measured_at)):
        raise ValueError(
            "Naměřený údaj o klíčovém slovu vyžaduje zdroj a datum měření; "
            "bez nich ho lze uložit jen jako neznámý/odhad bez hodnot.")
    existing = conn.execute(
        "SELECT id FROM keywords WHERE lower(term) = lower(?) AND language IS ? "
        "AND country IS ? AND source IS ? AND measured_at IS ?",
        (term, language, country, source, measured_at)).fetchone()
    values = (niche_id, term, language, country, category, search_volume, competition,
              source, period, measured_at, info_type)
    if existing:
        conn.execute(
            "UPDATE keywords SET niche_id = COALESCE(?, niche_id), term = ?, language = ?, "
            "country = ?, category = ?, search_volume = ?, competition = ?, source = ?, "
            "period = ?, measured_at = ?, info_type = ?, updated_at = datetime('now') "
            "WHERE id = ?", (*values, existing[0]))
        conn.commit()
        return existing[0]
    cursor = conn.execute(
        "INSERT INTO keywords (niche_id, term, language, country, category, search_volume, "
        "competition, source, period, measured_at, info_type) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
    conn.commit()
    return cursor.lastrowid


def list_keywords(conn: sqlite3.Connection, *, niche_id: int | None = None) -> list[dict]:
    sql = "SELECT * FROM keywords"
    params: list = []
    if niche_id is not None:
        sql += " WHERE niche_id = ?"
        params.append(niche_id)
    sql += " ORDER BY lower(term), measured_at"
    return [dict(row) for row in conn.execute(sql, params)]


def update_keyword(conn: sqlite3.Connection, keyword_id: int, **fields) -> None:
    """Aktualizuje povolená pole klíčového slova se stejnou validací jako vložení."""
    allowed = ("niche_id", "term", "language", "country", "category", "search_volume",
               "competition", "source", "period", "measured_at", "info_type")
    unknown_fields = set(fields) - set(allowed)
    if unknown_fields:
        raise ValueError(
            f"Neznámá pole klíčového slova: {sorted(unknown_fields)}")
    row = conn.execute("SELECT * FROM keywords WHERE id = ?", (keyword_id,)).fetchone()
    if row is None:
        raise ValueError(f"Klíčové slovo {keyword_id} neexistuje.")
    data = dict(row)
    data.update(fields)
    # Validace přes add_keyword na dočasném záznamu by vytvořila duplicitu;
    # proto se pravidla ověří přímo a pak se zapíše UPDATE.
    data["term"] = _clean(data["term"])
    if not data["term"]:
        raise ValueError("Klíčové slovo nesmí být prázdné.")
    _validate_keyword_numbers(data["search_volume"], data["competition"])
    if data["info_type"] not in INFO_TYPES:
        raise ValueError(f"Neznámý typ informace: {data['info_type']}")
    has_measurement = data["search_volume"] is not None or data["competition"] is not None
    if (data["info_type"] == "measured" or has_measurement) and not (
            _clean(data["source"]) and _clean(data["measured_at"])):
        raise ValueError("Naměřený údaj vyžaduje zdroj a datum měření.")
    assignments = ", ".join(f"{name} = ?" for name in allowed)
    conn.execute(
        f"UPDATE keywords SET {assignments}, updated_at = datetime('now') WHERE id = ?",
        (*[data[name] for name in allowed], keyword_id))
    conn.commit()


def delete_keyword(conn: sqlite3.Connection, keyword_id: int, *,
                   approval_id: int | None = None, actor: str = "owner") -> None:
    """Smaže klíčové slovo jen se schválenou bránou 'deletion' majitele.

    Stejný vzor jako ostatní brány (výroba, změna ceny): bez
    schválení se nic nemaže, schválení lze použít jen jednou
    a smazání se zapíše do change_log. Bez approval_id se použije
    dosud nepoužité schválení pro přesně toto klíčové slovo.
    """
    row = conn.execute("SELECT term FROM keywords WHERE id = ?",
                       (keyword_id,)).fetchone()
    if row is None:
        raise ValueError(f"Klíčové slovo {keyword_id} neexistuje.")
    approval = audit.available_approval(
        conn, approval_type="deletion", entity_type="keywords",
        entity_id=keyword_id, approval_id=approval_id)
    if approval is None:
        raise PermissionError(
            "Klíčové slovo nelze smazat bez platného schválení majitele "
            "(brána mazání 'deletion' pro entity_type='keywords'; "
            "expirované/spotřebované schválení nestačí).")
    conn.execute("DELETE FROM keywords WHERE id = ?", (keyword_id,))
    audit.consume_approval(
        conn, approval, actor=actor, entity_type="keywords",
        entity_id=keyword_id, field="deleted", old_value=row[0],
        reason="Smazání klíčového slova po schválení majitele "
               "(brána mazání).")


# --- Bod 30: mikro-niky a vazby ------------------------------------------

def add_niche(conn: sqlite3.Connection, *, name: str, description: str | None = None,
              country: str | None = None, language: str = "en",
              category: str | None = None, status: str = "active") -> int:
    """Přidá/aktualizuje mikro-niku (idempotentně podle názvu, země a jazyka)."""
    name = _clean(name)
    if not name:
        raise ValueError("Název niky nesmí být prázdný.")
    existing = conn.execute(
        "SELECT id FROM niches WHERE lower(name) = lower(?) AND country IS ? AND language IS ?",
        (name, country, language)).fetchone()
    values = (name, description, country, language, category, status)
    if existing:
        conn.execute(
            "UPDATE niches SET name = ?, description = COALESCE(?, description), country = ?, "
            "language = ?, category = COALESCE(?, category), status = ?, "
            "updated_at = datetime('now') WHERE id = ?", (*values, existing[0]))
        conn.commit()
        return existing[0]
    cursor = conn.execute(
        "INSERT INTO niches (name, description, country, language, category, status) "
        "VALUES (?, ?, ?, ?, ?, ?)", values)
    conn.commit()
    return cursor.lastrowid


def link_keyword_to_niche(conn: sqlite3.Connection, keyword_id: int, niche_id: int) -> None:
    cursor = conn.execute(
        "UPDATE keywords SET niche_id = ?, updated_at = datetime('now') WHERE id = ?",
        (niche_id, keyword_id))
    conn.commit()
    if cursor.rowcount == 0:
        raise ValueError(f"Klíčové slovo {keyword_id} neexistuje.")


def link_research_run_to_niche(conn: sqlite3.Connection, research_run_id: int,
                               niche_id: int) -> None:
    cursor = conn.execute(
        "UPDATE research_runs SET niche_id = ? WHERE id = ?", (niche_id, research_run_id))
    conn.commit()
    if cursor.rowcount == 0:
        raise ValueError(f"Výzkumný běh {research_run_id} neexistuje.")


def niche_detail(conn: sqlite3.Connection, niche_id: int) -> dict:
    """Nika včetně klíčových slov, výzkumných běhů a příležitostí."""
    row = conn.execute("SELECT * FROM niches WHERE id = ?", (niche_id,)).fetchone()
    if row is None:
        raise ValueError(f"Nika {niche_id} neexistuje.")
    return {
        "niche": dict(row),
        "keywords": list_keywords(conn, niche_id=niche_id),
        "research_runs": [dict(r) for r in conn.execute(
            "SELECT * FROM research_runs WHERE niche_id = ? ORDER BY run_at", (niche_id,))],
        "product_ideas": [dict(r) for r in conn.execute(
            "SELECT * FROM product_ideas WHERE niche_id = ? "
            "ORDER BY score_total IS NULL, score_total DESC, id", (niche_id,))],
    }


# --- Bod 31: snapshoty konkurence ----------------------------------------

def _listing_price(listing: dict) -> tuple[float | None, str | None]:
    price = listing.get("price")
    if isinstance(price, dict):
        amount = price.get("amount")
        divisor = price.get("divisor") or 100
        try:
            return (float(amount) / float(divisor) if amount is not None else None,
                    price.get("currency_code") or price.get("currency"))
        except (TypeError, ValueError, ZeroDivisionError):
            return None, price.get("currency_code")
    try:
        return (float(price) if price is not None else None,
                listing.get("currency") or listing.get("currency_code"))
    except (TypeError, ValueError):
        return None, listing.get("currency")


def _competitor_id(conn: sqlite3.Connection, listing: dict, snapshot_at: str) -> int:
    shop = listing.get("Shop") or listing.get("shop") or {}
    if isinstance(shop, str):  # exporty někdy nesou jen název obchodu
        shop = {"shop_name": shop}
    shop_name = _clean(listing.get("shop_name") or shop.get("shop_name")
                       or shop.get("name") or "Neznámý obchod")
    shop_url = listing.get("shop_url") or shop.get("url")
    existing = None
    if shop_url:
        existing = conn.execute(
            "SELECT id FROM competitors WHERE url = ?", (shop_url,)).fetchone()
    if existing is None:
        existing = conn.execute(
            "SELECT id FROM competitors WHERE lower(shop_name) = lower(?)",
            (shop_name,)).fetchone()
    if existing:
        conn.execute(
            "UPDATE competitors SET url = COALESCE(?, url), checked_at = ? WHERE id = ?",
            (shop_url, snapshot_at, existing[0]))
        return existing[0]
    cursor = conn.execute(
        "INSERT INTO competitors (shop_name, url, country, checked_at) VALUES (?, ?, ?, ?)",
        (shop_name, shop_url, listing.get("country"), snapshot_at))
    return cursor.lastrowid


def import_competitor_snapshots(conn: sqlite3.Connection, data, *, snapshot_at: str,
                                source: str = "market_research",
                                niche_id: int | None = None) -> dict:
    """Importuje snapshoty konkurenčních listingů z dat market_research.

    Přijímá seznam listingů (formát Etsy API) nebo výzkumný dict s klíčem
    listings/competitor_listings/results. Opakovaný import téhož snapshotu
    nevytvoří duplicitu; nový snapshot_at založí historický záznam.
    """
    if not _clean(snapshot_at):
        raise ValueError("Snapshot konkurence vyžaduje datum pozorování.")
    if isinstance(data, dict):
        listings = (data.get("listings") or data.get("competitor_listings")
                    or data.get("results") or [])
    else:
        listings = data or []
    report = {"created": 0, "skipped": 0, "competitors": 0}
    seen_competitors = set()
    for listing in listings:
        if not isinstance(listing, dict):
            report["skipped"] += 1
            continue
        price, currency = _listing_price(listing)
        currency = _clean(currency).upper() or None
        if price is not None and (not math.isfinite(price) or price < 0):
            # Záporná/neplatná pozorovaná cena se neukládá (zkreslila
            # by tržní referenci); záznam se přeskočí jako nevalidní.
            report["skipped"] += 1
            continue
        competitor_id = _competitor_id(conn, listing, snapshot_at)
        seen_competitors.add(competitor_id)
        url = listing.get("url")
        if not url and listing.get("listing_id"):
            url = f"https://www.etsy.com/listing/{listing['listing_id']}"
        existing = conn.execute(
            "SELECT id FROM competitor_listings WHERE competitor_id = ? AND url IS ? "
            "AND snapshot_at = ?", (competitor_id, url, snapshot_at)).fetchone()
        if existing:
            report["skipped"] += 1
            continue
        reviews = listing.get("num_reviews", listing.get("reviews_count"))
        try:
            reviews = int(reviews) if reviews is not None else None
        except (TypeError, ValueError):
            reviews = None
        if reviews is not None and reviews < 0:
            reviews = None
        tags = listing.get("tags") or []
        conn.execute(
            "INSERT INTO competitor_listings (competitor_id, niche_id, url, title, price, "
            "currency, reviews_count, tags, snapshot_at, source, info_type) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'observation')",
            (competitor_id, niche_id, url, listing.get("title"), price, currency, reviews,
             json.dumps(tags, ensure_ascii=False) if isinstance(tags, list) else str(tags),
             snapshot_at, source))
        report["created"] += 1
    conn.commit()
    report["competitors"] = len(seen_competitors)
    return report


def competitor_price_history(conn: sqlite3.Connection, url: str) -> list[dict]:
    """Historie ceny konkurenčního listingu podle snapshotů."""
    return [dict(row) for row in conn.execute(
        "SELECT cl.snapshot_at, cl.price, cl.currency, cl.reviews_count, c.shop_name "
        "FROM competitor_listings cl JOIN competitors c ON c.id = cl.competitor_id "
        "WHERE cl.url = ? ORDER BY cl.snapshot_at", (url,))]


# --- Body 32–34, 36: příležitosti, skóre, fronta, brána výroby -----------

def create_idea(conn: sqlite3.Connection, *, title: str, niche_id: int | None = None,
                customer: str | None = None, problem: str | None = None,
                solution: str | None = None, package_contents: str | None = None,
                effort_estimate: str | None = None, risks: str | None = None,
                status: str = "idea") -> int:
    """Založí produktovou příležitost (idempotentně podle názvu).

    Stav in_production založit nelze — do výroby vede jen
    transition_idea_to_production se schválením majitele (bod 34).
    """
    title = _clean(title)
    if not title:
        raise ValueError("Název příležitosti nesmí být prázdný.")
    status = _clean(status) or "idea"
    if status == "in_production":
        raise PermissionError(
            "Příležitost nelze založit rovnou ve stavu in_production; "
            "převod do výroby vyžaduje schválení majitele (bod 34).")
    existing = conn.execute(
        "SELECT id FROM product_ideas WHERE lower(title) = lower(?)", (title,)).fetchone()
    if existing:
        return existing[0]
    cursor = conn.execute(
        "INSERT INTO product_ideas (niche_id, title, customer, problem, solution, "
        "package_contents, effort_estimate, risks, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (niche_id, title, customer, problem, solution, package_contents,
         effort_estimate, risks, status))
    conn.commit()
    return cursor.lastrowid


def score_band(total: float | None) -> str:
    """Doporučení podle celkového skóre (dokument systému v2.0, kap. 7.2)."""
    if total is None:
        return "chybí data"
    if total >= 80:
        return "vytvořit/testovat"
    if total >= 65:
        return "druhá vlna"
    if total >= 50:
        return "doplnit výzkum"
    return "zatím vyřadit"


def score_idea(conn: sqlite3.Connection, idea_id: int, components: dict) -> dict:
    """Ohodnotí příležitost modelem 100 bodů s podklady každé složky.

    Složka může být číslo (body), dict {points, evidence, info_type},
    nebo None = neznámý vstup. Při neznámé složce je celkové skóre
    NULL (nečástečný součet by klamal) a složka se zapíše do
    score_unknown; podklady se ukládají do score_evidence (JSON).
    """
    row = conn.execute("SELECT id FROM product_ideas WHERE id = ?", (idea_id,)).fetchone()
    if row is None:
        raise ValueError(f"Příležitost {idea_id} neexistuje.")
    unknown_keys = set(components) - set(SCORE_WEIGHTS)
    if unknown_keys:
        raise ValueError(f"Neznámé složky skóre: {sorted(unknown_keys)}")
    points: dict[str, float | None] = {}
    evidence: dict[str, dict] = {}
    unknown: list[str] = []
    for name, weight in SCORE_WEIGHTS.items():
        raw = components.get(name)
        if raw is None:
            points[name] = None
            unknown.append(name)
            evidence[name] = {"points": None, "weight": weight, "info_type": "unknown",
                              "evidence": None}
            continue
        if isinstance(raw, dict):
            value = raw.get("points")
            info_type = raw.get("info_type", "estimate")
            note = raw.get("evidence")
        else:
            value, info_type, note = raw, "estimate", None
        if value is None:
            points[name] = None
            unknown.append(name)
            evidence[name] = {"points": None, "weight": weight, "info_type": "unknown",
                              "evidence": note}
            continue
        if info_type not in INFO_TYPES:
            raise ValueError(f"Neznámý typ informace u složky {name}: {info_type}")
        value = float(value)
        if not 0 <= value <= weight:
            raise ValueError(f"Složka {name} musí být 0–{weight} bodů, ne {value}.")
        points[name] = value
        evidence[name] = {"points": value, "weight": weight, "info_type": info_type,
                          "evidence": note}
    total = None if unknown else round(sum(points.values()), 2)
    # Pře-skórování mění podklad schválení výroby: dosud platné
    # schválení se zneplatní a majitel musí rozhodnout znovu.
    audit.invalidate_approvals(
        conn, approval_type="production", entity_type="product_ideas",
        entity_id=idea_id,
        reason="Příležitost byla pře-skórována po schválení výroby; "
               "schválení zneplatněno, je potřeba nové rozhodnutí.")
    assignments = ", ".join(f"{_SCORE_COLUMNS[name]} = ?" for name in SCORE_WEIGHTS)
    conn.execute(
        f"UPDATE product_ideas SET {assignments}, score_total = ?, score_evidence = ?, "
        "score_unknown = ?, updated_at = datetime('now') WHERE id = ?",
        (*[points[name] for name in SCORE_WEIGHTS], total,
         json.dumps(evidence, ensure_ascii=False),
         json.dumps(unknown, ensure_ascii=False), idea_id))
    conn.commit()
    return {"idea_id": idea_id, "total": total, "band": score_band(total),
            "points": points, "unknown": unknown, "evidence": evidence}


def list_opportunity_queue(conn: sqlite3.Connection) -> list[dict]:
    """Fronta příležitostí seřazená podle skóre (neznámé skóre na konci)."""
    rows = conn.execute(
        "SELECT i.*, n.name AS niche_name FROM product_ideas i "
        "LEFT JOIN niches n ON n.id = i.niche_id "
        "ORDER BY i.score_total IS NULL, i.score_total DESC, i.id").fetchall()
    queue = []
    for row in rows:
        item = dict(row)
        item["unknown"] = json.loads(item.pop("score_unknown") or "[]")
        item["evidence"] = json.loads(item.pop("score_evidence") or "{}")
        item["band"] = score_band(item["score_total"])
        item["production_approved"] = audit.has_approval(
            conn, approval_type="production", entity_type="product_ideas",
            entity_id=item["id"])
        queue.append(item)
    return queue


def transition_idea_to_production(conn: sqlite3.Connection, idea_id: int,
                                  *, actor: str = "ai") -> dict:
    """Převede příležitost do výroby jen se schválením majitele (bod 34).

    Bez schválené brány 'production' akci odmítne a stav nemění.
    Se schválením nastaví stav in_production a založí úlohu výroby
    (idempotentně — opakování nevytvoří druhou úlohu).
    """
    row = conn.execute(
        "SELECT status FROM product_ideas WHERE id = ?", (idea_id,)).fetchone()
    if row is None:
        raise ValueError(f"Příležitost {idea_id} neexistuje.")
    existing_job = conn.execute(
        "SELECT id FROM jobs WHERE idea_id = ? AND job_type = 'production' "
        "AND status IN ('pending', 'running') ORDER BY id LIMIT 1", (idea_id,)).fetchone()
    if existing_job:
        # Idempotentní opakování téhož převodu: běžící úloha už
        # schválení spotřebovala, nové se nevyžaduje. Po dokončení
        # úlohy další převod vyžaduje nové schválení.
        return {"idea_id": idea_id, "job_id": existing_job[0], "created": False}
    approval_id = audit.available_approval(
        conn, approval_type="production", entity_type="product_ideas",
        entity_id=idea_id)
    if approval_id is None:
        raise PermissionError(
            "Příležitost nelze převést do výroby bez platného schválení "
            "majitele (brána výroby, bod 34; expirované/spotřebované "
            "schválení nestačí).")
    conn.execute(
        "UPDATE product_ideas SET status = 'in_production', updated_at = datetime('now') "
        "WHERE id = ?", (idea_id,))
    cursor = conn.execute(
        "INSERT INTO jobs (idea_id, job_type, status) VALUES (?, 'production', 'pending')",
        (idea_id,))
    job_id = cursor.lastrowid
    audit.consume_approval(
        conn, approval_id, actor=actor, entity_type="product_ideas",
        entity_id=idea_id, field="status", old_value=row[0],
        new_value="in_production",
        reason="Převod do výroby po schválení majitele (bod 34).")
    return {"idea_id": idea_id, "job_id": job_id, "created": True}


# --- Bod 35: evidence AI doporučení ---------------------------------------

def add_ai_recommendation(conn: sqlite3.Connection, *, recommendation: str,
                          area: str | None = None, entity_type: str | None = None,
                          entity_id: int | None = None, evidence: str | None = None,
                          assumptions: str | None = None, confidence: float | None = None,
                          info_type: str = "hypothesis") -> int:
    """Zapíše AI doporučení; bez podkladů se vždy označí jako hypotéza."""
    recommendation = _clean(recommendation)
    if not recommendation:
        raise ValueError("Doporučení nesmí být prázdné.")
    if info_type not in INFO_TYPES:
        raise ValueError(f"Neznámý typ informace: {info_type}")
    if confidence is not None and not 0 <= confidence <= 1:
        raise ValueError("Míra jistoty musí být 0–1.")
    if not _clean(evidence):
        info_type = "hypothesis"
    cursor = conn.execute(
        "INSERT INTO ai_recommendations (entity_type, entity_id, area, recommendation, "
        "evidence, assumptions, confidence, info_type) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (entity_type, entity_id, area, recommendation, evidence, assumptions,
         confidence, info_type))
    conn.commit()
    return cursor.lastrowid


def list_ai_recommendations(conn: sqlite3.Connection, *,
                            entity_type: str | None = None,
                            entity_id: int | None = None,
                            limit: int | None = None) -> list[dict]:
    sql = "SELECT * FROM ai_recommendations WHERE 1=1"
    params: list = []
    if entity_type is not None:
        sql += " AND entity_type = ?"
        params.append(entity_type)
    if entity_id is not None:
        sql += " AND entity_id = ?"
        params.append(entity_id)
    sql += " ORDER BY id DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return [dict(row) for row in conn.execute(sql, params)]


# --- Bod 36: čtyři testovací produkty ze specifikace v1.0 ----------------

TEST_PRODUCT_IDEAS = (
    ("European Budget Planner 2027", "pdf_planner",
     "Evropští zákazníci plánující osobní rozpočet",
     "Přehledný roční rozpočet v evropských formátech"),
    ("Wedding Planner Bundle", "pdf_planner",
     "Páry plánující svatbu",
     "Kompletní plánování svatby na jednom místě"),
    ("Small Business Manager", "template",
     "Malí podnikatelé a živnostníci",
     "Evidence zakázek, faktur a úkolů malého podnikání"),
    ("Wildflower Wedding Canva Kit", "template",
     "Páry a svatební koordinátoři",
     "Editovatelné svatební tiskoviny s lučním motivem"),
)


def seed_test_product_ideas(conn: sqlite3.Connection) -> dict:
    """Zařadí 4 testovací produkty do fronty ke skórování (bod 36).

    Bez naměřených dat jsou všechny složky skóre neznámé; hledanost,
    konkurence ani ceny se nevymýšlí. Idempotentní podle názvu.
    """
    created, existing = [], []
    for title, category, customer, problem in TEST_PRODUCT_IDEAS:
        niche_id = add_niche(conn, name=title, country="Europe", language="en",
                             category=category)
        before = conn.execute(
            "SELECT id FROM product_ideas WHERE lower(title) = lower(?)", (title,)).fetchone()
        idea_id = create_idea(
            conn, title=title, niche_id=niche_id, customer=customer, problem=problem,
            risks="Chybí naměřená data o hledanosti, konkurenci a cenách; "
                  "před výrobou doplnit výzkum a skóre.")
        if before:
            existing.append(idea_id)
        else:
            created.append(idea_id)
            score_idea(conn, idea_id, {name: None for name in SCORE_WEIGHTS})
    return {"created": created, "existing": existing}
