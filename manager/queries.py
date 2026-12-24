"""Dotazy řídicí vrstvy pro GUI přehledy (bod 26).

Poškozená nebo nečitelná databáze nesmí shodit GUI stránku výjimkou:
dotazy v takovém případě vrátí ``db_error`` se srozumitelnou českou
hláškou (bez textu výjimky) a prázdná data. Stejně tak neplatné
období vrátí ``period_error`` jako upozornění pro uživatele.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import date
from pathlib import Path

from manager import backup as backup_mod
from manager import db, listing_links

logger = logging.getLogger(__name__)

# Cesta k databázi má jediné místo: manager.backup.manager_db_path
# (výchozí db.DEFAULT_DB_PATH, přepis přes MANAGER_DB_PATH).
manager_db_path = backup_mod.manager_db_path

DB_ERROR_MESSAGE = (
    "Databázi řídicí vrstvy se nepodařilo přečíst – soubor může být "
    "poškozený nebo nepřístupný. Obnov ji ze zálohy podle "
    "docs/zalohovani-databaze.md, případně zkontroluj cestu "
    "MANAGER_DB_PATH. Stav ověří stránka Monitoring."
)

_PERIOD_RE = re.compile(r"^\d{4}-\d{2}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate_period(period: str) -> str:
    """Chyba formátu měsíce YYYY-MM, nebo prázdný řetězec (v pořádku)."""
    if not period:
        return ""
    if not _PERIOD_RE.match(period):
        return "Období musí být ve tvaru YYYY-MM (např. 2026-12); filtr se nepoužil."
    month = int(period[5:7])
    if not 1 <= month <= 12:
        return "Období musí být platný měsíc ve tvaru YYYY-MM; filtr se nepoužil."
    return ""


def validate_period_range(period_start: str, period_end: str) -> str:
    """Chyba formátu/pořadí dat YYYY-MM-DD, nebo prázdný řetězec."""
    if not period_start and not period_end:
        return ""
    if not period_start or not period_end:
        return "Vyplň obě data období (od i do), nebo nech obě prázdná pro poslední období."
    parsed = []
    for value in (period_start, period_end):
        if not _DATE_RE.match(value):
            return "Data období musí být ve tvaru YYYY-MM-DD (např. 2026-12-01)."
        try:
            parsed.append(date.fromisoformat(value))
        except ValueError:
            return f"Datum {value} neexistuje; zkontroluj období."
    if parsed[0] > parsed[1]:
        return "Začátek období je po jeho konci; prohoď data od/do."
    return ""


def _open(path: Path, *, migrate: bool = False) -> sqlite3.Connection:
    """Otevře databázi; migrace jen na výslovné přání (zápis/start).

    GET přehledy migraci nespouští (vylepšení 8) — čtou schéma tak,
    jak je; zápisové akce GUI si migraci vyžádají samy.
    """
    if migrate:
        db.migrate(path)
    return db.connect(path)


def overview(category: str = "", status: str = "", period: str = "",
             db_path: str | Path | None = None) -> dict:
    """Přehled produktů řídicí vrstvy s filtry kategorie/stav/období.

    Kategorie = product_type (single/bundle), stav = production_status,
    období = měsíc vytvoření záznamu ve tvaru YYYY-MM. Pokud databáze
    ještě neexistuje, vrátí prázdný přehled s příznakem db_exists=False
    (GUI pak vysvětlí, že je potřeba nejdřív importovat produkty).
    Poškozená databáze vrátí db_error, neplatné období period_error.
    """
    path = Path(db_path) if db_path else manager_db_path()
    result = {"db_exists": path.is_file(), "db_error": "", "period_error": "",
              "products": [], "counts": {}, "categories": [], "statuses": []}
    result["period_error"] = validate_period(period)
    if not result["db_exists"]:
        return result
    try:
        conn = _open(path)
    except (sqlite3.Error, OSError):
        logger.exception("Přehled řídicí vrstvy: databázi nelze otevřít (%s)", path)
        result["db_error"] = DB_ERROR_MESSAGE
        return result
    try:
        result["categories"] = [r[0] for r in conn.execute(
            "SELECT DISTINCT product_type FROM products WHERE product_type IS NOT NULL "
            "ORDER BY product_type")]
        result["statuses"] = [r[0] for r in conn.execute(
            "SELECT DISTINCT production_status FROM products ORDER BY production_status")]
        result["counts"] = {
            "products": conn.execute("SELECT COUNT(*) FROM products").fetchone()[0],
            "listings": conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0],
            "research_runs": conn.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0],
            "pending_approvals": conn.execute(
                "SELECT COUNT(*) FROM approvals WHERE decision = 'pending'").fetchone()[0],
        }
        if result["period_error"]:
            return result
        # GET nemigruje: starší schéma bez sloupců ověření vazby se
        # čte jako neověřené vazby, ne jako chyba.
        listing_columns = {row[1] for row in conn.execute(
            "PRAGMA table_info(listings)")}
        verified_sql = ("l.link_verified_at"
                        if "link_verified_at" in listing_columns else "NULL")
        source_sql = ("l.link_source"
                      if "link_source" in listing_columns else "NULL")
        sql = (
            "SELECT p.id AS product_id, p.idea_id, l.id AS listing_id, "
            "p.sku, p.name, p.product_type, p.production_status, p.created_at, "
            "l.etsy_listing_id, l.state, l.price, l.currency, l.url, "
            f"{verified_sql} AS link_verified_at, {source_sql} AS link_source "
            "FROM products p LEFT JOIN listings l ON l.product_id = p.id WHERE 1=1"
        )
        params: list = []
        if category:
            sql += " AND p.product_type = ?"
            params.append(category)
        if status:
            sql += " AND p.production_status = ?"
            params.append(status)
        if period:
            sql += " AND substr(p.created_at, 1, 7) = ?"
            params.append(period)
        sql += " ORDER BY p.sku"
        products = []
        for row in conn.execute(sql, params):
            product = dict(row)
            product["link_verified"] = bool(product["link_verified_at"])
            product["link_warning"] = (
                listing_links.UNVERIFIED_WARNING
                if product["etsy_listing_id"] and not product["link_verified"]
                else "")
            if not product["link_verified"]:
                # URL z neověřeného ID se neprezentuje jako ověřená.
                product["url"] = None
            products.append(product)
        result["products"] = products
        result["counts"]["unverified_links"] = sum(
            1 for p in products if p["link_warning"])
        return result
    except (sqlite3.Error, OSError):
        logger.exception("Přehled řídicí vrstvy: dotaz selhal (%s)", path)
        result.update(db_error=DB_ERROR_MESSAGE, products=[], counts={},
                      categories=[], statuses=[])
        return result
    finally:
        conn.close()


def opportunity_queue(db_path: str | Path | None = None) -> dict:
    """Fronta příležitostí pro GUI (bod 33), seřazená podle skóre."""
    from manager import opportunities

    path = Path(db_path) if db_path else manager_db_path()
    result = {"db_exists": path.is_file(), "db_error": "", "ideas": []}
    if not result["db_exists"]:
        return result
    try:
        conn = _open(path)
        try:
            result["ideas"] = opportunities.list_opportunity_queue(conn)
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        logger.exception("Fronta příležitostí: databázi nelze přečíst (%s)", path)
        result.update(db_error=DB_ERROR_MESSAGE, ideas=[])
    return result


def analytics_dashboard(period_start: str = "", period_end: str = "",
                        db_path: str | Path | None = None) -> dict:
    """KPI dashboard a diagnostika pro GUI (body 44 a 46).

    Obě data prázdná = poslední období. Neplatný formát, chybějící
    jedno datum nebo začátek po konci vrátí period_error a KPI se
    nepočítá. Poškozená databáze vrátí db_error.
    """
    from manager import analytics

    period_error = validate_period_range(period_start, period_end)
    if not period_start and not period_end:
        period_start, period_end = analytics.last_period()
    path = Path(db_path) if db_path else manager_db_path()
    result = {"db_exists": path.is_file(), "db_error": "",
              "period_error": period_error, "period_start": period_start,
              "period_end": period_end, "kpi": None, "diagnostics": [],
              "api_snapshots": {"snapshots": [], "latest": [],
                                "increments": [],
                                "unknown": ["API snapshoty zatím "
                                            "nejsou dostupné"]}}
    if period_error or not result["db_exists"]:
        return result
    try:
        conn = _open(path)
        try:
            result["kpi"] = analytics.kpi_dashboard(conn, period_start, period_end)
            result["diagnostics"] = analytics.diagnostics(conn, period_start, period_end)
            # Bod 133: API čítače jsou samostatná evidence, nikdy se
            # nesčítají s Etsy Stats visits v KPI výše.
            from manager import listing_snapshots

            try:
                snapshots = listing_snapshots.list_snapshots(conn)
                latest = {}
                for row in snapshots:
                    latest[row["etsy_listing_id"]] = row
                result["api_snapshots"] = {
                    "snapshots": snapshots,
                    "latest": list(latest.values()),
                    "increments":
                        listing_snapshots.snapshot_increments(conn),
                    "unknown": [],
                    "note": "Kumulativní views/num_favorers z Etsy "
                            "API, ne Etsy Stats visits.",
                }
            except listing_snapshots.SnapshotTableMissingError as exc:
                result["api_snapshots"] = {
                    "snapshots": [], "latest": [], "increments": [],
                    "unknown": [str(exc)],
                    "note": "Kumulativní views/num_favorers z Etsy "
                            "API, ne Etsy Stats visits.",
                }
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        logger.exception("Analytika řídicí vrstvy: databázi nelze přečíst (%s)", path)
        result.update(db_error=DB_ERROR_MESSAGE, kpi=None, diagnostics=[])
    return result


APPROVAL_TYPE_LABELS = {
    "production": "Výroba",
    "publication": "Publikace",
    "price_change": "Změna ceny",
    "deletion": "Mazání",
}


def pending_approvals(db_path: str | Path | None = None) -> dict:
    """Čekající schválení pro GUI (vylepšení 1), nejstarší první."""
    path = Path(db_path) if db_path else manager_db_path()
    result = {"db_exists": path.is_file(), "db_error": "", "approvals": []}
    if not result["db_exists"]:
        return result
    try:
        conn = _open(path)
        try:
            rows = conn.execute(
                "SELECT id, approval_type, entity_type, entity_id, "
                "requested_by, note, created_at FROM approvals "
                "WHERE decision = 'pending' ORDER BY id").fetchall()
            result["approvals"] = [
                {**dict(row),
                 "type_label": APPROVAL_TYPE_LABELS.get(
                     row["approval_type"], row["approval_type"])}
                for row in rows]
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        logger.exception("Čekající schválení: databázi nelze přečíst (%s)", path)
        result.update(db_error=DB_ERROR_MESSAGE, approvals=[])
    return result
