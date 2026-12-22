"""Ověření vazby produktu na listing na Etsy (14. 12. 2026).

etsy_listing_id v listing_data.json (a tedy i v databázi po importu)
je jen tvrzení lokálních metadat. Za ověřenou se vazba považuje až
tehdy, když listing na Etsy skutečně našla synchronizace
(link_source='etsy_sync'), nebo když draft právě vznikl přes Etsy
API (link_source='api_upload'). Do té doby je vazba neověřená:
zobrazuje se s varováním, její URL se neprezentuje jako ověřená,
ale duplicitní nahrání dál blokuje – neověřeno neznamená neexistuje.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

UNVERIFIED_WARNING = (
    "neověřená vazba na Etsy – ověřit proti Etsy, nenahrávat znovu"
)
LINK_SOURCES = ("metadata_import", "etsy_sync", "api_upload")


def sequential_runs(ids) -> list[list[int]]:
    """Souvislé řady 3+ ID (podezření na zástupná/vymyšlená ID).

    Skutečná ID listingů přiděluje Etsy napříč celým tržištěm, takže
    souvislá řada napříč produkty jednoho obchodu je krajně
    nepravděpodobná a zaslouží si varování v importním reportu.
    """
    unique = sorted({int(i) for i in ids if i is not None})
    runs: list[list[int]] = []
    current: list[int] = []
    for value in unique:
        if current and value == current[-1] + 1:
            current.append(value)
        else:
            if len(current) >= 3:
                runs.append(current)
            current = [value]
    if len(current) >= 3:
        runs.append(current)
    return runs


def mark_link_verified(conn: sqlite3.Connection, etsy_listing_id,
                       source: str) -> bool:
    """Označí vazbu jako ověřenou (sync našel listing / API ho vytvořilo).

    Vrací True, když se v databázi našel odpovídající listing.
    Commit nechává na volajícím.
    """
    if source not in ("etsy_sync", "api_upload"):
        raise ValueError(f"Neplatný zdroj ověření vazby: {source!r}")
    cursor = conn.execute(
        "UPDATE listings SET link_verified_at = datetime('now'), "
        "link_source = ?, url = ?, updated_at = datetime('now') "
        "WHERE etsy_listing_id = ?",
        (source, f"https://www.etsy.com/listing/{int(etsy_listing_id)}",
         int(etsy_listing_id)))
    return cursor.rowcount > 0


def mark_link_unverified(conn: sqlite3.Connection, etsy_listing_id,
                         source: str = "metadata_import") -> bool:
    """Zruší ověření vazby (sync listing na Etsy nenašel / nový import).

    ID v evidenci zůstává a dál blokuje duplicitní nahrání; maže se
    jen ověření a z něj odvozená URL. Commit nechává na volajícím.
    """
    if source not in LINK_SOURCES:
        raise ValueError(f"Neplatný zdroj vazby: {source!r}")
    cursor = conn.execute(
        "UPDATE listings SET link_verified_at = NULL, link_source = ?, "
        "url = NULL, updated_at = datetime('now') "
        "WHERE etsy_listing_id = ?",
        (source, int(etsy_listing_id)))
    return cursor.rowcount > 0


def record_api_upload(conn: sqlite3.Connection, sku, etsy_listing_id) -> bool:
    """Zapíše vazbu ověřenou skutečným vytvořením draftu přes Etsy API.

    Produkt se hledá podle SKU; bez záznamu produktu v databázi se
    nic nezapisuje (vazbu pak drží metadata a registr). Commit
    nechává na volajícím.
    """
    if not sku or not etsy_listing_id:
        return False
    etsy_id = int(etsy_listing_id)
    product = conn.execute(
        "SELECT id FROM products WHERE sku = ?", (str(sku),)).fetchone()
    if product is None:
        return False
    url = f"https://www.etsy.com/listing/{etsy_id}"
    existing = conn.execute(
        "SELECT id FROM listings WHERE product_id = ? ORDER BY id LIMIT 1",
        (product[0],)).fetchone()
    if existing:
        conn.execute(
            "UPDATE listings SET etsy_listing_id = ?, url = ?, "
            "state = 'draft', link_verified_at = datetime('now'), "
            "link_source = 'api_upload', updated_at = datetime('now') "
            "WHERE id = ?", (etsy_id, url, existing[0]))
    else:
        conn.execute(
            "INSERT INTO listings (product_id, etsy_listing_id, url, state, "
            "link_verified_at, link_source) "
            "VALUES (?, ?, ?, 'draft', datetime('now'), 'api_upload')",
            (product[0], etsy_id, url))
    return True


def _db_path(db_path=None) -> Path:
    if db_path:
        return Path(db_path)
    from manager import backup as backup_mod

    return backup_mod.manager_db_path()


def all_db_links(db_path=None) -> dict:
    """Vazby z databáze podle SKU i názvu složky (jen čtení, bez migrace).

    Vrací {"by_sku": {...}, "by_folder": {...}, "db_error": bool}.
    Chybějící databáze = prázdné mapy bez chyby; existující, ale
    nečitelná databáze = db_error True (volající má nahrání
    zablokovat, protože vazbu nelze ověřit). Starší schéma bez
    sloupců ověření se čte jako neověřené vazby.
    """
    result = {"by_sku": {}, "by_folder": {}, "db_error": False}
    path = _db_path(db_path)
    if not path.is_file():
        return result
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        conn.execute("PRAGMA busy_timeout = 5000")
        try:
            columns = {row[1] for row in conn.execute(
                "PRAGMA table_info(listings)")}
            if not columns:
                return result
            verified = ("l.link_verified_at" if "link_verified_at" in columns
                        else "NULL")
            source = ("l.link_source" if "link_source" in columns
                      else "NULL")
            rows = conn.execute(
                "SELECT p.sku, p.product_folder_path, p.product_type, "
                f"l.etsy_listing_id, l.state, {verified}, {source} "
                "FROM products p JOIN listings l ON l.product_id = p.id "
                "WHERE l.etsy_listing_id IS NOT NULL").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        result["db_error"] = True
        return result
    for sku, folder_path, product_type, etsy_id, state, verified_at, src in rows:
        link = {
            "sku": sku,
            "folder": Path(folder_path).name if folder_path else "",
            "product_type": product_type,
            "etsy_listing_id": etsy_id,
            "state": state,
            "link_verified_at": verified_at,
            "link_source": src,
            "verified": bool(verified_at),
        }
        if sku:
            result["by_sku"][str(sku)] = link
        if link["folder"]:
            result["by_folder"][link["folder"]] = link
    return result


def lookup_db_link(sku=None, folder=None, db_path=None) -> dict | None:
    """Vazba produktu z databáze podle SKU/složky, nebo None.

    Při nečitelné existující databázi vrací {"db_error": True, ...},
    aby volající nahrání zablokoval místo tichého povolení duplicity.
    """
    links = all_db_links(db_path)
    if links["db_error"]:
        return {"etsy_listing_id": None, "verified": False,
                "db_error": True}
    if sku and str(sku) in links["by_sku"]:
        return links["by_sku"][str(sku)]
    if folder and str(folder) in links["by_folder"]:
        return links["by_folder"][str(folder)]
    if folder:
        derived_sku = str(folder).split("_")[0]
        return links["by_sku"].get(derived_sku)
    return None


def _atomic_write_json(path: Path, data) -> None:
    """Atomický zápis přes společný helper (bod 107)."""
    from manager.atomic_json import atomic_write_json

    atomic_write_json(path, data)


def remove_unverified_link(product_dir, sku=None, registry_path=None,
                           db_path=None, actor: str = "owner") -> dict:
    """Odstraní chybnou NEOVĚŘENOU vazbu na Etsy ze všech zdrojů (bod 87).

    Maže listing_id/state/url z 03_Metadata/listing_data.json
    (atomicky, předtím záloha listing_data.json.bak-<čas>), záznam
    SKU z data/listing_registry.json (atomicky) a vynuluje vazbu
    v databázi (etsy_listing_id/url/link_verified_at/link_source)
    včetně záznamu do change_log. Ověřenou vazbu (link_verified_at
    v DB) odstranit odmítne PermissionError bez jakékoli změny;
    nečitelná existující databáze akci také zastaví. Živé Etsy se
    nekontaktuje – listing na Etsy (pokud existuje) zůstává, maže
    se jen lokální evidence, takže produkt lze znovu nahrát.
    """
    import json
    import shutil
    from datetime import datetime

    product_dir = Path(product_dir)
    meta_path = product_dir / "03_Metadata" / "listing_data.json"
    meta = None
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(
                f"Metadata {meta_path} nelze přečíst, vazbu neodstraňuji: {exc}"
            ) from exc
        if not isinstance(meta, dict):
            raise ValueError("Metadata produktu nejsou JSON objekt, "
                             "vazbu neodstraňuji.")
    etsy = meta.get("etsy") if isinstance(meta, dict) else None
    etsy = etsy if isinstance(etsy, dict) else {}
    sku = str(sku or (meta or {}).get("sku")
              or product_dir.name.split("_")[0])

    registry = None
    registry_entry = None
    if registry_path:
        registry_path = Path(registry_path)
        if registry_path.is_file():
            try:
                registry = json.loads(
                    registry_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValueError(
                    "Registr listingů nelze přečíst, vazbu "
                    f"neodstraňuji: {exc}") from exc
            if isinstance(registry, dict):
                entry = (registry.get("listings") or {}).get(sku)
                registry_entry = entry if isinstance(entry, dict) else None

    removed_ids = {str(v) for v in (
        etsy.get("listing_id"),
        (registry_entry or {}).get("listing_id")) if v}

    # Databáze: ověřená vazba = zákaz; nečitelná DB = zákaz.
    conn = None
    listing_rows = []
    path = _db_path(db_path)
    if path.is_file():
        try:
            from manager import db as manager_db

            conn = manager_db.connect(path)
            columns = {row[1] for row in conn.execute(
                "PRAGMA table_info(listings)")}
            verified_col = ("link_verified_at"
                            if "link_verified_at" in columns else "NULL")
            rows = conn.execute(
                "SELECT l.id, l.etsy_listing_id, l.state, "
                f"l.{verified_col} AS verified_at, p.sku AS p_sku, "
                "p.product_folder_path AS p_folder "
                "FROM listings l JOIN products p ON p.id = l.product_id"
            ).fetchall()
            listing_rows = [
                dict(r) for r in rows
                if r["etsy_listing_id"] is not None and (
                    r["p_sku"] == sku or (
                        r["p_folder"]
                        and Path(r["p_folder"]).name == product_dir.name))]
            if removed_ids:
                extra = conn.execute(
                    "SELECT id, etsy_listing_id, state, "
                    f"{verified_col} AS verified_at FROM listings "
                    "WHERE CAST(etsy_listing_id AS TEXT) IN (%s)"
                    % ",".join("?" * len(removed_ids)),
                    tuple(removed_ids)).fetchall()
                known = {r["id"] for r in listing_rows}
                listing_rows += [dict(r) for r in extra
                                 if r["id"] not in known]
        except sqlite3.Error as exc:
            if conn is not None:
                conn.close()
            raise ValueError(
                "Databázi řídicí vrstvy nelze přečíst, vazbu "
                f"neodstraňuji: {exc}") from exc
        if any(r["verified_at"] for r in listing_rows):
            conn.close()
            raise PermissionError(
                "Vazba na Etsy je ověřená synchronizací/API – "
                "odstranit ji nelze. Ověřený listing spravuj na Etsy.")

    removed_ids |= {str(r["etsy_listing_id"]) for r in listing_rows}
    if not removed_ids:
        if conn is not None:
            conn.close()
        raise ValueError("Produkt nemá žádnou evidovanou vazbu na Etsy, "
                         "není co odstranit.")

    result = {"sku": sku, "removed_ids": sorted(removed_ids),
              "metadata": False, "metadata_backup": None,
              "registry": False, "database": False}
    try:
        if meta is not None and any(
                k in etsy for k in ("listing_id", "state", "url")):
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = meta_path.with_name(
                f"listing_data.json.bak-{stamp}")
            counter = 1
            while backup.exists():
                counter += 1
                backup = meta_path.with_name(
                    f"listing_data.json.bak-{stamp}-{counter}")
            shutil.copy2(meta_path, backup)
            result["metadata_backup"] = str(backup)
            for key in ("listing_id", "state", "url"):
                etsy.pop(key, None)
            meta["etsy"] = etsy
            _atomic_write_json(meta_path, meta)
            result["metadata"] = True
        if registry_entry is not None:
            registry["listings"].pop(sku, None)
            _atomic_write_json(registry_path, registry)
            result["registry"] = True
        if conn is not None and listing_rows:
            for row in listing_rows:
                conn.execute(
                    "UPDATE listings SET etsy_listing_id = NULL, "
                    "url = NULL, state = 'draft', "
                    + ("link_verified_at = NULL, link_source = NULL, "
                       if "link_verified_at" in columns else "")
                    + "updated_at = datetime('now') WHERE id = ?",
                    (row["id"],))
                conn.execute(
                    "INSERT INTO change_log (actor, entity_type, "
                    "entity_id, field, old_value, new_value, reason) "
                    "VALUES (?, 'listings', ?, 'etsy_listing_id', ?, "
                    "NULL, ?)",
                    (actor, row["id"], str(row["etsy_listing_id"]),
                     "Odstraněna neověřená vazba na Etsy majitelem "
                     f"(SKU {sku}); listing na Etsy se nemění."))
            conn.commit()
            result["database"] = True
    except Exception as exc:
        if conn is not None:
            conn.rollback()
        # Vícekroková operace (metadata/registr/DB) není atomická
        # napříč úložišti: co už proběhlo, se eviduje jako
        # pending-sync k reconciliaci místo tichého nesouladu (107).
        if result["metadata"] or result["registry"] or result["database"]:
            try:
                from manager import pending_sync

                entry = pending_sync.record_pending_sync(
                    "remove_unverified_link",
                    {"sku": sku, "removed_ids": sorted(removed_ids),
                     "product_dir": str(product_dir),
                     "registry_path": str(registry_path)
                     if registry_path else None,
                     "completed": {k: result[k] for k in
                                   ("metadata", "registry", "database")},
                     "metadata_backup": result["metadata_backup"]},
                    error=exc, db_path=path)
                result["pending_sync_id"] = entry["id"]
            except Exception:  # noqa: BLE001 - původní chyba má přednost
                pass
        raise
    finally:
        if conn is not None:
            conn.close()
    return result


def adopt_listing(conn: sqlite3.Connection, listing: dict) -> dict:
    """Převezme existující Etsy listing do lokální evidence (bod 120).

    Vytvoří externí produkt EXT-<etsy_id> a listing s ověřenou vazbou
    (link_source='etsy_sync', listing byl právě načten z Etsy API).
    Idempotentní: existující vazba se jen ověří/aktualizuje. Na Etsy
    nic nemění. Commit nechává na volajícím.
    """
    etsy_id = int(listing["listing_id"])
    sku = f"EXT-{etsy_id}"
    title = str(listing.get("title") or "")
    state = str(listing.get("state") or "active")
    price = listing.get("price")
    amount = currency = None
    if isinstance(price, dict):
        try:
            amount = int(price.get("amount", 0)) / max(
                int(price.get("divisor", 100) or 100), 1)
        except (TypeError, ValueError):
            amount = None
        currency = price.get("currency_code")
    url = f"https://www.etsy.com/listing/{etsy_id}"
    existing = conn.execute(
        "SELECT l.id, p.sku FROM listings l JOIN products p "
        "ON p.id = l.product_id WHERE l.etsy_listing_id = ?",
        (etsy_id,)).fetchone()
    if existing:
        conn.execute(
            "UPDATE listings SET title = ?, state = ?, price = ?, "
            "currency = ?, url = ?, link_verified_at = datetime('now'), "
            "link_source = 'etsy_sync', updated_at = datetime('now') "
            "WHERE id = ?",
            (title, state, amount, currency, url, existing[0]))
        return {"sku": existing[1], "etsy_listing_id": etsy_id,
                "state": state, "created": False, "verified": True}
    product = conn.execute(
        "SELECT id FROM products WHERE sku = ?", (sku,)).fetchone()
    if product:
        product_id = product[0]
    else:
        cursor = conn.execute(
            "INSERT INTO products (sku, name, product_type, "
            "production_status) VALUES (?, ?, 'single', 'external')",
            (sku, title))
        product_id = cursor.lastrowid
    conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, url, title, "
        "price, currency, state, link_verified_at, link_source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'), 'etsy_sync')",
        (product_id, etsy_id, url, title, amount, currency, state))
    return {"sku": sku, "etsy_listing_id": etsy_id, "state": state,
            "created": True, "verified": True}
