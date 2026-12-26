"""MCP nástroje manager zápisů (body 115, 125 a 126): příležitosti, plánování, ceny,
analytika, checklisty, licenční evidence, lokalizace, verze a vazby
listingů, ověření záloh a obnova databáze.

Modul importuje ``service_layer`` na svém konci a registruje nástroje
z ``TOOLS_115`` (risk třídy ``RISK_115``, dvoufázové potvrzení
``CONFIRM_115``, síťové nástroje ``OPEN_WORLD_115`` — žádné, modul
nikdy nevolá síť). Zápisy mají ``dry_run`` (jen validace/plán, nic se
nezapisuje) a ``idempotency_key``; destruktivní nástroje (mazání
klíčového slova, obnova DB) mají ``dry_run=True`` jako výchozí
a živé provedení jen s ``confirm_token`` z dry-runu (bod 110).

Rozhodnutí majitele MCP nevystavuje (stejně jako schvalovací brány):
``approve_localization`` tu záměrně chybí — schválení lokalizace po
lidské kontrole patří majiteli v GUI; přes MCP lze založit návrh
a zaznamenat lidskou kontrolu (``manager_localization_human_review``),
kterou kód nenahrazuje. Cena/měna listingu se verzováním nemění
(brána price_change), heslo šifrované cloud zálohy se přes MCP
neposílá (tajemství nikdy ven ani dovnitř).

Cesty souborů (proof doklady, zálohy, soubor obsahu) musí být uvnitř
povolených kořenů service_layer (bod 102). Licenční evidence přes MCP
navíc vyžaduje existující proof soubor už při zápisu (bod 96),
i když backend zápis před synchronizací dokladu povoluje a existenci
vynucuje až publikační brána.
"""

from __future__ import annotations

import base64
import csv
import io
import math
import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from mcp_server.service_layer import (
    _allowed_roots,
    _connect_existing_db,
    _connect_readonly_db,
    _db_path,
    _validate_allowed_path,
    mcp_tool,
)

# Tabulky, u kterých dry-run ověřuje existenci odkazovaného záznamu.
_REF_TABLES = frozenset({
    "keywords", "niches", "research_runs", "product_ideas", "products",
    "listings", "experiments", "campaigns", "content_items",
    "production_checklists", "listing_localizations",
    "generation_candidates", "generation_batches",
})

_CSV_MAX_CHARS = 2_000_000
_RECORDS_MAX = 5_000
_LISTINGS_MAX = 1_000


@contextmanager
def _write_conn():
    """Spojení na existující DB; commit po úspěchu, rollback při chybě.

    Před zápisem se aplikují čekající migrace schématu, stejně jako
    v zápisových GUI routách. Bez toho by například import snapshotu
    návštěvnosti po aktualizaci kódu selhal na databázi ve starším
    schématu (v9), dokud by majitel ručně neotevřel import v GUI.
    Chybějící/prázdná DB se nezakládá; odmítne ji
    ``_connect_existing_db``. Backend funkce si většinou commitují
    samy; závěrečný commit pokrývá ty, které ho nechávají na
    volajícím (vazby listingů).
    """
    path = Path(_db_path())
    if path.is_file() and path.stat().st_size > 0:
        from manager import db as manager_db

        manager_db.migrate(path)
    conn = _connect_existing_db()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def _read_conn():
    """Read-only spojení; chybějící DB odmítne s návodem (bod 102)."""
    conn = _connect_readonly_db()
    try:
        yield conn
    finally:
        conn.close()


def _plan(action: str, blockers: Optional[List[str]] = None,
          **details: Any) -> dict:
    """Výsledek dry-runu: plán akce, blokery a připravenost."""
    blockers = list(blockers or [])
    return {"dry_run": True, "action": action, "blockers": blockers,
            "ready": not blockers, **details}


def _ref_blockers(refs: List[tuple]) -> List[str]:
    """Blokery pro neexistující odkazy [(tabulka, id, popis), ...].

    Chybějící databáze je blocker plánu, ne výjimka — dry-run má
    vrátit předkontrolu, ne spadnout.
    """
    wanted = [(table, int(ref_id), label) for table, ref_id, label in refs
              if ref_id is not None]
    if not wanted:
        return []
    path = Path(_db_path())
    if not path.is_file() or path.stat().st_size == 0:
        return [f"databáze řídicí vrstvy chybí ({path}); nejdřív "
                "importuj produkty v GUI /manager"]
    blockers = []
    with _read_conn() as conn:
        for table, ref_id, label in wanted:
            if table not in _REF_TABLES:  # jen interní volání
                raise ValueError(f"Neznámá tabulka odkazu: {table}")
            row = conn.execute(
                f"SELECT 1 FROM {table} WHERE id = ?", (ref_id,)).fetchone()
            if row is None:
                blockers.append(f"{label} {ref_id} neexistuje")
    return blockers


def _require_text(value: Optional[str], label: str) -> str:
    """Povinný neprázdný text, jinak ValueError (i v dry-runu)."""
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label} nesmí být prázdné.")
    return text


def _validate_info_type(info_type: str) -> None:
    from manager.db import INFO_TYPES

    if info_type not in INFO_TYPES:
        raise ValueError(
            f"Neznámý typ informace: {info_type!r} "
            f"(povolené: {', '.join(INFO_TYPES)}).")


def _validate_nonnegative(value: Optional[float], label: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value < 0:
        raise ValueError(
            f"{label} musí být nezáporné konečné číslo, ne {value!r}.")


def _validate_iso_date(value: str, label: str) -> str:
    text = _require_text(value, label)
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise ValueError(
            f"{label} musí být datum YYYY-MM-DD, ne {value!r}.") from None
    if parsed.isoformat() != text:
        raise ValueError(f"{label} musí být datum YYYY-MM-DD, ne {value!r}.")
    return text


def _validate_metrics(metrics: Optional[dict], label: str) -> dict:
    if not isinstance(metrics, dict) or not metrics:
        raise ValueError(f"{label} musí být neprázdný slovník metrik.")
    return metrics


def _allowed_file(raw: str, purpose: str) -> Path:
    """Existující soubor uvnitř povolených kořenů, jinak ValueError."""
    _require_text(raw, purpose)
    path = _validate_allowed_path(raw, raw, purpose)
    if not path.is_file():
        raise ValueError(
            f"{purpose} neexistuje na disku: {path}. Soubor nejdřív "
            "ulož do skladu, datové složky projektu nebo složky "
            "databáze (povolené kořeny, bod 102).")
    return path


# ---------------------------------------------------------------------------
# Příležitosti: klíčová slova, niky, ideje, AI doporučení, konkurence
# ---------------------------------------------------------------------------

@mcp_tool("manager_keyword_add")
def manager_keyword_add(term: str, language: str = "en",
                        country: Optional[str] = None,
                        category: Optional[str] = None,
                        search_volume: Optional[float] = None,
                        competition: Optional[float] = None,
                        source: Optional[str] = None,
                        period: Optional[str] = None,
                        measured_at: Optional[str] = None,
                        info_type: str = "unknown",
                        niche_id: Optional[int] = None,
                        dry_run: bool = False,
                        idempotency_key: str = "") -> dict:
    """Přidá/aktualizuje klíčové slovo v evidenci (idempotentně).

    Naměřený údaj (search_volume/competition nebo info_type=measured)
    vyžaduje zdroj a datum měření — hledanost se nevymýšlí. Stejný
    termín/jazyk/země/zdroj/datum existující záznam aktualizuje.
    """
    from manager import opportunities

    _require_text(term, "Klíčové slovo")
    _validate_info_type(info_type)
    _validate_nonnegative(search_volume, "Hledanost")
    _validate_nonnegative(competition, "Konkurence")
    if (info_type == "measured" or search_volume is not None
            or competition is not None) and not (
                str(source or "").strip()
                and str(measured_at or "").strip()):
        raise ValueError(
            "Naměřený údaj vyžaduje zdroj a datum měření; bez nich ho "
            "lze uložit jen jako neznámý/odhad bez hodnot.")
    if dry_run:
        return _plan("keyword_add",
                     _ref_blockers([("niches", niche_id, "Nika")]),
                     term=term, language=language, info_type=info_type,
                     mode="insert_or_update")
    with _write_conn() as conn:
        keyword_id = opportunities.add_keyword(
            conn, term=term, language=language, country=country,
            category=category, search_volume=search_volume,
            competition=competition, source=source, period=period,
            measured_at=measured_at, info_type=info_type,
            niche_id=niche_id)
    return {"keyword_id": keyword_id}


@mcp_tool("manager_keyword_update")
def manager_keyword_update(keyword_id: int, fields: Dict[str, Any],
                           dry_run: bool = False,
                           idempotency_key: str = "") -> dict:
    """Aktualizuje pole klíčového slova (stejná validace jako vložení).

    Povolená pole: niche_id, term, language, country, category,
    search_volume, competition, source, period, measured_at,
    info_type. Neznámé pole akci odmítne.
    """
    from manager import opportunities

    allowed = ("niche_id", "term", "language", "country", "category",
               "search_volume", "competition", "source", "period",
               "measured_at", "info_type")
    if not isinstance(fields, dict) or not fields:
        raise ValueError("fields musí být neprázdný slovník polí.")
    unknown = set(fields) - set(allowed)
    if unknown:
        raise ValueError(f"Neznámá pole klíčového slova: {sorted(unknown)}")
    if dry_run:
        refs = [("keywords", keyword_id, "Klíčové slovo")]
        if fields.get("niche_id") is not None:
            refs.append(("niches", fields["niche_id"], "Nika"))
        return _plan("keyword_update", _ref_blockers(refs),
                     keyword_id=int(keyword_id), fields=sorted(fields))
    with _write_conn() as conn:
        opportunities.update_keyword(conn, int(keyword_id), **fields)
    return {"keyword_id": int(keyword_id), "updated_fields": sorted(fields)}


@mcp_tool("manager_keyword_delete")
def manager_keyword_delete(keyword_id: int, approval_id: Optional[int] = None,
                           dry_run: bool = True, confirm_token: str = "",
                           idempotency_key: str = "") -> dict:
    """Smaže klíčové slovo (D, dvoufázově); jen s bránou mazání majitele.

    dry_run=True (výchozí) ověří existenci a platné schválení
    'deletion' pro toto klíčové slovo (žádost přes
    manager_request_approval, rozhodnutí jen majitel v GUI) a vydá
    confirm_token. Bez schválení mazání odmítne backend i živě.
    """
    from manager import audit, opportunities

    if dry_run:
        blockers = _ref_blockers([("keywords", keyword_id, "Klíčové slovo")])
        term = None
        approval_ok = False
        if not blockers:
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT term FROM keywords WHERE id = ?",
                    (int(keyword_id),)).fetchone()
                term = row[0] if row else None
                available = audit.available_approval(
                    conn, approval_type="deletion",
                    entity_type="keywords", entity_id=int(keyword_id),
                    approval_id=approval_id)
                approval_ok = available is not None
            if not approval_ok:
                blockers.append(
                    "chybí platné schválení mazání majitele (brána "
                    "'deletion' pro entity_type='keywords')")
        return _plan("keyword_delete", blockers,
                     keyword_id=int(keyword_id), term=term,
                     deletion_approval=approval_ok)
    with _write_conn() as conn:
        opportunities.delete_keyword(
            conn, int(keyword_id), approval_id=approval_id,
            actor="mcp_server")
    return {"keyword_id": int(keyword_id), "deleted": True}


@mcp_tool("manager_niche_add")
def manager_niche_add(name: str, description: Optional[str] = None,
                      country: Optional[str] = None, language: str = "en",
                      category: Optional[str] = None, status: str = "active",
                      dry_run: bool = False,
                      idempotency_key: str = "") -> dict:
    """Přidá/aktualizuje mikro-niku (idempotentně podle názvu/země/jazyka)."""
    from manager import opportunities

    _require_text(name, "Název niky")
    if dry_run:
        existing_id = None
        if not _ref_blockers([]) and Path(_db_path()).is_file():
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT id FROM niches WHERE lower(name) = lower(?) "
                    "AND country IS ? AND language IS ?",
                    (name.strip(), country, language)).fetchone()
                existing_id = row[0] if row else None
        return _plan("niche_add", name=name, language=language,
                     mode="update" if existing_id else "insert",
                     existing_niche_id=existing_id)
    with _write_conn() as conn:
        niche_id = opportunities.add_niche(
            conn, name=name, description=description, country=country,
            language=language, category=category, status=status)
    return {"niche_id": niche_id}


@mcp_tool("manager_niche_detail")
def manager_niche_detail(niche_id: int) -> dict:
    """Detail niky: klíčová slova, výzkumné běhy a příležitosti (R)."""
    from manager import opportunities

    with _read_conn() as conn:
        return opportunities.niche_detail(conn, int(niche_id))


@mcp_tool("manager_niche_link_keyword")
def manager_niche_link_keyword(keyword_id: int, niche_id: int,
                               dry_run: bool = False,
                               idempotency_key: str = "") -> dict:
    """Naváže klíčové slovo na niku (přepíše předchozí vazbu)."""
    from manager import opportunities

    if dry_run:
        return _plan("niche_link_keyword", _ref_blockers([
            ("keywords", keyword_id, "Klíčové slovo"),
            ("niches", niche_id, "Nika")]),
            keyword_id=int(keyword_id), niche_id=int(niche_id))
    with _write_conn() as conn:
        opportunities.link_keyword_to_niche(
            conn, int(keyword_id), int(niche_id))
    return {"keyword_id": int(keyword_id), "niche_id": int(niche_id)}


@mcp_tool("manager_niche_link_research")
def manager_niche_link_research(research_run_id: int, niche_id: int,
                                dry_run: bool = False,
                                idempotency_key: str = "") -> dict:
    """Naváže výzkumný běh (research_runs.id) na niku."""
    from manager import opportunities

    if dry_run:
        return _plan("niche_link_research", _ref_blockers([
            ("research_runs", research_run_id, "Výzkumný běh"),
            ("niches", niche_id, "Nika")]),
            research_run_id=int(research_run_id), niche_id=int(niche_id))
    with _write_conn() as conn:
        opportunities.link_research_run_to_niche(
            conn, int(research_run_id), int(niche_id))
    return {"research_run_id": int(research_run_id),
            "niche_id": int(niche_id)}


@mcp_tool("manager_idea_create")
def manager_idea_create(title: str, niche_id: Optional[int] = None,
                        customer: Optional[str] = None,
                        problem: Optional[str] = None,
                        solution: Optional[str] = None,
                        package_contents: Optional[str] = None,
                        effort_estimate: Optional[str] = None,
                        risks: Optional[str] = None,
                        dry_run: bool = False,
                        idempotency_key: str = "") -> dict:
    """Založí produktovou příležitost ve stavu idea (idempotentně dle názvu).

    Stav in_production založit nelze — do výroby vede jen
    manager_transition_idea_to_production se schválením majitele.
    """
    from manager import opportunities

    _require_text(title, "Název příležitosti")
    if dry_run:
        existing_id = None
        if Path(_db_path()).is_file():
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT id FROM product_ideas "
                    "WHERE lower(title) = lower(?)",
                    (title.strip(),)).fetchone()
                existing_id = row[0] if row else None
        return _plan("idea_create",
                     _ref_blockers([("niches", niche_id, "Nika")]),
                     title=title, status="idea",
                     mode="existing" if existing_id else "insert",
                     existing_idea_id=existing_id)
    with _write_conn() as conn:
        idea_id = opportunities.create_idea(
            conn, title=title, niche_id=niche_id, customer=customer,
            problem=problem, solution=solution,
            package_contents=package_contents,
            effort_estimate=effort_estimate, risks=risks)
    return {"idea_id": idea_id, "status": "idea"}


@mcp_tool("manager_idea_score")
def manager_idea_score(idea_id: int, components: Dict[str, Any],
                       dry_run: bool = False,
                       idempotency_key: str = "") -> dict:
    """Ohodnotí příležitost modelem 100 bodů s podklady každé složky.

    Složky demand/competition/profit/trend/differentiation/effort:
    číslo (body), dict {points, evidence, info_type}, nebo None =
    neznámý vstup (celkové skóre pak zůstává neznámé, ne částečný
    součet). Pře-skórování zneplatní dosud platné schválení výroby.
    """
    from manager import opportunities

    if not isinstance(components, dict):
        raise ValueError("components musí být slovník složek skóre.")
    unknown_keys = set(components) - set(opportunities.SCORE_WEIGHTS)
    if unknown_keys:
        raise ValueError(f"Neznámé složky skóre: {sorted(unknown_keys)}")
    points: Dict[str, Optional[float]] = {}
    unknown: List[str] = []
    for name, weight in opportunities.SCORE_WEIGHTS.items():
        raw = components.get(name)
        value = raw.get("points") if isinstance(raw, dict) else raw
        if isinstance(raw, dict) and raw.get("info_type") is not None:
            _validate_info_type(raw["info_type"])
        if value is None:
            points[name] = None
            unknown.append(name)
            continue
        if isinstance(value, bool) \
                or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or not 0 <= value <= weight:
            raise ValueError(
                f"Složka {name} musí být 0–{weight} bodů, ne {value!r}.")
        points[name] = float(value)
    total = None if unknown else round(
        sum(v for v in points.values() if v is not None), 2)
    if dry_run:
        return _plan("idea_score",
                     _ref_blockers([("product_ideas", idea_id,
                                     "Příležitost")]),
                     idea_id=int(idea_id), points=points,
                     unknown=unknown, total=total,
                     band=opportunities.score_band(total),
                     warning="pře-skórování zneplatní platné schválení "
                             "výroby, majitel musí rozhodnout znovu")
    with _write_conn() as conn:
        result = opportunities.score_idea(conn, int(idea_id), components)
    result["warning"] = ("pře-skórování zneplatnilo případné platné "
                         "schválení výroby")
    return result


@mcp_tool("manager_ai_recommendation_add")
def manager_ai_recommendation_add(recommendation: str,
                                  area: Optional[str] = None,
                                  entity_type: Optional[str] = None,
                                  entity_id: Optional[int] = None,
                                  evidence: Optional[str] = None,
                                  assumptions: Optional[str] = None,
                                  confidence: Optional[float] = None,
                                  info_type: str = "hypothesis",
                                  dry_run: bool = False,
                                  idempotency_key: str = "") -> dict:
    """Zapíše AI doporučení; bez podkladů se vždy označí jako hypotéza."""
    from manager import opportunities

    _require_text(recommendation, "Doporučení")
    _validate_info_type(info_type)
    if confidence is not None and not 0 <= confidence <= 1:
        raise ValueError("Míra jistoty musí být 0–1.")
    effective_type = info_type if str(evidence or "").strip() \
        else "hypothesis"
    if dry_run:
        return _plan("ai_recommendation_add", area=area,
                     entity_type=entity_type, entity_id=entity_id,
                     info_type=effective_type)
    with _write_conn() as conn:
        recommendation_id = opportunities.add_ai_recommendation(
            conn, recommendation=recommendation, area=area,
            entity_type=entity_type, entity_id=entity_id,
            evidence=evidence, assumptions=assumptions,
            confidence=confidence, info_type=info_type)
    return {"recommendation_id": recommendation_id,
            "info_type": effective_type}


@mcp_tool("manager_ai_recommendations_list")
def manager_ai_recommendations_list(entity_type: Optional[str] = None,
                                    entity_id: Optional[int] = None,
                                    limit: int = 50) -> dict:
    """Seznam AI doporučení, nejnovější první (R)."""
    from manager import opportunities

    limit = max(1, min(int(limit), 200))
    with _read_conn() as conn:
        rows = opportunities.list_ai_recommendations(
            conn, entity_type=entity_type, entity_id=entity_id,
            limit=limit)
    return {"recommendations": rows, "count": len(rows)}


@mcp_tool("manager_competitor_import")
def manager_competitor_import(listings: List[dict], snapshot_at: str,
                              source: str = "market_research",
                              niche_id: Optional[int] = None,
                              dry_run: bool = False,
                              idempotency_key: str = "") -> dict:
    """Importuje snapshoty konkurenčních listingů (data z výzkumu trhu).

    listings je seznam dictů ve formátu Etsy API/výzkumu (title, url
    nebo listing_id, price, currency, shop_name/Shop, tags…).
    Opakovaný import téhož snapshot_at nevytvoří duplicitu. Žádná
    síť — data dodává volající, ceny se nevymýšlí.
    """
    from manager import opportunities

    _require_text(snapshot_at, "Datum snapshotu (snapshot_at)")
    if not isinstance(listings, list) or len(listings) > _LISTINGS_MAX:
        raise ValueError(
            f"listings musí být seznam nejvýše {_LISTINGS_MAX} záznamů.")
    valid = sum(1 for item in listings if isinstance(item, dict))
    if dry_run:
        return _plan("competitor_import",
                     _ref_blockers([("niches", niche_id, "Nika")]),
                     snapshot_at=snapshot_at, source=source,
                     listings=len(listings), valid_records=valid,
                     invalid_records=len(listings) - valid)
    with _write_conn() as conn:
        report = opportunities.import_competitor_snapshots(
            conn, listings, snapshot_at=snapshot_at, source=source,
            niche_id=niche_id)
    return {"snapshot_at": snapshot_at, **report}


@mcp_tool("manager_competitor_price_history")
def manager_competitor_price_history(url: str) -> dict:
    """Historie pozorované ceny konkurenčního listingu podle URL (R)."""
    from manager import opportunities

    _require_text(url, "URL konkurenčního listingu")
    with _read_conn() as conn:
        rows = opportunities.competitor_price_history(conn, url)
    return {"url": url, "snapshots": rows, "count": len(rows)}


# ---------------------------------------------------------------------------
# Plánování: experimenty, kampaně, obsah, sezónní události
# ---------------------------------------------------------------------------

@mcp_tool("manager_experiment_create")
def manager_experiment_create(hypothesis: str, change_description: str,
                              listing_id: Optional[int] = None,
                              metrics_before: Optional[Dict[str, Any]] = None,
                              starts_at: Optional[str] = None,
                              ends_at: Optional[str] = None,
                              dry_run: bool = False,
                              idempotency_key: str = "") -> dict:
    """Založí experiment s hypotézou a právě jednou změnou.

    listing_id je interní id z DB (listings.id), ne Etsy ID. Bez
    výchozího stavu (metrics_before) experiment nepůjde uzavřít.
    """
    from manager import planning

    _require_text(hypothesis, "Hypotéza experimentu")
    _require_text(change_description, "Popis změny experimentu")
    if metrics_before is not None:
        _validate_metrics(metrics_before, "Výchozí stav")
    if starts_at and ends_at and ends_at < starts_at:
        raise ValueError("Konec experimentu nesmí být před začátkem.")
    if dry_run:
        return _plan("experiment_create",
                     _ref_blockers([("listings", listing_id, "Listing")]),
                     listing_id=listing_id,
                     status="running" if starts_at else "planned",
                     has_baseline=metrics_before is not None)
    with _write_conn() as conn:
        experiment_id = planning.create_experiment(
            conn, hypothesis, change_description, listing_id=listing_id,
            metrics_before=metrics_before, starts_at=starts_at,
            ends_at=ends_at)
    return {"experiment_id": experiment_id,
            "status": "running" if starts_at else "planned"}


@mcp_tool("manager_experiment_baseline")
def manager_experiment_baseline(experiment_id: int,
                                metrics_before: Dict[str, Any],
                                dry_run: bool = False,
                                idempotency_key: str = "") -> dict:
    """Doplní výchozí stav experimentu; u uzavřeného už to nejde."""
    from manager import planning

    _validate_metrics(metrics_before, "Výchozí stav")
    if dry_run:
        blockers = _ref_blockers(
            [("experiments", experiment_id, "Experiment")])
        status = None
        if not blockers:
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT status FROM experiments WHERE id = ?",
                    (int(experiment_id),)).fetchone()
                status = row[0] if row else None
            if status == "closed":
                blockers.append("experiment už je uzavřený")
        return _plan("experiment_baseline", blockers,
                     experiment_id=int(experiment_id), status=status,
                     metrics=sorted(metrics_before))
    with _write_conn() as conn:
        planning.set_experiment_baseline(
            conn, int(experiment_id), metrics_before)
    return {"experiment_id": int(experiment_id), "baseline_set": True}


@mcp_tool("manager_experiment_close")
def manager_experiment_close(experiment_id: int,
                             metrics_after: Dict[str, Any], decision: str,
                             conclusion: Optional[str] = None,
                             ends_at: Optional[str] = None,
                             dry_run: bool = False,
                             idempotency_key: str = "") -> dict:
    """Uzavře experiment rozhodnutím keep/revert/extend/inconclusive.

    Bez výchozího stavu backend uzavření odmítne. Vrací metriky
    před/po a delty číselných metrik přítomných v obou.
    """
    from manager import planning

    _validate_metrics(metrics_after, "Metriky po změně")
    if decision not in planning.DECISIONS:
        raise ValueError(
            f"Rozhodnutí musí být jedno z {planning.DECISIONS}.")
    if dry_run:
        blockers = _ref_blockers(
            [("experiments", experiment_id, "Experiment")])
        status = None
        has_baseline = False
        if not blockers:
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT status, metrics_before FROM experiments "
                    "WHERE id = ?", (int(experiment_id),)).fetchone()
                status, has_baseline = row[0], bool(row[1])
            if status == "closed":
                blockers.append("experiment už je uzavřený")
            if not has_baseline:
                blockers.append(
                    "experiment nemá výchozí stav; nejdřív "
                    "manager_experiment_baseline")
        return _plan("experiment_close", blockers,
                     experiment_id=int(experiment_id), status=status,
                     has_baseline=has_baseline, decision=decision)
    with _write_conn() as conn:
        return planning.close_experiment(
            conn, int(experiment_id), metrics_after, decision,
            conclusion=conclusion, ends_at=ends_at)


@mcp_tool("manager_campaign_create")
def manager_campaign_create(platform: str, name: Optional[str] = None,
                            listing_id: Optional[int] = None,
                            product_id: Optional[int] = None,
                            country: Optional[str] = None,
                            starts_at: Optional[str] = None,
                            ends_at: Optional[str] = None,
                            budget: Optional[float] = None,
                            dry_run: bool = False,
                            idempotency_key: str = "") -> dict:
    """Založí kampaň na platformě (jen evidence, nic se nespouští ven).

    listing_id/product_id jsou interní id z DB. Bez product_id se
    produkt odvodí z listingu.
    """
    from manager import planning

    _require_text(platform, "Platforma kampaně")
    _validate_nonnegative(budget, "Rozpočet kampaně")
    if dry_run:
        return _plan("campaign_create", _ref_blockers([
            ("listings", listing_id, "Listing"),
            ("products", product_id, "Produkt")]),
            platform=platform, listing_id=listing_id,
            product_id=product_id, budget=budget)
    with _write_conn() as conn:
        campaign_id = planning.create_campaign(
            conn, platform, name=name, listing_id=listing_id,
            product_id=product_id, country=country, starts_at=starts_at,
            ends_at=ends_at, budget=budget)
    return {"campaign_id": campaign_id, "platform": platform}


@mcp_tool("manager_content_plan")
def manager_content_plan(listing_id: int, content_type: str,
                         planned_at: Optional[str] = None,
                         campaign_id: Optional[int] = None,
                         channel: Optional[str] = None,
                         text: Optional[str] = None,
                         file_path: Optional[str] = None,
                         dry_run: bool = False,
                         idempotency_key: str = "") -> dict:
    """Naplánuje obsah navázaný na konkrétní listing (interní id z DB).

    Obsah nelze naplánovat na jiný listing, než na jaký je navázaná
    kampaň. file_path musí být existující soubor v povolených
    kořenech; ukládá se jeho absolutní cesta.
    """
    from manager import planning

    _require_text(content_type, "Typ obsahu")
    resolved_file = None
    if file_path:
        resolved_file = str(_allowed_file(file_path, "Soubor obsahu"))
    if dry_run:
        blockers = _ref_blockers([
            ("listings", listing_id, "Listing"),
            ("campaigns", campaign_id, "Kampaň")])
        if campaign_id is not None and not blockers:
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT listing_id FROM campaigns WHERE id = ?",
                    (int(campaign_id),)).fetchone()
            if row and row[0] is not None and row[0] != int(listing_id):
                blockers.append(
                    f"kampaň {campaign_id} je navázaná na listing "
                    f"{row[0]}, ne {listing_id}")
        return _plan("content_plan", blockers,
                     listing_id=int(listing_id),
                     campaign_id=campaign_id, channel=channel,
                     content_type=content_type, file_path=resolved_file)
    with _write_conn() as conn:
        content_id = planning.plan_content(
            conn, int(listing_id), content_type, planned_at=planned_at,
            campaign_id=campaign_id, channel=channel, text=text,
            file_path=resolved_file)
    return {"content_id": content_id, "status": "planned"}


@mcp_tool("manager_content_list")
def manager_content_list(status: Optional[str] = None) -> dict:
    """Plán obsahu včetně listingu, na který odkazuje (R)."""
    from manager import planning

    with _read_conn() as conn:
        rows = planning.list_planned_content(conn, status=status)
    return {"content": rows, "count": len(rows)}


@mcp_tool("manager_content_mark_published")
def manager_content_mark_published(content_id: int,
                                   published_at: Optional[str] = None,
                                   dry_run: bool = False,
                                   idempotency_key: str = "") -> dict:
    """Označí obsah jako publikovaný (jen evidence, nic se neodesílá)."""
    from manager import planning

    if dry_run:
        return _plan("content_mark_published", _ref_blockers(
            [("content_items", content_id, "Obsah")]),
            content_id=int(content_id), published_at=published_at)
    with _write_conn() as conn:
        planning.mark_content_published(
            conn, int(content_id), published_at=published_at)
    return {"content_id": int(content_id), "status": "published"}


@mcp_tool("manager_content_results")
def manager_content_results(content_id: int, source: str,
                            clicks: Optional[int] = None,
                            visits: Optional[int] = None,
                            favorites: Optional[int] = None,
                            orders_count: Optional[int] = None,
                            measured_at: Optional[str] = None,
                            dry_run: bool = False,
                            idempotency_key: str = "") -> dict:
    """Zapíše naměřené výsledky obsahu; zdroj měření je povinný.

    Neuvedené metriky zůstanou neznámé (původní hodnota se nemaže),
    opakovaný zápis se s předchozím slučuje.
    """
    from manager import planning

    _require_text(source, "Zdroj měření výsledků")
    metrics = {"clicks": clicks, "visits": visits,
               "favorites": favorites, "orders_count": orders_count}
    if all(value is None for value in metrics.values()):
        raise ValueError("Zapište aspoň jednu naměřenou metriku.")
    for label, value in metrics.items():
        _validate_nonnegative(value, f"Metrika {label}")
    if dry_run:
        return _plan("content_results", _ref_blockers(
            [("content_items", content_id, "Obsah")]),
            content_id=int(content_id), source=source,
            metrics={k: v for k, v in metrics.items() if v is not None})
    with _write_conn() as conn:
        return planning.record_content_results(
            conn, int(content_id), source, clicks=clicks, visits=visits,
            favorites=favorites, orders_count=orders_count,
            measured_at=measured_at)


@mcp_tool("manager_channel_report")
def manager_channel_report() -> dict:
    """Vyhodnocení kanálů z naměřených výsledků obsahu (R).

    Součty jen z naměřených hodnot; položky bez měření se vykazují
    zvlášť, konverze jen z položek s návštěvami i objednávkami.
    """
    from manager import planning

    with _read_conn() as conn:
        rows = planning.channel_report(conn)
    return {"channels": rows, "count": len(rows)}


@mcp_tool("manager_seasonal_event_add")
def manager_seasonal_event_add(name: str, country: str, event_date: str,
                               category: Optional[str] = None,
                               lead_days_production: int = 45,
                               lead_days_publish: int = 30,
                               source: Optional[str] = None,
                               info_type: str = "observation",
                               notes: Optional[str] = None,
                               dry_run: bool = False,
                               idempotency_key: str = "") -> dict:
    """Přidá sezónní termín do kalendáře země (čtení: manager_seasonal_calendar).

    Předstihy výroby/publikace jsou předpoklad, ne naměřená poptávka.
    """
    from manager import planning

    _require_text(name, "Název sezónní události")
    _require_text(country, "Země sezónní události")
    event_date = _validate_iso_date(event_date, "Datum události")
    _validate_info_type(info_type)
    if lead_days_production < 0 or lead_days_publish < 0:
        raise ValueError("Předstihy nesmí být záporné.")
    if dry_run:
        return _plan("seasonal_event_add", name=name, country=country,
                     event_date=event_date, info_type=info_type)
    with _write_conn() as conn:
        event_id = planning.add_seasonal_event(
            conn, name, country, event_date, category=category,
            lead_days_production=int(lead_days_production),
            lead_days_publish=int(lead_days_publish), source=source,
            info_type=info_type, notes=notes)
    return {"event_id": event_id, "country": country,
            "event_date": event_date}


# ---------------------------------------------------------------------------
# Náklady, sazby poplatků a návrh ceny
# ---------------------------------------------------------------------------

@mcp_tool("manager_cost_add")
def manager_cost_add(cost_type: str, amount: float,
                     product_id: Optional[int] = None,
                     listing_id: Optional[int] = None,
                     currency: str = "EUR",
                     cost_date: Optional[str] = None,
                     source: Optional[str] = None,
                     is_recurring: bool = False,
                     recurrence_period: Optional[str] = None,
                     note: Optional[str] = None,
                     dry_run: bool = False,
                     idempotency_key: str = "") -> dict:
    """Zapíše náklad produktu/listingu (licence, asset, software…).

    product_id/listing_id jsou interní id z DB; aspoň jedno je
    povinné. Čtení evidence: manager_costs.
    """
    from manager import pricing

    if cost_type not in pricing.COST_TYPES:
        raise ValueError(
            f"Neznámý typ nákladu: {cost_type!r} "
            f"(povolené: {', '.join(pricing.COST_TYPES)}).")
    _validate_nonnegative(amount, "Náklad")
    _require_text(currency, "Měna nákladu")
    if cost_date is not None:
        cost_date = _validate_iso_date(cost_date, "Datum nákladu")
    if product_id is None and listing_id is None:
        raise ValueError("Náklad musí patřit produktu, nebo listingu.")
    if is_recurring and not str(recurrence_period or "").strip():
        raise ValueError("Opakovaný náklad musí mít období (např. monthly).")
    if dry_run:
        return _plan("cost_add", _ref_blockers([
            ("products", product_id, "Produkt"),
            ("listings", listing_id, "Listing")]),
            cost_type=cost_type, amount=amount, currency=currency,
            product_id=product_id, listing_id=listing_id)
    with _write_conn() as conn:
        cost_id = pricing.add_cost(
            conn, cost_type=cost_type, amount=amount,
            product_id=product_id, listing_id=listing_id,
            currency=currency, cost_date=cost_date, source=source,
            is_recurring=is_recurring,
            recurrence_period=recurrence_period, note=note)
    return {"cost_id": cost_id, "cost_type": cost_type, "amount": amount,
            "currency": currency.strip().upper()}


@mcp_tool("manager_fee_rate_add")
def manager_fee_rate_add(fee_type: str, country: str, valid_from: str,
                         source: str, currency: str = "EUR",
                         rate_percent: Optional[float] = None,
                         fixed_amount: Optional[float] = None,
                         valid_to: Optional[str] = None,
                         dry_run: bool = False,
                         idempotency_key: str = "") -> dict:
    """Zapíše sazbu poplatku se zdrojem a datem účinnosti (bod 37).

    Sazby se nevymýšlí: source musí uvádět, odkud sazba pochází
    (potvrzení majitele/oficiální stránka), i nulová sazba se
    zapisuje výslovně.
    """
    from manager import pricing

    if fee_type not in pricing.FEE_TYPES:
        raise ValueError(
            f"Neznámý typ poplatku: {fee_type!r} "
            f"(povolené: {', '.join(pricing.FEE_TYPES)}).")
    _require_text(country, "Země platebního účtu")
    _require_text(source, "Zdroj sazby")
    _require_text(currency, "Měna sazby")
    valid_from = _validate_iso_date(valid_from, "Datum účinnosti sazby")
    if valid_to is not None:
        valid_to = _validate_iso_date(valid_to, "Konec platnosti sazby")
        if valid_to < valid_from:
            raise ValueError(
                "Konec platnosti sazby nesmí být před datem účinnosti.")
    if rate_percent is None and fixed_amount is None:
        raise ValueError(
            "Sazba musí mít procento, pevnou částku, nebo obojí "
            "(i nulu je třeba zapsat výslovně).")
    if rate_percent is not None and not 0 <= rate_percent <= 100:
        raise ValueError("Procentní sazba musí být 0–100 %.")
    _validate_nonnegative(fixed_amount, "Pevná částka sazby")
    if dry_run:
        return _plan("fee_rate_add", fee_type=fee_type, country=country,
                     currency=currency, rate_percent=rate_percent,
                     fixed_amount=fixed_amount, valid_from=valid_from,
                     valid_to=valid_to, source=source)
    with _write_conn() as conn:
        rate_id = pricing.add_fee_rate(
            conn, fee_type=fee_type, country=country, currency=currency,
            rate_percent=rate_percent, fixed_amount=fixed_amount,
            valid_from=valid_from, valid_to=valid_to, source=source)
    return {"fee_rate_id": rate_id, "fee_type": fee_type,
            "country": country.strip().upper()}


@mcp_tool("manager_price_simulate")
def manager_price_simulate(price: float, country: str,
                           currency: str = "EUR",
                           new_price: Optional[float] = None,
                           discount_percent: float = 0.0,
                           shipping: float = 0.0, costs: float = 0.0,
                           on_date: Optional[str] = None,
                           fx_rates: Optional[Dict[str, float]] = None) -> dict:
    """Simulace nové ceny/slevy a dopadu na čistý příspěvek (R).

    Nad potvrzenými sazbami z fee_rates; bez nich odmítne. Elasticita
    poptávky zůstává neznámá — simulace neslibuje počet prodejů.
    """
    from manager import pricing

    with _read_conn() as conn:
        return pricing.simulate_price_change(
            conn, price=price, country=country, currency=currency,
            new_price=new_price, discount_percent=discount_percent,
            shipping=shipping, costs=costs, on_date=on_date,
            fx_rates=fx_rates)


@mcp_tool("manager_price_propose")
def manager_price_propose(listing_id: int, new_price: float, country: str,
                          discount_percent: float = 0.0,
                          reason: Optional[str] = None,
                          on_date: Optional[str] = None,
                          fx_rates: Optional[Dict[str, float]] = None,
                          dry_run: bool = False,
                          idempotency_key: str = "") -> dict:
    """Navrhne cenu listingu: AI doporučení + žádost o schválení majitele.

    Nic se nemění: vznikne doporučení s podklady a čekající brána
    price_change (rozhoduje majitel v GUI, provedení pak
    manager_apply_price_change). listing_id je interní id z DB.
    dry_run vrátí jen simulaci bez zápisu doporučení i žádosti.
    """
    from manager import pricing

    _validate_nonnegative(new_price, "Navrhovaná cena")
    if not 0 <= discount_percent < 100:
        raise ValueError("Sleva musí být 0 až <100 %.")
    if dry_run:
        blockers = _ref_blockers([("listings", listing_id, "Listing")])
        simulation = None
        if not blockers:
            try:
                with _read_conn() as conn:
                    listing = conn.execute(
                        "SELECT price, currency FROM listings WHERE id = ?",
                        (int(listing_id),)).fetchone()
                    if listing[0] is None:
                        blockers.append(
                            f"listing {listing_id} nemá současnou cenu")
                    else:
                        costs = pricing.calculate_for_listing(
                            conn, int(listing_id), country=country,
                            on_date=on_date, fx_rates=fx_rates)
                        simulation = pricing.simulate_price_change(
                            conn, price=listing[0], country=country,
                            currency=listing[1] or "EUR",
                            new_price=new_price,
                            discount_percent=discount_percent,
                            costs=costs["costs"], on_date=on_date,
                            fx_rates=fx_rates)
            except ValueError as exc:
                blockers.append(str(exc))
        return _plan("price_propose", blockers,
                     listing_id=int(listing_id), new_price=new_price,
                     discount_percent=discount_percent,
                     simulation=simulation)
    with _write_conn() as conn:
        return pricing.propose_price(
            conn, listing_id=int(listing_id), new_price=new_price,
            country=country, discount_percent=discount_percent,
            reason=reason, on_date=on_date, fx_rates=fx_rates)


# ---------------------------------------------------------------------------
# Import objednávek a návštěvnosti
#
# Volba vstupu: records (list[dict]) NEBO csv_text. Cesta k CSV souboru
# na serveru se nepřijímá — klient soubor nemusí mít na notebooku
# a cesta by obcházela povolené kořeny; csv_text se parsuje v paměti
# stejným alias mapováním sloupců jako backend CSV import, takže
# sloupce mimo evidenci (jméno/adresa kupujícího) se zahodí a nikdy
# se neuloží. Záznamy se navíc omezí na whitelist klíčů. Osobní údaje
# kupujících do vstupu nepatří (audit argumentů je maskuje a zkracuje,
# ale nejlepší je je vůbec neposílat).
# ---------------------------------------------------------------------------

_ORDER_RECORD_KEYS = frozenset({
    "receipt_id", "etsy_receipt_id", "order_date", "currency",
    "gross_amount", "discounts", "fees", "refunds", "net_income",
    "items"})
_ORDER_ITEM_KEYS = frozenset({
    "title", "quantity", "unit_price", "discount", "etsy_listing_id",
    "sku", "external_key"})
_TRAFFIC_RECORD_KEYS = frozenset({
    "period_start", "period_end", "dimension", "visits", "views",
    "favorites", "conversion_rate", "traffic_source",
    "etsy_listing_id", "sku", "listing_title", "listing_state",
    "search_term", "orders_count", "orders", "revenue_amount",
    "revenue", "revenue_currency", "currency"})


def _parse_csv_text(csv_text: str, aliases: dict) -> List[dict]:
    """CSV text → záznamy jen s mapovanými sloupci (jako _read_csv).

    Oddělovač se určí z hlavičky (čárka/středník/tabulátor), velikost
    i počet řádků jsou omezené. Nemapované sloupce se zahodí.
    """
    if len(csv_text) > _CSV_MAX_CHARS:
        raise ValueError(
            f"csv_text je příliš velké (limit {_CSV_MAX_CHARS} znaků); "
            "import rozděl na menší části.")
    text = csv_text.lstrip("\ufeff")
    header = text.splitlines()[0] if text.splitlines() else ""
    delimiter = max((",", ";", "\t"), key=header.count)
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    mapping = {}
    for field_name in reader.fieldnames or []:
        normalized = str(field_name).strip().lower()
        for field, names in aliases.items():
            if normalized == field or normalized in names:
                mapping[field_name] = field
    if not mapping:
        raise ValueError(
            "CSV hlavička neobsahuje žádný známý sloupec; očekává se "
            "export Shop Manageru nebo sloupce podle evidence.")
    rows = [{mapping[k]: v for k, v in row.items() if k in mapping}
            for row in reader]
    if len(rows) > _RECORDS_MAX:
        raise ValueError(
            f"CSV má příliš mnoho řádků (limit {_RECORDS_MAX}); "
            "import rozděl na menší části.")
    return rows


def _import_rows(records: Optional[List[dict]], csv_text: str,
                 aliases: dict, label: str) -> tuple:
    """Vstup importu: právě jeden z records/csv_text; vrací (řádky, druh)."""
    has_records = records is not None
    has_csv = bool(str(csv_text or "").strip())
    if has_records == has_csv:
        raise ValueError(
            f"{label}: zadej právě jeden vstup — records (list[dict]), "
            "nebo csv_text, ne oba ani žádný.")
    if has_csv:
        return _parse_csv_text(csv_text, aliases), "csv_text"
    if not isinstance(records, list) or len(records) > _RECORDS_MAX:
        raise ValueError(
            f"records musí být seznam nejvýše {_RECORDS_MAX} záznamů.")
    if any(not isinstance(record, dict) for record in records):
        raise ValueError("Každý záznam v records musí být dict.")
    return records, "records"


def _group_order_rows(rows: List[dict]) -> List[dict]:
    """Řádky CSV (řádek = položka) seskupí na objednávky jako backend."""
    grouped: Dict[str, dict] = {}
    for row in rows:
        receipt_id = row.get("receipt_id")
        if not receipt_id:
            continue
        order = grouped.setdefault(str(receipt_id), {
            "receipt_id": receipt_id, "items": []})
        for field in ("order_date", "currency", "gross_amount",
                      "discounts", "fees", "refunds", "net_income"):
            if row.get(field) not in (None, "") \
                    and order.get(field) is None:
                order[field] = row[field]
        order["items"].append({field: row.get(field) for field in
                                ("title", "quantity", "unit_price",
                                 "discount", "etsy_listing_id", "sku")})
    return list(grouped.values())


def _whitelist_orders(orders: List[dict]) -> List[dict]:
    """Objednávky jen s evidovanými klíči (osobní údaje se zahodí)."""
    cleaned = []
    for order in orders:
        item = {k: v for k, v in order.items()
                if k in _ORDER_RECORD_KEYS and k != "items"}
        items = order.get("items") or []
        if not isinstance(items, list) \
                or any(not isinstance(i, dict) for i in items):
            raise ValueError("items objednávky musí být seznam dictů.")
        item["items"] = [{k: v for k, v in entry.items()
                          if k in _ORDER_ITEM_KEYS} for entry in items]
        cleaned.append(item)
    return cleaned


@mcp_tool("manager_analytics_import_orders")
def manager_analytics_import_orders(records: Optional[List[dict]] = None,
                                    csv_text: str = "",
                                    source: str = "shop_manager_export",
                                    dry_run: bool = False,
                                    idempotency_key: str = "") -> dict:
    """Idempotentní import objednávek z records, nebo csv_text exportu.

    Právě jeden vstup: records = [{receipt_id, order_date, currency,
    gross_amount, discounts, fees, refunds, net_income, items:
    [{etsy_listing_id|sku, title, quantity, unit_price, discount}]}],
    nebo csv_text = CSV export Shop Manageru (řádek = položka).
    Chybějící hodnoty zůstávají neznámé; osobní údaje kupujících se
    neimportují (sloupce/klíče mimo evidenci se zahodí).
    """
    from manager import analytics

    rows, kind = _import_rows(records, csv_text, analytics._ORDER_ALIASES,
                              "Import objednávek")
    orders = _group_order_rows(rows) if kind == "csv_text" else rows
    orders = _whitelist_orders(orders)
    if dry_run:
        with_receipt = sum(
            1 for order in orders
            if str(order.get("receipt_id")
                   or order.get("etsy_receipt_id") or "").strip())
        return _plan("analytics_import_orders", input_kind=kind,
                     source=source, orders=len(orders),
                     orders_with_receipt_id=with_receipt,
                     items=sum(len(o["items"]) for o in orders))
    with _write_conn() as conn:
        report = analytics.import_orders(conn, orders, source=source)
    return {"input_kind": kind, "source": source, **report}


@mcp_tool("manager_analytics_import_traffic")
def manager_analytics_import_traffic(records: Optional[List[dict]] = None,
                                     csv_text: str = "",
                                     source: str = "",
                                     dry_run: bool = False,
                                     idempotency_key: str = "") -> dict:
    """Idempotentní import návštěvnosti z records, nebo csv_text.

    Zdroj dat (source) je povinný. Záznam snapshotu: {period_start,
    period_end, dimension: shop_total|traffic_source|listing|
    listing_source|search_term, visits, views, favorites,
    conversion_rate, traffic_source, etsy_listing_id|sku,
    listing_title, listing_state, search_term, orders_count,
    revenue_amount, revenue_currency}; chybějící metrika zůstává
    neznámá a dimenze se v dashboardu nesčítají dohromady.
    """
    from manager import analytics

    _require_text(source, "Zdroj dat návštěvnosti")
    rows, kind = _import_rows(records, csv_text,
                              analytics._TRAFFIC_ALIASES,
                              "Import návštěvnosti")
    cleaned = [{k: v for k, v in row.items()
                if k in _TRAFFIC_RECORD_KEYS} for row in rows]
    if dry_run:
        valid_periods = 0
        for row in cleaned:
            try:
                start = date.fromisoformat(
                    str(row.get("period_start") or "")[:10])
                end = date.fromisoformat(
                    str(row.get("period_end") or "")[:10])
            except ValueError:
                continue
            if end >= start:
                valid_periods += 1
        return _plan("analytics_import_traffic", input_kind=kind,
                     source=source, rows=len(cleaned),
                     rows_with_valid_period=valid_periods)
    with _write_conn() as conn:
        report = analytics.import_traffic(conn, cleaned, source=source)
    return {"input_kind": kind, "source": source, **report}


# ---------------------------------------------------------------------------
# Checklisty nových typů produktů a licenční evidence (bod 96)
# ---------------------------------------------------------------------------

@mcp_tool("manager_checklist_create")
def manager_checklist_create(product_id: int, product_type: str,
                             dry_run: bool = False,
                             idempotency_key: str = "") -> dict:
    """Založí checklist typu produktu (idempotentně) a nastaví typ produktu.

    product_type: pdf_planner, canva_template, nebo graphic_elements.
    """
    from manager import product_types

    if product_type not in product_types.CHECKLISTS:
        raise ValueError(
            f"Neznámý typ produktu: {product_type!r} (povolené: "
            f"{', '.join(product_types.CHECKLISTS)}).")
    if dry_run:
        existing_id = None
        if Path(_db_path()).is_file():
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT id FROM production_checklists "
                    "WHERE product_id = ? AND product_type = ?",
                    (int(product_id), product_type)).fetchone()
                existing_id = row[0] if row else None
        return _plan("checklist_create",
                     _ref_blockers([("products", product_id, "Produkt")]),
                     product_id=int(product_id),
                     product_type=product_type,
                     items=[key for key, _label
                            in product_types.CHECKLISTS[product_type]],
                     mode="existing" if existing_id else "insert",
                     existing_checklist_id=existing_id)
    with _write_conn() as conn:
        checklist_id = product_types.create_checklist(
            conn, int(product_id), product_type)
    return {"checklist_id": checklist_id, "product_id": int(product_id),
            "product_type": product_type}


@mcp_tool("manager_checklist_get")
def manager_checklist_get(checklist_id: int) -> dict:
    """Připravenost checklistu: položky, chybějící a blokery bran (R).

    Připravenost vyžaduje splněné povinné položky, funkční přístupový
    odkaz šablony a skutečnou licenční evidenci (bod 96).
    """
    from manager import product_types

    with _read_conn() as conn:
        return product_types.readiness(conn, int(checklist_id))


@mcp_tool("manager_checklist_complete_item")
def manager_checklist_complete_item(checklist_id: int, item_key: str,
                                    evidence: str,
                                    dry_run: bool = False,
                                    idempotency_key: str = "") -> dict:
    """Označí položku checklistu jako splněnou; evidence je povinná.

    Evidence = odkaz/cesta/poznámka dokládající splnění; zapisuje se
    checked_by='mcp_server' (splnění se nepředstírá za majitele).
    Položka 'license' nenahrazuje licenční evidenci v licenses_assets.
    """
    from manager import product_types

    _require_text(item_key, "Klíč položky checklistu")
    _require_text(evidence, "Evidence splnění položky")
    if dry_run:
        blockers = _ref_blockers(
            [("production_checklists", checklist_id, "Checklist")])
        if not blockers:
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT 1 FROM checklist_items "
                    "WHERE checklist_id = ? AND item_key = ?",
                    (int(checklist_id), item_key)).fetchone()
            if row is None:
                blockers.append(
                    f"položka {item_key} v checklistu {checklist_id} není")
        return _plan("checklist_complete_item", blockers,
                     checklist_id=int(checklist_id), item_key=item_key)
    with _write_conn() as conn:
        product_types.complete_item(
            conn, int(checklist_id), item_key, evidence=evidence,
            checked_by="mcp_server")
    return {"checklist_id": int(checklist_id), "item_key": item_key,
            "done": True, "checked_by": "mcp_server"}


@mcp_tool("manager_checklist_access_link")
def manager_checklist_access_link(checklist_id: int, url: str, ok: bool,
                                  checked_at: str,
                                  note: Optional[str] = None,
                                  dry_run: bool = False,
                                  idempotency_key: str = "") -> dict:
    """Zaznamená výsledek ruční kontroly přístupového odkazu šablony.

    Odkaz se živě nevolá (žádná síť); ok je výsledek kontroly
    majitelem/offline testem. Jen pro checklist canva_template;
    nefunkční odkaz blokuje připravenost.
    """
    from manager import product_types

    _require_text(url, "Přístupový odkaz šablony")
    _require_text(checked_at, "Datum kontroly odkazu")
    if urlparse(url).scheme not in ("http", "https"):
        raise ValueError("Přístupový odkaz musí být http(s) URL.")
    if dry_run:
        blockers = _ref_blockers(
            [("production_checklists", checklist_id, "Checklist")])
        if not blockers:
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT product_type FROM production_checklists "
                    "WHERE id = ?", (int(checklist_id),)).fetchone()
            if row and row[0] != "canva_template":
                blockers.append(
                    "přístupový odkaz patří jen k checklistu šablony "
                    "(Canva)")
        return _plan("checklist_access_link", blockers,
                     checklist_id=int(checklist_id), url=url, ok=bool(ok),
                     checked_at=checked_at)
    with _write_conn() as conn:
        product_types.record_access_link(
            conn, int(checklist_id), url, ok=bool(ok),
            checked_at=checked_at, note=note)
    return {"checklist_id": int(checklist_id), "access_ok": bool(ok)}


@mcp_tool("manager_checklist_mark_ready")
def manager_checklist_mark_ready(checklist_id: int,
                                 dry_run: bool = False,
                                 idempotency_key: str = "") -> dict:
    """Označí produkt jako připravený; nesplněné brány akci odmítnou.

    Brány: povinné položky, přístupový odkaz šablony a úplná
    licenční evidence (bod 96). dry_run vrátí blokery bez zápisu.
    """
    from manager import product_types

    if dry_run:
        blockers = _ref_blockers(
            [("production_checklists", checklist_id, "Checklist")])
        state = None
        if not blockers:
            with _read_conn() as conn:
                state = product_types.readiness(conn, int(checklist_id))
            blockers = list(state["missing_items"]) + list(state["blockers"])
        return _plan("checklist_mark_ready", blockers,
                     checklist_id=int(checklist_id),
                     product_id=state["product_id"] if state else None,
                     status=state["status"] if state else None)
    with _write_conn() as conn:
        state = product_types.mark_ready(
            conn, int(checklist_id), actor="mcp_server")
    return {"checklist_id": int(checklist_id),
            "product_id": state["product_id"], "status": state["status"],
            "ready": state["ready"]}


def _validate_license_input(product_id: int, source: str,
                            license_name: str, proof_path: str,
                            allowed_use: str,
                            covered_assets: Optional[List[str]]) -> tuple:
    """Validace licenční evidence bodu 96 před zápisem přes MCP.

    Vrací (absolutní proof cesta, seznam assetů). Proof soubor musí
    existovat v povolených kořenech už při zápisu — přísněji než
    backend, který existenci vynucuje až v publikační bráně.
    """
    from manager import publication

    _require_text(source, "Zdroj licence")
    _require_text(license_name, "Název licence")
    _require_text(allowed_use, "Povolené použití (allowed_use)")
    if not publication.allowed_use_ok(allowed_use):
        raise ValueError(
            "allowed_use musí být povolená hodnota komerčního prodeje "
            f"({', '.join(publication.ALLOWED_USE_VALUES)}), "
            f"ne {allowed_use!r}.")
    assets = publication.parse_covered_assets(covered_assets)
    if not assets:
        raise ValueError(
            "Licenční evidence musí být vázaná na konkrétní assety "
            "(covered_assets); doklad bez vazby nekryje nic.")
    proof = _allowed_file(proof_path, "Doklad licence (proof_path)")
    return proof, assets


@mcp_tool("manager_license_evidence_add")
def manager_license_evidence_add(product_id: int, source: str,
                                 license_name: str, proof_path: str,
                                 allowed_use: str,
                                 covered_assets: List[str],
                                 author: Optional[str] = None,
                                 restrictions: Optional[str] = None,
                                 covered_sha256: Optional[List[str]] = None,
                                 asset_kind: Optional[str] = None,
                                 license_url: Optional[str] = None,
                                 verified_on: Optional[str] = None,
                                 dry_run: bool = False,
                                 idempotency_key: str = "") -> dict:
    """Zapíše doklad o licenci vázaný na assety a hashe (body 96, 125).

    proof_path musí být existující soubor v povolených kořenech
    (sklad/datová složka/složka DB), allowed_use jen povolená hodnota
    komerčního prodeje a covered_assets musí krýt finální soubory
    produktu, jinak publikační brána listing nepustí. Licence se
    nevymýšlí — bez dokladu záznam nevznikne.
    """
    from manager import product_types

    proof, assets = _validate_license_input(
        product_id, source, license_name, proof_path, allowed_use,
        covered_assets)
    if dry_run:
        return _plan("license_evidence_add",
                     _ref_blockers([("products", product_id, "Produkt")]),
                     product_id=int(product_id), source=source,
                     license=license_name, proof_path=str(proof),
                     allowed_use=allowed_use, covered_assets=assets,
                     covered_sha256=covered_sha256 or [],
                     asset_kind=asset_kind)
    with _write_conn() as conn:
        evidence_id = product_types.add_license_evidence(
            conn, int(product_id), source=source,
            license_name=license_name, proof_path=str(proof),
            allowed_use=allowed_use, author=author,
            restrictions=restrictions, covered_assets=assets,
            covered_sha256=covered_sha256, asset_kind=asset_kind,
            license_url=license_url, verified_on=verified_on)
    return {"evidence_id": evidence_id, "product_id": int(product_id),
            "proof_path": str(proof), "covered_assets": assets,
            "covered_sha256": covered_sha256 or [],
            "asset_kind": asset_kind}


@mcp_tool("manager_license_evidence_add_pollinations")
def manager_license_evidence_add_pollinations(
        product_id: int, metadata: Dict[str, Any], proof_path: str,
        dry_run: bool = False, idempotency_key: str = "") -> dict:
    """Zapíše evidenci původu AI výstupu (Pollinations) k produktu.

    metadata je doklad z generování (provider, kanonický model, seed,
    prompt, generated_at, terms_url, model_license); alias typu
    'flux' ani nedoložená licence modelu neprojde. proof_path je
    sidecar <obraz>.pollinations.json v povolených kořenech.
    """
    from manager import product_types

    if not isinstance(metadata, dict) or not metadata:
        raise ValueError("metadata musí být doklad původu z generování.")
    model = str(metadata.get("model") or "").strip()
    if not model or model == "flux":
        raise ValueError(
            "Evidence původu musí uvádět kanonický model (např. "
            "black-forest-labs/flux.1-schnell), ne alias.")
    license_name = str(metadata.get("model_license") or "").strip()
    if not license_name or license_name.startswith("neověřeno"):
        raise ValueError(
            f"Licence modelu {model} není doložená; před zápisem "
            "evidence ji ověř.")
    proof = _allowed_file(proof_path, "Doklad původu (proof_path)")
    if dry_run:
        return _plan("license_evidence_add_pollinations",
                     _ref_blockers([("products", product_id, "Produkt")]),
                     product_id=int(product_id), model=model,
                     model_license=license_name, proof_path=str(proof))
    with _write_conn() as conn:
        evidence_id = product_types.add_pollinations_evidence(
            conn, int(product_id), metadata=metadata,
            proof_path=str(proof))
    return {"evidence_id": evidence_id, "product_id": int(product_id),
            "model": model, "proof_path": str(proof)}


@mcp_tool("manager_license_evidence_verify")
def manager_license_evidence_verify(product_id: int) -> dict:
    """Ověří licenční evidenci produktu včetně existence proof souborů (R).

    Rozšiřuje manager_license_status o detail záznamů: u každého
    dokladu existence proof souboru na disku, zda je v povolených
    kořenech, povolené allowed_use, vazba na assety a kryté SHA-256.
    complete=True jen když platné doklady kryjí finální soubory a u
    přímého generování i jejich hashe (body 96 a 125).
    """
    from manager import publication

    project_root = Path(__file__).resolve().parent.parent
    with _read_conn() as conn:
        product = conn.execute(
            "SELECT product_folder_path FROM products WHERE id = ?",
            (int(product_id),)).fetchone()
        if product is None:
            raise ValueError(f"Produkt {product_id} neexistuje.")
        status = publication.license_evidence_status(conn, int(product_id))
        columns = {row[1] for row in conn.execute(
            "PRAGMA table_info(licenses_assets)")}
        covered_expr = "covered_assets" if "covered_assets" in columns \
            else "NULL"
        sha_expr = ("covered_sha256" if "covered_sha256" in columns
                    else "NULL")
        kind_expr = "asset_kind" if "asset_kind" in columns else "NULL"
        url_expr = "license_url" if "license_url" in columns else "NULL"
        verified_expr = ("verified_on" if "verified_on" in columns
                         else "NULL")
        rows = conn.execute(
            "SELECT id, source, author, license, proof_path, "
            f"allowed_use, restrictions, {covered_expr}, {sha_expr}, "
            f"{kind_expr}, {url_expr}, {verified_expr} "
            "FROM licenses_assets WHERE product_id = ? ORDER BY id",
            (int(product_id),)).fetchall()
    records = []
    for row in rows:
        proof_raw = str(row[4] or "").strip()
        candidates = []
        if proof_raw:
            candidate = Path(proof_raw).expanduser()
            if candidate.is_absolute():
                candidates = [candidate]
            else:
                if product[0]:
                    candidates.append(Path(product[0]) / candidate)
                candidates.append(project_root / candidate)
        proof_exists = any(path.is_file() for path in candidates)
        try:
            _validate_allowed_path(proof_raw, proof_raw, "proof_path")
            in_roots = bool(proof_raw)
        except ValueError:
            in_roots = False
        records.append({
            "id": row[0], "source": row[1], "author": row[2],
            "license": row[3], "proof_path": row[4],
            "proof_exists": proof_exists,
            "proof_in_allowed_roots": in_roots,
            "allowed_use": row[5],
            "allowed_use_ok": publication.allowed_use_ok(row[5]),
            "restrictions": row[6],
            "covered_assets": publication.parse_covered_assets(row[7]),
            "covered_sha256": publication.parse_covered_sha256(row[8]),
            "asset_kind": row[9],
            "license_url": row[10],
            "verified_on": row[11],
        })
    return {"product_id": int(product_id), **status,
            "evidence_records": records}


# ---------------------------------------------------------------------------
# Evidence přímého generování a kandidáti (body 125–126)
# ---------------------------------------------------------------------------

@mcp_tool("manager_generation_evidence_record")
def manager_generation_evidence_record(
        metadata: Dict[str, Any], candidate_path: str,
        product_id: Optional[int] = None,
        original_prompt: Optional[str] = None,
        negative_prompt: Optional[str] = None,
        checks: Optional[Dict[str, Any]] = None,
        actual_neurons: Optional[float] = None,
        batch_id: Optional[int] = None,
        batch_position: Optional[int] = None,
        dry_run: bool = False,
        idempotency_key: str = "") -> dict:
    """Zapíše běh a kandidáta Cloudflare generování (W, body 125–126).

    metadata musí být výstup Cloudflare klienta bodu 124; model,
    licence a podmínky se ověří proti registru a SHA-256/formát/
    rozměry proti souboru kandidáta v povolených kořenech. Samotné
    generování nástroj nespouští a kvótu nespotřebovává.
    """
    from manager import generation_evidence

    if not isinstance(metadata, dict) or not metadata:
        raise ValueError("metadata musí být doklad z Cloudflare klienta.")
    candidate = _allowed_file(candidate_path, "Soubor kandidáta")
    _validate_nonnegative(actual_neurons, "actual_neurons")
    if dry_run:
        return _plan(
            "generation_evidence_record",
            _ref_blockers([("products", product_id, "Produkt"),
                           ("generation_batches", batch_id, "Dávka")]),
            product_id=product_id, batch_id=batch_id,
            batch_position=batch_position,
            candidate_path=str(candidate),
            model=metadata.get("model"),
            image_sha256=metadata.get("image_sha256"))
    with _write_conn() as conn:
        return generation_evidence.record_generation_candidate(
            conn, metadata=metadata, candidate_path=str(candidate),
            product_id=product_id, original_prompt=original_prompt,
            negative_prompt=negative_prompt, checks=checks,
            actual_neurons=actual_neurons,
            idempotency_key=idempotency_key or None,
            batch_id=batch_id, batch_position=batch_position)


@mcp_tool("manager_generation_candidate_select")
def manager_generation_candidate_select(
        candidate_id: int, note: str, owner_confirmed: bool = False,
        edits_note: Optional[str] = None,
        dry_run: bool = False, idempotency_key: str = "") -> dict:
    """Zaznamená výběr kandidáta majitelem (W, bod 125).

    owner_confirmed=True smí volající nastavit jen po výslovném
    výběru majitele v GUI/chatu; nástroj výběr nenahrazuje. Kontroly
    značek/postav/textu/podobnosti musí být všechny pass.
    """
    from manager import generation_evidence

    _require_text(note, "Poznámka výběru majitele")
    if not owner_confirmed:
        raise PermissionError(
            "Výběr kandidáta vyžaduje výslovné potvrzení majitele.")
    if dry_run:
        return _plan(
            "generation_candidate_select",
            _ref_blockers([("generation_candidates", candidate_id,
                            "Kandidát")]),
            candidate_id=int(candidate_id), note=note)
    with _write_conn() as conn:
        return generation_evidence.select_candidate(
            conn, int(candidate_id), note=note, edits_note=edits_note,
            actor="owner")


@mcp_tool("manager_generation_candidate_reject")
def manager_generation_candidate_reject(
        candidate_id: int, reason: str, owner_confirmed: bool = False,
        edits_note: Optional[str] = None,
        dry_run: bool = False, idempotency_key: str = "") -> dict:
    """Zaznamená zamítnutí kandidáta majitelem s důvodem (W, body 125–126)."""
    from manager import generation_evidence

    _require_text(reason, "Důvod zamítnutí")
    if not owner_confirmed:
        raise PermissionError(
            "Zamítnutí kandidáta vyžaduje výslovné potvrzení majitele.")
    if dry_run:
        return _plan(
            "generation_candidate_reject",
            _ref_blockers([("generation_candidates", candidate_id,
                            "Kandidát")]),
            candidate_id=int(candidate_id), reason=reason)
    with _write_conn() as conn:
        return generation_evidence.reject_candidate(
            conn, int(candidate_id), reason=reason,
            edits_note=edits_note, actor="owner")


@mcp_tool("manager_generation_asset_evidence_add")
def manager_generation_asset_evidence_add(
        product_id: int, asset_kind: str, source: str,
        license_name: str, proof_path: str, allowed_use: str,
        covered_assets: List[str],
        covered_sha256: Optional[List[str]] = None,
        author: Optional[str] = None,
        restrictions: Optional[str] = None,
        license_url: Optional[str] = None,
        verified_on: Optional[str] = None,
        dry_run: bool = False, idempotency_key: str = "") -> dict:
    """Doloží font/upscaler/mockup asset včetně hashů (W, bod 125)."""
    from manager import generation_evidence

    proof, assets = _validate_license_input(
        product_id, source, license_name, proof_path, allowed_use,
        covered_assets)
    if dry_run:
        return _plan(
            "generation_asset_evidence_add",
            _ref_blockers([("products", product_id, "Produkt")]),
            product_id=int(product_id), asset_kind=asset_kind,
            source=source, license=license_name, proof_path=str(proof),
            covered_assets=assets,
            covered_sha256=covered_sha256 or [])
    with _write_conn() as conn:
        return generation_evidence.add_asset_evidence(
            conn, int(product_id), asset_kind=asset_kind, source=source,
            license_name=license_name, proof_path=str(proof),
            allowed_use=allowed_use, covered_assets=assets,
            covered_sha256=covered_sha256, author=author,
            restrictions=restrictions, license_url=license_url,
            verified_on=verified_on)


@mcp_tool("manager_generation_provenance_export")
def manager_generation_provenance_export(
        product_id: int, dry_run: bool = False,
        idempotency_key: str = "") -> dict:
    """Exportuje provenance.json a synchronizuje licence (W, bod 125)."""
    from manager import generation_evidence

    if dry_run:
        return _plan(
            "generation_provenance_export",
            _ref_blockers([("products", product_id, "Produkt")]),
            product_id=int(product_id))
    with _write_conn() as conn:
        result = generation_evidence.export_provenance(
            conn, int(product_id))
        result["evidence"] = generation_evidence.generation_evidence_status(
            conn, int(product_id))
        return result


@mcp_tool("manager_generation_evidence_verify")
def manager_generation_evidence_verify(product_id: int) -> dict:
    """Ověří úplnost původu přímého generování produktu (R, bod 125)."""
    from manager import generation_evidence

    with _read_conn() as conn:
        try:
            return generation_evidence.generation_evidence_status(
                conn, int(product_id))
        except ValueError as exc:
            if "schéma bodu 125" not in str(exc):
                raise
            return {"required": False, "complete": False,
                    "product_id": int(product_id),
                    "blockers": [str(exc)]}


@mcp_tool("manager_generation_batch_create")
def manager_generation_batch_create(
        product_id: int, original_prompt: str,
        submitted_prompt: Optional[str] = None,
        negative_prompt: Optional[str] = None,
        title: Optional[str] = None, theme: Optional[str] = None,
        requested_count: int = 8, retention_days: int = 14,
        created_by: str = "muse", dry_run: bool = False,
        idempotency_key: str = "") -> dict:
    """Založí dávku kandidátů jednoho motivu (W, bod 126).

    Nic negeneruje a nespotřebovává kvótu. Produkt se označí jako
    přímé generování; kandidáti se do dávky zapisují po generování
    nástroji manager_generation_batch_record nebo
    manager_generation_evidence_record s batch_id.
    """
    from manager import generation_evidence

    _require_text(original_prompt, "Původní prompt dávky")
    generation_evidence._validate_int(
        requested_count, "requested_count", 1,
        generation_evidence.MAX_BATCH_CANDIDATES)
    generation_evidence._validate_int(
        retention_days, "retention_days", 0, 365)
    if str(created_by or "").strip().lower() not in {
            "owner", "muse", "system"}:
        raise ValueError("created_by musí být owner, muse nebo system.")
    if dry_run:
        return _plan(
            "generation_batch_create",
            _ref_blockers([("products", product_id, "Produkt")]),
            product_id=int(product_id), title=title, theme=theme,
            requested_count=requested_count,
            retention_days=retention_days)
    with _write_conn() as conn:
        return generation_evidence.create_generation_batch(
            conn, int(product_id), original_prompt=original_prompt,
            submitted_prompt=submitted_prompt,
            negative_prompt=negative_prompt, title=title, theme=theme,
            requested_count=requested_count,
            retention_days=retention_days, created_by=created_by,
            idempotency_key=idempotency_key or None)


@mcp_tool("manager_generation_batch_record")
def manager_generation_batch_record(
        batch_id: int, items: List[Dict[str, Any]],
        dry_run: bool = False, idempotency_key: str = "") -> dict:
    """Zapíše dávku už vygenerovaných kandidátů (W, bod 126).

    Každá položka items má metadata z Cloudflare klienta,
    candidate_path v povolených kořenech a volitelně checks,
    actual_neurons, batch_position a idempotency_key. Chyba jedné
    položky se vrátí v errors a nezahodí ostatní záznamy. Nástroj
    sám negeneruje a nespotřebovává kvótu.
    """
    from manager import generation_evidence

    if not isinstance(items, list) or not items:
        raise ValueError("items musí být neprázdný seznam kandidátů.")
    if len(items) > generation_evidence.MAX_BATCH_CANDIDATES:
        raise ValueError(
            "Najednou lze zapsat nejvýš "
            f"{generation_evidence.MAX_BATCH_CANDIDATES} kandidátů.")
    prepared = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Položka {index} musí být objekt.")
        metadata = item.get("metadata")
        if not isinstance(metadata, dict) or not metadata:
            raise ValueError(
                f"Položka {index} nemá metadata Cloudflare klienta.")
        candidate = _allowed_file(
            str(item.get("candidate_path") or ""),
            f"Soubor kandidáta {index}")
        _validate_nonnegative(item.get("actual_neurons"),
                              f"actual_neurons položky {index}")
        prepared.append({**item, "candidate_path": str(candidate)})
    if dry_run:
        return _plan(
            "generation_batch_record",
            _ref_blockers([("generation_batches", batch_id, "Dávka")]),
            batch_id=int(batch_id), item_count=len(prepared),
            candidate_paths=[item["candidate_path"] for item in prepared])
    with _write_conn() as conn:
        return generation_evidence.record_generation_batch_candidates(
            conn, int(batch_id), prepared)


@mcp_tool("manager_generation_batches_list")
def manager_generation_batches_list(
        product_id: Optional[int] = None, status: Optional[str] = None,
        limit: int = 50) -> dict:
    """Seznam dávek kandidátů s počty stavů (R, bod 126)."""
    from manager import generation_evidence

    with _read_conn() as conn:
        return generation_evidence.list_generation_batches(
            conn, product_id=product_id, status=status, limit=limit)


@mcp_tool("manager_generation_batch_detail")
def manager_generation_batch_detail(batch_id: int) -> dict:
    """Detail dávky, kandidátů a retenčního náhledu (R, bod 126)."""
    from manager import generation_evidence

    with _read_conn() as conn:
        return generation_evidence.get_generation_batch_detail(
            conn, int(batch_id), allowed_roots=_allowed_roots())


@mcp_tool("manager_generation_candidates_list")
def manager_generation_candidates_list(
        product_id: Optional[int] = None,
        batch_id: Optional[int] = None, status: Optional[str] = None,
        limit: int = 100, offset: int = 0) -> dict:
    """Kandidáti pro kontaktní list a lidský výběr (R, bod 126)."""
    from manager import generation_evidence

    with _read_conn() as conn:
        return generation_evidence.list_generation_candidates(
            conn, product_id=product_id, batch_id=batch_id,
            status=status, limit=limit, offset=offset,
            allowed_roots=_allowed_roots())


@mcp_tool("manager_generation_candidate_detail")
def manager_generation_candidate_detail(candidate_id: int) -> dict:
    """Detail kandidáta včetně ověření SHA-256 souboru (R, bod 126)."""
    from manager import generation_evidence

    with _read_conn() as conn:
        return generation_evidence.get_generation_candidate_detail(
            conn, int(candidate_id), allowed_roots=_allowed_roots())


@mcp_tool("manager_generation_candidate_thumbnail")
def manager_generation_candidate_thumbnail(
        candidate_id: int, max_side: int = 512) -> dict:
    """JPEG miniatura kandidáta jako base64 (R, bod 126)."""
    from manager import generation_evidence

    with _read_conn() as conn:
        data = generation_evidence.candidate_thumbnail_bytes(
            conn, int(candidate_id), max_side=max_side,
            allowed_roots=_allowed_roots())
    if not data:
        raise ValueError(
            "Miniaturu kandidáta nelze vytvořit (soubor chybí, byl "
            "smazán, je mimo povolené kořeny nebo nesedí SHA-256).")
    return {"candidate_id": int(candidate_id),
            "media_type": "image/jpeg", "size_bytes": len(data),
            "data_base64": base64.b64encode(data).decode("ascii"),
            "max_side": max_side}


@mcp_tool("manager_generation_candidate_checks_set")
def manager_generation_candidate_checks_set(
        candidate_id: int, checks: Dict[str, Any], actor: str = "muse",
        dry_run: bool = False, idempotency_key: str = "") -> dict:
    """Zapíše kontroly motivu kandidáta (W, bod 126).

    Kontroly značek/postav/textu/podobnosti může po vizuální kontrole
    kontaktního listu zapsat Muse; samotný výběr kandidáta dál
    vyžaduje výslovné potvrzení majitele.
    """
    from manager import generation_evidence

    normalized = generation_evidence._normalize_checks(checks)
    if str(actor or "").strip().lower() not in {
            "owner", "muse", "system"}:
        raise ValueError("actor musí být owner, muse nebo system.")
    if dry_run:
        return _plan(
            "generation_candidate_checks_set",
            _ref_blockers([("generation_candidates", candidate_id,
                            "Kandidát")]),
            candidate_id=int(candidate_id), checks=normalized,
            actor=actor)
    with _write_conn() as conn:
        return generation_evidence.set_candidate_checks(
            conn, int(candidate_id), normalized, actor=actor)


@mcp_tool("manager_generation_contact_sheet_create")
def manager_generation_contact_sheet_create(
        batch_id: Optional[int] = None,
        product_id: Optional[int] = None,
        candidate_ids: Optional[List[int]] = None, columns: int = 4,
        thumb_width: int = 320, output_path: Optional[str] = None,
        dry_run: bool = False, idempotency_key: str = "") -> dict:
    """Vytvoří kontaktní list kandidátů jako JPEG (W, bod 126).

    Právě jeden zdroj: batch_id, product_id nebo candidate_ids.
    Bez output_path se uloží do 03_Metadata/contact-sheets produktu;
    zadaná cesta musí být v povolených kořenech.
    """
    from manager import generation_evidence

    sources = sum(value is not None for value in (
        batch_id, product_id, candidate_ids))
    if sources != 1:
        raise ValueError(
            "Kontaktní list vyžaduje právě jeden zdroj: batch_id, "
            "product_id nebo candidate_ids.")
    generation_evidence._validate_int(columns, "columns", 1, 6)
    generation_evidence._validate_int(
        thumb_width, "thumb_width", 160, 480)
    target = None
    if output_path:
        target = _validate_allowed_path(
            output_path, output_path, "Cíl kontaktního listu")
    if dry_run:
        return _plan(
            "generation_contact_sheet_create",
            _ref_blockers([
                ("generation_batches", batch_id, "Dávka"),
                ("products", product_id, "Produkt")]),
            batch_id=batch_id, product_id=product_id,
            candidate_ids=candidate_ids or [], columns=columns,
            thumb_width=thumb_width,
            output_path=str(target) if target else None)
    with _write_conn() as conn:
        return generation_evidence.create_contact_sheet(
            conn, batch_id=batch_id, product_id=product_id,
            candidate_ids=candidate_ids, columns=columns,
            thumb_width=thumb_width, output_path=target,
            allowed_roots=_allowed_roots())


@mcp_tool("manager_generation_retention_preview")
def manager_generation_retention_preview(
        batch_id: Optional[int] = None,
        product_id: Optional[int] = None,
        retention_days: Optional[int] = None) -> dict:
    """Náhled retenčního úklidu bez mazání (R, bod 126)."""
    from manager import generation_evidence

    with _read_conn() as conn:
        return generation_evidence.retention_preview(
            conn, batch_id=batch_id, product_id=product_id,
            retention_days=retention_days,
            allowed_roots=_allowed_roots())


@mcp_tool("manager_generation_retention_cleanup")
def manager_generation_retention_cleanup(
        batch_id: Optional[int] = None,
        product_id: Optional[int] = None,
        retention_days: Optional[int] = None,
        owner_confirmed: bool = False, dry_run: bool = True,
        confirm_token: str = "", idempotency_key: str = "") -> dict:
    """Retenční úklid nevybraných souborů kandidátů (W, bod 126).

    Dvoufázově: dry_run=True (výchozí) vrátí přesný seznam a
    confirm_token; živé smazání vyžaduje token i
    owner_confirmed=True po výslovném potvrzení majitele. Mažou se
    jen způsobilé nevybrané soubory v povolených kořenech se
    shodným SHA-256; metadata a hashe zůstávají.
    """
    from manager import generation_evidence

    if not owner_confirmed:
        raise PermissionError(
            "Retenční úklid vyžaduje výslovné potvrzení majitele; "
            "bez něj použij manager_generation_retention_preview.")
    if dry_run:
        with _read_conn() as conn:
            preview = generation_evidence.retention_preview(
                conn, batch_id=batch_id, product_id=product_id,
                retention_days=retention_days,
                allowed_roots=_allowed_roots())
        return {**preview, "dry_run": True,
                "action": "generation_retention_cleanup",
                "ready": True, "blockers": []}
    with _write_conn() as conn:
        return generation_evidence.cleanup_retention(
            conn, batch_id=batch_id, product_id=product_id,
            retention_days=retention_days,
            allowed_roots=_allowed_roots(), dry_run=False,
            actor="owner")


@mcp_tool("manager_generation_fonts_list")
def manager_generation_fonts_list() -> dict:
    """Registr licencovaných fontů pro lokální sazbu (R, bod 127)."""
    from manager import composition

    return composition.list_fonts(allowed_roots=_allowed_roots())


@mcp_tool("manager_generation_font_register")
def manager_generation_font_register(
        font: Dict[str, Any], dry_run: bool = False,
        idempotency_key: str = "") -> dict:
    """Zaregistruje font s dokladem licence (W, bod 127).

    font má id, name, path, source, author, license, license_url,
    proof_path, allowed_use, verified_on a volitelně sha256. Soubor
    fontu i doklad musí existovat v povolených kořenech; SHA-256 se
    spočítá a uloží do data/font_registry.json.
    """
    from manager import composition

    validated = composition.validate_font_entry(
        font, allowed_roots=_allowed_roots())
    if dry_run:
        return _plan("generation_font_register", [], font=validated)
    return composition.register_font(
        validated, allowed_roots=_allowed_roots())


@mcp_tool("manager_generation_upscaler_diagnostics")
def manager_generation_upscaler_diagnostics(
        benchmark: bool = False) -> dict:
    """Diagnostika Real-ESRGAN a Lanczos fallbacku (R, bod 127).

    Ověřený je jen upscaler s existující binárkou, oběma soubory
    modelu a očekávanými SHA-256 v config.json image sekci, které
    sedí. Benchmark volitelně spustí 64x64 test jen pro ověřený
    Real-ESRGAN a změří čas; nic negeneruje přes síť.
    """
    from gui import core
    from manager import composition

    return composition.upscaler_diagnostics(
        core.read_config(), allowed_roots=_allowed_roots(),
        benchmark=benchmark)



@mcp_tool("manager_generation_cloudflare_diagnostics")
def manager_generation_cloudflare_diagnostics() -> dict:
    """Lokální diagnostika Cloudflare bez sítě a tajemství (R, bod 128).

    Vrací jen nastaveno/nenastaveno a formát Account ID/tokenu,
    povolený model, interní strop a dnešní kvótový ledger. Síť se
    nevolá a nic se negeneruje.
    """
    from gui import core
    from manager import cloudflare_quota

    env_info = core.cloudflare_env_values()
    path = Path(_db_path())
    if path.is_file() and path.stat().st_size > 0:
        with _read_conn() as conn:
            return cloudflare_quota.diagnostics(
                env_info["values"], env_sources=env_info["sources"],
                config=core.read_config(), conn=conn,
                env_file_mode=env_info["env_file_mode"])
    return cloudflare_quota.diagnostics(
        env_info["values"], env_sources=env_info["sources"],
        config=core.read_config(), conn=None,
        env_file_mode=env_info["env_file_mode"])


@mcp_tool("manager_generation_quota_status")
def manager_generation_quota_status(history_days: int = 7) -> dict:
    """Denní Cloudflare ledger a zbývající interní rozpočet (R, bod 128)."""
    from gui import core
    from manager import cloudflare_quota

    path = Path(_db_path())
    if not path.is_file() or path.stat().st_size == 0:
        return cloudflare_quota.quota_status(
            None, config=core.read_config(), history_days=history_days)
    with _read_conn() as conn:
        return cloudflare_quota.quota_status(
            conn, config=core.read_config(), history_days=history_days)


@mcp_tool("manager_generation_quota_estimate")
def manager_generation_quota_estimate(
        count: int = 8, width: int = 1280, height: int = 1920,
        model_id: Optional[str] = None) -> dict:
    """Odhad neuronů a zda se vejde do dnešního stropu (R, bod 128)."""
    from gui import core
    from manager import cloudflare_quota

    path = Path(_db_path())
    if not path.is_file() or path.stat().st_size == 0:
        return cloudflare_quota.estimate_with_quota(
            None, count=count, width=width, height=height,
            model_id=model_id, config=core.read_config())
    with _read_conn() as conn:
        return cloudflare_quota.estimate_with_quota(
            conn, count=count, width=width, height=height,
            model_id=model_id, config=core.read_config())


@mcp_tool("manager_generation_cloudflare_generate")
def manager_generation_cloudflare_generate(
        batch_id: int, count: Optional[int] = None,
        width: int = 1280, height: int = 1920,
        seeds: Optional[List[int]] = None,
        guidance: Optional[float] = None,
        owner_confirmed: bool = False, dry_run: bool = True,
        confirm_token: str = "", idempotency_key: str = "") -> dict:
    """Hlídané živé generování kandidátů dávky přes Cloudflare (X, bod 128).

    Dvoufázově: dry_run=True (výchozí) vrátí odhad neuronů, dnešní
    ledger, blokery a confirm_token. Živý běh vyžaduje token,
    owner_confirmed=True po výslovném potvrzení majitele a neprázdný
    idempotency_key; spustí se jako job. Před prvním síťovým voláním
    job atomicky rezervuje celý odhad proti internímu stropu
    8 000 neuronů/den UTC — nad strop se generování nespustí.
    Kandidáti se ukládají do složky produktu a evidují včetně původu.
    """
    from gui import core
    from manager import cloudflare_quota, generation_evidence

    if not str(idempotency_key or "").strip():
        raise ValueError(
            "Živé Cloudflare generování vyžaduje idempotency_key.")
    if seeds is not None and (
            not isinstance(seeds, list)
            or any(isinstance(seed, bool) or not isinstance(seed, int)
                   for seed in seeds)):
        raise ValueError("seeds musí být seznam celých čísel.")
    env_info = core.cloudflare_env_values()
    config = core.read_config()
    blockers = []
    batch = None
    estimate = None
    diagnostics = None
    path = Path(_db_path())
    if not path.is_file() or path.stat().st_size == 0:
        blockers.append(
            "databáze řídicí vrstvy chybí; nejdřív importuj produkty")
    else:
        with _read_conn() as conn:
            diagnostics = cloudflare_quota.diagnostics(
                env_info["values"], env_sources=env_info["sources"],
                config=config, conn=conn,
                env_file_mode=env_info["env_file_mode"])
            try:
                batch = generation_evidence._batch(conn, int(batch_id))
            except Exception as exc:  # noqa: BLE001 - blocker plánu
                blockers.append(str(exc))
            if batch is not None:
                if batch["status"] == "closed":
                    blockers.append("dávka kandidátů je uzavřená")
                counts = generation_evidence._batch_counts(
                    conn, int(batch_id))
                remaining = int(batch["requested_count"]) - int(
                    counts["total"])
                clean_count = remaining if count is None else int(count)
                if remaining <= 0:
                    blockers.append(
                        "dávka už má všechny požadované kandidáty")
                    clean_count = max(1, clean_count)
                elif clean_count > remaining:
                    blockers.append(
                        f"dávka potřebuje už jen {remaining} kandidátů")
                if seeds is not None and len(seeds) != clean_count:
                    blockers.append(
                        "počet seeds musí sedět s počtem kandidátů")
                try:
                    estimate = cloudflare_quota.estimate_with_quota(
                        conn, count=clean_count, width=width,
                        height=height, config=config)
                except Exception as exc:  # noqa: BLE001 - blocker plánu
                    blockers.append(str(exc))
    if diagnostics is not None:
        for blocker in diagnostics["blockers"]:
            if "migraci schématu" in blocker:
                blockers.append(
                    "databáze čeká na migraci bodu 128; živý job ji "
                    "aplikuje před rezervací kvóty")
            else:
                blockers.append(blocker)
    if estimate is not None and not estimate["fits_internal_cap"] \
            and estimate["schema_ready"]:
        blockers.append(
            "odhad překračuje zbývající interní denní strop; "
            "generování se nespustí")
    if not owner_confirmed:
        blockers.append(
            "živé generování vyžaduje výslovné potvrzení majitele "
            "(owner_confirmed=true až po jeho souhlasu s odhadem)")
    plan = _plan(
        "generation_cloudflare_generate", blockers,
        batch_id=int(batch_id),
        product_id=int(batch["product_id"]) if batch else None,
        count=estimate["count"] if estimate else count,
        width=width, height=height, seeds=seeds or [],
        guidance=guidance, estimate=estimate,
        diagnostics_ready=bool(diagnostics and diagnostics["ready"]),
        quota=diagnostics["quota"] if diagnostics else None)
    if dry_run:
        return plan
    if blockers:
        raise ValueError(
            "Cloudflare generování se nespustí: " + "; ".join(blockers))
    from src import jobs

    job = jobs.get_manager().submit(
        f"MCP: Cloudflare kandidáti dávky {int(batch_id)}",
        cloudflare_quota.run_generation_job,
        args=(str(path),),
        kwargs={
            "batch_id": int(batch_id), "count": count,
            "width": width, "height": height, "seeds": seeds,
            "guidance": guidance, "env_values": env_info["values"],
            "config": config, "allowed_roots": _allowed_roots(),
            "actor": "muse", "idempotency_key": idempotency_key,
        })
    return {**plan, "dry_run": False, "job_id": job.id,
            "action": "generation_cloudflare_generate"}


@mcp_tool("manager_generation_compose_candidate")
def manager_generation_compose_candidate(
        candidate_id: int, options: Optional[Dict[str, Any]] = None,
        dry_run: bool = False, idempotency_key: str = "") -> dict:
    """Lokální kompozice a tisk vybraného kandidáta (W, bod 127).

    options: text_title/text_subtitle + font_id z registru,
    text_position/color, background/border, focal_x/y,
    brightness/contrast/color/sharpness, master_width/height,
    print_size_tokens, upscaler_mode auto/lanczos/realesrgan,
    mockups, stored_mockup_templates (jména šablon z editoru
    mockupů, bod 143; jen usable_for_creation z mockup_templates)
    a template_mockups s licenční evidencí. Vznikne master,
    tiskové JPG sRGB 300 DPI, delivery ZIP, náhledy/vlastní mockupy,
    product_files, licenční evidence kryjící hashe a provenance.
    """
    from gui import core
    from manager import composition

    if options is not None and not isinstance(options, dict):
        raise ValueError("options musí být objekt voleb kompozice.")
    if dry_run:
        with _read_conn() as conn:
            return composition.plan_composition(
                conn, int(candidate_id), options or {},
                image_config=core.read_config(),
                allowed_roots=_allowed_roots())
    with _write_conn() as conn:
        return composition.compose_candidate(
            conn, int(candidate_id), options or {},
            image_config=core.read_config(),
            allowed_roots=_allowed_roots())


@mcp_tool("manager_generation_mockups_create")
def manager_generation_mockups_create(
        candidate_id: int, own_scenes: bool = True,
        template_mockups: Optional[List[Dict[str, Any]]] = None,
        stored_mockup_templates: Optional[List[str]] = None,
        replace_mockups: bool = False, dry_run: bool = False,
        idempotency_key: str = "") -> dict:
    """Přidá/nahradí mockupy z masteru kandidáta (W, bod 127).

    Vlastní syntetické scény nemají externí assety.
    stored_mockup_templates jsou jména šablon uložených v editoru
    mockupů (bod 143): rám se bere z editoru a licence z registru;
    použitelné jsou jen šablony s usable_for_creation=True
    z mockup_templates, ostatní se fail-closed odmítnou s důvodem.
    Externí šablona v template_mockups musí mít template_path,
    config rámu, source/license/proof_path/allowed_use a volitelně
    sha256.
    """
    from manager import composition

    if template_mockups is not None \
            and not isinstance(template_mockups, list):
        raise ValueError("template_mockups musí být seznam šablon.")
    if stored_mockup_templates is not None and not isinstance(
            stored_mockup_templates, list):
        raise ValueError(
            "stored_mockup_templates musí být seznam jmen šablon "
            "z editoru mockupů.")
    if dry_run:
        # Validace šablon a existence kandidáta bez zápisu.
        normalized = composition._normalize_options(
            {"template_mockups": template_mockups or [],
             "stored_mockup_templates": stored_mockup_templates or []},
            allowed_roots=_allowed_roots())
        return _plan(
            "generation_mockups_create",
            _ref_blockers([("generation_candidates", candidate_id,
                            "Kandidát")]),
            candidate_id=int(candidate_id), own_scenes=own_scenes,
            template_count=len(normalized["template_mockups"]),
            stored_mockup_templates=normalized[
                "stored_mockup_templates"],
            replace_mockups=replace_mockups)
    with _write_conn() as conn:
        return composition.create_candidate_mockups(
            conn, int(candidate_id), own_scenes=own_scenes,
            template_mockups=template_mockups or [],
            stored_mockup_templates=stored_mockup_templates or [],
            replace_mockups=replace_mockups,
            allowed_roots=_allowed_roots())


# ---------------------------------------------------------------------------
# Lokalizace a verze listingů
# ---------------------------------------------------------------------------

def _normalize_language(language: str) -> str:
    """Primární subtag jazyka ověřený proti whitelistu (bod 55)."""
    from manager import product_types

    primary = str(language or "").strip().lower().replace(
        "_", "-").split("-")[0]
    if primary not in product_types.SUPPORTED_LANGUAGES:
        raise ValueError(
            f"Nepodporovaný jazyk lokalizace: {language!r}. Povolené "
            f"jazyky: {', '.join(product_types.SUPPORTED_LANGUAGES)}.")
    return primary


@mcp_tool("manager_localization_create")
def manager_localization_create(listing_id: int, language: str, title: str,
                                description: str, tags: str,
                                demand_evidence: Optional[str] = None,
                                dry_run: bool = False,
                                idempotency_key: str = "") -> dict:
    """Založí/aktualizuje návrh lokalizace listingu (interní id z DB).

    Francouzština/nizozemština vyžadují podklad o ověřené poptávce
    (bod 55). Opakované uložení návrhu vrátí lokalizaci do stavu
    draft a zruší předchozí lidskou kontrolu. Schválení lokalizace
    patří majiteli v GUI (approve_localization MCP nevystavuje).
    """
    from manager import product_types

    language = _normalize_language(language)
    _require_text(title, "Název lokalizace")
    _require_text(description, "Popis lokalizace")
    if not any(tag.strip() for tag in str(tags or "").split(",")):
        raise ValueError("Tagy lokalizace nesmí být prázdné.")
    if dry_run:
        blockers = _ref_blockers([("listings", listing_id, "Listing")])
        existing_id = None
        if not blockers:
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT id, demand_evidence FROM "
                    "listing_localizations WHERE listing_id = ? "
                    "AND language = ?",
                    (int(listing_id), language)).fetchone()
            existing_id = row[0] if row else None
            if language in product_types.DEMAND_GATED_LANGUAGES \
                    and not str(demand_evidence or "").strip() \
                    and not (row and str(row[1] or "").strip()):
                blockers.append(
                    f"lokalizace do '{language}' vyžaduje podklad o "
                    "ověřené poptávce z analytiky (bod 55)")
        return _plan("localization_create", blockers,
                     listing_id=int(listing_id), language=language,
                     mode="update_draft" if existing_id else "insert",
                     existing_localization_id=existing_id,
                     warning="uložení návrhu ruší předchozí lidskou "
                             "kontrolu" if existing_id else None)
    with _write_conn() as conn:
        localization_id = product_types.create_localization(
            conn, int(listing_id), language, title=title,
            description=description, tags=tags,
            demand_evidence=demand_evidence)
    return {"localization_id": localization_id,
            "listing_id": int(listing_id), "language": language,
            "status": "draft"}


@mcp_tool("manager_localization_human_review")
def manager_localization_human_review(localization_id: int,
                                      reviewed_by: str,
                                      economics_note: str,
                                      dry_run: bool = False,
                                      idempotency_key: str = "") -> dict:
    """Zaznamená lidskou kontrolu překladu a spočítanou ekonomiku (bod 54).

    Kontrolu provádí člověk — nástroj ji jen eviduje, nenahrazuje;
    reviewed_by proto musí být jméno kontrolující osoby, ne AI.
    Schválení lokalizace pak patří majiteli v GUI.
    """
    from manager import product_types

    reviewer = _require_text(reviewed_by, "Kontrolující osoba")
    _require_text(economics_note, "Poznámka o ekonomice lokalizace")
    if reviewer.lower() in ("ai", "muse", "mcp_server", "mcp", "bot",
                            "chatgpt", "claude"):
        raise ValueError(
            "Lidskou kontrolu překladu musí provést člověk; "
            "reviewed_by nesmí být AI/nástroj (bod 54).")
    if dry_run:
        blockers = _ref_blockers([("listing_localizations",
                                   localization_id, "Lokalizace")])
        status = None
        if not blockers:
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT status FROM listing_localizations "
                    "WHERE id = ?", (int(localization_id),)).fetchone()
                status = row[0] if row else None
        return _plan("localization_human_review", blockers,
                     localization_id=int(localization_id),
                     current_status=status, reviewed_by=reviewer)
    with _write_conn() as conn:
        product_types.record_human_review(
            conn, int(localization_id), reviewed_by=reviewer,
            economics_note=economics_note)
    return {"localization_id": int(localization_id),
            "status": "human_reviewed", "reviewed_by": reviewer}


@mcp_tool("manager_listing_versions_list")
def manager_listing_versions_list(listing_id: int) -> dict:
    """Historie verzí obsahu listingu (interní id z DB) (R)."""
    from manager import product_types

    with _read_conn() as conn:
        versions = product_types.list_listing_versions(
            conn, int(listing_id))
    return {"listing_id": int(listing_id), "versions": versions,
            "count": len(versions)}


@mcp_tool("manager_listing_version_update")
def manager_listing_version_update(listing_id: int, reason: str,
                                   title: Optional[str] = None,
                                   description: Optional[str] = None,
                                   tags: Optional[str] = None,
                                   language: Optional[str] = None,
                                   dry_run: bool = False,
                                   idempotency_key: str = "") -> dict:
    """Změní obsah listingu jako novou verzi; předchozí stav jde do historie.

    Měnit lze title/description/tags/language. Cena a měna záměrně
    chybí — mění se jen branou price_change. Jen lokální evidence,
    na Etsy se nic neposílá.
    """
    from manager import product_types

    _require_text(reason, "Důvod změny listingu")
    changes: Dict[str, Any] = {}
    if title is not None:
        changes["title"] = _require_text(title, "Název listingu")
    if description is not None:
        changes["description"] = description
    if tags is not None:
        changes["tags"] = tags
    if language is not None:
        changes["language"] = _normalize_language(language)
    if not changes:
        raise ValueError(
            "Zadej aspoň jedno pole změny (title/description/tags/"
            "language).")
    if dry_run:
        blockers = _ref_blockers([("listings", listing_id, "Listing")])
        current_version = None
        if not blockers:
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT version FROM listings WHERE id = ?",
                    (int(listing_id),)).fetchone()
                current_version = row[0] if row else None
        return _plan("listing_version_update", blockers,
                     listing_id=int(listing_id),
                     current_version=current_version,
                     new_version=(current_version + 1
                                  if current_version else None),
                     changed_fields=sorted(changes), reason=reason)
    with _write_conn() as conn:
        updated = product_types.update_listing_versioned(
            conn, int(listing_id), reason=reason, actor="mcp_server",
            **changes)
    return {"listing_id": int(listing_id), "version": updated["version"],
            "changed_fields": sorted(changes), "listing": updated}


@mcp_tool("manager_listing_version_restore")
def manager_listing_version_restore(listing_id: int, version: int,
                                    dry_run: bool = False,
                                    idempotency_key: str = "") -> dict:
    """Vrátí obsah starší verze listingu jako novou verzi (historie zůstává).

    Obnovuje se jen obsah (název, popis, tagy, jazyk); současná cena
    a měna zůstávají (brána price_change). Jen lokální evidence.
    """
    from manager import product_types

    if dry_run:
        blockers = _ref_blockers([("listings", listing_id, "Listing")])
        current_version = None
        if not blockers:
            with _read_conn() as conn:
                row = conn.execute(
                    "SELECT version FROM listings WHERE id = ?",
                    (int(listing_id),)).fetchone()
                current_version = row[0] if row else None
                target = conn.execute(
                    "SELECT 1 FROM listing_versions "
                    "WHERE listing_id = ? AND version = ?",
                    (int(listing_id), int(version))).fetchone()
            if target is None:
                blockers.append(
                    f"verze {version} listingu {listing_id} neexistuje")
        return _plan("listing_version_restore", blockers,
                     listing_id=int(listing_id),
                     restore_version=int(version),
                     current_version=current_version,
                     new_version=(current_version + 1
                                  if current_version else None))
    with _write_conn() as conn:
        updated = product_types.restore_listing_version(
            conn, int(listing_id), int(version), actor="mcp_server")
    return {"listing_id": int(listing_id),
            "restored_version": int(version),
            "version": updated["version"], "listing": updated}


# ---------------------------------------------------------------------------
# Vazby listingů na Etsy (ověření synchronizací/API)
# ---------------------------------------------------------------------------

@mcp_tool("manager_listing_links_list")
def manager_listing_links_list(sku: Optional[str] = None,
                               folder: Optional[str] = None) -> dict:
    """Vazby produktů na Etsy listingy z databáze (R).

    Bez sku/folder vrátí všechny vazby (by_sku/by_folder), s nimi
    jen vazbu daného produktu. Neověřená vazba není důkaz existence
    listingu na Etsy, ale dál blokuje duplicitní nahrání.
    """
    from manager import listing_links

    if sku or folder:
        link = listing_links.lookup_db_link(sku=sku, folder=folder)
        return {"sku": sku, "folder": folder, "link": link,
                "db_exists": Path(_db_path()).is_file()}
    links = listing_links.all_db_links()
    return {**links, "db_exists": Path(_db_path()).is_file(),
            "count": len(links["by_sku"])}


@mcp_tool("manager_listing_adopt")
def manager_listing_adopt(etsy_listing_id: int, dry_run: bool = False,
                          idempotency_key: str = "") -> dict:
    """Převezme existující Etsy listing do lokální evidence (bod 120).

    Listing načte z Etsy API (jen čtení, na Etsy nic nemění) a založí
    externí produkt EXT-<id> s ověřenou vazbou; idempotentní.
    dry_run=True jen ověří evidenci, Etsy nevolá.
    """
    from manager import listing_links

    if dry_run:
        state = _link_state(int(etsy_listing_id)) \
            if Path(_db_path()).is_file() else None
        return _plan("listing_adopt", [],
                     etsy_listing_id=int(etsy_listing_id),
                     sku=f"EXT-{int(etsy_listing_id)}", current=state)
    from automation.etsy_api import EtsyClient

    listing = EtsyClient.from_env().get_listing(str(int(etsy_listing_id)))
    if not listing or int(listing.get("listing_id") or 0) != int(etsy_listing_id):
        raise ValueError(
            f"Listing {etsy_listing_id} se z Etsy nepodařilo načíst.")
    with _write_conn() as conn:
        result = listing_links.adopt_listing(conn, dict(listing))
    return {**result, "title": listing.get("title")}


def _link_state(etsy_listing_id: int) -> Optional[dict]:
    """Současný stav vazby podle Etsy ID, nebo None (jen čtení)."""
    with _read_conn() as conn:
        columns = {row[1] for row in conn.execute(
            "PRAGMA table_info(listings)")}
        verified = "link_verified_at" if "link_verified_at" in columns \
            else "NULL"
        source = "link_source" if "link_source" in columns else "NULL"
        row = conn.execute(
            f"SELECT id, state, {verified}, {source} FROM listings "
            "WHERE etsy_listing_id = ?", (int(etsy_listing_id),)).fetchone()
    if row is None:
        return None
    return {"internal_listing_id": row[0], "state": row[1],
            "link_verified_at": row[2], "link_source": row[3],
            "verified": bool(row[2])}


@mcp_tool("manager_listing_link_mark_verified")
def manager_listing_link_mark_verified(etsy_listing_id: int, source: str,
                                       evidence: str,
                                       dry_run: bool = False,
                                       idempotency_key: str = "") -> dict:
    """Označí vazbu na Etsy jako ověřenou (jen se skutečným podkladem).

    Ověřená vazba znamená, že listing na Etsy našla synchronizace
    (source='etsy_sync'), nebo vznikl přes API (source='api_upload');
    evidence musí tento podklad popsat a zapíše se do auditu.
    Ověření bez podkladu by obcházelo publikační bránu — běžná cesta
    je start_etsy_sync, tohle je ruční dorovnání evidence.
    """
    from manager import audit, listing_links

    if source not in ("etsy_sync", "api_upload"):
        raise ValueError(
            "Zdroj ověření vazby musí být 'etsy_sync' nebo 'api_upload', "
            f"ne {source!r}.")
    evidence = _require_text(evidence, "Podklad ověření vazby (evidence)")
    if dry_run:
        state = None
        blockers: List[str] = []
        if Path(_db_path()).is_file():
            state = _link_state(int(etsy_listing_id))
            if state is None:
                blockers.append(
                    f"listing s Etsy ID {etsy_listing_id} není "
                    "evidovaný v databázi")
        else:
            blockers.append("databáze řídicí vrstvy chybí")
        return _plan("listing_link_mark_verified", blockers,
                     etsy_listing_id=int(etsy_listing_id), source=source,
                     current=state)
    with _write_conn() as conn:
        found = listing_links.mark_link_verified(
            conn, int(etsy_listing_id), source)
        if not found:
            raise ValueError(
                f"Listing s Etsy ID {etsy_listing_id} není evidovaný "
                "v databázi.")
        row = conn.execute(
            "SELECT id FROM listings WHERE etsy_listing_id = ?",
            (int(etsy_listing_id),)).fetchone()
        audit.log_change(
            conn, actor="mcp_server", entity_type="listings",
            entity_id=row[0], field="link_verified_at",
            new_value=source,
            reason=f"Vazba na Etsy označena jako ověřená přes MCP; "
                   f"podklad: {evidence}")
    return {"etsy_listing_id": int(etsy_listing_id), "verified": True,
            "link_source": source}


@mcp_tool("manager_listing_link_mark_unverified")
def manager_listing_link_mark_unverified(etsy_listing_id: int, reason: str,
                                         source: str = "metadata_import",
                                         dry_run: bool = False,
                                         idempotency_key: str = "") -> dict:
    """Zruší ověření vazby na Etsy (ID v evidenci zůstává).

    Použití: synchronizace listing na Etsy nenašla, nebo nový import
    přinesl jen tvrzení metadat. ID dál blokuje duplicitní nahrání;
    odstranění chybné vazby jako celku je jiná operace (GUI).
    """
    from manager import audit, listing_links

    reason = _require_text(reason, "Důvod zrušení ověření vazby")
    if source not in listing_links.LINK_SOURCES:
        raise ValueError(
            f"Neplatný zdroj vazby: {source!r} (povolené: "
            f"{', '.join(listing_links.LINK_SOURCES)}).")
    if dry_run:
        state = None
        blockers: List[str] = []
        if Path(_db_path()).is_file():
            state = _link_state(int(etsy_listing_id))
            if state is None:
                blockers.append(
                    f"listing s Etsy ID {etsy_listing_id} není "
                    "evidovaný v databázi")
        else:
            blockers.append("databáze řídicí vrstvy chybí")
        return _plan("listing_link_mark_unverified", blockers,
                     etsy_listing_id=int(etsy_listing_id), source=source,
                     current=state)
    with _write_conn() as conn:
        found = listing_links.mark_link_unverified(
            conn, int(etsy_listing_id), source)
        if not found:
            raise ValueError(
                f"Listing s Etsy ID {etsy_listing_id} není evidovaný "
                "v databázi.")
        row = conn.execute(
            "SELECT id FROM listings WHERE etsy_listing_id = ?",
            (int(etsy_listing_id),)).fetchone()
        audit.log_change(
            conn, actor="mcp_server", entity_type="listings",
            entity_id=row[0], field="link_verified_at", new_value=None,
            reason=f"Ověření vazby na Etsy zrušeno přes MCP: {reason}")
    return {"etsy_listing_id": int(etsy_listing_id), "verified": False,
            "link_source": source}


# ---------------------------------------------------------------------------
# Ověření záloh a obnova databáze (D, dvoufázově, bod 107)
# ---------------------------------------------------------------------------

@mcp_tool("manager_backup_verify")
def manager_backup_verify(backup_path: str) -> dict:
    """Ověří integritu zálohy databáze a vrátí verzi schématu a počty (R).

    Cesta musí být uvnitř povolených kořenů; ověření zálohu nemění
    (čtení mode=ro). Vytvoření zálohy: manager_backup_database.
    """
    from manager import backup

    path = _allowed_file(backup_path, "Záloha databáze")
    try:
        result = backup.verify_database(path)
    except sqlite3.Error as exc:
        raise ValueError(
            f"Soubor {path} není čitelná SQLite databáze: {exc}") from exc
    return {"backup_path": str(path),
            "ok": result["integrity"] == "ok", **result}


@mcp_tool("manager_cloud_backup_verify")
def manager_cloud_backup_verify(bundle_path: str) -> dict:
    """Ověří cloud export balíček: otisky, manifest a integritu DB (R).

    Cesta musí být uvnitř povolených kořenů. Šifrovaný balíček
    (.zip.enc) přes MCP ověřit nelze — heslo ani soukromý klíč se
    přes MCP neposílají; test obnovy běží lokálně přes CLI.
    Vytvoření balíčku: manager_cloud_backup.
    """
    from manager import cloud_backup

    path = _allowed_file(bundle_path, "Cloud záloha (balíček)")
    try:
        result = cloud_backup.verify_export_bundle(path)
    except Exception as exc:  # BadZipFile/JSON/chybějící manifest apod.
        if isinstance(exc, ValueError) and "šifrovan" in str(exc):
            raise ValueError(
                f"{exc} Heslo ani soukromý klíč přes MCP neposílej; "
                "balíček ověř lokálně přes CLI na notebooku.") from exc
        raise ValueError(
            f"Balíček {path} nelze ověřit: "
            f"{type(exc).__name__}: {exc}") from exc
    return {"bundle_path": str(path), **result}


def _db_locked(target: Path) -> bool:
    """Drží cílovou DB jiné spojení? (zkouška exkluzivního zámku).

    Bez zápisu: BEGIN EXCLUSIVE + ROLLBACK. WAL checkpoint se tu
    nedělá (měnil by soubory); plnou kontrolu při živé obnově dělá
    manager.backup.restore_database (bod 107).
    """
    if not target.is_file():
        return False
    conn = sqlite3.connect(target, timeout=0)
    try:
        conn.execute("PRAGMA busy_timeout = 0")
        try:
            conn.execute("BEGIN EXCLUSIVE")
            conn.execute("ROLLBACK")
        except sqlite3.OperationalError:
            return True
        return False
    finally:
        conn.close()


@mcp_tool("manager_db_restore")
def manager_db_restore(backup_path: str, dry_run: bool = True,
                       confirm_token: str = "",
                       idempotency_key: str = "") -> dict:
    """Obnoví databázi řídicí vrstvy ze zálohy (D, dvoufázově, bod 107).

    dry_run=True (výchozí) ověří zálohu (integrita, verze schématu,
    počty), cíl a zámek databáze a vydá confirm_token. Živá obnova
    jen s confirm_tokenem a jen při zastavené aplikaci: zamčenou DB
    (běžící GUI) odmítne s návodem. Před přepsáním vznikne
    bezpečnostní záloha současné DB. Cíl je vždy databáze řídicí
    vrstvy (MANAGER_DB_PATH), záloha musí být v povolených kořenech.
    """
    from manager import backup

    path = _allowed_file(backup_path, "Záloha databáze pro obnovu")
    target = Path(_db_path())
    if dry_run:
        blockers: List[str] = []
        try:
            check = backup.verify_database(path)
        except sqlite3.Error as exc:
            check = {"integrity": f"nečitelná databáze: {exc}",
                     "version": None, "counts": {}}
        if check["integrity"] != "ok":
            blockers.append(
                f"záloha neprošla kontrolou integrity: "
                f"{check['integrity']}")
        if target.exists() and path.resolve() == target.resolve():
            blockers.append(
                "záloha a cílová databáze jsou tentýž soubor")
        locked = _db_locked(target)
        if locked:
            blockers.append(
                "databázi drží jiné spojení (běžící GUI); obnovu lze "
                "provést jen při zastavené aplikaci — zavři GUI "
                "a dry-run zopakuj")
        return _plan("db_restore", blockers, backup_path=str(path),
                     target_db=str(target),
                     target_exists=target.is_file(),
                     target_locked=locked, backup_check=check,
                     safety_backup="před obnovou vznikne bezpečnostní "
                                   "záloha současné databáze")
    if target.exists() and path.resolve() == target.resolve():
        raise ValueError(
            "Záloha a cílová databáze jsou tentýž soubor; obnova se "
            "neprovádí.")
    try:
        check = backup.verify_database(path)
    except sqlite3.Error as exc:
        raise ValueError(
            f"Záloha {path} není čitelná SQLite databáze: {exc}") from exc
    if check["integrity"] != "ok":
        raise ValueError(
            f"Záloha {path} neprošla kontrolou integrity: "
            f"{check['integrity']}; obnova se neprovádí.")
    if _db_locked(target):
        raise PermissionError(
            f"Databáze {target} je zamčená jiným spojením; obnovu lze "
            "provést jen při zastavené aplikaci (zavři GUI, MCP server "
            "sám databázi mezi voláními nedrží) a zopakovat včetně "
            "nového dry-runu.")
    result = backup.restore_database(path)
    return {"backup_path": str(path), "target_db": str(target),
            "restored": True, **result}


@mcp_tool("manager_pending_sync_list")
def manager_pending_sync_list(include_resolved: bool = False) -> dict:
    """Reconciliační záznamy pending-sync (bod 107/115).

    Záznamy vznikají, když evidence po API akci selže; seznam je
    podklad pro ruční reconciliaci, nic se samo neopravuje.
    """
    from manager import pending_sync

    records = pending_sync.list_pending_sync(
        _db_path(), include_resolved=include_resolved)
    return {"records": records, "count": len(records)}


@mcp_tool("manager_pending_sync_resolve")
def manager_pending_sync_resolve(entry_id: str, resolution: str = "",
                                 dry_run: bool = False,
                                 idempotency_key: str = "") -> dict:
    """Uzavře pending-sync záznam po ruční reconciliaci (bod 115).

    Uzavření jen eviduje, že nesoulad byl vyřešen; samo nic
    neopravuje. ``resolution`` popisuje, jak byl nesoulad srovnán.
    """
    from manager import pending_sync

    if not str(entry_id or "").strip():
        raise ValueError("entry_id je povinné.")
    records = pending_sync.list_pending_sync(
        _db_path(), include_resolved=True)
    entry = next((r for r in records
                  if str(r.get("id")) == str(entry_id)), None)
    if entry is None:
        raise ValueError(f"Pending-sync záznam {entry_id} neexistuje.")
    if dry_run:
        return {"dry_run": True, "action": "manager_pending_sync_resolve",
                "entry": entry, "ready": not entry.get("resolved_at")}
    if entry.get("resolved_at"):
        return {"resolved": False, "entry": entry,
                "note": "Záznam už je uzavřený."}
    ok = pending_sync.resolve_pending_sync(
        str(entry_id), _db_path(), resolution=resolution)
    return {"resolved": bool(ok), "entry_id": str(entry_id)}



# ---------------------------------------------------------------------------
# Body 132–134: seed poplatků, API snapshoty a listing health
# ---------------------------------------------------------------------------

@mcp_tool("manager_fee_rates_seed_cz")
def manager_fee_rates_seed_cz(dry_run: bool = True,
                              idempotency_key: str = "") -> dict:
    """Seed potvrzených CZ/EUR sazeb poplatků (W, bod 132).

    Sazby potvrdil majitel 12. 12. 2026 (CZ bez DIČ, EUR; listing
    0,20 USD, transakční 6,5 %, platební 4 % + 0,30 EUR,
    regulatorní 0, DPH na poplatcích 21 %). Dry-run je výchozí a
    nic nezapisuje. Živý běh je idempotentní, auditovávaný a při
    odlišné ručně upravené sazbě nic nepřepíše ani částečně
    nevloží; vrátí konflikty.
    """
    from manager import pricing

    path = Path(_db_path())
    if not path.is_file() or path.stat().st_size == 0:
        return _plan(
            "fee_rates_seed_cz",
            ["databáze řídicí vrstvy chybí; nejdřív importuj produkty"],
            rates=[dict(rate) for rate in pricing.CONFIRMED_FEE_RATES_CZ],
            source=pricing.CONFIRMED_FEE_RATES_CZ_SOURCE,
            valid_from=pricing.CONFIRMED_FEE_RATES_CZ_VALID_FROM)
    if dry_run:
        with _read_conn() as conn:
            result = pricing.seed_confirmed_fee_rates_cz(
                conn, dry_run=True, actor="mcp_server")
        return {"dry_run": True, "action": "fee_rates_seed_cz",
                "blockers": (["existuje konflikt s ručně upravenou sazbou"]
                             if result["conflicts"] else []),
                **result}
    with _write_conn() as conn:
        result = pricing.seed_confirmed_fee_rates_cz(
            conn, dry_run=False, actor="mcp_server")
    return {"action": "fee_rates_seed_cz", **result}


def _snapshot_preview() -> dict:
    from datetime import datetime, timezone

    from manager import db as manager_db

    today = datetime.now(timezone.utc).date().isoformat()
    path = Path(_db_path())
    blockers = []
    local_active = []
    existing_today = None
    schema_version = None
    if not path.is_file() or path.stat().st_size == 0:
        blockers.append(
            "databáze řídicí vrstvy chybí; nejdřív importuj produkty")
    else:
        with _read_conn() as conn:
            schema_version = manager_db.current_version(conn)
            columns = {row[1] for row in conn.execute(
                "PRAGMA table_info(listings)")}
            if {"id", "etsy_listing_id", "state"} <= columns:
                local_active = [dict(row) for row in conn.execute(
                    "SELECT id AS listing_id, etsy_listing_id, title "
                    "FROM listings WHERE state IN ('active', 'published') "
                    "AND etsy_listing_id IS NOT NULL ORDER BY id")]
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "listing_api_snapshots" in tables:
                existing_today = conn.execute(
                    "SELECT COUNT(*) FROM listing_api_snapshots "
                    "WHERE snapshot_date = ?", (today,)).fetchone()[0]
            else:
                blockers.append(
                    "databáze čeká na migraci v14; živý sběr ji "
                    "aplikuje před zápisem snapshotů")
    return {
        "snapshot_date_utc": today,
        "schema_version": schema_version,
        "local_active_listings": local_active,
        "local_active_count": len(local_active),
        "existing_snapshots_today": existing_today,
        "blockers": blockers,
        "note": "Sběr jen čte Etsy API (active listingy, views a "
                "num_favorers) a zapisuje lokální denní snapshot; "
                "na Etsy nic nemění. Nejde o Etsy Stats visits.",
    }


@mcp_tool("manager_listing_api_snapshots_collect")
def manager_listing_api_snapshots_collect(
        dry_run: bool = True, confirm_token: str = "",
        idempotency_key: str = "") -> dict:
    """Denní sběr views/num_favorers aktivních listingů (X, bod 133).

    Dvoufázově: dry-run bez sítě vrátí plán a confirm_token. Živý
    běh jen čte Etsy API se stránkováním, na Etsy nic nemění a
    idempotentně zapíše jeden snapshot na listing a UTC den.
    Chybějící čítač zůstává neznámý (NULL), ne nula.
    """
    from datetime import datetime, timezone

    from manager import audit, listing_snapshots

    preview = _snapshot_preview()
    if dry_run:
        return {"dry_run": True,
                "action": "listing_api_snapshots_collect",
                "ready": not preview["blockers"]
                or all("migraci v14" in item
                       for item in preview["blockers"]),
                **preview}
    if not str(idempotency_key or "").strip():
        raise ValueError(
            "Živý sběr API snapshotů vyžaduje idempotency_key.")
    fatal = [item for item in preview["blockers"]
             if "migraci v14" not in item]
    if fatal:
        raise ValueError("; ".join(fatal))
    from automation.etsy_api import EtsyClient

    client = EtsyClient.from_env()
    listings = []
    offset = 0
    while True:
        page = client.get_shop_listings(
            state="active", limit=100, offset=offset)
        if page is None:
            raise RuntimeError(
                "Etsy API nevrátilo seznam aktivních listingů; "
                "snapshoty se nezapsaly.")
        listings.extend(page)
        if len(page) < 100:
            break
        offset += len(page)
        if offset >= 10000:
            raise RuntimeError(
                "Etsy API vrátilo neočekávaně mnoho listingů; "
                "sběr byl z bezpečnostních důvodů zastaven.")
    local_by_etsy = {
        int(item["etsy_listing_id"]): int(item["listing_id"])
        for item in preview["local_active_listings"]}
    enriched = []
    for item in listings:
        row = dict(item)
        etsy_id = row.get("listing_id", row.get("etsy_listing_id"))
        try:
            local_id = local_by_etsy.get(int(etsy_id))
        except (TypeError, ValueError):
            local_id = None
        if local_id is not None:
            row["local_listing_id"] = local_id
        enriched.append(row)
    captured_at = datetime.now(timezone.utc)
    with _write_conn() as conn:
        report = listing_snapshots.record_snapshots(
            conn, enriched, captured_at=captured_at, source="etsy_api")
        audit.log_change(
            conn, actor="mcp_server",
            entity_type="listing_api_snapshots", entity_id=0,
            field="collect",
            new_value=(f"inserted={report['inserted']} "
                       f"updated={report['updated']} "
                       f"unchanged={report['unchanged']}"),
            reason="Denní read-only sběr views/num_favorers z Etsy API "
                   "(bod 133)", commit=False)
        conn.commit()
    return {"action": "listing_api_snapshots_collect",
            "snapshot_date_utc": captured_at.date().isoformat(),
            "captured_at": captured_at.isoformat(timespec="seconds"),
            "api_active_listings": len(listings),
            **report,
            "note": preview["note"]}


@mcp_tool("manager_listing_api_snapshots_list")
def manager_listing_api_snapshots_list(
        etsy_listing_id: Optional[int] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        limit: Optional[int] = None) -> dict:
    """Uložené denní API snapshoty views/num_favorers (R, bod 133)."""
    from manager import listing_snapshots

    if limit is not None and not 1 <= int(limit) <= 10000:
        raise ValueError("limit musí být 1–10000.")
    try:
        with _read_conn() as conn:
            rows = listing_snapshots.list_snapshots(
                conn, etsy_listing_id, date_from=date_from,
                date_to=date_to, limit=limit)
    except listing_snapshots.SnapshotTableMissingError as exc:
        return {"snapshots": [], "count": 0, "unknown": [str(exc)],
                "note": "Snapshoty zatím nejsou k dispozici; "
                        "neznamená to nulové views/favorites."}
    return {"snapshots": rows, "count": len(rows), "unknown": [],
            "note": "Kumulativní čítače z Etsy API, ne Etsy Stats visits."}


@mcp_tool("manager_listing_api_snapshots_increments")
def manager_listing_api_snapshots_increments(
        etsy_listing_id: Optional[int] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None) -> dict:
    """Přírůstky mezi srovnatelnými API snapshoty (R, bod 133).

    Záporný rozdíl čítače je reset/neznámý a přírůstek je null,
    nikdy záporné číslo. Chybějící hodnota je rovněž neznámá.
    """
    from manager import listing_snapshots

    try:
        with _read_conn() as conn:
            rows = listing_snapshots.snapshot_increments(
                conn, etsy_listing_id, date_from=date_from,
                date_to=date_to)
    except listing_snapshots.SnapshotTableMissingError as exc:
        return {"increments": [], "count": 0, "unknown": [str(exc)]}
    return {"increments": rows, "count": len(rows), "unknown": []}


def _health_delivery_urls(conn) -> dict:
    """Delivery URL z listing_data.json podle SKU/product_id, jen čtení."""
    import json

    urls: dict = {}
    try:
        rows = conn.execute(
            "SELECT id, sku, product_folder_path FROM products").fetchall()
    except Exception:  # noqa: BLE001 - health má hlásit unknown, ne spadnout
        rows = []
    for row in rows:
        folder = row["product_folder_path"]
        if not folder:
            continue
        meta_path = Path(folder) / "03_Metadata" / "listing_data.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            url = str((meta.get("delivery") or {}).get(
                "download_url") or "")
        except (OSError, ValueError, AttributeError):
            continue
        urls[row["id"]] = url or None
        if row["sku"]:
            urls[row["sku"]] = url or None
    try:
        from gui import products as gui_products

        for item in gui_products.list_products():
            sku = item.get("sku") or str(item.get("folder") or "").split("_")[0]
            if not sku or sku in urls:
                continue
            detail = gui_products.get_product(item["kind"], item["folder"])
            urls[sku] = detail.get("download_url") or None
    except Exception:  # noqa: BLE001 - sklad nemusí být dostupný
        pass
    return urls


@mcp_tool("manager_listing_health")
def manager_listing_health(product_id: Optional[int] = None,
                           sku: Optional[str] = None) -> dict:
    """Listing health a prioritizovaný další krok (R, bod 134).

    Jen čte lokální DB, listing_data.json a lokální stav zálohy.
    Nekontaktuje Etsy a nic automaticky nepublikuje, nemaže ani
    nemění cenu. Neznámé hodnoty jsou explicitně neznámé.
    """
    from manager import cloud_backup_sync, listing_health

    try:
        backup_status = cloud_backup_sync.backup_status()
    except Exception as exc:  # noqa: BLE001 - health nesmí spadnout
        backup_status = {"last_error": f"stav zálohy nelze přečíst: {exc}"}
    with _read_conn() as conn:
        return listing_health.listing_health(
            conn, backup_status=backup_status,
            delivery_urls=_health_delivery_urls(conn),
            product_id=product_id, sku=sku)


@mcp_tool("manager_gemini_research_prompt")
def manager_gemini_research_prompt(template_kind: str = "trend",
                                   topic: str = "",
                                   market: str = "",
                                   language: str = "") -> dict:
    """Zadání pro ruční Gemini Deep Research rešerši (R, bod 144).

    Jen vygeneruje text zadání (trendy/konkurence/SEO, evropský trh,
    povinné citace a datum) pro ruční běh v aplikaci Gemini; žádná
    síť, API ani klíč. Bez tématu vrátí seznam šablon.
    """
    from manager import gemini_research

    if not str(topic or "").strip():
        return {"templates": gemini_research.template_kinds(),
                "default_market": gemini_research.DEFAULT_MARKET,
                "default_language": gemini_research.DEFAULT_LANGUAGE,
                "prompt": None}
    prompt = gemini_research.build_prompt(
        template_kind, topic,
        market=market or gemini_research.DEFAULT_MARKET,
        language=language or gemini_research.DEFAULT_LANGUAGE)
    return {"template_kind": template_kind, "topic": topic.strip(),
            "prompt": prompt}


@mcp_tool("manager_gemini_research_import")
def manager_gemini_research_import(query: str, report_text: str,
                                   run_at: str,
                                   template_kind: str = "",
                                   market: str = "",
                                   language: str = "",
                                   dry_run: bool = False,
                                   idempotency_key: str = "") -> dict:
    """Import hotové zprávy Gemini Deep Research do research_runs (W, bod 144).

    Zpráva vznikla ručně v Gemini (free plán); nástroj ji jen ověří a
    uloží se source=gemini_deep_research, datem a URL zdrojů.
    Idempotentní podle hashe obsahu; zpráva bez zdrojů se uloží
    označená sources_missing. Dry-run jen validuje, nic nezapisuje.
    """
    from manager import gemini_research

    if dry_run:
        data = gemini_research.validate_import(
            query, report_text, run_at, template_kind)
        return _plan(
            "gemini_research_import", [],
            query=data["query"], run_at=data["run_at"],
            template_kind=data["template_kind"] or None,
            source_urls=data["source_urls"],
            sources_missing=data["sources_missing"],
            content_sha256=data["content_sha256"],
            char_count=data["char_count"])
    with _write_conn() as conn:
        return gemini_research.import_report(
            conn, query=query, report_text=report_text, run_at=run_at,
            template_kind=template_kind,
            market=market or gemini_research.DEFAULT_MARKET,
            language=language or gemini_research.DEFAULT_LANGUAGE,
            imported_via="mcp")


@mcp_tool("manager_gemini_research_list")
def manager_gemini_research_list(limit: int = 20,
                                 include_text: bool = False) -> dict:
    """Uložené Gemini Deep Research rešerše z research_runs (R, bod 144)."""
    from manager import gemini_research

    with _read_conn() as conn:
        reports = gemini_research.list_reports(
            conn, limit=limit, include_text=include_text)
    return {"source": gemini_research.SOURCE, "count": len(reports),
            "reports": reports}


# ---------------------------------------------------------------------------
# Registr nástrojů bodu 115 (integrace v service_layer/access)
# ---------------------------------------------------------------------------

TOOLS_115: Dict[str, Callable] = {
    "manager_keyword_add": manager_keyword_add,
    "manager_keyword_update": manager_keyword_update,
    "manager_keyword_delete": manager_keyword_delete,
    "manager_niche_add": manager_niche_add,
    "manager_niche_detail": manager_niche_detail,
    "manager_niche_link_keyword": manager_niche_link_keyword,
    "manager_niche_link_research": manager_niche_link_research,
    "manager_idea_create": manager_idea_create,
    "manager_idea_score": manager_idea_score,
    "manager_ai_recommendation_add": manager_ai_recommendation_add,
    "manager_ai_recommendations_list": manager_ai_recommendations_list,
    "manager_competitor_import": manager_competitor_import,
    "manager_competitor_price_history": manager_competitor_price_history,
    "manager_experiment_create": manager_experiment_create,
    "manager_experiment_baseline": manager_experiment_baseline,
    "manager_experiment_close": manager_experiment_close,
    "manager_campaign_create": manager_campaign_create,
    "manager_content_plan": manager_content_plan,
    "manager_content_list": manager_content_list,
    "manager_content_mark_published": manager_content_mark_published,
    "manager_content_results": manager_content_results,
    "manager_channel_report": manager_channel_report,
    "manager_seasonal_event_add": manager_seasonal_event_add,
    "manager_cost_add": manager_cost_add,
    "manager_fee_rate_add": manager_fee_rate_add,
    "manager_price_simulate": manager_price_simulate,
    "manager_price_propose": manager_price_propose,
    "manager_analytics_import_orders": manager_analytics_import_orders,
    "manager_analytics_import_traffic": manager_analytics_import_traffic,
    "manager_checklist_create": manager_checklist_create,
    "manager_checklist_get": manager_checklist_get,
    "manager_checklist_complete_item": manager_checklist_complete_item,
    "manager_checklist_access_link": manager_checklist_access_link,
    "manager_checklist_mark_ready": manager_checklist_mark_ready,
    "manager_license_evidence_add": manager_license_evidence_add,
    "manager_license_evidence_add_pollinations":
        manager_license_evidence_add_pollinations,
    "manager_license_evidence_verify": manager_license_evidence_verify,
    "manager_generation_evidence_record":
        manager_generation_evidence_record,
    "manager_generation_candidate_select":
        manager_generation_candidate_select,
    "manager_generation_candidate_reject":
        manager_generation_candidate_reject,
    "manager_generation_asset_evidence_add":
        manager_generation_asset_evidence_add,
    "manager_generation_provenance_export":
        manager_generation_provenance_export,
    "manager_generation_evidence_verify":
        manager_generation_evidence_verify,
    "manager_generation_batch_create": manager_generation_batch_create,
    "manager_generation_batch_record": manager_generation_batch_record,
    "manager_generation_batches_list": manager_generation_batches_list,
    "manager_generation_batch_detail": manager_generation_batch_detail,
    "manager_generation_candidates_list":
        manager_generation_candidates_list,
    "manager_generation_candidate_detail":
        manager_generation_candidate_detail,
    "manager_generation_candidate_thumbnail":
        manager_generation_candidate_thumbnail,
    "manager_generation_candidate_checks_set":
        manager_generation_candidate_checks_set,
    "manager_generation_contact_sheet_create":
        manager_generation_contact_sheet_create,
    "manager_generation_retention_preview":
        manager_generation_retention_preview,
    "manager_generation_retention_cleanup":
        manager_generation_retention_cleanup,
    "manager_generation_fonts_list": manager_generation_fonts_list,
    "manager_generation_font_register":
        manager_generation_font_register,
    "manager_generation_upscaler_diagnostics":
        manager_generation_upscaler_diagnostics,
    "manager_generation_cloudflare_diagnostics":
        manager_generation_cloudflare_diagnostics,
    "manager_generation_quota_status": manager_generation_quota_status,
    "manager_generation_quota_estimate":
        manager_generation_quota_estimate,
    "manager_generation_cloudflare_generate":
        manager_generation_cloudflare_generate,
    "manager_generation_compose_candidate":
        manager_generation_compose_candidate,
    "manager_generation_mockups_create":
        manager_generation_mockups_create,
    "manager_localization_create": manager_localization_create,
    "manager_localization_human_review": manager_localization_human_review,
    "manager_listing_versions_list": manager_listing_versions_list,
    "manager_listing_version_update": manager_listing_version_update,
    "manager_listing_version_restore": manager_listing_version_restore,
    "manager_listing_links_list": manager_listing_links_list,
    "manager_listing_adopt": manager_listing_adopt,
    "manager_listing_link_mark_verified":
        manager_listing_link_mark_verified,
    "manager_listing_link_mark_unverified":
        manager_listing_link_mark_unverified,
    "manager_backup_verify": manager_backup_verify,
    "manager_cloud_backup_verify": manager_cloud_backup_verify,
    "manager_db_restore": manager_db_restore,
    "manager_pending_sync_list": manager_pending_sync_list,
    "manager_pending_sync_resolve": manager_pending_sync_resolve,
    "manager_fee_rates_seed_cz": manager_fee_rates_seed_cz,
    "manager_listing_api_snapshots_collect":
        manager_listing_api_snapshots_collect,
    "manager_listing_api_snapshots_list":
        manager_listing_api_snapshots_list,
    "manager_listing_api_snapshots_increments":
        manager_listing_api_snapshots_increments,
    "manager_listing_health": manager_listing_health,
    "manager_gemini_research_prompt": manager_gemini_research_prompt,
    "manager_gemini_research_import": manager_gemini_research_import,
    "manager_gemini_research_list": manager_gemini_research_list,
}

RISK_115: Dict[str, str] = {
    # R — čtení
    "manager_niche_detail": "R",
    "manager_ai_recommendations_list": "R",
    "manager_competitor_price_history": "R",
    "manager_content_list": "R",
    "manager_channel_report": "R",
    "manager_price_simulate": "R",
    "manager_checklist_get": "R",
    "manager_license_evidence_verify": "R",
    "manager_generation_evidence_verify": "R",
    "manager_generation_batches_list": "R",
    "manager_generation_batch_detail": "R",
    "manager_generation_candidates_list": "R",
    "manager_generation_candidate_detail": "R",
    "manager_generation_candidate_thumbnail": "R",
    "manager_generation_retention_preview": "R",
    "manager_generation_fonts_list": "R",
    "manager_generation_upscaler_diagnostics": "R",
    "manager_generation_cloudflare_diagnostics": "R",
    "manager_generation_quota_status": "R",
    "manager_generation_quota_estimate": "R",
    "manager_listing_versions_list": "R",
    "manager_listing_links_list": "R",
    "manager_backup_verify": "R",
    "manager_cloud_backup_verify": "R",
    "manager_pending_sync_list": "R",
    "manager_listing_api_snapshots_list": "R",
    "manager_listing_api_snapshots_increments": "R",
    "manager_listing_health": "R",
    "manager_gemini_research_prompt": "R",
    "manager_gemini_research_list": "R",
    # W — lokální zápis
    "manager_keyword_add": "W",
    "manager_keyword_update": "W",
    "manager_niche_add": "W",
    "manager_niche_link_keyword": "W",
    "manager_niche_link_research": "W",
    "manager_idea_create": "W",
    "manager_idea_score": "W",
    "manager_ai_recommendation_add": "W",
    "manager_competitor_import": "W",
    "manager_experiment_create": "W",
    "manager_experiment_baseline": "W",
    "manager_experiment_close": "W",
    "manager_campaign_create": "W",
    "manager_content_plan": "W",
    "manager_content_mark_published": "W",
    "manager_content_results": "W",
    "manager_seasonal_event_add": "W",
    "manager_cost_add": "W",
    "manager_fee_rate_add": "W",
    "manager_price_propose": "W",
    "manager_analytics_import_orders": "W",
    "manager_analytics_import_traffic": "W",
    "manager_checklist_create": "W",
    "manager_checklist_complete_item": "W",
    "manager_checklist_access_link": "W",
    "manager_checklist_mark_ready": "W",
    "manager_license_evidence_add": "W",
    "manager_license_evidence_add_pollinations": "W",
    "manager_generation_evidence_record": "W",
    "manager_generation_candidate_select": "W",
    "manager_generation_candidate_reject": "W",
    "manager_generation_asset_evidence_add": "W",
    "manager_generation_provenance_export": "W",
    "manager_generation_batch_create": "W",
    "manager_generation_batch_record": "W",
    "manager_generation_candidate_checks_set": "W",
    "manager_generation_contact_sheet_create": "W",
    "manager_generation_retention_cleanup": "W",
    "manager_generation_font_register": "W",
    "manager_generation_compose_candidate": "W",
    "manager_generation_mockups_create": "W",
    "manager_localization_create": "W",
    "manager_localization_human_review": "W",
    "manager_listing_version_update": "W",
    "manager_listing_version_restore": "W",
    "manager_listing_adopt": "W",
    "manager_listing_link_mark_verified": "W",
    "manager_listing_link_mark_unverified": "W",
    "manager_pending_sync_resolve": "W",
    "manager_fee_rates_seed_cz": "W",
    "manager_gemini_research_import": "W",
    # X — živé generování se spotřebou kvóty (bod 128)
    "manager_generation_cloudflare_generate": "X",
    "manager_listing_api_snapshots_collect": "X",
    # D — destruktivní (dvoufázově s confirm_tokenem)
    "manager_keyword_delete": "D",
    "manager_db_restore": "D",
}

# D nástroje vyžadující dvoufázové potvrzení (bod 110).
CONFIRM_115 = frozenset({
    "manager_keyword_delete",
    "manager_db_restore",
    "manager_generation_retention_cleanup",
    "manager_generation_cloudflare_generate",
    "manager_listing_api_snapshots_collect",
})

# Síť volá hlídané Cloudflare generování bodu 128 a read-only
# sběr API snapshotů bodu 133; ostatní nástroje modulu berou data
# od volajícího nebo pracují lokálně.
OPEN_WORLD_115 = frozenset({
    "manager_generation_cloudflare_generate",
    "manager_listing_api_snapshots_collect",
})
