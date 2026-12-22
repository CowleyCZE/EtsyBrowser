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

TRAFFIC_DIMENSIONS = (
    "shop_total", "traffic_source", "listing", "listing_source",
    "search_term",
)

_TRAFFIC_SOURCE_ALIASES = {
    "etsy app and pages": "etsy_app_and_pages",
    "etsy app & other etsy pages": "etsy_app_and_pages",
    "etsy search": "etsy_search",
    "etsy marketing and seo": "etsy_marketing_and_seo",
    "etsy marketing & seo": "etsy_marketing_and_seo",
    "direct and referral traffic": "direct_and_referral",
    "direct & other traffic": "direct_and_referral",
    "social media": "social_media",
    "etsy ads": "etsy_ads",
    "other traffic": "other",
    "other": "other",
}


def _clean_text(value, limit=500):
    if value is None:
        return None
    text = " ".join(str(value).strip().split())
    return text[:limit] or None


def _traffic_source(value):
    text = _clean_text(value, 120)
    if not text:
        return ""
    normalized = text.lower().replace("-", " ").replace("_", " ")
    normalized = " ".join(normalized.split())
    if normalized in _TRAFFIC_SOURCE_ALIASES:
        return _TRAFFIC_SOURCE_ALIASES[normalized]
    return normalized.replace(" ", "_")


def _nonnegative_int(value):
    """Celé nezáporné číslo; chybějící = None, nevalidní = False."""
    if value is None or value == "":
        return None
    number = _num(value)
    if number is None or number < 0 or number != int(number):
        return False
    return int(number)


def _conversion_rate(value):
    if value is None or value == "":
        return None
    percent = isinstance(value, str) and value.strip().endswith("%")
    number = _num(str(value).strip().rstrip("%") if percent else value)
    if number is None or number < 0:
        return False
    if percent or number > 1:
        number /= 100
    return number if number <= 1 else False


def _traffic_dimension(row, listing_id, traffic_source, search_term):
    dimension = _clean_text(row.get("dimension"), 40)
    if dimension:
        dimension = dimension.lower().replace("-", "_").replace(" ", "_")
        return dimension if dimension in TRAFFIC_DIMENSIONS else None
    if search_term:
        return "search_term"
    has_listing = bool(listing_id or row.get("etsy_listing_id")
                       or row.get("sku") or row.get("listing_title")
                       or row.get("title"))
    if has_listing and traffic_source:
        return "listing_source"
    if has_listing:
        return "listing"
    if traffic_source:
        return "traffic_source"
    return "shop_total"


def import_traffic(conn: sqlite3.Connection, rows: list[dict],
                   source: str) -> dict:
    """Idempotentní import snapshotu návštěvnosti.

    Jeden snapshot za období může obsahovat celek obchodu
    (``dimension=shop_total``), rozpad po zdrojích
    (``traffic_source``), rozpad po listinzích (``listing``),
    návštěvy listingu z konkrétního zdroje (``listing_source``)
    a vyhledávací fráze (``search_term``). Dashboard tyto dimenze
    nikdy nesčítá dohromady. Listing, který zatím není v lokální
    evidenci, se zachová přes ``etsy_listing_id``/``listing_title``
    a nezamění se za celek obchodu. Chybějící metrika zůstává
    neznámá (NULL), nikdy se nedoplňuje nulou.
    """
    if not source:
        raise ValueError("Zdroj dat návštěvnosti je povinný.")
    report = {"new": 0, "updated": 0, "skipped": 0, "unresolved": 0}
    with conn:
        for row in rows:
            start, end = _iso_date(row.get("period_start")), _iso_date(
                row.get("period_end"))
            if not start or not end or end < start:
                report["skipped"] += 1
                continue
            metrics = {name: _nonnegative_int(row.get(name))
                       for name in ("visits", "views", "favorites",
                                    "orders_count")}
            # CSV ze Stats může mít sloupec Orders; records používají
            # jednoznačné orders_count, aby se nepletl s detailními
            # objednávkami v tabulce orders.
            if metrics["orders_count"] is None and row.get("orders") not in (
                    None, ""):
                metrics["orders_count"] = _nonnegative_int(row.get("orders"))
            revenue = _num(row.get("revenue_amount")
                           if row.get("revenue_amount") not in (None, "")
                           else row.get("revenue"))
            conversion = _conversion_rate(row.get("conversion_rate"))
            if (any(value is False for value in metrics.values())
                    or conversion is False
                    or (revenue is not None and revenue < 0)):
                report["skipped"] += 1
                continue

            etsy_listing_id = _positive_int(row.get("etsy_listing_id"))
            if row.get("etsy_listing_id") not in (None, "") \
                    and etsy_listing_id is None:
                report["skipped"] += 1
                continue
            listing_id = _resolve_listing(
                conn, etsy_listing_id, row.get("sku"))
            listing_title = _clean_text(
                row.get("listing_title") or row.get("title"))
            listing_state = _clean_text(
                row.get("listing_state") or row.get("status"), 40)
            if listing_state:
                listing_state = listing_state.lower()
            search_term = _clean_text(row.get("search_term"), 300)
            traffic_source = _traffic_source(row.get("traffic_source"))
            dimension = _traffic_dimension(
                row, listing_id, traffic_source, search_term)
            if dimension is None:
                report["skipped"] += 1
                continue
            if dimension == "search_term":
                traffic_source = traffic_source or "etsy_search"
                if not search_term:
                    report["skipped"] += 1
                    continue
            elif dimension == "traffic_source" and not traffic_source:
                report["skipped"] += 1
                continue
            elif dimension == "listing_source" and not traffic_source:
                report["skipped"] += 1
                continue
            elif dimension in ("listing", "listing_source") and not (
                    listing_id or etsy_listing_id or listing_title):
                report["skipped"] += 1
                continue
            elif dimension == "shop_total":
                # Celek nesmí nést identitu listingu, zdroje ani fráze;
                # jinak by se v dashboardu mohl započítat jako rozpad.
                listing_id = None
                etsy_listing_id = None
                listing_title = None
                listing_state = None
                traffic_source = ""
                search_term = None
            if dimension in ("listing", "listing_source") \
                    and listing_id is None:
                report["unresolved"] += 1

            revenue_currency = _clean_text(
                row.get("revenue_currency") or row.get("currency"), 10)
            revenue_currency = (revenue_currency.upper()
                                if revenue_currency else None)
            if revenue is not None and not revenue_currency:
                revenue_currency = "EUR"

            # Identita snapshotu: stejný řádek z opakovaného importu se
            # aktualizuje, nevytváří duplicitu. U listingu se nejdřív
            # hledá podle Etsy ID, potom lokálního ID a nakonec titulu,
            # aby pozdější převzetí listingu do evidence řádek spojilo.
            identity_sql = (
                "SELECT id FROM traffic_analytics WHERE dimension=? "
                "AND period_start=? AND period_end=? AND source=? "
                "AND COALESCE(traffic_source, '')=? "
                "AND lower(COALESCE(search_term, ''))=lower(?)")
            identity_args = (dimension, start, end, source,
                             traffic_source, search_term or "")
            found = None
            if dimension in ("listing", "listing_source"):
                if etsy_listing_id:
                    found = conn.execute(
                        identity_sql + " AND etsy_listing_id=?",
                        (*identity_args, etsy_listing_id)).fetchone()
                if found is None and listing_id:
                    found = conn.execute(
                        identity_sql + " AND listing_id=?",
                        (*identity_args, listing_id)).fetchone()
                if found is None and listing_title:
                    found = conn.execute(
                        identity_sql
                        + " AND lower(COALESCE(listing_title, ''))=lower(?)",
                        (*identity_args, listing_title)).fetchone()
            else:
                found = conn.execute(identity_sql, identity_args).fetchone()

            values = (
                metrics["visits"], metrics["views"], metrics["favorites"],
                conversion, metrics["orders_count"], revenue,
                revenue_currency)
            if found:
                conn.execute(
                    "UPDATE traffic_analytics SET "
                    "listing_id=COALESCE(?, listing_id), "
                    "etsy_listing_id=COALESCE(?, etsy_listing_id), "
                    "listing_title=COALESCE(?, listing_title), "
                    "listing_state=COALESCE(?, listing_state), "
                    "visits=COALESCE(?, visits), "
                    "views=COALESCE(?, views), "
                    "favorites=COALESCE(?, favorites), "
                    "conversion_rate=COALESCE(?, conversion_rate), "
                    "orders_count=COALESCE(?, orders_count), "
                    "revenue_amount=COALESCE(?, revenue_amount), "
                    "revenue_currency=COALESCE(?, revenue_currency), "
                    "imported_at=datetime('now') WHERE id=?",
                    (listing_id, etsy_listing_id, listing_title,
                     listing_state, *values, found[0]))
                report["updated"] += 1
            else:
                conn.execute(
                    "INSERT INTO traffic_analytics ("
                    "listing_id, period_start, period_end, visits, views, "
                    "favorites, conversion_rate, traffic_source, source, "
                    "dimension, etsy_listing_id, listing_title, "
                    "listing_state, search_term, orders_count, "
                    "revenue_amount, revenue_currency) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (listing_id, start, end, values[0], values[1],
                     values[2], values[3], traffic_source, source,
                     dimension, etsy_listing_id, listing_title,
                     listing_state, search_term, values[4], values[5],
                     values[6]))
                report["new"] += 1
    return report


_TRAFFIC_ALIASES = {
    "period_start": ("period start", "from", "od"),
    "period_end": ("period end", "to", "do"),
    "dimension": ("dimension", "dimenze", "row type", "typ řádku"),
    "visits": ("visits", "návštěvy"),
    "views": ("views", "zobrazení"),
    "favorites": ("favorites", "favourites", "oblíbené"),
    "conversion_rate": ("conversion rate", "konverze"),
    "traffic_source": ("traffic source", "zdroj návštěvnosti"),
    "etsy_listing_id": ("listing id", "etsy_listing_id"),
    "sku": ("sku",),
    "listing_title": ("listing title", "listing", "název listingu"),
    "listing_state": ("listing state", "status", "stav"),
    "search_term": ("search term", "search terms", "vyhledávací fráze"),
    "orders_count": ("orders count", "orders", "objednávky"),
    "revenue_amount": ("revenue amount", "revenue", "tržby"),
    "revenue_currency": ("revenue currency", "currency", "měna"),
}


def import_traffic_csv(conn: sqlite3.Connection, path: str | Path,
                       source: str) -> dict:
    return import_traffic(conn, _read_csv(path, _TRAFFIC_ALIASES), source=source)


# --- Bod 44: KPI dashboard ---

def _row_dimension(row):
    dimension = row.get("dimension")
    # Výchozí shop_total z migrace nesmí přebít strukturu staršího
    # řádku zapsaného přímo s listingem nebo zdrojem návštěvnosti.
    if dimension in TRAFFIC_DIMENSIONS and dimension != "shop_total":
        return dimension
    if row.get("search_term"):
        return "search_term"
    if row.get("listing_id") is not None and row.get("traffic_source"):
        return "listing_source"
    if row.get("listing_id") is not None:
        return "listing"
    if row.get("traffic_source"):
        return "traffic_source"
    return "shop_total"


def _traffic_rows(conn, period_start, period_end):
    """Řádky snapshotů v období; přesné období má přednost.

    Když existuje snapshot přesně pro dotazované období, použije se
    jen ten. Jinak by například all-time snapshot 2024–2026 a v něm
    obsažený last-30-days snapshot započítaly stejná data dvakrát.
    Starší databáze před migrací v10 se čte s výchozími hodnotami
    nových sloupců, aby GET dashboard nemusel spouštět migraci.
    """
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(traffic_analytics)")}
    optional = {
        "dimension": "NULL AS dimension",
        "etsy_listing_id": "NULL AS etsy_listing_id",
        "listing_title": "NULL AS listing_title",
        "listing_state": "NULL AS listing_state",
        "search_term": "NULL AS search_term",
        "orders_count": "NULL AS orders_count",
        "revenue_amount": "NULL AS revenue_amount",
        "revenue_currency": "NULL AS revenue_currency",
    }
    rows = [dict(row) for row in conn.execute(
        "SELECT t.id, t.listing_id, t.period_start, t.period_end, "
        "t.visits, t.views, t.favorites, t.conversion_rate, "
        "t.traffic_source, t.source, t.imported_at, "
        + ", ".join(
            f"t.{name}" if name in columns else fallback
            for name, fallback in optional.items())
        + ", l.etsy_listing_id AS linked_etsy_listing_id, "
          "l.title AS linked_title, l.state AS linked_state "
          "FROM traffic_analytics t "
          "LEFT JOIN listings l ON l.id = t.listing_id "
          "WHERE t.period_start >= ? AND t.period_end <= ? "
          "ORDER BY t.period_start, t.period_end, t.imported_at, t.id",
        (period_start, period_end))]
    exact = [row for row in rows
             if row["period_start"] == period_start
             and row["period_end"] == period_end]
    selected = exact or rows
    for row in selected:
        row["dimension"] = _row_dimension(row)
        row["traffic_source"] = _traffic_source(row.get("traffic_source"))
        row["etsy_listing_id"] = (row.get("etsy_listing_id")
                                  or row.get("linked_etsy_listing_id"))
        row["listing_title"] = (row.get("listing_title")
                                or row.get("linked_title"))
        row["listing_state"] = (row.get("listing_state")
                                or row.get("linked_state"))
    return selected, bool(exact)


def _dedupe_traffic(rows):
    """Překrývající se snapshoty téže dimenze nezapočítá dvakrát.

    Identita neobsahuje ``source`` (název importu) ani období:
    tentýž celek/rozpad z více zdrojů, all-time snapshot a v něm
    obsažený kratší snapshot, nebo měsíční a týdenní snapshot se
    nesmí sečíst. Z překrývajících se řádků se použije nejdelší
    období (při shodě nejnovější import) a překryv se označí jako
    konflikt/neúplnost. Nepřekrývající se týdenní snapshoty se
    dál sčítají.
    """
    def identity(row):
        listing_key = (
            row.get("etsy_listing_id") or row.get("listing_id")
            or (row.get("listing_title") or "").lower())
        return (
            row["dimension"], listing_key,
            row.get("traffic_source") or "",
            (row.get("search_term") or "").lower())

    def period_days(row):
        try:
            return (date.fromisoformat(row["period_end"])
                    - date.fromisoformat(row["period_start"])).days
        except ValueError:
            return -1

    accepted = []
    conflicts = False
    candidates = sorted(
        rows,
        key=lambda row: (period_days(row), row.get("imported_at") or "",
                         row.get("id") or 0),
        reverse=True)
    for row in candidates:
        overlapping = [
            other for other in accepted
            if identity(other) == identity(row)
            and not (row["period_start"] > other["period_end"]
                     or other["period_start"] > row["period_end"])]
        if overlapping:
            conflicts = True
            continue
        accepted.append(row)
    accepted.sort(key=lambda row: (
        row["period_start"], row["period_end"], row["dimension"],
        row.get("id") or 0))
    return accepted, conflicts


def _sum_metric(rows, field):
    if not rows or any(row.get(field) is None for row in rows):
        return None
    return sum(row[field] for row in rows)


def _revenue_by_currency(rows):
    if not rows or any(row.get("revenue_amount") is None
                       or not row.get("revenue_currency") for row in rows):
        return {}
    result = {}
    for row in rows:
        currency = row["revenue_currency"]
        result[currency] = round(
            result.get(currency, 0.0) + row["revenue_amount"], 2)
    return result


def kpi_dashboard(conn: sqlite3.Connection, period_start: str,
                  period_end: str) -> dict:
    """KPI za období ze snapshotů návštěvnosti a detailních objednávek.

    Celek obchodu, rozpad po zdrojích, rozpad po listinzích a fráze
    jsou samostatné dimenze: dashboard z nich vybírá kanonickou
    hodnotu a nikdy je nesčítá dohromady. Přesný snapshot období má
    přednost před kratšími snapshoty uvnitř něj. Chybějící metrika
    zůstává neznámá; neúplný nebo nesouhlasící rozpad se označí
    v ``unknown`` a příznakem ``traffic_incomplete``.
    """
    unknown: list[str] = []
    traffic, exact_snapshot = _traffic_rows(conn, period_start, period_end)
    traffic, duplicate_conflict = _dedupe_traffic(traffic)
    by_dimension = {dimension: [row for row in traffic
                                if row["dimension"] == dimension]
                    for dimension in TRAFFIC_DIMENSIONS}
    shop_rows = by_dimension["shop_total"]
    source_rows = by_dimension["traffic_source"]
    listing_rows = by_dimension["listing"]
    listing_source_rows = by_dimension["listing_source"]
    search_rows = by_dimension["search_term"]

    traffic_incomplete = duplicate_conflict
    if duplicate_conflict:
        unknown.append(
            "návštěvnost (překrývající se snapshoty téže dimenze; "
            "použito je nejdelší období, kratší se nepřičítá)")

    totals = {}
    # Visits: celek obchodu, jinak rozpad po zdrojích, jinak součet
    # návštěv listingů. Views/favorites: celek, jinak listingy.
    totals["visits"] = _sum_metric(shop_rows, "visits")
    if totals["visits"] is None:
        totals["visits"] = _sum_metric(source_rows, "visits")
    if totals["visits"] is None:
        totals["visits"] = _sum_metric(listing_rows, "visits")
    if totals["visits"] is None:
        totals["visits"] = _sum_metric(listing_source_rows, "visits")
    for name in ("views", "favorites"):
        totals[name] = _sum_metric(shop_rows, name)
        if totals[name] is None:
            totals[name] = _sum_metric(listing_rows, name)
        if totals[name] is None:
            totals[name] = _sum_metric(listing_source_rows, name)
        if totals[name] is None and listing_rows and any(
                row.get(name) is not None for row in listing_rows):
            traffic_incomplete = True
            unknown.append(
                f"{name} (neúplný součet – v části listingů metrika chybí)")
    for name in ("visits", "views", "favorites"):
        if totals[name] is None and not any(
                item.startswith(name) for item in unknown):
            unknown.append(name)

    # Kontrola rozpadů proti celku. Nesoulad neznamená, že celek
    # zahodíme; znamená, že rozpad není úplný nebo pochází z jiného
    # okamžiku aktualizace Stats.
    source_visits = _sum_metric(source_rows, "visits")
    if (totals["visits"] is not None and source_visits is not None
            and source_visits != totals["visits"]):
        traffic_incomplete = True
        unknown.append(
            "rozpad visits podle zdrojů nesouhlasí s celkem obchodu "
            f"({source_visits} vs {totals['visits']})")
    for name in ("views", "favorites"):
        breakdown = _sum_metric(listing_rows, name)
        if (totals[name] is not None and breakdown is not None
                and breakdown != totals[name]):
            traffic_incomplete = True
            unknown.append(
                f"rozpad {name} po listinzích nesouhlasí s celkem "
                f"({breakdown} vs {totals[name]})")

    snapshot_orders = _sum_metric(shop_rows, "orders_count")
    if snapshot_orders is None:
        snapshot_orders = _sum_metric(listing_rows, "orders_count")
    snapshot_revenue = _revenue_by_currency(shop_rows)
    if not snapshot_revenue:
        snapshot_revenue = _revenue_by_currency(listing_rows)
    listing_orders = _sum_metric(listing_rows, "orders_count")
    if (snapshot_orders is not None and listing_orders is not None
            and shop_rows and listing_orders != snapshot_orders):
        traffic_incomplete = True
        unknown.append(
            "rozpad objednávek po listinzích nesouhlasí s celkem "
            f"({listing_orders} vs {snapshot_orders})")

    orders = conn.execute(
        "SELECT currency, COUNT(*) AS n, SUM(gross_amount) AS gross, "
        "SUM(net_income) AS net, SUM(CASE WHEN gross_amount IS NULL THEN 1 "
        "ELSE 0 END) AS gross_missing, SUM(CASE WHEN net_income IS NULL "
        "THEN 1 ELSE 0 END) AS net_missing FROM orders "
        "WHERE order_date >= ? AND order_date <= ? GROUP BY currency",
        (period_start, period_end)).fetchall()
    detailed_order_count = sum(row["n"] for row in orders)
    detailed_revenue, net_income = {}, {}
    for row in orders:
        currency = row["currency"] or "neznámá měna"
        detailed_revenue[currency] = (
            None if row["gross_missing"] else round(row["gross"], 2))
        net_income[currency] = (
            None if row["net_missing"] else round(row["net"], 2))

    if orders:
        order_count = detailed_order_count
        orders_known = True
        revenue = detailed_revenue
        if snapshot_orders is not None \
                and snapshot_orders != detailed_order_count:
            unknown.append(
                "objednávky ze snapshotu Stats se liší od detailního "
                f"importu ({snapshot_orders} vs {detailed_order_count}); "
                "použit je detailní import")
    elif snapshot_orders is not None:
        order_count = snapshot_orders
        orders_known = True
        revenue = snapshot_revenue
    else:
        order_count = 0
        orders_known = False
        revenue = {}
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
    if totals["visits"] and orders_known:
        conversion = round(order_count / totals["visits"], 4)
    elif totals["visits"] == 0 and orders_known:
        unknown.append("konverze (visits jsou 0)")
    elif traffic_incomplete and totals["visits"] is None:
        unknown.append("konverze (visits jsou neúplné)")
    elif not orders_known:
        unknown.append("konverze (chybí naměřené objednávky)")
    else:
        unknown.append("konverze (chybí naměřené visits)")

    views_per_visit = (
        round(totals["views"] / totals["visits"], 4)
        if totals["views"] is not None and totals["visits"] else None)
    favorites_per_view = (
        round(totals["favorites"] / totals["views"], 4)
        if totals["favorites"] is not None and totals["views"] else None)

    source_breakdown = []
    grouped_sources = {}
    for row in source_rows:
        previous = grouped_sources.get(row["traffic_source"], 0)
        grouped_sources[row["traffic_source"]] = (
            previous + row["visits"]
            if previous is not None and row["visits"] is not None
            else None)
    for traffic_source, visits in sorted(
            grouped_sources.items(),
            key=lambda item: (-(item[1] or 0), item[0])):
        source_breakdown.append({
            "traffic_source": traffic_source,
            "visits": visits,
            "share": (round(visits / totals["visits"], 4)
                      if visits is not None and totals["visits"] else None),
        })

    grouped_terms = {}
    for row in search_rows:
        key = (row["traffic_source"], row["search_term"])
        previous = grouped_terms.get(key, 0)
        grouped_terms[key] = (
            previous + row["visits"]
            if previous is not None and row["visits"] is not None
            else None)
    search_terms = [{
        "traffic_source": traffic_source,
        "search_term": term,
        "visits": visits,
    } for (traffic_source, term), visits in sorted(
        grouped_terms.items(), key=lambda item: (-(item[1] or 0), item[0][1]))]
    search_terms_visits = _sum_metric(search_rows, "visits")

    grouped_listings = {}
    for row in listing_rows + listing_source_rows:
        key = (row.get("etsy_listing_id"), row.get("listing_id"),
               (row.get("listing_title") or "").lower())
        item = grouped_listings.setdefault(key, {
            "listing_id": row.get("listing_id"),
            "etsy_listing_id": row.get("etsy_listing_id"),
            "title": row.get("listing_title"),
            "state": row.get("listing_state"),
            "visits": None, "views": None, "favorites": None,
            "orders": None, "revenue": {}, "source_visits": {},
        })
        if row["dimension"] == "listing":
            for field in ("visits", "views", "favorites"):
                if row.get(field) is not None:
                    item[field] = (item[field] or 0) + row[field]
            if row.get("orders_count") is not None:
                item["orders"] = (item["orders"] or 0) \
                    + row["orders_count"]
            for currency, amount in _revenue_by_currency([row]).items():
                item["revenue"][currency] = round(
                    item["revenue"].get(currency, 0.0) + amount, 2)
        elif row.get("visits") is not None:
            source_name = row["traffic_source"]
            item["source_visits"][source_name] = item[
                "source_visits"].get(source_name, 0) + row["visits"]
    listings = []
    for item in grouped_listings.values():
        item["favorites_per_view"] = (
            round(item["favorites"] / item["views"], 4)
            if item["favorites"] is not None and item["views"] else None)
        listings.append(item)
    listings.sort(key=lambda item: (
        -(item["views"] or 0), -(item["visits"] or 0),
        item["title"] or ""))

    data_sources = sorted({row["source"] for row in traffic if row["source"]})
    return {
        "period_start": period_start, "period_end": period_end,
        "visits": totals["visits"], "views": totals["views"],
        "favorites": totals["favorites"], "orders": order_count,
        "orders_known": orders_known,
        "snapshot_orders": snapshot_orders,
        "snapshot_revenue": snapshot_revenue,
        "traffic_incomplete": traffic_incomplete,
        "exact_snapshot": exact_snapshot,
        "traffic_imported_at": max(
            (row["imported_at"] for row in traffic
             if row.get("imported_at")), default=None),
        "conversion_rate": conversion,
        "views_per_visit": views_per_visit,
        "favorites_per_view": favorites_per_view,
        "revenue": revenue,
        "net_income": net_income, "costs": cost_by_currency,
        "net_contribution": net_contribution,
        # Historický název: zdroje dat importu, ne zdroje návštěvnosti.
        "traffic_sources": data_sources,
        "data_sources": data_sources,
        "traffic_source_breakdown": source_breakdown,
        "search_terms": search_terms,
        "search_terms_visits": search_terms_visits,
        "listings": listings,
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
            "Snapshot návštěvnosti je neúplný nebo si jeho dimenze "
            "odporují, takže visits nelze spolehlivě určit.",
            ["chybějící metrika v části snapshotu",
             "celek a rozpad z různého okamžiku aktualizace Stats"],
            "Znovu importovat celý snapshot za stejné období a zdroj.")
    elif kpi["visits"] is None:
        add("chybí data návštěvnosti",
            "Za období nejsou importované žádné visits.",
            ["snapshot návštěvnosti zatím neproběhl",
             "období neodpovídá importu"],
            "Importovat snapshot ze Shop Manager Stats za stejné období.")
    elif kpi["visits"] < low_visits_threshold:
        add("nízká návštěvnost",
            f"Visits za období: {kpi['visits']} (práh {low_visits_threshold}).",
            ["slabá viditelnost ve vyhledávání", "málo listingů",
             "sezónnost"],
            "Zkontrolovat klíčová slova a počet aktivních listingů.")
    if kpi["visits"] and kpi["orders_known"] and kpi["orders"] == 0:
        add("návštěvnost bez objednávek",
            f"{kpi['visits']} visits, 0 objednávek za období.",
            ["cena mimo očekávání", "slabé náhledy/mockupy",
             "chybějící informace v popisu", "návštěvnost z nerelevantních dotazů"],
            "Projít listingy s nejvyšší návštěvností a porovnat cenu s konkurencí.")
    if kpi["favorites"] and kpi["orders_known"] and kpi["orders"] == 0:
        add("oblíbené bez objednávek",
            f"{kpi['favorites']} favorites, 0 objednávek.",
            ["zájem bez nákupního záměru", "cena", "čekání na slevu/sezónu"],
            "Zvážit experiment s cenou nebo náhledem (bod 47).")

    for item in kpi["listings"]:
        traffic_value = item["visits"]
        metric_label = "visits"
        if traffic_value is None or traffic_value < low_visits_threshold:
            traffic_value = item["views"]
            metric_label = "views"
        if (traffic_value is None
                or traffic_value < low_visits_threshold
                or not kpi["orders_known"]):
            continue
        # Detailní objednávky mají přednost; snapshot objednávky
        # listingu použijeme, když detailní import chybí.
        sold = None
        if item["listing_id"] is not None:
            sold = conn.execute(
                "SELECT COUNT(*) FROM order_items oi "
                "JOIN orders o ON o.id = oi.order_id "
                "WHERE oi.listing_id = ? AND o.order_date >= ? "
                "AND o.order_date <= ?",
                (item["listing_id"], period_start, period_end)).fetchone()[0]
            if sold == 0 and item["orders"]:
                sold = item["orders"]
        else:
            sold = item["orders"]
        if sold == 0:
            label = item["etsy_listing_id"] or item["listing_id"] \
                or item["title"] or "bez ID"
            add("listing s návštěvností bez prodeje",
                f"Listing {label} ({item['title'] or 'bez názvu'}): "
                f"{traffic_value} {metric_label}, 0 prodaných položek.",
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
             f"| Objednávky | {kpi['orders'] if kpi['orders_known'] else 'neznámé'} |",
             f"| Konverze (objednávky/visits) | {_fmt(kpi['conversion_rate'])} |",
             f"| Views/visit | {_fmt(kpi['views_per_visit'])} |",
             f"| Favorites/views | {_fmt(kpi['favorites_per_view'])} |"]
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

    if kpi["traffic_source_breakdown"]:
        lines += ["", "## Zdroje návštěvnosti", "",
                  "| Zdroj | Visits | Podíl |", "|---|---:|---:|"]
        for item in kpi["traffic_source_breakdown"]:
            lines.append(
                f"| {item['traffic_source']} | {_fmt(item['visits'])} | "
                f"{_fmt(item['share'])} |")
    if kpi["search_terms"]:
        lines += ["", "## Vyhledávací fráze", "",
                  "| Fráze | Visits |", "|---|---:|"]
        for item in kpi["search_terms"]:
            term = str(item["search_term"]).replace("|", "\\|")
            lines.append(f"| {term} | {_fmt(item['visits'])} |")
    if kpi["listings"]:
        lines += ["", "## Listingy", "",
                  "| Listing | Stav | Views | Favorites | Objednávky | "
                  "Revenue | Favorites/views |",
                  "|---|---|---:|---:|---:|---|---:|"]
        for item in kpi["listings"]:
            title = str(item["title"] or item["etsy_listing_id"]
                        or item["listing_id"] or "bez názvu").replace(
                            "|", "\\|")
            revenue = ", ".join(
                f"{amount} {currency}"
                for currency, amount in sorted(item["revenue"].items()))
            lines.append(
                f"| {title} | {item['state'] or 'neznámý'} | "
                f"{_fmt(item['views'])} | {_fmt(item['favorites'])} | "
                f"{_fmt(item['orders'])} | {revenue or 'neznámé'} | "
                f"{_fmt(item['favorites_per_view'])} |")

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
