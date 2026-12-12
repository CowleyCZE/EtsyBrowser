"""Analytika řídicí vrstvy: import objednávek a návštěvnosti, KPI,
týdenní report a diagnostická pravidla (body 42–46).

Zásady: import je idempotentní, chybějící hodnoty zůstávají neznámé
(None), nikdy se nedopočítávají jako nula. Konverze se počítá jen
z naměřených vstupů za stejné období. Diagnostika vrací hypotézy,
ne závěry. Osobní údaje kupujících se neimportují.
"""

from __future__ import annotations

import csv
import hashlib
import math
import sqlite3
from datetime import date, timedelta
from pathlib import Path


def _num(value):
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    text = str(value).strip().replace("\xa0", "").replace(" ", "")
    text = text.replace("€", "").replace("$", "").replace("Kč", "")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _int(value):
    number = _num(value)
    return None if number is None else int(round(number))


def _iso_date(value):
    """Datum jako YYYY-MM-DD; nevalidní datum vrací None (ne původní text)."""
    if not value:
        return None
    text = str(value).strip()[:10]
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%m/%d/%Y", "%d/%m/%Y"):
        try:
            from datetime import datetime
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _positive_int(value):
    number = _num(value)
    if number is None or number <= 0 or number != int(number):
        return None
    return int(number)


def _resolve_listing(conn, etsy_listing_id=None, sku=None):
    if etsy_listing_id:
        parsed = _positive_int(etsy_listing_id)
        if parsed is not None:
            row = conn.execute("SELECT id FROM listings WHERE etsy_listing_id = ?",
                               (parsed,)).fetchone()
            if row:
                return row[0]
    if sku:
        row = conn.execute(
            "SELECT l.id FROM listings l JOIN products p ON p.id = l.product_id "
            "WHERE p.sku = ? ORDER BY l.id LIMIT 1", (sku,)).fetchone()
        if row:
            return row[0]
    return None


# --- Bod 42: import objednávek ---

def import_orders(conn: sqlite3.Connection, orders: list[dict],
                  source: str = "shop_manager_export") -> dict:
    """Idempotentní import objednávek s položkami.

    Každá objednávka: receipt_id (povinné), order_date, currency,
    gross_amount, discounts, fees, refunds, net_income (chybějící =
    neznámé) a items: [{etsy_listing_id|sku, title, quantity,
    unit_price, discount, external_key}]. Opakovaný import aktualizuje
    existující záznamy, duplicity nevytváří. Nevalidní datum
    objednávky objednávku přeskočí (skipped); položka s nevalidním
    množstvím (musí být kladné celé) nebo zápornou/nečíselnou cenou
    či slevou se přeskočí zvlášť (items_skipped). Stejné položky
    jedné objednávky rozliší index v klíči, takže se neslijí do jedné.
    """
    report = {"orders_new": 0, "orders_updated": 0, "items_new": 0,
              "items_updated": 0, "items_skipped": 0,
              "unresolved_items": 0, "skipped": 0}
    with conn:
        for order in orders:
            receipt_id = _positive_int(
                order.get("receipt_id") or order.get("etsy_receipt_id"))
            if receipt_id is None:
                report["skipped"] += 1
                continue
            order_date = _iso_date(order.get("order_date"))
            if order.get("order_date") not in (None, "") and order_date is None:
                report["skipped"] += 1
                continue
            existing = conn.execute(
                "SELECT id FROM orders WHERE etsy_receipt_id = ?",
                (receipt_id,)).fetchone()
            currency = order.get("currency")
            values = (order_date,
                      str(currency).strip().upper() if currency else None,
                      _num(order.get("gross_amount")), _num(order.get("discounts")),
                      _num(order.get("fees")), _num(order.get("refunds")),
                      _num(order.get("net_income")), source)
            if existing:
                order_id = existing[0]
                conn.execute(
                    "UPDATE orders SET order_date=COALESCE(?,order_date), "
                    "currency=COALESCE(?,currency), "
                    "gross_amount=COALESCE(?,gross_amount), "
                    "discounts=COALESCE(?,discounts), fees=COALESCE(?,fees), "
                    "refunds=COALESCE(?,refunds), "
                    "net_income=COALESCE(?,net_income), import_source=?, "
                    "updated_at=datetime('now') WHERE id=?",
                    (*values, order_id))
                report["orders_updated"] += 1
            else:
                cursor = conn.execute(
                    "INSERT INTO orders (etsy_receipt_id, order_date, currency, "
                    "gross_amount, discounts, fees, refunds, net_income, "
                    "import_source) VALUES (?,?,?,?,?,?,?,?,?)",
                    (receipt_id, *values))
                order_id = cursor.lastrowid
                report["orders_new"] += 1
            seen_keys: set[str] = set()
            for index, item in enumerate(order.get("items", [])):
                quantity_raw = item.get("quantity")
                quantity = 1 if quantity_raw in (None, "") \
                    else _positive_int(quantity_raw)
                unit_price = _num(item.get("unit_price"))
                discount = _num(item.get("discount"))
                invalid_price = (
                    item.get("unit_price") not in (None, "")
                    and (unit_price is None or unit_price < 0))
                invalid_discount = (
                    item.get("discount") not in (None, "")
                    and (discount is None or discount < 0))
                if quantity is None or invalid_price or invalid_discount:
                    report["items_skipped"] += 1
                    continue
                listing_id = _resolve_listing(
                    conn, item.get("etsy_listing_id"), item.get("sku"))
                if listing_id is None:
                    report["unresolved_items"] += 1
                # Index rozliší i zcela stejné položky téže objednávky;
                # při opakovaném importu ve stejném pořadí je klíč
                # stabilní, takže import zůstává idempotentní.
                legacy_key = None
                if item.get("external_key"):
                    key = item["external_key"]
                else:
                    key = hashlib.sha1(
                        f"{receipt_id}|{index}|{item.get('etsy_listing_id')}|"
                        f"{item.get('sku')}|{item.get('title')}".encode()
                    ).hexdigest()
                    # Klíč bez indexu z dřívějších importů: první stejná
                    # položka si ho převezme, další už vznikne nová.
                    legacy_key = hashlib.sha1(
                        f"{receipt_id}|{item.get('etsy_listing_id')}|"
                        f"{item.get('sku')}|{item.get('title')}".encode()
                    ).hexdigest()
                if key in seen_keys:
                    key = f"{key}#{index}"
                seen_keys.add(key)
                item_values = (order_id, listing_id, item.get("title"),
                               quantity, unit_price, discount)
                found = conn.execute(
                    "SELECT id FROM order_items WHERE external_key = ?",
                    (key,)).fetchone()
                if found is None and legacy_key is not None:
                    found = conn.execute(
                        "SELECT id FROM order_items WHERE external_key = ?",
                        (legacy_key,)).fetchone()
                if found:
                    conn.execute(
                        "UPDATE order_items SET order_id=?, "
                        "listing_id=COALESCE(?,listing_id), title=?, quantity=?, "
                        "unit_price=?, discount=?, external_key=? WHERE id=?",
                        (*item_values, key, found[0]))
                    report["items_updated"] += 1
                else:
                    conn.execute(
                        "INSERT INTO order_items (order_id, listing_id, title, "
                        "quantity, unit_price, discount, external_key) "
                        "VALUES (?,?,?,?,?,?,?)", (*item_values, key))
                    report["items_new"] += 1
    return report


_ORDER_ALIASES = {
    "receipt_id": ("order id", "receipt id", "etsy_receipt_id", "číslo objednávky"),
    "order_date": ("sale date", "order date", "date", "datum"),
    "currency": ("currency", "měna"),
    "gross_amount": ("order value", "grand total", "gross amount", "celkem"),
    "discounts": ("discount amount", "discounts", "sleva celkem"),
    "fees": ("fees", "poplatky"),
    "refunds": ("refunds", "vráceno"),
    "net_income": ("net income", "net amount", "čistý příjem"),
    "title": ("item name", "title", "název položky"),
    "quantity": ("quantity", "množství"),
    "unit_price": ("price", "unit price", "cena"),
    "discount": ("item discount", "discount"),
    "etsy_listing_id": ("listing id", "etsy_listing_id"),
    "sku": ("sku",),
}


def _read_csv(path: str | Path, aliases: dict) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        mapping = {}
        for header in reader.fieldnames or []:
            normalized = header.strip().lower()
            for field, names in aliases.items():
                if normalized == field or normalized in names:
                    mapping[header] = field
        return [{mapping[k]: v for k, v in row.items() if k in mapping}
                for row in reader]


def import_orders_csv(conn: sqlite3.Connection, path: str | Path,
                      source: str = "shop_manager_export") -> dict:
    """Import CSV exportu Shop Manageru (řádek = položka objednávky)."""
    grouped: dict[str, dict] = {}
    for row in _read_csv(path, _ORDER_ALIASES):
        receipt_id = row.get("receipt_id")
        if not receipt_id:
            continue
        order = grouped.setdefault(str(receipt_id), {
            "receipt_id": receipt_id, "items": []})
        for field in ("order_date", "currency", "gross_amount", "discounts",
                      "fees", "refunds", "net_income"):
            if row.get(field) not in (None, "") and order.get(field) is None:
                order[field] = row[field]
        order["items"].append({field: row.get(field) for field in
                                ("title", "quantity", "unit_price", "discount",
                                 "etsy_listing_id", "sku")})
    return import_orders(conn, list(grouped.values()), source=source)


# --- Bod 43: import návštěvnosti ---

def import_traffic(conn: sqlite3.Connection, rows: list[dict],
                   source: str) -> dict:
    """Idempotentní import návštěvnosti. Zdroj dat je povinný, každá
    metrika nese období a datum importu; chybějící metrika = neznámá."""
    if not source:
        raise ValueError("Zdroj dat návštěvnosti je povinný.")
    report = {"new": 0, "updated": 0, "skipped": 0, "unresolved": 0}
    with conn:
        for row in rows:
            start, end = _iso_date(row.get("period_start")), _iso_date(row.get("period_end"))
            if not start or not end or end < start:
                report["skipped"] += 1
                continue
            metrics = {name: _int(row.get(name))
                       for name in ("visits", "views", "favorites")}
            if any(v is not None and v < 0 for v in metrics.values()):
                report["skipped"] += 1
                continue
            listing_id = _resolve_listing(conn, row.get("etsy_listing_id"),
                                          row.get("sku"))
            if (row.get("etsy_listing_id") or row.get("sku")) and listing_id is None:
                report["unresolved"] += 1
            traffic_source = row.get("traffic_source") or ""
            found = conn.execute(
                "SELECT id FROM traffic_analytics WHERE listing_id IS ? "
                "AND period_start=? AND period_end=? AND source=? "
                "AND traffic_source=?",
                (listing_id, start, end, source, traffic_source)).fetchone()
            values = (metrics["visits"], metrics["views"], metrics["favorites"],
                      _num(row.get("conversion_rate")))
            if found:
                conn.execute(
                    "UPDATE traffic_analytics SET visits=COALESCE(?,visits), "
                    "views=COALESCE(?,views), favorites=COALESCE(?,favorites), "
                    "conversion_rate=COALESCE(?,conversion_rate), "
                    "imported_at=datetime('now') WHERE id=?", (*values, found[0]))
                report["updated"] += 1
            else:
                conn.execute(
                    "INSERT INTO traffic_analytics (listing_id, period_start, "
                    "period_end, visits, views, favorites, conversion_rate, "
                    "traffic_source, source) VALUES (?,?,?,?,?,?,?,?,?)",
                    (listing_id, start, end, *values, traffic_source, source))
                report["new"] += 1
    return report


_TRAFFIC_ALIASES = {
    "period_start": ("period start", "from", "od"),
    "period_end": ("period end", "to", "do"),
    "visits": ("visits", "návštěvy"),
    "views": ("views", "zobrazení"),
    "favorites": ("favorites", "favourites", "oblíbené"),
    "conversion_rate": ("conversion rate", "konverze"),
    "traffic_source": ("traffic source", "zdroj návštěvnosti"),
    "etsy_listing_id": ("listing id", "etsy_listing_id"),
    "sku": ("sku",),
}


def import_traffic_csv(conn: sqlite3.Connection, path: str | Path,
                       source: str) -> dict:
    return import_traffic(conn, _read_csv(path, _TRAFFIC_ALIASES), source=source)


# --- Bod 44: KPI dashboard ---

def _traffic_double_counted(traffic) -> bool:
    """True, když by součet řádků návštěvnosti něco započetl dvakrát.

    Řádek je buď celek, nebo rozpad: listing_id NULL = celý obchod,
    traffic_source '' = všechny zdroje návštěvnosti. Dva řádky se
    překrývají, když se protínají jejich období a v obou dimenzích
    (listing, zdroj návštěvnosti) je jeden celek, nebo stejná
    hodnota. Např. celek obchodu + rozpad po listinzích, celek
    listingu + rozpad po zdrojích, ale i celek obchodu z jednoho
    importu a tentýž celek z jiného. Rozpad bez celku (různé
    listingy, různé zdroje) se sčítat smí.
    """
    rows = [(row["listing_id"], row["traffic_source"] or "",
             row["period_start"], row["period_end"]) for row in traffic]
    for i, (listing_a, source_a, start_a, end_a) in enumerate(rows):
        for listing_b, source_b, start_b, end_b in rows[i + 1:]:
            if start_a > end_b or start_b > end_a:
                continue  # období se neprotínají
            listing_overlap = listing_a is None or listing_b is None \
                or listing_a == listing_b
            source_overlap = not source_a or not source_b \
                or source_a == source_b
            if listing_overlap and source_overlap:
                return True
    return False


def kpi_dashboard(conn: sqlite3.Connection, period_start: str,
                  period_end: str) -> dict:
    """KPI za období se zdrojem. Konverze = objednávky / visits jen
    když jsou obě hodnoty naměřené za stejné období; jinak neznámá.
    Částky se nesčítají napříč měnami. Součet návštěvnosti, který
    by míchal celek s rozpadem (dvojí započtení) nebo kterému
    v části řádků chybí metrika (NULL), se nevrací zkreslený —
    hodnota je None a neúplnost je označená v unknown
    i příznakem traffic_incomplete."""
    unknown: list[str] = []
    traffic = conn.execute(
        "SELECT visits, views, favorites, source, traffic_source, "
        "period_start, period_end, listing_id FROM traffic_analytics "
        "WHERE period_start >= ? AND period_end <= ?",
        (period_start, period_end)).fetchall()
    double_counted = _traffic_double_counted(traffic)
    traffic_incomplete = double_counted
    totals = {}
    for name in ("visits", "views", "favorites"):
        values = [row[name] for row in traffic if row[name] is not None]
        missing = len(values) < len(traffic)
        if double_counted or missing or not values:
            # Částečný součet bez NULL řádků by byl zkreslený stejně
            # jako součet celku s rozpadem — vrací se neznámé.
            totals[name] = None
            if missing and values:
                traffic_incomplete = True
                unknown.append(
                    f"{name} (neúplný součet – v části záznamů návštěvnosti "
                    "metrika chybí)")
            elif not values:
                unknown.append(name)
        else:
            totals[name] = sum(values)
    if double_counted:
        unknown.append(
            "návštěvnost (celek i rozpad za překrývající se období – "
            "součet by započetl data dvakrát, proto je neúplný)")

    orders = conn.execute(
        "SELECT currency, COUNT(*) AS n, SUM(gross_amount) AS gross, "
        "SUM(net_income) AS net, SUM(CASE WHEN gross_amount IS NULL THEN 1 "
        "ELSE 0 END) AS gross_missing, SUM(CASE WHEN net_income IS NULL "
        "THEN 1 ELSE 0 END) AS net_missing FROM orders "
        "WHERE order_date >= ? AND order_date <= ? GROUP BY currency",
        (period_start, period_end)).fetchall()
    order_count = sum(row["n"] for row in orders)
    revenue, net_income = {}, {}
    for row in orders:
        currency = row["currency"] or "neznámá měna"
        revenue[currency] = None if row["gross_missing"] else row["gross"]
        net_income[currency] = None if row["net_missing"] else row["net"]
    if not orders:
        unknown.append("objednávky (žádné importované za období)")

    costs = conn.execute(
        "SELECT currency, SUM(amount) AS total FROM prices_costs "
        "WHERE cost_date >= ? AND cost_date <= ? GROUP BY currency",
        (period_start, period_end)).fetchall()
    cost_by_currency = {row["currency"]: row["total"] for row in costs}
    net_contribution = {}
    for currency, net in net_income.items():
        if net is None:
            net_contribution[currency] = None
        else:
            net_contribution[currency] = round(
                net - cost_by_currency.get(currency, 0.0), 2)
    if any(v is None for v in net_contribution.values()):
        unknown.append("čistý příspěvek (chybí čistý příjem objednávek)")

    conversion = None
    if totals["visits"]:
        conversion = round(order_count / totals["visits"], 4)
    elif traffic_incomplete:
        unknown.append("konverze (visits jsou neúplné – celek/rozpad "
                       "nebo chybějící metrika)")
    else:
        unknown.append("konverze (chybí naměřené visits)")

    return {
        "period_start": period_start, "period_end": period_end,
        "visits": totals["visits"], "views": totals["views"],
        "favorites": totals["favorites"], "orders": order_count,
        "traffic_incomplete": traffic_incomplete,
        "conversion_rate": conversion, "revenue": revenue,
        "net_income": net_income, "costs": cost_by_currency,
        "net_contribution": net_contribution,
        "traffic_sources": sorted({row["source"] for row in traffic if row["source"]}),
        "order_sources": [row[0] for row in conn.execute(
            "SELECT DISTINCT import_source FROM orders WHERE order_date >= ? "
            "AND order_date <= ?", (period_start, period_end)) if row[0]],
        "unknown": unknown,
    }


# --- Bod 46: diagnostická pravidla (hypotézy) ---

def diagnostics(conn: sqlite3.Connection, period_start: str, period_end: str,
                low_visits_threshold: int = 100) -> list[dict]:
    """Pravidla nad KPI a listingy. Výstup je vždy hypotéza s možnými
    příčinami a návrhem ověření, ne závěr."""
    kpi = kpi_dashboard(conn, period_start, period_end)
    findings = []

    def add(rule, observation, causes, check):
        findings.append({"rule": rule, "info_type": "hypothesis",
                         "observation": observation,
                         "possible_causes": causes, "suggested_check": check})

    if kpi["visits"] is None and kpi["traffic_incomplete"]:
        add("neúplná data návštěvnosti",
            "Součet visits nelze spočítat bez zkreslení (celek i rozpad, "
            "nebo chybějící metrika v části záznamů).",
            ["import celku obchodu i rozpadu po listinzích/zdrojích",
             "chybějící metrika v části exportu"],
            "Importovat za období buď celek, nebo rozpad, a doplnit "
            "chybějící metriky.")
    elif kpi["visits"] is None:
        add("chybí data návštěvnosti",
            "Za období nejsou importované žádné visits.",
            ["export návštěvnosti zatím neproběhl", "období neodpovídá importu"],
            "Importovat návštěvnost ze Shop Manageru za stejné období.")
    elif kpi["visits"] < low_visits_threshold:
        add("nízká návštěvnost",
            f"Visits za období: {kpi['visits']} (práh {low_visits_threshold}).",
            ["slabá viditelnost ve vyhledávání", "málo listingů",
             "sezónnost"],
            "Zkontrolovat klíčová slova a počet aktivních listingů.")
    if kpi["visits"] and kpi["orders"] == 0:
        add("návštěvnost bez objednávek",
            f"{kpi['visits']} visits, 0 objednávek za období.",
            ["cena mimo očekávání", "slabé náhledy/mockupy",
             "chybějící informace v popisu", "návštěvnost z nerelevantních dotazů"],
            "Projít listingy s nejvyšší návštěvností a porovnat cenu s konkurencí.")
    if kpi["favorites"] and kpi["orders"] == 0:
        add("oblíbené bez objednávek",
            f"{kpi['favorites']} favorites, 0 objednávek.",
            ["zájem bez nákupního záměru", "cena", "čekání na slevu/sezónu"],
            "Zvážit experiment s cenou nebo náhledem (bod 47).")

    per_listing = conn.execute(
        "SELECT l.id AS listing_id, l.etsy_listing_id, l.title, "
        "SUM(t.visits) AS visits, "
        "SUM(t.favorites) AS favorites FROM traffic_analytics t "
        "JOIN listings l ON l.id = t.listing_id "
        "WHERE t.period_start >= ? AND t.period_end <= ? "
        "GROUP BY l.id HAVING visits >= ?",
        (period_start, period_end, low_visits_threshold)).fetchall()
    for row in per_listing:
        # Párování přes interní listings.id: etsy_listing_id může být
        # NULL (dosud nepublikovaný listing) a `IS NULL` by pak
        # spárovalo prodeje všech listingů bez Etsy id dohromady.
        sold = conn.execute(
            "SELECT COUNT(*) FROM order_items oi JOIN orders o ON o.id = oi.order_id "
            "WHERE oi.listing_id = ? AND o.order_date >= ? AND o.order_date <= ?",
            (row["listing_id"], period_start, period_end)).fetchone()[0]
        if sold == 0:
            label = row["etsy_listing_id"] \
                if row["etsy_listing_id"] is not None else row["listing_id"]
            add("listing s návštěvností bez prodeje",
                f"Listing {label} ({row['title'] or 'bez názvu'}): "
                f"{row['visits']} visits, 0 prodaných položek.",
                ["cena", "náhled", "popis", "relevance dotazů"],
                "Porovnat s konkurencí a zvážit experiment jedné změny.")
    return findings


# --- Bod 45: týdenní report ---

def _fmt(value):
    return "neznámé" if value is None else str(value)


def weekly_report(conn: sqlite3.Connection, period_start: str,
                  period_end: str) -> str:
    """Markdown report z databáze bez ručního přepisování: KPI,
    experimenty, doporučení, úkoly a diagnostické hypotézy."""
    kpi = kpi_dashboard(conn, period_start, period_end)
    lines = [f"# Týdenní report {period_start} – {period_end}", "",
             "## KPI", "",
             "| Metrika | Hodnota |", "|---|---|",
             f"| Visits | {_fmt(kpi['visits'])} |",
             f"| Views | {_fmt(kpi['views'])} |",
             f"| Favorites | {_fmt(kpi['favorites'])} |",
             f"| Objednávky | {kpi['orders']} |",
             f"| Konverze (objednávky/visits) | {_fmt(kpi['conversion_rate'])} |"]
    for label, data in (("Revenue", kpi["revenue"]),
                        ("Čistý příjem", kpi["net_income"]),
                        ("Náklady", kpi["costs"]),
                        ("Čistý příspěvek", kpi["net_contribution"])):
        if data:
            for currency, amount in sorted(data.items()):
                lines.append(f"| {label} ({currency}) | {_fmt(amount)} |")
        else:
            lines.append(f"| {label} | neznámé |")
    sources = kpi["traffic_sources"] + kpi["order_sources"]
    lines += ["", f"Zdroje dat: {', '.join(sources) if sources else 'žádné importované'}; "
              f"období {period_start} – {period_end}."]
    if kpi["unknown"]:
        lines.append("Neznámé položky: " + "; ".join(kpi["unknown"]) + ".")

    lines += ["", "## Experimenty", ""]
    experiments = conn.execute(
        "SELECT hypothesis, change_description, decision, conclusion "
        "FROM experiments WHERE (starts_at IS NULL OR starts_at <= ?) "
        "AND (ends_at IS NULL OR ends_at >= ?) ORDER BY id",
        (period_end, period_start)).fetchall()
    if experiments:
        for row in experiments:
            lines.append(f"- {row['hypothesis']} | změna: "
                         f"{row['change_description'] or 'neuvedena'} | "
                         f"rozhodnutí: {row['decision'] or 'čeká'}")
    else:
        lines.append("- Žádné experimenty za období (evidence od bodu 47).")

    lines += ["", "## Doporučení", ""]
    from manager import opportunities
    recommendations = opportunities.list_ai_recommendations(conn, limit=10)
    if recommendations:
        for row in recommendations:
            lines.append(f"- [{row['info_type']}] {row['recommendation']} "
                         f"(jistota {_fmt(row['confidence'])}, "
                         f"stav {row['approval_status']})")
    else:
        lines.append("- Žádná uložená doporučení.")

    lines += ["", "## Diagnostika (hypotézy, ne závěry)", ""]
    findings = diagnostics(conn, period_start, period_end)
    if findings:
        for finding in findings:
            lines.append(f"- **{finding['rule']}**: {finding['observation']} "
                         f"Možné příčiny: {', '.join(finding['possible_causes'])}. "
                         f"Ověření: {finding['suggested_check']}")
    else:
        lines.append("- Žádné pravidlo se nespustilo.")

    lines += ["", "## Úkoly", ""]
    tasks = conn.execute(
        "SELECT title, owner, due_at, priority FROM tasks "
        "WHERE status != 'done' ORDER BY due_at IS NULL, due_at, id").fetchall()
    if tasks:
        for row in tasks:
            lines.append(f"- [{row['priority']}] {row['title']} "
                         f"(vlastník: {row['owner'] or 'neuveden'}, "
                         f"termín: {row['due_at'] or 'neuveden'})")
    else:
        lines.append("- Žádné otevřené úkoly.")
    return "\n".join(lines) + "\n"


def last_period(days: int = 28, today: date | None = None) -> tuple[str, str]:
    end = today or date.today()
    return (end - timedelta(days=days - 1)).isoformat(), end.isoformat()
