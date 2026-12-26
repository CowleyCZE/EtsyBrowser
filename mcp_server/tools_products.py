"""MCP nástroje produktů a mockupů (bod 114).

Modul se importuje na konci ``mcp_server.service_layer``; dekorátor
``@mcp_tool`` odtud řeší scope, audit, idempotenci a confirm_token.
Zde je jen věcná logika nad existujícím backendem (``gui.products``,
``gui.mockups``, ``gui.tasks``, ``manager.listing_links``) — žádná
nová cesta k Etsy a žádné obcházení bran:

- úprava produktu deleguje zápis na ``products.save_product``
  (stejná validace a atomický JSON jako GUI formulář),
- mazání lokálního produktu vynucuje stejnou schvalovací bránu
  mazání jako GUI (evidovaný produkt = platné schválení ``deletion``
  majitele, po smazání se schválení spotřebuje; nečitelná DB akci
  zastaví),
- hromadný draft používá pro každý produkt stejnou předkontrolu
  jako ``start_etsy_draft`` (``service_layer._draft_blockers``),
  dávka s blokery se nespustí vůbec a při provedení brány znovu
  vynutí ``publish_to_etsy``/``etsy_api``,
- odstranění neověřené vazby deleguje na
  ``manager.listing_links.remove_unverified_link`` (ověřenou vazbu
  odmítne backend).

Explicitní zdroj mockupu: render/uložení nikdy nepoužívají globálně
vybraný art obrázek GUI (``data/mockup_preview/art.png``) ani ho
nemění. Zdroj se předává explicitně (fronta / zdrojový obrázek
produktu / base64 upload), načte se do paměti a vykreslí přes
``automation.super_robot.render_mockup`` — stejnou funkci, jakou
používá ``gui.mockups.render``, jen bez globálního stavu, takže
není potřeba zámek ani dočasné nastavení/obnova a souběžné volání
si nemohou přepsat zdroj. Upload se drží jen v paměti (žádný
dočasný soubor, není co uklízet), s limitem velikosti, validací
formátu/rozměrů a zmenšením na ``ART_MAX_SIDE`` jako GUI upload.
Cesty se řeší výhradně přes backendové helpery s ochranou proti
path traversal; klient nikdy neposílá absolutní cestu.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from mcp_server.service_layer import mcp_tool

# Limity base64 přenosů (audit argumenty stejně zkracuje na 200 znaků).
MAX_UPLOAD_BYTES = 20 * 1024 * 1024       # dekódovaný upload zdroje mockupu
MAX_UPLOAD_PIXELS = 50_000_000            # ochrana před decompression bombou
MAX_THUMB_BYTES = 1_000_000               # miniatura product_media_get (JPEG)
MAX_RENDER_BYTES = 4_000_000              # náhled mockup_render_source (JPEG)
MAX_RENDER_FULL_BYTES = 8_000_000         # plný render přes MCP (jinak uložit k produktu)
MAX_URL_LEN = 2048
_SOURCE_TYPES = ("queue", "product", "upload")


# ---------------------------------------------------------------------------
# Pomocné funkce: produkty
# ---------------------------------------------------------------------------

def _product(kind: str, folder: str) -> Dict[str, Any]:
    """Detail produktu; FileNotFoundError z backendu = česká chyba nástroje."""
    from gui import products

    try:
        return products.get_product(kind, folder)
    except FileNotFoundError:
        raise ValueError(f"Produkt nenalezen: {kind}/{folder}") from None


def _product_path(kind: str, folder: str) -> Path:
    from gui import products

    try:
        return products.product_dir(kind, folder)
    except FileNotFoundError:
        raise ValueError(f"Produkt nenalezen: {kind}/{folder}") from None


def _parse_items(items: List[str]) -> List[Tuple[str, str]]:
    """Rozparsuje hromadný výběr "kind|folder" jako GUI; dedup + limit bodu 106."""
    from gui import tasks

    if not items:
        raise ValueError("Nejsou vybrány žádné produkty (items je prázdné).")
    seen: List[Tuple[str, str]] = []
    for raw in items:
        kind, sep, folder = str(raw).partition("|")
        if not sep or not kind or not folder:
            raise ValueError(
                f"Neplatná položka výběru {raw!r}; očekává se formát "
                "'single|<složka>' nebo 'bundle|<složka>'.")
        pair = (kind, folder)
        if pair not in seen:
            seen.append(pair)
    if len(seen) > tasks.BULK_MAX_ITEMS:
        raise ValueError(
            f"Hromadná akce je omezená na {tasks.BULK_MAX_ITEMS} produktů "
            f"(vybráno {len(seen)}); dávku rozděl.")
    for kind, folder in seen:
        _product_path(kind, folder)  # existence + traversal ochrana backendu
    return seen


def _items_arg(pairs: List[Tuple[str, str]]) -> List[str]:
    return [f"{kind}|{folder}" for kind, folder in pairs]


def _validate_product_fields(title: str, tags: List[str],
                             price: float) -> Tuple[str, List[str], float]:
    """Validace jako GUI formulář (products.save_product), bez zápisu.

    Slouží dry-runu; živý zápis pak deleguje na save_product, který
    validaci zopakuje a zapíše atomicky. Navíc oproti GUI odmítá
    NaN/inf cenu a čárku v tagu (formulář by tag tiše rozdělil).
    """
    from gui import products

    errors: List[str] = []
    clean_title = " ".join(str(title).split())
    if not clean_title:
        errors.append("Titulek nesmí být prázdný.")
    elif len(clean_title) > products.TITLE_MAX:
        errors.append(
            f"Titulek má {len(clean_title)} znaků, Etsy povoluje max. "
            f"{products.TITLE_MAX}.")
    clean_tags: List[str] = []
    for raw in tags:
        tag = str(raw).strip()
        if not tag:
            continue
        if "," in tag:
            errors.append(f"Tag „{tag}“ nesmí obsahovat čárku.")
        elif len(tag) > products.TAG_MAX_LEN:
            errors.append(
                f"Tag „{tag}“ má {len(tag)} znaků, max. je "
                f"{products.TAG_MAX_LEN}.")
        elif tag.lower() not in [t.lower() for t in clean_tags]:
            clean_tags.append(tag)
    if len(clean_tags) > products.TAG_MAX_COUNT:
        errors.append(
            f"Tagů je {len(clean_tags)}, Etsy povoluje max. "
            f"{products.TAG_MAX_COUNT}.")
    try:
        clean_price = float(price)
    except (TypeError, ValueError):
        errors.append(f"Cena „{price}“ není platné číslo.")
        clean_price = 0.0
    else:
        if not math.isfinite(clean_price) or clean_price < 0.2:
            errors.append("Cena musí být konečné číslo alespoň 0.20.")
    if errors:
        raise ValueError(" ".join(errors))
    return clean_title, clean_tags, clean_price


def _deletion_gate(kind: str, folder: str,
                   product: Dict[str, Any]) -> Dict[str, Any]:
    """Stav brány mazání jako GUI (_deletion_gate_error), jen čtení.

    Evidovaný produkt (záznam v DB podle SKU/složky) smí smazat jen
    s platným schválením deletion majitele. Bez DB / bez záznamu
    brána neplatí (stačí dvoufázový confirm_token). Existující, ale
    nečitelná DB = blokace (fail-closed), nic se nemigruje ani
    nezakládá.
    """
    import sqlite3

    from manager import audit
    from mcp_server.service_layer import _db_path

    gate: Dict[str, Any] = {"evidenced": False, "product_id": None,
                            "deletion_approval": None, "blockers": []}
    path = Path(_db_path())
    if not path.is_file() or path.stat().st_size == 0:
        return gate
    sku = str(product.get("sku") or folder.split("_")[0])
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            rows = conn.execute(
                "SELECT id, sku, product_folder_path FROM products"
            ).fetchall()
            product_id = None
            for row in rows:
                folder_path = row["product_folder_path"] or ""
                if (folder_path and Path(folder_path).name == folder) \
                        or row["sku"] == sku:
                    product_id = row["id"]
                    break
            if product_id is None:
                return gate
            gate["evidenced"] = True
            gate["product_id"] = product_id
            gate["deletion_approval"] = audit.has_approval(
                conn, approval_type="deletion",
                entity_type="products", entity_id=product_id)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        gate["blockers"].append(
            "Databázi řídicí vrstvy nelze přečíst, schválení mazání "
            f"proto nelze ověřit ({exc}); smazání se neprovádí.")
        return gate
    if not gate["deletion_approval"]:
        gate["blockers"].append(
            "Produkt je evidovaný v řídicí vrstvě a chybí platné "
            "schválení mazání majitelem (approval typu deletion; "
            "žádost přes manager_request_approval, rozhodnutí jen "
            "majitel v GUI). Samotné potvrzení přes MCP nestačí.")
    return gate


def _consume_deletion_approval(product_id: int, folder: str) -> Dict[str, Any]:
    """Po smazání spotřebuje schválení mazání jako GUI; chyba = varování."""
    from manager import audit, db
    from mcp_server.service_layer import _db_path

    try:
        conn = db.connect(Path(_db_path()))
        try:
            approval_id = audit.available_approval(
                conn, approval_type="deletion", entity_type="products",
                entity_id=product_id)
            if approval_id is None:
                return {"approval_consumed": False,
                        "warning": "Schválení mazání se nepodařilo "
                                   "spotřebovat (už není dostupné)."}
            audit.consume_approval(
                conn, approval_id, actor="mcp_server",
                entity_type="products", entity_id=product_id,
                field="deleted", old_value=folder,
                reason="Produkt smazán přes MCP po schválení majitele.")
            return {"approval_consumed": True, "approval_id": approval_id}
        finally:
            conn.close()
    except Exception as exc:
        return {"approval_consumed": False,
                "warning": f"Spotřebování schválení mazání selhalo: {exc}"}


def _folder_stats(path: Path) -> Dict[str, Any]:
    files = [f for f in path.rglob("*") if f.is_file()]
    return {"file_count": len(files),
            "size_bytes": sum(f.stat().st_size for f in files)}


# ---------------------------------------------------------------------------
# Produkty: úprava, mazání, delivery URL, vazba
# ---------------------------------------------------------------------------


@mcp_tool("product_create")
def product_create(kind: str, sku: str, slug: str, title: str,
                   description: str = "", tags: Optional[List[str]] = None,
                   price: float = 7.9, dry_run: bool = False,
                   idempotency_key: str = "") -> dict:
    """Založí nový produkt ve skladu (složka + listing_data.json, W).

    SKU ve formátu SP-YYMMDD-SEQ-S/B podle druhu, slug bez mezer.
    Vytvoří podsložky 01_Print_Files, 02_Marketing_Assets,
    03_Metadata, 04_Delivery a metadata; soubory se pak nahrávají
    přes file_upload target=product a evidence přes
    manager_import_products. Existující složka/SKU se odmítne.
    Na Etsy se nic neposílá.
    """
    from gui import products
    from manager.atomic_json import atomic_write_json

    if kind not in ("single", "bundle"):
        raise ValueError("kind musí být 'single' nebo 'bundle'.")
    suffix = "S" if kind == "single" else "B"
    if not re.fullmatch(rf"SP-\d{{6}}-\d{{2}}-{suffix}", str(sku)):
        raise ValueError(
            f"SKU musí mít formát SP-YYMMDD-SEQ-{suffix} pro {kind}.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", str(slug)):
        raise ValueError("slug smí obsahovat jen písmena, čísla, - a _.")
    clean_title, clean_tags, clean_price = _validate_product_fields(
        title, tags or [], price)
    folder = f"{sku}_{slug}"
    base = products.kinds()[kind][1]
    path = base / folder
    plan = {"action": "product_create", "kind": kind, "folder": folder,
            "sku": sku, "title": clean_title, "price": clean_price,
            "ready": not path.exists(),
            "blockers": [] if not path.exists() else
            [f"Složka {folder} už ve skladu existuje."]}
    if dry_run:
        return {"dry_run": True, **plan}
    if path.exists():
        raise ValueError(plan["blockers"][0])
    for sub in ("01_Print_Files", "02_Marketing_Assets",
                "03_Metadata", "04_Delivery"):
        (path / sub).mkdir(parents=True)
    atomic_write_json(path / "03_Metadata" / "listing_data.json", {
        "sku": sku, "title": clean_title,
        "description_generated": str(description or ""),
        "seo_tags": clean_tags,
        "pricing": {"currency": "EUR", "amount": clean_price},
        "file_paths": {}})
    return {**plan, "created": True}

@mcp_tool("product_update")
def product_update(kind: str, folder: str,
                   title: Optional[str] = None,
                   description: Optional[str] = None,
                   tags: Optional[List[str]] = None,
                   price: Optional[float] = None,
                   dry_run: bool = False,
                   idempotency_key: str = "") -> dict:
    """Upraví titulek/popis/tagy/cenu produktu (lokální metadata, W).

    Nevyplněné pole (None) zůstává beze změny. Validace i zápis jsou
    stejné jako GUI formulář (titulek max. 140 znaků, max. 13 tagů
    po 20 znacích, cena min. 0.20 EUR; měna zůstává EUR). Na Etsy
    se nic neposílá. dry_run=True jen zvaliduje a vrátí diff.
    """
    from gui import products

    current = _product(kind, folder)
    if title is None and description is None and tags is None \
            and price is None:
        raise ValueError(
            "Není co upravit: zadej aspoň jedno z polí title, "
            "description, tags, price.")
    current_tags = [t.strip() for t in
                    str(current.get("tags") or "").split(",") if t.strip()]
    new_title, new_tags, new_price = _validate_product_fields(
        current.get("title", "") if title is None else title,
        current_tags if tags is None else tags,
        current.get("price") if price is None else price)
    new_description = str(current.get("description") or "").strip() \
        if description is None else str(description).strip()
    before = {"title": current.get("title", ""),
              "description": str(current.get("description") or "").strip(),
              "tags": current_tags,
              "price": current.get("price")}
    after = {"title": new_title, "description": new_description,
             "tags": new_tags, "price": new_price}
    changed = [field for field in after if after[field] != before[field]]
    plan = {"action": "product_update", "kind": kind, "folder": folder,
            "sku": current.get("sku"), "changed_fields": changed,
            "before": {f: before[f] for f in changed},
            "after": {f: after[f] for f in changed}}
    if dry_run:
        return {"dry_run": True, **plan}
    errors = products.save_product(kind, folder, {
        "title": new_title, "description": new_description,
        "tags": ", ".join(new_tags), "price": str(new_price)})
    if errors:
        raise ValueError(" ".join(errors))
    return {**plan, "saved": True}


@mcp_tool("product_delete")
def product_delete(kind: str, folder: str, dry_run: bool = True,
                   confirm_token: str = "",
                   idempotency_key: str = "") -> dict:
    """Smaže lokální složku produktu (D, dvoufázově); Etsy se nemění.

    dry_run=True (výchozí) vrátí souhrn produktu, stav brány mazání
    a confirm_token. Evidovaný produkt vyžaduje navíc platné
    schválení deletion majitele jako v GUI (po smazání se
    spotřebuje); bez něj i živé volání odmítne. Listing na Etsy
    (pokud existuje) zůstává, maže se jen lokální sklad.
    """
    from gui import products

    product = _product(kind, folder)
    path = _product_path(kind, folder)
    gate = _deletion_gate(kind, folder, product)
    plan = {"action": "product_delete", "kind": kind, "folder": folder,
            "sku": product.get("sku"), "title": product.get("title"),
            "status": product.get("status"),
            "effective_listing_id": product.get("effective_listing_id"),
            "link_verified": product.get("link_verified"),
            **_folder_stats(path),
            "gate": gate, "blockers": gate["blockers"],
            "ready": not gate["blockers"],
            "note": "Maže se jen lokální složka produktu; případný "
                    "listing na Etsy zůstává beze změny."}
    if dry_run:
        return {"dry_run": True, **plan}
    if gate["blockers"]:
        raise PermissionError(
            "Smazání odmítnuto bránou jako v GUI: "
            + "; ".join(gate["blockers"]))
    try:
        products.delete_product(kind, folder)
    except FileNotFoundError:
        raise ValueError(f"Produkt nenalezen: {kind}/{folder}") from None
    result = {**plan, "deleted": True}
    if gate["evidenced"] and gate["product_id"] is not None:
        result.update(_consume_deletion_approval(gate["product_id"], folder))
    return result


@mcp_tool("product_delivery_url_set")
def product_delivery_url_set(kind: str, folder: str, url: str,
                             dry_run: bool = False,
                             idempotency_key: str = "") -> dict:
    """Nastaví (nebo prázdným url smaže) odkaz ke stažení plných souborů (W).

    Validace jako GUI (http/https bez mezer), navíc bez přihlašovacích
    údajů v URL, aby se tajemství nedostalo do metadat/auditu.
    dry_run=True jen ověří a vrátí současnou a novou hodnotu.
    """
    from gui import products

    current = _product(kind, folder)
    clean = str(url or "").strip()
    if clean:
        parsed = urlparse(clean)
        if len(clean) > MAX_URL_LEN or parsed.scheme not in ("http", "https") \
                or not parsed.netloc or any(c.isspace() for c in clean):
            raise ValueError(
                "Odkaz musí být platná http:// nebo https:// URL "
                "bez mezer (max. 2048 znaků).")
        if parsed.username or parsed.password:
            raise ValueError(
                "Odkaz nesmí obsahovat přihlašovací údaje "
                "(user:heslo@); použij sdílecí odkaz bez tajemství.")
    plan = {"action": "product_delivery_url_set", "kind": kind,
            "folder": folder, "sku": current.get("sku"),
            "current_url": current.get("download_url", ""),
            "new_url": clean}
    if dry_run:
        return {"dry_run": True, **plan}
    errors = products.save_download_url(kind, folder, clean)
    if errors:
        raise ValueError(" ".join(errors))
    return {**plan, "saved": True}


@mcp_tool("product_remove_unverified_link")
def product_remove_unverified_link(kind: str, folder: str,
                                   dry_run: bool = True,
                                   confirm_token: str = "",
                                   idempotency_key: str = "") -> dict:
    """Odstraní chybnou neověřenou vazbu na Etsy (D, dvoufázově).

    Maže listing_id/state/url z metadat (se zálohou), záznam
    z registru a vazbu v databázi přes
    manager.listing_links.remove_unverified_link. Ověřenou vazbu
    backend odmítne. Živé Etsy se nekontaktuje; produkt lze pak
    znovu nahrát jako draft. dry_run=True (výchozí) vrátí evidovanou
    vazbu, blokery a confirm_token.
    """
    from gui import core
    from manager import listing_links

    product = _product(kind, folder)
    path = _product_path(kind, folder)
    blockers: List[str] = []
    if not product.get("effective_listing_id"):
        blockers.append(
            "Produkt nemá žádnou evidovanou vazbu na Etsy, není co "
            "odstranit.")
    if product.get("link_verified"):
        blockers.append(
            "Vazba na Etsy je ověřená synchronizací/API – odstranit "
            "ji nelze. Ověřený listing spravuj na Etsy.")
    plan = {"action": "product_remove_unverified_link", "kind": kind,
            "folder": folder, "sku": product.get("sku"),
            "effective_listing_id": product.get("effective_listing_id"),
            "listing_id": product.get("listing_id"),
            "registry_listing_id": product.get("registry_listing_id"),
            "db_listing_id": product.get("db_listing_id"),
            "link_verified": product.get("link_verified"),
            "link_warning": product.get("link_warning"),
            "blockers": blockers, "ready": not blockers}
    if dry_run:
        return {"dry_run": True, **plan}
    if blockers:
        raise PermissionError(
            "Odstranění vazby odmítnuto: " + "; ".join(blockers))
    result = listing_links.remove_unverified_link(
        path, sku=product.get("sku") or folder.split("_")[0],
        registry_path=core.PROJECT_ROOT / "data" / "listing_registry.json",
        actor="mcp_server")
    return {**plan, "removed": True, "result": result}


# ---------------------------------------------------------------------------
# Produkty: hromadné akce, archiv, export, média, health
# ---------------------------------------------------------------------------

def _bulk_plan(pairs: List[Tuple[str, str]]) -> List[Dict[str, Any]]:
    plan = []
    for kind, folder in pairs:
        product = _product(kind, folder)
        plan.append({"kind": kind, "folder": folder,
                     "sku": product.get("sku"),
                     "title": product.get("title"),
                     "status": product.get("status"),
                     "zip_ready": product.get("zip_ready"),
                     "delivery_files": len(product.get("delivery_files") or [])})
    return plan


@mcp_tool("products_bulk_zip")
def products_bulk_zip(items: List[str], dry_run: bool = False,
                      idempotency_key: str = "") -> dict:
    """Hromadná příprava archivních ZIPů vybraných produktů (W, úloha).

    items jsou položky "single|<složka>"/"bundle|<složka>" jako
    v GUI, max. 20 (bod 106), duplicity se zpracují jednou.
    dry_run=True vrátí seznam produktů bez spuštění úlohy; živé
    volání spustí stejnou úlohu jako GUI (gui.tasks.bulk_action)
    a vrátí job_id pro jobs_get.
    """
    from gui import tasks
    from src import jobs

    pairs = _parse_items(items)
    plan = {"action": "products_bulk_zip", "items": _bulk_plan(pairs),
            "count": len(pairs)}
    if dry_run:
        return {"dry_run": True, **plan}
    job = jobs.get_manager().submit(
        "MCP: hromadná příprava ZIPů",
        lambda: tasks.bulk_action(_items_arg(pairs), "zip"))
    return {**plan, "job_id": job.id}


@mcp_tool("products_bulk_draft")
def products_bulk_draft(items: List[str], dry_run: bool = True,
                        confirm_token: str = "",
                        idempotency_key: str = "") -> dict:
    """Hromadné nahrání draftů na Etsy (X, dvoufázově, úloha).

    Každý produkt projde stejnou předkontrolou jako
    start_etsy_draft (existující vazba, připravenost, schvalovací
    brány); dávka s jakýmkoli blokerem se nespustí vůbec (žádné
    částečné nahrání). Při provedení brány znovu vynutí
    publish_to_etsy/etsy_api. dry_run=True (výchozí) vrátí blokery
    per produkt a confirm_token, na Etsy nic neposílá.
    """
    from gui import tasks
    from mcp_server.service_layer import _draft_blockers
    from src import jobs

    pairs = _parse_items(items)
    entries = []
    for kind, folder in pairs:
        product = _product(kind, folder)
        blockers = _draft_blockers(kind, folder, product)
        entries.append({"kind": kind, "folder": folder,
                        "sku": product.get("sku"),
                        "title": product.get("title"),
                        "blockers": blockers, "ready": not blockers})
    blocked = [e for e in entries if e["blockers"]]
    plan = {"action": "products_bulk_draft", "items": entries,
            "count": len(entries), "ready": not blocked}
    if dry_run:
        return {"dry_run": True, **plan}
    if blocked:
        detail = "; ".join(
            f"{e['folder']}: {', '.join(e['blockers'])}" for e in blocked)
        raise PermissionError(
            "Hromadný draft se nespouští, předkontrola našla "
            f"blokery: {detail}")
    job = jobs.get_manager().submit(
        "MCP: hromadné nahrání draftů na Etsy",
        lambda: tasks.bulk_action(_items_arg(pairs), "draft"))
    return {**plan, "job_id": job.id}


@mcp_tool("product_archive_zip")
def product_archive_zip(kind: str, folder: str, dry_run: bool = False,
                        idempotency_key: str = "") -> dict:
    """Připraví archivní ZIP tiskových souborů produktu (W, úloha).

    Stejná úloha jako GUI tlačítko (gui.tasks.prepare_archive_zip);
    ZIP vznikne v 04_Delivery produktu k nahrání na Drive/Dropbox.
    dry_run=True jen vrátí stav delivery souborů, úlohu nespustí.
    """
    from gui import tasks
    from src import jobs

    product = _product(kind, folder)
    path = _product_path(kind, folder)
    plan = {"action": "product_archive_zip", "kind": kind,
            "folder": folder, "sku": product.get("sku"),
            "zip_ready": product.get("zip_ready"),
            "delivery_files": product.get("delivery_files") or []}
    if dry_run:
        return {"dry_run": True, **plan}
    job = jobs.get_manager().submit(
        f"MCP: příprava ZIPu ke stažení: {folder}",
        lambda: tasks.prepare_archive_zip(str(path)))
    return {**plan, "job_id": job.id}


@mcp_tool("products_export_csv")
def products_export_csv() -> dict:
    """Export přehledu všech produktů skladu jako CSV text (R).

    Stejný export jako GUI /products/export.csv (vč. ochrany proti
    CSV injection); vrací text, počet produktů a velikost v bajtech.
    """
    from gui import products

    text = products.export_csv()
    return {"filename": "produkty.csv", "media_type": "text/csv",
            "product_count": len(products.list_products()),
            "size_bytes": len(text.encode("utf-8")), "csv": text}


@mcp_tool("warehouse_health")
def warehouse_health() -> dict:
    """Health report skladu (R): nehotové produkty a souhrnné počty.

    Nad gui.products.health_report (chybějící metadata/SEO/mockupy,
    nesrovnalosti vazeb, chybějící delivery odkaz bundlu).
    """
    from gui import products

    items = products.health_report()
    all_products = products.list_products()
    by_status: Dict[str, int] = {}
    for product in all_products:
        status = str(product.get("status") or "?")
        by_status[status] = by_status.get(status, 0) + 1
    return {"product_count": len(all_products),
            "products_with_issues": len(items),
            "healthy_count": len(all_products) - len(items),
            "issue_count": sum(len(i.get("issues") or []) for i in items),
            "by_status": by_status, "items": items}


@mcp_tool("product_media_list")
def product_media_list(kind: str, folder: str) -> dict:
    """Seznam médií produktu (R): mockupy, delivery soubory, zdroje.

    Jen názvy a velikosti; obsah obrázku vrací product_media_get.
    """
    from gui import mockups, products

    product = _product(kind, folder)
    media = []
    for name in product.get("images") or []:
        path = products.media_path(kind, folder, name)
        media.append({"name": name, "size_bytes": path.stat().st_size})
    delivery = []
    for entry in product.get("delivery_files") or []:
        path = products.delivery_file_path(kind, folder, entry["name"])
        delivery.append({"name": entry["name"],
                         "size_bytes": path.stat().st_size,
                         "size_mb": entry.get("size_mb")})
    return {"kind": kind, "folder": folder, "sku": product.get("sku"),
            "media": media, "delivery": delivery,
            "sources": mockups.product_sources(kind, folder),
            "download_url": product.get("download_url", ""),
            "zip_ready": product.get("zip_ready")}


def _jpeg_thumbnail(image, max_side: int, max_bytes: int) -> bytes:
    """JPEG miniatura do limitu bajtů (zmenšuje stranu/kvalitu)."""
    from PIL import Image

    side = max_side
    quality = 85
    while True:
        thumb = image.copy()
        thumb.thumbnail((side, side), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        thumb.convert("RGB").save(buffer, "JPEG", quality=quality)
        data = buffer.getvalue()
        if len(data) <= max_bytes or (side <= 64 and quality <= 40):
            return data
        if quality > 55:
            quality -= 15
        else:
            side = max(64, side // 2)
            quality = 70


@mcp_tool("product_media_get")
def product_media_get(kind: str, folder: str, filename: str,
                      section: str = "media", max_side: int = 512) -> dict:
    """Base64 JPEG miniatura obrázku produktu (R, s limitem velikosti).

    section je "media" (02_Marketing_Assets) nebo "delivery"
    (04_Delivery, jen obrázky; ZIP/PDF miniaturu nemají — jejich
    velikosti vrací product_media_list). max_side se ořízne na
    64–1024 px a výsledek na 1 MB.
    """
    from PIL import Image, ImageOps

    from gui import products

    if section not in ("media", "delivery"):
        raise ValueError("section musí být 'media' nebo 'delivery'.")
    try:
        path = (products.media_path(kind, folder, filename)
                if section == "media"
                else products.delivery_file_path(kind, folder, filename))
    except FileNotFoundError:
        raise ValueError(
            f"Soubor nenalezen: {kind}/{folder}/{section}/{filename}"
        ) from None
    if path.suffix.lower() not in products.MEDIA_EXTS:
        raise ValueError(
            f"Soubor {filename} není obrázek, miniaturu nelze "
            "vytvořit; velikost zjistíš přes product_media_list.")
    side = max(64, min(int(max_side or 512), 1024))
    try:
        with Image.open(path) as img:
            img.load()
            original_size = img.size
            art = ImageOps.exif_transpose(img)
            data = _jpeg_thumbnail(art, side, MAX_THUMB_BYTES)
            thumb_size = None
            with Image.open(io.BytesIO(data)) as thumb:
                thumb_size = thumb.size
    except Exception as exc:
        raise ValueError(f"Obrázek {filename} nelze přečíst: {exc}") from exc
    return {"kind": kind, "folder": folder, "section": section,
            "filename": filename, "media_type": "image/jpeg",
            "original_width": original_size[0],
            "original_height": original_size[1],
            "width": thumb_size[0], "height": thumb_size[1],
            "size_bytes": len(data),
            "data_base64": base64.b64encode(data).decode("ascii")}


# ---------------------------------------------------------------------------
# Mockupy: explicitní zdroj, render, šablony
# ---------------------------------------------------------------------------

def _load_art_image(path: Path, descriptor: Dict[str, Any]):
    """Načte zdrojový obrázek do paměti (EXIF, limit rozměrů, zmenšení)."""
    from PIL import Image, ImageOps

    from gui import mockups

    try:
        with Image.open(path) as img:
            if img.format not in ("PNG", "JPEG"):
                raise ValueError(
                    f"Zdrojový obrázek musí být PNG nebo JPEG, ne "
                    f"{img.format or 'neznámý formát'}.")
            if img.width * img.height > MAX_UPLOAD_PIXELS:
                raise ValueError(
                    f"Zdrojový obrázek je moc velký ({img.width}×"
                    f"{img.height} px, limit {MAX_UPLOAD_PIXELS} px).")
            img.load()
            art = ImageOps.exif_transpose(img)
            art = art.convert("RGBA") if "A" in art.mode \
                else art.convert("RGB")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Zdrojový obrázek nelze přečíst: {exc}") from exc
    art.thumbnail((mockups.ART_MAX_SIDE, mockups.ART_MAX_SIDE),
                  Image.Resampling.LANCZOS)
    descriptor = {**descriptor, "width": art.width, "height": art.height}
    return art, descriptor


def _resolve_source(source_type: str, queue_name: str, source_kind: str,
                    source_folder: str, source_filename: str,
                    image_base64: str, image_filename: str):
    """Explicitní zdroj art obrázku do paměti; globální GUI art se nepoužije.

    Vrací (PIL obrázek, popis zdroje bez absolutních cest a bez dat).
    Cesty řeší backendové helpery (traversal ochrana); upload je
    base64 v paměti s limitem velikosti a validací obrázku.
    """
    from gui import mockups

    if source_type not in _SOURCE_TYPES:
        raise ValueError(
            "source_type musí být 'queue' (fronta _To_Edit), "
            "'product' (zdrojový obrázek produktu) nebo 'upload' "
            "(base64 obrázek).")
    if source_type == "queue":
        if not queue_name:
            raise ValueError(
                "Pro source_type='queue' zadej queue_name (název "
                "z mockup_art_sources).")
        try:
            path = mockups.queue_image_path(queue_name)
        except FileNotFoundError:
            raise ValueError(
                f"Obrázek ve frontě nenalezen: {queue_name}") from None
        return _load_art_image(path, {"source_type": "queue",
                                      "queue_name": queue_name})
    if source_type == "product":
        if not (source_kind and source_folder and source_filename):
            raise ValueError(
                "Pro source_type='product' zadej source_kind, "
                "source_folder a source_filename "
                "(viz mockup_art_sources).")
        try:
            path = mockups.product_source_path(
                source_kind, source_folder, source_filename)
        except FileNotFoundError:
            raise ValueError(
                "Zdrojový obrázek produktu nenalezen: "
                f"{source_kind}/{source_folder}/{source_filename}"
            ) from None
        return _load_art_image(path, {
            "source_type": "product", "source_kind": source_kind,
            "source_folder": source_folder,
            "source_filename": source_filename})
    # upload: base64 jen v paměti, žádný dočasný soubor
    raw = str(image_base64 or "").strip()
    if not raw:
        raise ValueError(
            "Pro source_type='upload' zadej image_base64 (PNG/JPEG).")
    if "," in raw[:64] and raw.lower().startswith("data:"):
        raw = raw.split(",", 1)[1]  # data URL prefix
    if len(raw) > (MAX_UPLOAD_BYTES * 4 // 3 + 1024):
        raise ValueError(
            f"Upload je moc velký (limit {MAX_UPLOAD_BYTES // 1048576} "
            "MB dekódovaně).")
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("image_base64 není platný base64 řetězec.") \
            from None
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(
            f"Upload je moc velký ({len(data)} B, limit "
            f"{MAX_UPLOAD_BYTES} B).")
    name = Path(str(image_filename or "")).name
    if name and Path(name).suffix.lower() not in mockups.UPLOAD_EXTS:
        raise ValueError(
            f"{name}: povolené jsou jen PNG a JPG (podle přípony i "
            "skutečného formátu).")
    # Validace skutečného formátu/rozměrů přes stejný loader jako soubor.
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format not in ("PNG", "JPEG"):
                raise ValueError(
                    "Upload musí být PNG nebo JPEG obrázek, ne "
                    f"{img.format or 'neznámý formát'}.")
            if img.width * img.height > MAX_UPLOAD_PIXELS:
                raise ValueError(
                    f"Upload je moc velký ({img.width}×{img.height} "
                    f"px, limit {MAX_UPLOAD_PIXELS} px).")
            img.load()
            art = ImageOps.exif_transpose(img)
            art = art.convert("RGBA") if "A" in art.mode \
                else art.convert("RGB")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Upload není platný obrázek: {exc}") from exc
    art.thumbnail((mockups.ART_MAX_SIDE, mockups.ART_MAX_SIDE),
                  Image.Resampling.LANCZOS)
    return art, {"source_type": "upload",
                 "image_filename": name or None,
                 "upload_bytes": len(data),
                 "width": art.width, "height": art.height}


def _render(template: str, art, full: bool) -> Tuple[bytes, Dict[str, Any]]:
    """Render explicitního zdroje do šablony (bez globálního art stavu).

    Stejná renderovací funkce jako GUI (super_robot.render_mockup)
    a stejná konfigurace rámu; liší se jen zdroj obrázku, který sem
    přichází explicitně místo z data/mockup_preview/art.png.
    """
    from PIL import Image

    from gui import mockups

    try:
        path = mockups.template_path(template)
    except FileNotFoundError:
        raise ValueError(f"Šablona nenalezena: {template}") from None
    sr = mockups._robot()
    config = mockups.template_config(template)
    configured = config is not None
    result = sr.render_mockup(art, str(path),
                              config or sr.DEFAULT_MOCKUP_CONFIG)
    if not full:
        result.thumbnail(
            (mockups.PREVIEW_MAX_SIDE, mockups.PREVIEW_MAX_SIDE),
            Image.Resampling.LANCZOS)
    limit = MAX_RENDER_FULL_BYTES if full else MAX_RENDER_BYTES
    quality = 95 if full else 88
    while True:
        buffer = io.BytesIO()
        result.save(buffer, "JPEG", quality=quality)
        data = buffer.getvalue()
        if len(data) <= limit or quality <= 40:
            break
        quality -= 15
    if len(data) > limit:
        raise ValueError(
            f"Render má {len(data)} B, přes MCP se vrací max. "
            f"{limit} B; použij full=False, nebo mockup ulož "
            "k produktu přes mockup_save_source_to_product.")
    return data, {"template": template, "configured": configured,
                  "full": full, "width": result.width,
                  "height": result.height, "size_bytes": len(data)}


@mcp_tool("mockup_art_sources")
def mockup_art_sources(limit: int = 100) -> dict:
    """Dostupné explicitní zdroje mockupu (R): fronta a produkty.

    Vrací obrázky vstupní fronty _To_Edit a zdrojové obrázky
    produktů (00_Master_Source/00_Masters) pro mockup_render_source
    a mockup_save_source_to_product. Globálně vybraný art obrázek
    GUI se záměrně nenabízí ani nepoužívá; třetí možnost je
    source_type='upload' s base64 obrázkem (limit 20 MB).
    """
    from gui import mockups, products, tasks

    cap = max(1, min(int(limit or 100), 500))
    queue = tasks.queue_files()
    product_sources = []
    for product in products.list_products():
        sources = mockups.product_sources(product["kind"],
                                          product["folder"])
        if sources:
            product_sources.append({
                "kind": product["kind"], "folder": product["folder"],
                "sku": product.get("sku"), "sources": sources})
    return {"queue_count": len(queue), "queue": queue[:cap],
            "queue_truncated": len(queue) > cap,
            "product_count": len(product_sources),
            "products": product_sources[:cap],
            "products_truncated": len(product_sources) > cap,
            "upload": {"source_type": "upload",
                       "max_bytes": MAX_UPLOAD_BYTES,
                       "formats": ["PNG", "JPEG"]}}


@mcp_tool("mockup_render_source")
def mockup_render_source(template: str, source_type: str,
                         queue_name: str = "", source_kind: str = "",
                         source_folder: str = "",
                         source_filename: str = "",
                         image_base64: str = "",
                         image_filename: str = "",
                         full: bool = False) -> dict:
    """Vykreslí mockup z explicitního zdroje jako base64 JPEG (R).

    source_type: 'queue' (+queue_name), 'product'
    (+source_kind/source_folder/source_filename) nebo 'upload'
    (+image_base64, volitelně image_filename). Globální art obrázek
    GUI se nepoužívá ani nemění. full=False je náhled do 1400 px
    a 4 MB; full=True plná velikost šablony do 8 MB.
    """
    art, descriptor = _resolve_source(
        source_type, queue_name, source_kind, source_folder,
        source_filename, image_base64, image_filename)
    data, info = _render(template, art, full)
    return {**info, "source": descriptor, "media_type": "image/jpeg",
            "data_base64": base64.b64encode(data).decode("ascii")}


@mcp_tool("mockup_save_source_to_product")
def mockup_save_source_to_product(kind: str, folder: str, template: str,
                                  source_type: str,
                                  queue_name: str = "",
                                  source_kind: str = "",
                                  source_folder: str = "",
                                  source_filename: str = "",
                                  image_base64: str = "",
                                  image_filename: str = "",
                                  dry_run: bool = False,
                                  idempotency_key: str = "") -> dict:
    """Uloží mockup z explicitního zdroje do 02_Marketing_Assets (W).

    Zdroj jako u mockup_render_source (queue/product/upload);
    globální art obrázek GUI se nepoužívá ani nemění. Render je
    v plné velikosti šablony, zápis atomický a název souboru
    stejný jako GUI uložení (NN_Mockup_<šablona>.jpg).
    dry_run=True jen ověří produkt, šablonu a zdroj (vč. validace
    uploadu), nic neukládá.
    """
    from gui import mockups

    product = _product(kind, folder)
    path = _product_path(kind, folder)
    try:
        mockups.template_path(template)
    except FileNotFoundError:
        raise ValueError(f"Šablona nenalezena: {template}") from None
    art, descriptor = _resolve_source(
        source_type, queue_name, source_kind, source_folder,
        source_filename, image_base64, image_filename)
    plan = {"action": "mockup_save_source_to_product", "kind": kind,
            "folder": folder, "sku": product.get("sku"),
            "template": template, "source": descriptor}
    if dry_run:
        return {"dry_run": True, **plan}
    data, info = _render(template, art, full=True)
    marketing = path / "02_Marketing_Assets"
    marketing.mkdir(parents=True, exist_ok=True)
    # Stejné číslování/název jako gui.mockups.save_to_product.
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_",
                  Path(template).stem).strip("_") or "Mockup"
    numbers = [0]
    for existing in marketing.iterdir():
        match = re.match(r"^(\d+)_", existing.name)
        if match:
            numbers.append(int(match.group(1)))
    target = marketing / f"{max(numbers) + 1:02d}_Mockup_{stem}.jpg"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    return {**plan, "saved_name": target.name,
            "size_bytes": info["size_bytes"],
            "width": info["width"], "height": info["height"]}


@mcp_tool("mockup_template_get")
def mockup_template_get(template: str) -> dict:
    """Detail šablony mockupu (R): rám, kategorie, velikost, body editoru.

    Vč. licenční evidence a usable_for_creation (bod 143): šablonu
    lze při vytváření použít jen s ověřenou licencí, blockers říká proč ne.
    """
    from gui import mockups

    try:
        width, height = mockups.template_size(template)
    except FileNotFoundError:
        raise ValueError(f"Šablona nenalezena: {template}") from None
    entry = next((item for item in mockups.list_templates()
                  if item["name"] == template), {})
    mode, points = mockups.editor_points(template)
    return {"template": template, "width": width, "height": height,
            "category": entry.get("category", ""),
            "configured": entry.get("configured", False),
            "mode": mode if entry.get("configured") else None,
            "points": points,
            "config": mockups.template_config(template),
            "ratio": entry.get("ratio"),
            "panorama": entry.get("panorama", False),
            "sha256": entry.get("sha256"),
            "license_status": entry.get("license_status", "missing"),
            "license": entry.get("license"),
            "usable_for_creation": entry.get(
                "usable_for_creation", False),
            "blockers": entry.get("blockers", []),
            "categories": mockups.categories()}


def _validate_template_points(template: str, category: str, mode: str,
                              points: List[List[int]]) -> List[List[int]]:
    """Validace rámu jako gui.mockups.save_template_config, bez zápisu."""
    from gui import mockups

    try:
        width, height = mockups.template_size(template)
    except FileNotFoundError:
        raise ValueError(f"Šablona nenalezena: {template}") from None
    clean_category = " ".join(str(category).split())
    if not clean_category or len(clean_category) > mockups.CATEGORY_MAX_LEN:
        raise ValueError(
            f"Kategorie je povinná (max. {mockups.CATEGORY_MAX_LEN} "
            "znaků).")
    expected = {"perspective": 4, "rect": 2}.get(mode)
    if expected is None:
        raise ValueError("mode musí být 'perspective' nebo 'rect'.")
    try:
        clean = [[int(round(float(p[0]))), int(round(float(p[1])))]
                 for p in points]
    except (TypeError, ValueError, IndexError, KeyError):
        raise ValueError(
            "points musí být seznam bodů [x, y] v pixelech šablony."
        ) from None
    if len(clean) != expected:
        raise ValueError(
            f"Pro režim {mode} je potřeba přesně {expected} bodů, "
            f"zadáno {len(clean)}.")
    if any(not (0 <= x <= width and 0 <= y <= height) for x, y in clean):
        raise ValueError(
            f"Body musí ležet uvnitř šablony ({width}×{height} px).")
    xs = [p[0] for p in clean]
    ys = [p[1] for p in clean]
    if max(xs) - min(xs) < mockups.MIN_FRAME_SIDE \
            or max(ys) - min(ys) < mockups.MIN_FRAME_SIDE:
        raise ValueError(
            f"Rám je moc malý (min. {mockups.MIN_FRAME_SIDE} px na "
            "každou stranu).")
    if mode == "perspective":
        def cross(o, a, b):
            return (a[0] - o[0]) * (b[1] - o[1]) \
                - (a[1] - o[1]) * (b[0] - o[0])

        signs = [cross(clean[i], clean[(i + 1) % 4],
                       clean[(i + 2) % 4]) for i in range(4)]
        if not (all(s > 0 for s in signs) or all(s < 0 for s in signs)):
            raise ValueError(
                "Body nejsou ve správném pořadí. Označ je postupně: "
                "levý horní, pravý horní, pravý dolní, levý dolní "
                "(kolem dokola, bez křížení).")
    return clean


@mcp_tool("mockup_template_save")
def mockup_template_save(template: str, category: str, mode: str,
                         points: List[List[int]],
                         license_evidence: Optional[Dict[str, Any]] = None,
                         dry_run: bool = False,
                         idempotency_key: str = "") -> dict:
    """Uloží rám/kategorii šablony mockupu (W, editor šablon).

    mode 'perspective' = 4 rohy (TL, TR, BR, BL), 'rect' = 2 rohy
    obdélníku; body v pixelech šablony. Validace i atomický zápis
    do data/mockup_templates.json stejné jako GUI editor.
    Volitelná license_evidence (source/license/proof_path/
    allowed_use, volitelně author/license_url/verified_on/
    restrictions/sha256) se uloží do registru licencí šablon
    (bod 143); teprve pak je šablona usable_for_creation při
    vytváření produktů. dry_run=True jen zvaliduje a vrátí
    současnou a novou konfiguraci.
    """
    from gui import mockups

    clean_points = _validate_template_points(template, category, mode,
                                             points)
    clean_category = " ".join(str(category).split())
    if license_evidence is not None and not isinstance(
            license_evidence, dict):
        raise ValueError("license_evidence musí být objekt evidence.")
    plan = {"action": "mockup_template_save", "template": template,
            "category": clean_category, "mode": mode,
            "points": clean_points,
            "current_config": mockups.template_config(template),
            "license_evidence": license_evidence}
    if dry_run:
        # Licenci zvaliduj proti současnému rámu, pokud existuje;
        # bez rámu ji ověří až živé uložení po zápisu rámu.
        if license_evidence and mockups.template_config(template):
            from manager import composition

            composition.validate_stored_mockup_template_license(
                template, license_evidence,
                templates_dir=mockups.TEMPLATES_DIR,
                templates_json=mockups.TEMPLATES_JSON,
                allowed_roots=mockups.license_roots())
        return {"dry_run": True, **plan}
    errors = mockups.save_template_config(
        template, clean_category, mode, json.dumps(clean_points))
    if errors:
        raise ValueError(" ".join(errors))
    result = {**plan, "saved": True,
              "config": mockups.template_config(template)}
    if license_evidence:
        errors = mockups.save_template_license(
            template, license_evidence)
        if errors:
            raise ValueError(" ".join(errors))
        detail = mockups.template_license(template)
        result["license_status"] = detail["license_status"]
        result["license"] = detail["license"]
        result["usable_for_creation"] = detail["usable_for_creation"]
    return result


@mcp_tool("mockup_template_remove")
def mockup_template_remove(template: str, dry_run: bool = True,
                           confirm_token: str = "",
                           idempotency_key: str = "") -> dict:
    """Smaže konfiguraci rámu šablony (D, dvoufázově); PNG zůstává.

    Maže jen záznam z data/mockup_templates.json jako GUI editor;
    soubor šablony se nemaže a render pak použije výchozí rám.
    dry_run=True (výchozí) vrátí současnou konfiguraci a
    confirm_token.
    """
    from gui import mockups

    try:
        mockups.template_path(template)
    except FileNotFoundError:
        raise ValueError(f"Šablona nenalezena: {template}") from None
    config = mockups.template_config(template)
    blockers = [] if config is not None else [
        "Šablona nemá uloženou konfiguraci, není co smazat."]
    plan = {"action": "mockup_template_remove", "template": template,
            "config": config, "blockers": blockers,
            "ready": not blockers,
            "note": "Maže se jen konfigurace rámu; PNG šablony zůstává."}
    if dry_run:
        return {"dry_run": True, **plan}
    if blockers:
        raise ValueError(" ".join(blockers))
    errors = mockups.remove_template_config(template)
    if errors:
        raise ValueError(" ".join(errors))
    return {**plan, "removed": True}


# ---------------------------------------------------------------------------
# Registr bodu 114 (integraci do TOOLS/access dělá hlavní agent)
# ---------------------------------------------------------------------------

TOOLS_114: Dict[str, Any] = {
    "product_create": product_create,
    "product_update": product_update,
    "product_delete": product_delete,
    "products_bulk_zip": products_bulk_zip,
    "products_bulk_draft": products_bulk_draft,
    "products_export_csv": products_export_csv,
    "product_delivery_url_set": product_delivery_url_set,
    "product_remove_unverified_link": product_remove_unverified_link,
    "product_archive_zip": product_archive_zip,
    "product_media_list": product_media_list,
    "product_media_get": product_media_get,
    "warehouse_health": warehouse_health,
    "mockup_art_sources": mockup_art_sources,
    "mockup_render_source": mockup_render_source,
    "mockup_save_source_to_product": mockup_save_source_to_product,
    "mockup_template_get": mockup_template_get,
    "mockup_template_save": mockup_template_save,
    "mockup_template_remove": mockup_template_remove,
}

RISK_114: Dict[str, str] = {
    "product_create": "W",
    "product_update": "W",
    "product_delete": "D",
    "products_bulk_zip": "W",
    "products_bulk_draft": "X",
    "products_export_csv": "R",
    "product_delivery_url_set": "W",
    "product_remove_unverified_link": "D",
    "product_archive_zip": "W",
    "product_media_list": "R",
    "product_media_get": "R",
    "warehouse_health": "R",
    "mockup_art_sources": "R",
    "mockup_render_source": "R",
    "mockup_save_source_to_product": "W",
    "mockup_template_get": "R",
    "mockup_template_save": "W",
    "mockup_template_remove": "D",
}

CONFIRM_114 = frozenset({
    "product_delete",
    "products_bulk_draft",
    "product_remove_unverified_link",
    "mockup_template_remove",
})

OPEN_WORLD_114 = frozenset({
    "products_bulk_draft",
})
