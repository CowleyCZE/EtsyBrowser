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
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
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
