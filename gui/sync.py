"""V-4: synchronizace stavů listingů z Etsy do lokálních listing_data.json.

Porovná produkty s listing_id (z metadat i jen z databáze řídicí
vrstvy) proti listingům obchodu na Etsy (active/draft/inactive)
a aktualizuje rozdíly (stav, titulek, cena) atomickým zápisem.
Nalezený listing vazbu v databázi ověří (link_source='etsy_sync'),
nenalezený při úplném stažení ověření zruší – ID zůstává evidované
a dál blokuje duplicitní nahrání. Při částečném selhání stažení se
ověření neruší, protože nenalezení pak nic nedokazuje.
Report se ukládá do data/sync_report.json a zobrazuje na stránce /etsy.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.logger import emit

from . import core, products

SYNC_STATES = ("active", "draft", "inactive")
PAGE_SIZE = 100
REPORT_PATH = core.PROJECT_ROOT / "data" / "sync_report.json"


def _listing_price(listing: Dict[str, Any]) -> Optional[float]:
    """Cena listingu (Etsy vrací {amount, divisor, currency_code})."""
    price = listing.get("price")
    if isinstance(price, dict):
        try:
            return int(price.get("amount", 0)) / max(int(price.get("divisor", 100) or 100), 1)
        except (TypeError, ValueError):
            return None
    try:
        return float(price)
    except (TypeError, ValueError):
        return None


def _local_by_listing() -> Dict[str, Dict[str, Any]]:
    """Produkty s listing_id z metadat i jen z databáze, klíč = ID.

    Vazba známá jen databázi (v metadatech ID chybí) se synchronizuje
    stejně jako ostatní – jinak by ji sync nikdy nepotvrdil ani
    nevyvrátil a sklad by ji dál ukazoval jako nesrovnalost.
    """
    local: Dict[str, Dict[str, Any]] = {}
    links = core.db_links()
    for kind_key, (_label, base) in products.kinds().items():
        if not base.is_dir():
            continue
        for folder in base.iterdir():
            if not folder.is_dir():
                continue
            meta = products._read_meta(folder)
            etsy = meta.get("etsy") if isinstance(meta.get("etsy"), dict) else {}
            sku = str(meta.get("sku", "") or folder.name.split("_")[0])
            db_link = core.db_link_for(links, sku, folder.name)
            db_id = str(db_link.get("etsy_listing_id") or "") if db_link else ""
            listing_id = str(etsy.get("listing_id") or "").strip() or db_id
            if not listing_id:
                continue
            pricing = meta.get("pricing") if isinstance(meta.get("pricing"), dict) else {}
            local[listing_id] = {
                "kind": kind_key,
                "folder": folder.name,
                "path": folder,
                "sku": sku,
                "state": str(etsy.get("state", "") or (db_link.get("state", "") if db_link and not etsy.get("listing_id") else "")),
                "title": str(meta.get("title", "")),
                "price": pricing.get("amount"),
                "from_db_only": not etsy.get("listing_id"),
                "db_listing_id": db_id,
            }
    # Vazby z databáze, jejichž složka ve skladu chybí/neodpovídá:
    # ověřit proti Etsy jdou i bez lokální složky.
    for link in links.get("by_sku", {}).values():
        listing_id = str(link.get("etsy_listing_id") or "")
        if listing_id and listing_id not in local:
            kind_key = "bundle" if link.get("product_type") == "bundle" else "single"
            local[listing_id] = {
                "kind": kind_key,
                "folder": link.get("folder") or link.get("sku") or listing_id,
                "path": None,
                "sku": link.get("sku", ""),
                "state": str(link.get("state", "") or ""),
                "title": "",
                "price": None,
                "from_db_only": True,
                "db_listing_id": listing_id,
            }
    return local


def _fetch_all(client, state: str) -> Optional[List[Dict[str, Any]]]:
    """Všechny listingy daného stavu (stránkování); None při chybě API."""
    out: List[Dict[str, Any]] = []
    offset = 0
    while True:
        listings = client.get_shop_listings(state=state, limit=PAGE_SIZE, offset=offset)
        if listings is None:
            return None
        out.extend(listings)
        if len(listings) < PAGE_SIZE:
            return out
        offset += PAGE_SIZE


def _apply(path: Path, listing: Dict[str, Any], changes: Dict[str, Any]) -> None:
    """Aktualizuje listing_data.json o změny z Etsy (atomicky).

    Listing nalezený na Etsy zároveň obnoví chybějící etsy.listing_id
    v metadatech (vazba známá dosud jen databázi).
    """
    meta = products._read_meta(path)
    if not meta:
        return
    if listing.get("listing_id"):
        try:
            meta.setdefault("etsy", {})["listing_id"] = int(listing["listing_id"])
        except (TypeError, ValueError):
            meta.setdefault("etsy", {})["listing_id"] = listing["listing_id"]
    if "state" in changes:
        meta.setdefault("etsy", {})["state"] = changes["state"]
    if "title" in changes:
        meta["title"] = changes["title"]
    if "amount" in changes:
        pricing = meta.setdefault("pricing", {})
        pricing["amount"] = changes["amount"]
        price = listing.get("price")
        if isinstance(price, dict) and price.get("currency_code"):
            pricing["currency"] = str(price["currency_code"])
    target = path / "03_Metadata" / "listing_data.json"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)


def _save_report(report: Dict[str, Any]) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = REPORT_PATH.with_name(REPORT_PATH.name + ".tmp")
    tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(REPORT_PATH)


def _update_db_links(verified: List[str], unverified: List[str]) -> str:
    """Zapíše ověření vazeb do databáze; vrací chybu jako text, nebo ''.

    Bez databáze se nic neděje (vazby drží metadata/registr).
    """
    if not verified and not unverified:
        return ""
    try:
        from manager import db as manager_db
        from manager import listing_links, queries as manager_queries

        db_path = manager_queries.manager_db_path()
        if not db_path.is_file():
            return ""
        manager_db.migrate(db_path)
        conn = manager_db.connect(db_path)
        try:
            for listing_id in verified:
                listing_links.mark_link_verified(conn, listing_id, "etsy_sync")
            for listing_id in unverified:
                listing_links.mark_link_unverified(conn, listing_id)
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - sync report musí vzniknout
        return f"Ověření vazeb se nepodařilo zapsat do databáze: {exc}"
    return ""


def load_report() -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def run_sync(client) -> Dict[str, Any]:
    """Synchronizuje lokální produkty (s listing_id) proti listingům na Etsy."""
    local = _local_by_listing()
    remote: Dict[str, Dict[str, Any]] = {}
    fetch_errors: List[str] = []
    for state in SYNC_STATES:
        listings = _fetch_all(client, state)
        if listings is None:
            fetch_errors.append(state)
            continue
        for listing in listings:
            lid = str(listing.get("listing_id") or "").strip()
            if lid:
                remote[lid] = listing

    differences: List[Dict[str, Any]] = []
    updated = 0
    verified_links: List[str] = []
    unverified_links: List[str] = []
    for lid, entry in local.items():
        if entry.get("db_listing_id") and entry["db_listing_id"] != lid:
            differences.append({"kind": entry["kind"], "folder": entry["folder"], "listing_id": lid,
                                "pole": "vazba",
                                "lokalne": f"metadata {lid}, databáze {entry['db_listing_id']}",
                                "etsy": "nesrovnalost vazby – ověřit ručně, nenahrávat znovu"})
        listing = remote.get(lid)
        if listing is None:
            # Jen úplné stažení dokazuje, že listing na Etsy není;
            # při chybě některého stavu se ověření neruší.
            if not fetch_errors:
                unverified_links.append(lid)
            differences.append({"kind": entry["kind"], "folder": entry["folder"], "listing_id": lid,
                                "pole": "listing", "lokalne": entry["state"] or "neznámý",
                                "etsy": "nenalezen – neověřená vazba na Etsy, ověřit proti Etsy, nenahrávat znovu"})
            continue
        verified_links.append(lid)
        changes: Dict[str, Any] = {}
        state = str(listing.get("state", "")).strip()
        if state and state != entry["state"]:
            changes["state"] = state
        title = " ".join(str(listing.get("title", "")).split())
        if title and title != entry["title"]:
            changes["title"] = title
        price = _listing_price(listing)
        if price is not None and (not isinstance(entry["price"], (int, float))
                                  or abs(price - float(entry["price"])) > 0.005):
            changes["amount"] = price
        if entry["path"] is not None and (changes or entry.get("from_db_only")):
            # from_db_only: nalezený listing obnoví ID i v metadatech.
            _apply(entry["path"], listing, changes)
            if changes:
                updated += 1
        before = {"state": entry["state"], "title": entry["title"], "amount": entry["price"]}
        for pole, value in changes.items():
            differences.append({"kind": entry["kind"], "folder": entry["folder"], "listing_id": lid,
                                "pole": pole, "lokalne": str(before[pole]), "etsy": str(value)})

    remote_only = [
        {"listing_id": lid, "title": str(listing.get("title", "")), "state": str(listing.get("state", ""))}
        for lid, listing in sorted(remote.items()) if lid not in local
    ]
    if len(fetch_errors) == len(SYNC_STATES):
        # Úplné selhání nesmí přepsat poslední dobrý report ani
        # zrušit ověření vazeb v databázi.
        raise RuntimeError("Etsy API nevrátilo žádné listingy (chyba připojení, klíče nebo tokenu). "
                           "Poslední úspěšný report zůstal zachován; podrobnosti jsou v logu úlohy.")
    db_link_error = _update_db_links(verified_links, unverified_links)
    report: Dict[str, Any] = {
        "synced_at": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
        "local_with_listing": len(local),
        "remote_listings": len(remote),
        "matched": sum(1 for lid in local if lid in remote),
        "remote_only": remote_only,
        "updated": updated,
        "differences": differences,
        "fetch_errors": fetch_errors,
        "incomplete": bool(fetch_errors),
        "verified_links": verified_links,
        "unverified_links": unverified_links,
        "db_link_error": db_link_error,
    }
    _save_report(report)
    emit("sync", logging.INFO,
         f"Synchronizace z Etsy: lokálně {len(local)}, na Etsy {len(remote)}, spárováno {report['matched']}, "
         f"jen na Etsy {len(remote_only)}, aktualizováno {updated}, rozdílů {len(differences)}"
         + (f", NEPODAŘILO SE načíst stavy: {', '.join(fetch_errors)} (report je neúplný)" if fetch_errors else ""))
    return report
