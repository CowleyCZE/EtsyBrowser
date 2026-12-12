"""Dotazy řídicí vrstvy pro GUI přehledy (bod 26)."""

from __future__ import annotations

import os
from pathlib import Path

from manager import db


def manager_db_path() -> Path:
    """Cesta k databázi; lze přepsat proměnnou prostředí MANAGER_DB_PATH."""
    override = os.environ.get("MANAGER_DB_PATH", "").strip()
    return Path(override) if override else db.DEFAULT_DB_PATH


def overview(category: str = "", status: str = "", period: str = "",
             db_path: str | Path | None = None) -> dict:
    """Přehled produktů řídicí vrstvy s filtry kategorie/stav/období.

    Kategorie = product_type (single/bundle), stav = production_status,
    období = měsíc vytvoření záznamu ve tvaru YYYY-MM. Pokud databáze
    ještě neexistuje, vrátí prázdný přehled s příznakem db_exists=False
    (GUI pak vysvětlí, že je potřeba nejdřív importovat produkty).
    """
    path = Path(db_path) if db_path else manager_db_path()
    result = {"db_exists": path.is_file(), "products": [], "counts": {},
              "categories": [], "statuses": []}
    if not result["db_exists"]:
        return result
    db.migrate(path)
    conn = db.connect(path)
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
        sql = (
            "SELECT p.sku, p.name, p.product_type, p.production_status, p.created_at, "
            "l.etsy_listing_id, l.state, l.price, l.currency "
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
        result["products"] = [dict(row) for row in conn.execute(sql, params)]
        return result
    finally:
        conn.close()


def opportunity_queue(db_path: str | Path | None = None) -> dict:
    """Fronta příležitostí pro GUI (bod 33), seřazená podle skóre."""
    from manager import opportunities

    path = Path(db_path) if db_path else manager_db_path()
    result = {"db_exists": path.is_file(), "ideas": []}
    if not result["db_exists"]:
        return result
    db.migrate(path)
    conn = db.connect(path)
    try:
        result["ideas"] = opportunities.list_opportunity_queue(conn)
        return result
    finally:
        conn.close()


def analytics_dashboard(period_start: str = "", period_end: str = "",
                        db_path: str | Path | None = None) -> dict:
    """KPI dashboard a diagnostika pro GUI (body 44 a 46)."""
    from manager import analytics

    if not period_start or not period_end:
        period_start, period_end = analytics.last_period()
    path = Path(db_path) if db_path else manager_db_path()
    result = {"db_exists": path.is_file(), "period_start": period_start,
              "period_end": period_end, "kpi": None, "diagnostics": []}
    if not result["db_exists"]:
        return result
    db.migrate(path)
    conn = db.connect(path)
    try:
        result["kpi"] = analytics.kpi_dashboard(conn, period_start, period_end)
        result["diagnostics"] = analytics.diagnostics(conn, period_start, period_end)
        return result
    finally:
        conn.close()
