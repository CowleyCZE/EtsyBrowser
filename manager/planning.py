"""Experimenty, sezónní kalendář a marketingový plánovač (body 47–50).

Zásady: experiment testuje jednu změnu a bez výchozího stavu ho nelze
uzavřít. Sezónní termíny jsou obecně známé svátky a období; předstihy
výroby a publikace jsou výslovný předpoklad (info_type=estimate), ne
naměřená poptávka. Obsah vždy odkazuje na konkrétní listing a výsledky
se zapisují jen s uvedeným zdrojem měření; chybějící metriky zůstávají
neznámé (None), nikdy nula.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta

DECISIONS = ("keep", "revert", "extend", "inconclusive")


def _listing_exists(conn, listing_id) -> bool:
    return conn.execute("SELECT 1 FROM listings WHERE id = ?",
                        (listing_id,)).fetchone() is not None


def _metrics_json(metrics, label):
    if metrics is None:
        return None
    if not isinstance(metrics, dict) or not metrics:
        raise ValueError(f"{label} musí být neprázdný slovník metrik.")
    return json.dumps(metrics, ensure_ascii=False, sort_keys=True)


# --- Bod 47: evidence experimentů ---

def create_experiment(conn: sqlite3.Connection, hypothesis: str,
                      change_description: str, listing_id=None,
                      metrics_before: dict | None = None,
                      starts_at: str | None = None,
                      ends_at: str | None = None) -> int:
    """Založí experiment s hypotézou a jednou změnou.

    Výchozí stav (metrics_before) lze doplnit později, ale bez něj
    experiment nepůjde uzavřít.
    """
    if not hypothesis or not hypothesis.strip():
        raise ValueError("Experiment musí mít hypotézu.")
    if not change_description or not change_description.strip():
        raise ValueError("Experiment musí popisovat právě jednu změnu.")
    if listing_id is not None and not _listing_exists(conn, listing_id):
        raise ValueError(f"Listing {listing_id} neexistuje.")
    if starts_at and ends_at and ends_at < starts_at:
        raise ValueError("Konec experimentu nesmí být před začátkem.")
    status = "running" if starts_at else "planned"
    with conn:
        cursor = conn.execute(
            "INSERT INTO experiments (listing_id, hypothesis, "
            "change_description, starts_at, ends_at, metrics_before, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (listing_id, hypothesis.strip(), change_description.strip(),
             starts_at, ends_at,
             _metrics_json(metrics_before, "Výchozí stav"), status))
    return cursor.lastrowid


def set_experiment_baseline(conn: sqlite3.Connection, experiment_id: int,
                            metrics_before: dict) -> None:
    """Doplní výchozí stav; u uzavřeného experimentu už to nejde."""
    row = conn.execute("SELECT status FROM experiments WHERE id = ?",
                       (experiment_id,)).fetchone()
    if row is None:
        raise ValueError(f"Experiment {experiment_id} neexistuje.")
    if row[0] == "closed":
        raise ValueError("Uzavřený experiment nelze měnit.")
    with conn:
        conn.execute(
            "UPDATE experiments SET metrics_before = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (_metrics_json(metrics_before, "Výchozí stav"), experiment_id))


def close_experiment(conn: sqlite3.Connection, experiment_id: int,
                     metrics_after: dict, decision: str,
                     conclusion: str | None = None,
                     ends_at: str | None = None) -> dict:
    """Uzavře experiment rozhodnutím; bez výchozího stavu odmítne.

    Vrací metriky před/po a delty číselných metrik přítomných v obou.
    """
    if decision not in DECISIONS:
        raise ValueError(f"Rozhodnutí musí být jedno z {DECISIONS}.")
    row = conn.execute(
        "SELECT metrics_before, status, starts_at FROM experiments "
        "WHERE id = ?", (experiment_id,)).fetchone()
    if row is None:
        raise ValueError(f"Experiment {experiment_id} neexistuje.")
    if row[1] == "closed":
        raise ValueError("Experiment už je uzavřený.")
    if not row[0]:
        raise ValueError(
            "Experiment bez výchozího stavu nelze uzavřít; "
            "nejdřív doplňte metriky před změnou.")
    before = json.loads(row[0])
    after_json = _metrics_json(metrics_after, "Metriky po změně")
    with conn:
        conn.execute(
            "UPDATE experiments SET metrics_after = ?, conclusion = ?, "
            "decision = ?, status = 'closed', "
            "ends_at = COALESCE(?, ends_at, date('now')), "
            "updated_at = datetime('now') WHERE id = ?",
            (after_json, conclusion, decision, ends_at, experiment_id))
    deltas = {}
    for key, value in metrics_after.items():
        if isinstance(value, (int, float)) and isinstance(
                before.get(key), (int, float)):
            deltas[key] = value - before[key]
    return {"id": experiment_id, "metrics_before": before,
            "metrics_after": metrics_after, "deltas": deltas,
            "decision": decision, "status": "closed"}


def list_experiments(conn: sqlite3.Connection, status: str | None = None) -> list[dict]:
    """Přehled experimentů, volitelně podle stavu."""
    query = "SELECT * FROM experiments"
    params: tuple = ()
    if status:
        query += " WHERE status = ?"
        params = (status,)
    rows = conn.execute(query + " ORDER BY id", params).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        for field in ("metrics_before", "metrics_after"):
            item[field] = json.loads(item[field]) if item[field] else None
        result.append(item)
    return result


# --- Bod 48: sezónní kalendář podle země ---

def _easter_sunday(year: int) -> date:
    """Velikonoční neděle (západní kalendář, computus)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """n-tý den v týdnu v měsíci (weekday: pondělí=0)."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _seasonal_dates(country: str, year: int) -> list[tuple[str, date, str]]:
    """Obecně známé sezónní termíny; liší se podle země.

    Vrací (název, datum, kategorie). Nejde o naměřenou poptávku —
    jen o kalendářní svátky a období.
    """
    easter = _easter_sunday(year)
    events = [
        ("Nový rok", date(year, 1, 1), "svátek"),
        ("Valentýn", date(year, 2, 14), "svátek"),
        ("Velikonoce", easter, "svátek"),
        ("Halloween", date(year, 10, 31), "období"),
        ("Začátek adventu (přibližně)", date(year, 11, 27), "období"),
    ]
    if country == "GB":
        # Mothering Sunday: 4. neděle postní, 3 týdny před Velikonocemi.
        events.append(("Den matek (Mothering Sunday)",
                       easter - timedelta(days=21), "svátek"))
    else:
        events.append(("Den matek", _nth_weekday(year, 5, 6, 2), "svátek"))
    if country == "DE":
        # Den otců v DE = Nanebevstoupení, 39 dní po Velikonocích.
        events.append(("Den otců", easter + timedelta(days=39), "svátek"))
    else:
        events.append(("Den otců", _nth_weekday(year, 6, 6, 3), "svátek"))
    if country in ("CZ", "DE"):
        events.append(("Vánoce (Štědrý den)", date(year, 12, 24), "svátek"))
    else:
        events.append(("Vánoce", date(year, 12, 25), "svátek"))
    if country == "US":
        events.append(("Den díkůvzdání", _nth_weekday(year, 11, 3, 4),
                       "svátek"))
        events.append(("Den nezávislosti", date(year, 7, 4), "svátek"))
    if country == "CZ":
        events.append(("Mikuláš", date(year, 12, 5), "období"))
    return events


def seed_seasonal_events(conn: sqlite3.Connection, year: int,
                         countries=("CZ", "DE", "US", "GB"),
                         lead_days_production: int = 45,
                         lead_days_publish: int = 30) -> dict:
    """Idempotentně naplní sezónní kalendář pro daný rok a země.

    Předstihy výroby/publikace jsou předpoklad (estimate) k úpravě
    podle zkušeností, ne naměřená data.
    """
    if lead_days_production < 0 or lead_days_publish < 0:
        raise ValueError("Předstihy nesmí být záporné.")
    created, existing = [], []
    for country in countries:
        for name, event_date, category in _seasonal_dates(country, year):
            event_id = add_seasonal_event(
                conn, name, country, event_date.isoformat(),
                category=category,
                lead_days_production=lead_days_production,
                lead_days_publish=lead_days_publish,
                source="kalendářní svátky a období (obecně známé)",
                info_type="observation",
                notes=("Předstih výroby/publikace je předpoklad, "
                       "ne naměřená poptávka."),
                ignore_existing=True)
            target = created if event_id is not None else existing
            target.append(f"{country}:{name}:{event_date.isoformat()}")
    return {"created": created, "existing": existing}


def add_seasonal_event(conn: sqlite3.Connection, name: str, country: str,
                       event_date: str, category: str | None = None,
                       lead_days_production: int = 45,
                       lead_days_publish: int = 30,
                       source: str | None = None,
                       info_type: str = "observation",
                       notes: str | None = None,
                       ignore_existing: bool = False) -> int | None:
    """Sezónní termín se zdrojem; s ignore_existing vrací None u duplicity."""
    date.fromisoformat(event_date)  # ověří formát
    if lead_days_production < 0 or lead_days_publish < 0:
        raise ValueError("Předstihy nesmí být záporné.")
    verb = "INSERT OR IGNORE" if ignore_existing else "INSERT"
    with conn:
        cursor = conn.execute(
            f"{verb} INTO seasonal_events (name, country, event_date, "
            "category, lead_days_production, lead_days_publish, source, "
            "info_type, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, country, event_date, category, lead_days_production,
             lead_days_publish, source, info_type, notes))
    return cursor.lastrowid if cursor.rowcount else None


def seasonal_calendar(conn: sqlite3.Connection, country: str,
                      year: int | None = None) -> list[dict]:
    """Kalendář země se zpětnými termíny výroby a publikace."""
    query = "SELECT * FROM seasonal_events WHERE country = ?"
    params: list = [country]
    if year is not None:
        query += " AND substr(event_date, 1, 4) = ?"
        params.append(str(year))
    rows = conn.execute(query + " ORDER BY event_date", params).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        event = date.fromisoformat(item["event_date"])
        item["production_deadline"] = (
            event - timedelta(days=item["lead_days_production"])).isoformat()
        item["publish_deadline"] = (
            event - timedelta(days=item["lead_days_publish"])).isoformat()
        result.append(item)
    return result


# --- Bod 49: marketingový plánovač obsahu ---

def create_campaign(conn: sqlite3.Connection, platform: str,
                    name: str | None = None, listing_id=None,
                    product_id=None, country: str | None = None,
                    starts_at: str | None = None, ends_at: str | None = None,
                    budget: float | None = None) -> int:
    """Kampaň na platformě, volitelně navázaná na listing/produkt."""
    if not platform or not platform.strip():
        raise ValueError("Kampaň musí mít platformu/kanál.")
    if listing_id is not None and not _listing_exists(conn, listing_id):
        raise ValueError(f"Listing {listing_id} neexistuje.")
    if product_id is None and listing_id is not None:
        row = conn.execute("SELECT product_id FROM listings WHERE id = ?",
                           (listing_id,)).fetchone()
        product_id = row[0]
    with conn:
        cursor = conn.execute(
            "INSERT INTO campaigns (product_id, listing_id, platform, name, "
            "country, starts_at, ends_at, budget) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (product_id, listing_id, platform.strip(), name, country,
             starts_at, ends_at, budget))
    return cursor.lastrowid


def plan_content(conn: sqlite3.Connection, listing_id: int,
                 content_type: str, planned_at: str | None = None,
                 campaign_id=None, channel: str | None = None,
                 text: str | None = None, file_path: str | None = None) -> int:
    """Naplánuje obsah; odkaz na konkrétní listing je povinný.

    Obsah nelze naplánovat na jiný listing, než na jaký je navázaná
    kampaň; jinak by výsledky kampaně patřily jinému listingu.
    Kampaň bez listingu obsah na libovolný listing připouští.
    """
    if listing_id is None:
        raise ValueError("Obsah musí odkazovat na konkrétní listing.")
    if not _listing_exists(conn, listing_id):
        raise ValueError(f"Listing {listing_id} neexistuje.")
    campaign = None
    if campaign_id is not None:
        campaign = conn.execute(
            "SELECT platform, listing_id FROM campaigns WHERE id = ?",
            (campaign_id,)).fetchone()
        if campaign is None:
            raise ValueError(f"Kampaň {campaign_id} neexistuje.")
        if campaign[1] is not None and campaign[1] != listing_id:
            raise ValueError(
                f"Obsah nelze naplánovat na listing {listing_id}: "
                f"kampaň {campaign_id} je navázaná na listing {campaign[1]}.")
    if channel is None and campaign is not None:
        channel = campaign[0]
    with conn:
        cursor = conn.execute(
            "INSERT INTO content_items (campaign_id, listing_id, channel, "
            "content_type, file_path, text, planned_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'planned')",
            (campaign_id, listing_id, channel, content_type, file_path,
             text, planned_at))
    return cursor.lastrowid


def mark_content_published(conn: sqlite3.Connection, content_id: int,
                           published_at: str | None = None) -> None:
    """Označí obsah jako publikovaný (jen evidence, nic se neodesílá)."""
    with conn:
        cursor = conn.execute(
            "UPDATE content_items SET status = 'published', "
            "published_at = COALESCE(?, date('now')), "
            "updated_at = datetime('now') WHERE id = ?",
            (published_at, content_id))
    if cursor.rowcount == 0:
        raise ValueError(f"Obsah {content_id} neexistuje.")


def list_planned_content(conn: sqlite3.Connection,
                         status: str | None = None) -> list[dict]:
    """Plán obsahu včetně listingu, na který odkazuje."""
    query = ("SELECT c.*, l.title AS listing_title FROM content_items c "
             "LEFT JOIN listings l ON l.id = c.listing_id")
    params: tuple = ()
    if status:
        query += " WHERE c.status = ?"
        params = (status,)
    rows = conn.execute(
        query + " ORDER BY COALESCE(c.planned_at, '9999'), c.id",
        params).fetchall()
    return [dict(row) for row in rows]


# --- Bod 50: výsledky obsahu a vyhodnocení kanálů ---

def record_content_results(conn: sqlite3.Connection, content_id: int,
                           source: str, clicks=None, visits=None,
                           favorites=None, orders_count=None,
                           measured_at: str | None = None) -> dict:
    """Zapíše naměřené výsledky obsahu zpět; zdroj měření je povinný.

    Neuvedené metriky zůstanou neznámé (původní hodnota se nepřepíše).
    Opakovaný zápis se s předchozím slučuje: sloupce i JSON results
    vždy nesou stejné sloučené metriky, nikdy si neodporují.
    """
    if not source or not source.strip():
        raise ValueError("Výsledky musí mít uvedený zdroj měření.")
    metrics = {"clicks": clicks, "visits": visits, "favorites": favorites,
               "orders_count": orders_count}
    if all(value is None for value in metrics.values()):
        raise ValueError("Zapište aspoň jednu naměřenou metriku.")
    for label, value in metrics.items():
        if value is not None and value < 0:
            raise ValueError(f"Metrika {label} nesmí být záporná.")
    row = conn.execute(
        "SELECT clicks, visits, favorites, orders_count, results "
        "FROM content_items WHERE id = ?", (content_id,)).fetchone()
    if row is None:
        raise ValueError(f"Obsah {content_id} neexistuje.")
    # Sloučení: dřívější JSON, přes něj naměřené sloupce (zdroj pravdy),
    # nakonec nové hodnoty. Neuvedená metrika dřívější hodnotu nemaže.
    merged: dict = {}
    if row[4]:
        try:
            previous = json.loads(row[4])
        except ValueError:
            previous = None
        if isinstance(previous, dict):
            merged.update(previous)
    for key, value in zip(metrics, row[:4]):
        if value is not None:
            merged[key] = value
    merged.update({key: value for key, value in metrics.items()
                   if value is not None})
    with conn:
        conn.execute(
            "UPDATE content_items SET clicks = ?, visits = ?, "
            "favorites = ?, orders_count = ?, results = ?, "
            "results_source = ?, measured_at = COALESCE(?, date('now')), "
            "updated_at = datetime('now') WHERE id = ?",
            (merged.get("clicks"), merged.get("visits"),
             merged.get("favorites"), merged.get("orders_count"),
             json.dumps(merged, ensure_ascii=False, sort_keys=True),
             source.strip(), measured_at, content_id))
    return {"id": content_id, **merged, "source": source.strip()}


def channel_report(conn: sqlite3.Connection) -> list[dict]:
    """Vyhodnocení kanálů z naměřených výsledků obsahu.

    Součty jen z naměřených hodnot; počet položek bez měření se
    vykazuje zvlášť jako neznámý. Konverze se počítá jen z položek,
    které mají naměřené návštěvy i objednávky zároveň — návštěvy
    jedné položky se nedělí objednávkami jiné.
    """
    rows = conn.execute(
        "SELECT COALESCE(channel, 'neznámý kanál') AS channel, "
        "COUNT(*) AS items, "
        "SUM(CASE WHEN status = 'published' THEN 1 ELSE 0 END) AS published, "
        "SUM(clicks) AS clicks, SUM(visits) AS visits, "
        "SUM(favorites) AS favorites, SUM(orders_count) AS orders_count, "
        "SUM(CASE WHEN visits IS NOT NULL AND orders_count IS NOT NULL "
        "THEN visits END) AS conversion_visits, "
        "SUM(CASE WHEN visits IS NOT NULL AND orders_count IS NOT NULL "
        "THEN orders_count END) AS conversion_orders, "
        "SUM(CASE WHEN measured_at IS NULL THEN 1 ELSE 0 END) AS unmeasured "
        "FROM content_items GROUP BY channel ORDER BY channel").fetchall()
    report = []
    for row in rows:
        item = dict(row)
        visits = item.pop("conversion_visits")
        orders = item.pop("conversion_orders")
        item["conversion_rate"] = (
            round(orders / visits, 4)
            if visits and orders is not None else None)
        report.append(item)
    return report
