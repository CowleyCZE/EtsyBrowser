"""Denní snapshoty kumulativních čítačů aktivních Etsy listingů (bod 133).

Etsy API vrací u listingu mimo jiné ``listing_id``, ``state``, ``views``
a ``num_favorers`` (viz ``automation.etsy_api.EtsyAPI.get_listing`` a
``get_shop_listings``). ``views``/``num_favorers`` jsou kumulativní
čítače, ne denní hodnoty; denní přírůstek proto vzniká až rozdílem
dvou srovnatelných snapshotů.

Funkce pracují s existujícím ``sqlite3.Connection`` a předpokládají
tabulku ``listing_api_snapshots`` (migraci v14 přidává koordinátor;
doporučené DDL je v :data:`SNAPSHOT_TABLE_SQL`). Samy tabulku
nevytvářejí, nevolají síť ani Etsy a chybějící metriku nikdy
nedoplňují nulou: ``None`` znamená neznámé.

Pravidla:

- zapisuje se jen listing ve stavu ``active``; jiný stav
  :func:`record_snapshot` odmítne a :func:`record_snapshots` přeskočí,
- identita snapshotu je ``(etsy_listing_id, snapshot_date)`` v UTC,
  opakovaný zápis téhož dne je idempotentní (novější zachycení
  aktualizuje, starší se ignoruje, neznámá hodnota nemaže známou),
- přírůstek se počítá jen mezi po sobě jdoucími ``active`` snapshoty
  téhož listingu; neaktivní řádek v tabulce řetěz přeruší,
- záporný rozdíl čítače znamená reset/neznámou příčinu
  (``status="reset"``, přírůstek ``None``), chybějící hodnota
  ``status="unknown"`` a přírůstek ``None``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime

TABLE = "listing_api_snapshots"

# Doporučené schéma pro migraci v14 (koordinátor). Funkce níže vyžadují
# sloupce etsy_listing_id, snapshot_date, state, views, num_favorers
# a source; listing_id, captured_at, created_at a updated_at jsou
# volitelné a přes PRAGMA se použijí, jen když existují.
SNAPSHOT_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS listing_api_snapshots (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER REFERENCES listings(id),
    etsy_listing_id INTEGER NOT NULL CHECK (etsy_listing_id > 0),
    snapshot_date TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'active',
    views INTEGER CHECK (views IS NULL OR views >= 0),
    num_favorers INTEGER CHECK (num_favorers IS NULL OR num_favorers >= 0),
    source TEXT NOT NULL DEFAULT 'etsy_api',
    title TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (etsy_listing_id, snapshot_date)
);
CREATE INDEX IF NOT EXISTS idx_listing_api_snapshots_listing_date
    ON listing_api_snapshots(etsy_listing_id, snapshot_date);
"""

_REQUIRED_COLUMNS = frozenset({
    "etsy_listing_id", "snapshot_date", "state", "views",
    "num_favorers", "source",
})
_OPTIONAL_COLUMNS = ("id", "listing_id", "captured_at", "title",
                     "created_at", "updated_at")
_METRICS = ("views", "num_favorers")


class SnapshotTableMissingError(RuntimeError):
    """Tabulka listing_api_snapshots (migrace v14) v DB chybí."""


def _columns(conn: sqlite3.Connection) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({TABLE})")}


def _require_table(conn: sqlite3.Connection) -> set[str]:
    columns = _columns(conn)
    if not columns:
        raise SnapshotTableMissingError(
            f"Tabulka {TABLE} v databázi chybí (migrace v14 zatím "
            "neproběhla); snapshot nelze zapsat ani číst.")
    missing = sorted(_REQUIRED_COLUMNS - columns)
    if missing:
        raise SnapshotTableMissingError(
            f"Tabulka {TABLE} nemá povinné sloupce: {', '.join(missing)}.")
    return columns


def _positive_int(value, label: str) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{label} musí být kladné celé číslo, ne {value!r}.")
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            raise ValueError(
                f"{label} musí být kladné celé číslo, ne {value!r}.")
        value = int(text)
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(
                f"{label} musí být kladné celé číslo, ne {value!r}.")
        value = int(value)
    if not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} musí být kladné celé číslo, ne {value!r}.")
    return value


def _counter(value, label: str) -> int | None:
    """Nezáporný celočíselný čítač, nebo None (neznámé)."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        # ValueError záměrně: dávkový zápis vadné položky přeskočí.
        raise ValueError(f"{label} musí být nezáporné celé číslo nebo "  # noqa: TRY004
                         f"None, ne {value!r}.")
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            raise ValueError(f"{label} musí být nezáporné celé číslo "
                             f"nebo None, ne {value!r}.")
        return int(text)
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"{label} musí být nezáporné celé číslo "
                             f"nebo None, ne {value!r}.")
        value = int(value)
    if not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} musí být nezáporné celé číslo nebo "
                         f"None, ne {value!r}.")
    return value


def _parse_captured_at(value) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment = datetime(value.year, value.month, value.day, tzinfo=UTC)
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise ValueError(
                f"captured_at není platný ISO čas: {value!r}.") from None
    else:
        raise ValueError(f"captured_at není platný ISO čas: {value!r}.")
    if moment.tzinfo is None:
        # Bez časového pásma se čas bere jako UTC (snapshot_date je UTC).
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _parse_snapshot_date(value, captured_at: datetime) -> str:
    if value is None or value == "":
        return captured_at.date().isoformat()
    if isinstance(value, datetime):
        return _parse_captured_at(value).date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10]).isoformat()
        except ValueError:
            raise ValueError(
                f"snapshot_date musí být datum YYYY-MM-DD (UTC), "
                f"ne {value!r}.") from None
    raise ValueError(
        f"snapshot_date musí být datum YYYY-MM-DD (UTC), ne {value!r}.")


def normalize_snapshot(raw: Mapping, *, snapshot_date=None,
                       captured_at=None,
                       source: str = "etsy_api") -> dict:
    """Normalizuje jeden listing z Etsy API na snapshot (čistá funkce).

    Přijímá tvar z ``get_listing``/``get_shop_listings``
    (``listing_id``, ``state``, ``views``, ``num_favorers``) i tvar
    s ``etsy_listing_id`` a aliasem ``favorites``. Hodnoty
    ``snapshot_date``/``captured_at``/``source`` v ``raw`` mají
    přednost před parametry jen tehdy, když parametr není zadaný;
    výchozí den je UTC den zachycení (výchozí zachycení je teď).
    Stav jiný než ``active`` vyhodí ``ValueError`` stejně jako
    záporný/neceločíselný čítač nebo chybějící ID.
    """
    if not isinstance(raw, Mapping):
        # ValueError záměrně: dávkový zápis vadné položky přeskočí.
        raise ValueError(  # noqa: TRY004
            f"Snapshot musí být mapping, ne {type(raw).__name__}.")
    state = str(raw.get("state") or "").strip().lower()
    if state != "active":
        raise ValueError(
            f"Snapshot se zapisuje jen pro active listing, ne "
            f"{state or 'neznámý stav'!r}.")
    etsy_listing_id = _positive_int(
        raw.get("etsy_listing_id", raw.get("listing_id")),
        "etsy_listing_id")
    local_id = raw.get("local_listing_id", raw.get("manager_listing_id"))
    listing_id = (_positive_int(local_id, "listing_id")
                  if local_id not in (None, "") else None)
    moment = _parse_captured_at(
        captured_at if captured_at is not None
        else raw.get("captured_at"))
    day = _parse_snapshot_date(
        snapshot_date if snapshot_date is not None
        else raw.get("snapshot_date"), moment)
    source_value = str(source or raw.get("source") or "").strip()
    if not source_value:
        raise ValueError("Zdroj snapshotu (source) je povinný.")
    favorers = raw.get("num_favorers", raw.get("favorites"))
    return {
        "listing_id": listing_id,
        "etsy_listing_id": etsy_listing_id,
        "snapshot_date": day,
        "captured_at": moment.isoformat(timespec="seconds"),
        "state": state,
        "views": _counter(raw.get("views"), "views"),
        "num_favorers": _counter(favorers, "num_favorers"),
        "source": source_value,
        "title": (str(raw.get("title")).strip()
                  if raw.get("title") else None),
    }


def _row_to_snapshot(row: Mapping) -> dict:
    return {
        "id": row.get("id"),
        "listing_id": row.get("listing_id"),
        "etsy_listing_id": row.get("etsy_listing_id"),
        "snapshot_date": row.get("snapshot_date"),
        "captured_at": row.get("captured_at"),
        "state": row.get("state"),
        "views": row.get("views"),
        "num_favorers": row.get("num_favorers"),
        "source": row.get("source"),
        "title": row.get("title"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _select_sql(columns: set[str]) -> str:
    parts = []
    for name in ("id", "listing_id", "etsy_listing_id", "snapshot_date",
                 "captured_at", "state", "views", "num_favorers",
                 "source", "title", "created_at", "updated_at"):
        parts.append(name if name in columns else f"NULL AS {name}")
    return f"SELECT {', '.join(parts)} FROM {TABLE}"


def _fetch_one(conn, columns, etsy_listing_id: int,
               snapshot_date: str) -> dict | None:
    cursor = conn.execute(
        _select_sql(columns)
        + " WHERE etsy_listing_id = ? AND snapshot_date = ?",
        (etsy_listing_id, snapshot_date))
    row = cursor.fetchone()
    if row is None:
        return None
    names = [item[0] for item in cursor.description]
    return _row_to_snapshot(dict(zip(names, row, strict=True)))


def _is_stale(existing: dict, incoming: dict) -> bool:
    """Starší zachycení téhož dne nesmí přepsat novější hodnoty."""
    old = existing.get("captured_at")
    if not old:
        return False
    try:
        return _parse_captured_at(incoming["captured_at"]) < \
            _parse_captured_at(old)
    except ValueError:
        return False


def record_snapshot(conn: sqlite3.Connection, raw: Mapping, *,
                    snapshot_date=None, captured_at=None,
                    source: str = "etsy_api") -> dict:
    """Idempotentně zapíše snapshot jednoho active listingu.

    Vrací ``{"status": "inserted"|"updated"|"unchanged",
    "snapshot": {...}}``. Opakovaný zápis stejných hodnot je
    ``unchanged`` a řádek nemění; novější zachycení téhož UTC dne
    hodnoty aktualizuje, starší se ignoruje. ``None`` u čítače
    známou hodnotu nemaže. Neaktivní listing nebo neplatné hodnoty
    vyhodí ``ValueError`` a nic nezapíšou.
    """
    snapshot = normalize_snapshot(
        raw, snapshot_date=snapshot_date, captured_at=captured_at,
        source=source)
    columns = _require_table(conn)
    existing = _fetch_one(conn, columns, snapshot["etsy_listing_id"],
                          snapshot["snapshot_date"])
    if existing is not None and _is_stale(existing, snapshot):
        return {"status": "unchanged", "snapshot": existing}
    merged = dict(snapshot)
    if existing is not None:
        for name in ("listing_id", "title", *_METRICS):
            if merged[name] is None:
                merged[name] = existing.get(name)
        comparable = ("listing_id", "state", "views", "num_favorers",
                      "source", "title")
        if all(existing.get(name) == merged[name] for name in comparable):
            return {"status": "unchanged", "snapshot": existing}
    writable = [name for name in
                ("listing_id", "etsy_listing_id", "snapshot_date",
                 "captured_at", "state", "views", "num_favorers",
                 "source", "title")
                if name in columns]
    with conn:
        if existing is None:
            conn.execute(
                f"INSERT INTO {TABLE} ({', '.join(writable)}) "
                f"VALUES ({', '.join('?' for _ in writable)})",
                [merged[name] for name in writable])
            status = "inserted"
        else:
            assignments = [name for name in writable
                           if name not in ("etsy_listing_id",
                                           "snapshot_date")]
            set_sql = ", ".join(f"{name} = ?" for name in assignments)
            if "updated_at" in columns:
                set_sql += ", updated_at = datetime('now')"
            conn.execute(
                f"UPDATE {TABLE} SET {set_sql} "
                "WHERE etsy_listing_id = ? AND snapshot_date = ?",
                [merged[name] for name in assignments]
                + [merged["etsy_listing_id"], merged["snapshot_date"]])
            status = "updated"
    stored = _fetch_one(conn, columns, merged["etsy_listing_id"],
                        merged["snapshot_date"])
    return {"status": status, "snapshot": stored or merged}


def record_snapshots(conn: sqlite3.Connection, listings: Iterable[Mapping],
                     *, snapshot_date=None, captured_at=None,
                     source: str = "etsy_api") -> dict:
    """Dávkový zápis snapshotů; neaktivní/neplatné položky přeskočí.

    Vrací počty ``inserted``/``updated``/``unchanged``/
    ``skipped_non_active``/``skipped_invalid``, seznam ``errors``
    (index + důvod) a zapsané ``snapshots``. Jedna vadná položka
    dávku nezastaví; chybějící tabulka ano
    (:class:`SnapshotTableMissingError`).
    """
    _require_table(conn)
    report = {"inserted": 0, "updated": 0, "unchanged": 0,
              "skipped_non_active": 0, "skipped_invalid": 0,
              "errors": [], "snapshots": []}
    moment = _parse_captured_at(captured_at)
    for index, raw in enumerate(listings):
        state = (str(raw.get("state") or "").strip().lower()
                 if isinstance(raw, Mapping) else "")
        if state != "active":
            report["skipped_non_active"] += 1
            continue
        try:
            result = record_snapshot(
                conn, raw, snapshot_date=snapshot_date,
                captured_at=moment, source=source)
        except ValueError as exc:
            report["skipped_invalid"] += 1
            report["errors"].append({"index": index, "error": str(exc)})
            continue
        report[result["status"]] += 1
        report["snapshots"].append(result["snapshot"])
    return report


def list_snapshots(conn: sqlite3.Connection,
                   etsy_listing_id: int | None = None, *,
                   listing_id: int | None = None,
                   date_from: str | None = None,
                   date_to: str | None = None,
                   limit: int | None = None) -> list[dict]:
    """Snapshoty seřazené podle listingu a data (vzestupně)."""
    columns = _require_table(conn)
    sql = _select_sql(columns) + " WHERE 1 = 1"
    params: list = []
    if etsy_listing_id is not None:
        sql += " AND etsy_listing_id = ?"
        params.append(_positive_int(etsy_listing_id, "etsy_listing_id"))
    if listing_id is not None and "listing_id" in columns:
        sql += " AND listing_id = ?"
        params.append(_positive_int(listing_id, "listing_id"))
    for bound, operator in ((date_from, ">="), (date_to, "<=")):
        if bound is not None:
            sql += f" AND snapshot_date {operator} ?"
            params.append(_parse_snapshot_date(bound, datetime.now(UTC)))
    sql += " ORDER BY etsy_listing_id, snapshot_date"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(_positive_int(limit, "limit"))
    cursor = conn.execute(sql, params)
    names = [item[0] for item in cursor.description]
    return [_row_to_snapshot(dict(zip(names, row, strict=True)))
            for row in cursor.fetchall()]


def _metric_increment(previous: dict, current: dict, metric: str) -> dict:
    before, after = previous.get(metric), current.get(metric)
    result = {"from": before, "to": after, "increment": None,
              "status": "unknown", "reason": None}
    if before is None or after is None:
        result["reason"] = "chybějící hodnota čítače v jednom ze snapshotů"
        return result
    difference = after - before
    if difference < 0:
        result["status"] = "reset"
        result["reason"] = (
            "čítač klesl; přírůstek nelze určit (reset/neznámá příčina)")
        return result
    result["increment"] = difference
    result["status"] = "ok"
    return result


def compute_increments(snapshots: Iterable[Mapping]) -> list[dict]:
    """Přírůstky mezi srovnatelnými active snapshoty (čistá funkce).

    Srovnatelné jsou po sobě jdoucí ``active`` snapshoty téhož
    ``etsy_listing_id`` s rostoucím datem; neaktivní řádek řetěz
    přeruší (další active je nový baseline bez přírůstku přes mezeru)
    a duplicitní den se bere podle nejnovějšího ``captured_at``.
    První snapshot řetězu přírůstek nemá a ve výstupu není.
    """
    by_listing: dict[int, list[dict]] = {}
    for raw in snapshots:
        try:
            etsy_id = _positive_int(
                raw.get("etsy_listing_id", raw.get("listing_id")),
                "etsy_listing_id")
            day = _parse_snapshot_date(raw.get("snapshot_date"),
                                       datetime.now(UTC))
        except ValueError:
            continue
        item = {
            "etsy_listing_id": etsy_id,
            "listing_id": raw.get("listing_id"),
            "snapshot_date": day,
            "captured_at": raw.get("captured_at"),
            "state": str(raw.get("state") or "").strip().lower(),
            "views": raw.get("views"),
            "num_favorers": raw.get(
                "num_favorers", raw.get("favorites")),
            "source": raw.get("source"),
        }
        by_listing.setdefault(etsy_id, []).append(item)
    increments = []
    for etsy_id in sorted(by_listing):
        rows = sorted(by_listing[etsy_id],
                      key=lambda r: (r["snapshot_date"],
                                     str(r["captured_at"] or "")))
        deduped: list[dict] = []
        for row in rows:
            if deduped and deduped[-1]["snapshot_date"] == \
                    row["snapshot_date"]:
                deduped[-1] = row
            else:
                deduped.append(row)
        previous = None
        for current in deduped:
            if current["state"] != "active":
                previous = None
                continue
            if previous is not None:
                metrics = {name: _metric_increment(previous, current, name)
                           for name in _METRICS}
                statuses = {item["status"] for item in metrics.values()}
                overall = ("reset" if "reset" in statuses else
                           "unknown" if "unknown" in statuses else "ok")
                days = (date.fromisoformat(current["snapshot_date"])
                        - date.fromisoformat(
                            previous["snapshot_date"])).days
                increments.append({
                    "etsy_listing_id": etsy_id,
                    "listing_id": current.get("listing_id")
                    or previous.get("listing_id"),
                    "from_date": previous["snapshot_date"],
                    "to_date": current["snapshot_date"],
                    "days": days,
                    "status": overall,
                    "views": metrics["views"],
                    "num_favorers": metrics["num_favorers"],
                    "views_increment": metrics["views"]["increment"],
                    "views_status": metrics["views"]["status"],
                    "num_favorers_increment":
                        metrics["num_favorers"]["increment"],
                    "num_favorers_status":
                        metrics["num_favorers"]["status"],
                    "source_from": previous.get("source"),
                    "source_to": current.get("source"),
                })
            previous = current
    increments.sort(key=lambda r: (r["etsy_listing_id"], r["to_date"]))
    return increments


def snapshot_increments(conn: sqlite3.Connection,
                        etsy_listing_id: int | None = None, *,
                        date_from: str | None = None,
                        date_to: str | None = None) -> list[dict]:
    """Přírůstky z uložených snapshotů; viz :func:`compute_increments`.

    Filtr ``date_from``/``date_to`` omezuje datum cílového snapshotu
    páru, baseline před ``date_from`` se pro první pár použije.
    """
    rows = list_snapshots(conn, etsy_listing_id, date_to=date_to)
    increments = compute_increments(rows)
    if date_from is not None:
        start = _parse_snapshot_date(date_from, datetime.now(UTC))
        increments = [item for item in increments
                      if item["to_date"] >= start]
    return increments
