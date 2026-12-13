"""V-4: synchronizace stavů listingů z Etsy do lokálních listing_data.json.

Porovná produkty s listing_id proti listingům obchodu na Etsy (active/draft/
inactive) a aktualizuje rozdíly (stav, titulek, cena) atomickým zápisem.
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
    """Produkty ve skladu s listing_id, klíč = listing_id jako string."""
    local: Dict[str, Dict[str, Any]] = {}
    for kind_key, (_label, base) in products.KINDS.items():
        if not base.is_dir():
            continue
        for folder in base.iterdir():
            if not folder.is_dir():
                continue
            meta = products._read_meta(folder)
            etsy = meta.get("etsy") if isinstance(meta.get("etsy"), dict) else {}
            listing_id = str(etsy.get("listing_id") or "").strip()
            if not listing_id:
                continue
            pricing = meta.get("pricing") if isinstance(meta.get("pricing"), dict) else {}
            local[listing_id] = {
                "kind": kind_key,
                "folder": folder.name,
                "path": folder,
                "state": str(etsy.get("state", "")),
                "title": str(meta.get("title", "")),
                "price": pricing.get("amount"),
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
    """Aktualizuje listing_data.json o změny z Etsy (atomicky)."""
    meta = products._read_meta(path)
    if not meta:
        return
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
    for lid, entry in local.items():
        listing = remote.get(lid)
        if listing is None:
            differences.append({"kind": entry["kind"], "folder": entry["folder"], "listing_id": lid,
                                "pole": "listing", "lokalne": entry["state"] or "neznámý",
                                "etsy": "nenalezen (smazaný na Etsy?)"})
            continue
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
        if changes:
            _apply(entry["path"], listing, changes)
            updated += 1
        before = {"state": entry["state"], "title": entry["title"], "amount": entry["price"]}
        for pole, value in changes.items():
            differences.append({"kind": entry["kind"], "folder": entry["folder"], "listing_id": lid,
                                "pole": pole, "lokalne": str(before[pole]), "etsy": str(value)})

    remote_only = [
        {"listing_id": lid, "title": str(listing.get("title", "")), "state": str(listing.get("state", ""))}
        for lid, listing in sorted(remote.items()) if lid not in local
    ]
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
    }
    if len(fetch_errors) == len(SYNC_STATES):
        # Úplné selhání nesmí přepsat poslední dobrý report.
        raise RuntimeError("Etsy API nevrátilo žádné listingy (chyba připojení, klíče nebo tokenu). "
                           "Poslední úspěšný report zůstal zachován; podrobnosti jsou v logu úlohy.")
    _save_report(report)
    emit("sync", logging.INFO,
         f"Synchronizace z Etsy: lokálně {len(local)}, na Etsy {len(remote)}, spárováno {report['matched']}, "
         f"jen na Etsy {len(remote_only)}, aktualizováno {updated}, rozdílů {len(differences)}"
         + (f", NEPODAŘILO SE načíst stavy: {', '.join(fetch_errors)} (report je neúplný)" if fetch_errors else ""))
    return report
