"""GUI-4: sklad produktů - výpis, detail a úprava metadat (listing_data.json)."""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import core

KINDS = {"single": ("Single", core.SINGLES_DIR), "bundle": ("Bundle", core.BUNDLES_DIR)}
_KINDS_SYNCED = (core.SINGLES_DIR, core.BUNDLES_DIR)


def kinds() -> Dict[str, Tuple[str, Path]]:
    """Aktuální cesty skladu podle core (bod 102), ne zachycené při importu.

    Když se core.SINGLES_DIR/BUNDLES_DIR změnily (Nastavení/refresh),
    KINDS se srovná; ručně nastavené KINDS (testy) zůstává, dokud se
    core cesty nezmění.
    """
    global KINDS, _KINDS_SYNCED
    current = (core.SINGLES_DIR, core.BUNDLES_DIR)
    if current != _KINDS_SYNCED:
        KINDS = {"single": ("Single", current[0]),
                 "bundle": ("Bundle", current[1])}
        _KINDS_SYNCED = current
    return KINDS
MEDIA_EXTS = (".jpg", ".jpeg", ".png")
DELIVERY_EXTS = (".zip", ".pdf", ".jpg", ".jpeg", ".png")
TITLE_MAX = 140
TAG_MAX_LEN = 20
TAG_MAX_COUNT = 13


def _safe_name(name: str) -> bool:
    return bool(name) and name not in (".", "..") and "/" not in name and "\\" not in name


def product_dir(kind: str, folder: str) -> Path:
    """Bezpečně vyřeší složku produktu; vyhodí FileNotFoundError při neplatném vstupu."""
    if kind not in kinds() or not _safe_name(folder):
        raise FileNotFoundError("Produkt nenalezen.")
    base = kinds()[kind][1].resolve()
    path = (base / folder).resolve()
    if path.parent != base or not path.is_dir():
        raise FileNotFoundError("Produkt nenalezen.")
    return path


def _marketing_images(path: Path) -> List[str]:
    folder = path / "02_Marketing_Assets"
    if not folder.is_dir():
        return []
    return sorted(f.name for f in folder.iterdir() if f.is_file() and f.suffix.lower() in MEDIA_EXTS)


def registry_listing_id(sku: str) -> Optional[Any]:
    """listing_id z centrálního registru data/listing_registry.json podle SKU."""
    return core.registry_listing_id(sku)


def db_listing_link(sku: str, folder: str) -> Optional[Dict[str, Any]]:
    """Vazba produktu z databáze řídicí vrstvy (jen čtení), nebo None."""
    return core.db_link_for(core.db_links(), sku, folder)


def _read_meta(path: Path) -> Dict[str, Any]:
    try:
        return json.loads((path / "03_Metadata" / "listing_data.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def list_products(query: str = "", status: str = "") -> List[Dict[str, Any]]:
    query = query.strip().lower()
    items = []
    links = core.db_links()
    for kind_key, (kind_label, base) in kinds().items():
        if not base.is_dir():
            continue
        for folder in base.iterdir():
            if not folder.is_dir():
                continue
            meta = _read_meta(folder)
            etsy = meta.get("etsy") or {}
            pricing = meta.get("pricing") or {}
            tags = meta.get("seo_tags")
            sku = meta.get("sku", "") or folder.name.split("_")[0]
            db_link = core.db_link_for(links, sku, folder.name)
            registry_id = registry_listing_id(str(sku))
            item_status = core.status_label(etsy, db_link, registry_id)
            title = meta.get("title") or folder.name
            if status and item_status != status:
                continue
            if query and query not in f"{title} {folder.name} {meta.get('sku', '')}".lower():
                continue
            images = _marketing_images(folder)
            items.append(
                {
                    "kind": kind_key,
                    "kind_label": kind_label,
                    "folder": folder.name,
                    "sku": meta.get("sku", ""),
                    "title": title,
                    "status": item_status,
                    "price": pricing.get("amount", ""),
                    "currency": pricing.get("currency", "EUR"),
                    "tags": [str(t) for t in tags] if isinstance(tags, list) else [],
                    "listing_id": etsy.get("listing_id"),
                    "registry_listing_id": registry_id,
                    "db_listing_id": db_link.get("etsy_listing_id") if db_link else None,
                    "effective_listing_id": etsy.get("listing_id") or registry_id or (
                        db_link.get("etsy_listing_id") if db_link else None),
                    "link_verified": bool(db_link and db_link.get("verified")),
                    "link_warning": core.link_warning(etsy, db_link, registry_id),
                    "thumb": images[0] if images else None,
                    "mtime": folder.stat().st_mtime,
                    "date": datetime.fromtimestamp(folder.stat().st_mtime).strftime("%d.%m.%Y"),
                }
            )
    items.sort(key=lambda i: i["mtime"], reverse=True)
    return items


def get_product(kind: str, folder: str) -> Dict[str, Any]:
    path = product_dir(kind, folder)
    meta = _read_meta(path)
    etsy = meta.get("etsy") or {}
    research = meta.get("research") or {}
    similar_theme = str(research.get("bundle_theme") or meta.get("title") or "") if isinstance(research, dict) else ""
    sku = meta.get("sku", "") or folder.split("_")[0]
    db_link = db_listing_link(str(sku), folder)
    registry_id = registry_listing_id(str(sku))
    return {
        "kind": kind,
        "kind_label": kinds()[kind][0],
        "folder": folder,
        "sku": meta.get("sku", ""),
        "title": meta.get("title", ""),
        "description": meta.get("description_generated", ""),
        "tags": ", ".join(meta.get("seo_tags", [])),
        "price": (meta.get("pricing") or {}).get("amount", ""),
        "status": core.status_label(etsy, db_link, registry_id),
        "listing_id": etsy.get("listing_id"),
        "registry_listing_id": registry_id,
        "db_listing_id": db_link.get("etsy_listing_id") if db_link else None,
        "db_link_state": db_link.get("state") if db_link else None,
        "effective_listing_id": etsy.get("listing_id") or registry_id or (
            db_link.get("etsy_listing_id") if db_link else None),
        "link_verified": bool(db_link and db_link.get("verified")
                              and str(db_link.get("etsy_listing_id")) == str(
                                  etsy.get("listing_id") or registry_id or
                                  db_link.get("etsy_listing_id"))),
        "link_verified_at": db_link.get("link_verified_at") if db_link else None,
        "link_source": db_link.get("link_source") if db_link else None,
        "link_warning": core.link_warning(etsy, db_link, registry_id),
        "files_uploaded": bool(etsy.get("files_uploaded")),
        "images": _marketing_images(path),
        "has_meta": bool(meta),
        "currency": (meta.get("pricing") or {}).get("currency", "EUR"),
        "download_url": str((meta.get("delivery") or {}).get("download_url", "")),
        "warnings": [str(w) for w in meta.get("warnings", [])] if isinstance(meta.get("warnings"), list) else [],
        "seo_generated": meta.get("seo_generated", True),
        "external_delivery": kind == "bundle",
        "zip_ready": any(path.glob("04_Delivery/*_Full_Print_Files.zip")),
        "delivery_files": _delivery_files(path),
        "similar_theme": " ".join(similar_theme.split())[:100],
        "preview": _publish_preview(kind, path, meta),
    }


def _publish_preview(kind: str, path: Path, meta: Dict[str, Any]) -> Dict[str, Any]:
    """Kontrolní náhled toho, co se pošle na Etsy, včetně kontrol připravenosti (GUI-10)."""
    pricing = meta.get("pricing") or {}
    tags = [str(t) for t in (meta.get("seo_tags") or [])]
    images = _marketing_images(path)
    delivery = _delivery_files(path)
    price = pricing.get("amount")
    download_url = str((meta.get("delivery") or {}).get("download_url", "")).strip()
    issues: List[str] = []
    if meta.get("incomplete"):
        issues.append("Bundle je neúplný (méně obrazů, než bylo plánováno) — draft se nevytvoří.")
    if not re.fullmatch(r"SP-\d{6}-\d{2}-[SB]", str(meta.get("sku") or "")):
        issues.append("SKU nemá platný formát SP-RRMMDD-ČČ-S/B.")
    if not str(meta.get("title", "")).strip():
        issues.append("Chybí titulek.")
    if not tags:
        issues.append("Chybí tagy (SEO) — doplň je ve formuláři níže.")
    if meta.get("seo_generated") is False:
        issues.append("SEO nebylo vygenerováno (neúplné SEO) — zkontroluj titulek, popis a tagy.")
    if not isinstance(price, (int, float)) or price < 0.2:
        issues.append("Chybí platná cena (min. 0.20 EUR).")
    if not images:
        issues.append("Produkt nemá žádné mockup obrázky (02_Marketing_Assets).")
    if kind == "bundle" and not re.match(r"^https?://\S+$", download_url):
        issues.append("Bundle nemá platný odkaz ke stažení plných souborů — připrav ZIP, nahraj ho "
                      "na Drive/Dropbox a vlož odkaz výše; bez něj draft nelze vytvořit.")
    if kind == "single" and not delivery:
        issues.append("Single nemá digitální soubory ve složce 04_Delivery.")
    return {
        "title": str(meta.get("title", "")),
        "description": bool(str(meta.get("description_generated", "")).strip()),
        "tags": tags,
        "price": price,
        "currency": pricing.get("currency", "EUR"),
        "images_count": len(images),
        "delivery_count": len(delivery),
        "download_url": download_url,
        "issues": issues,
        "ready": not issues,
    }


def _delivery_files(path: Path) -> List[Dict[str, Any]]:
    """Vypíše tiskové/doručené soubory produktu ze složky 04_Delivery včetně velikosti."""
    folder = path / "04_Delivery"
    if not folder.is_dir():
        return []
    files = []
    for f in sorted(folder.iterdir()):
        if f.is_file() and f.suffix.lower() in DELIVERY_EXTS:
            files.append({"name": f.name, "size_mb": round(f.stat().st_size / (1024 * 1024), 2)})
    return files


def save_download_url(kind: str, folder: str, url: str) -> List[str]:
    """Uloží odkaz ke stažení plné kvality (Drive/Dropbox) k produktu. Prázdný odkaz ho smaže."""
    path = product_dir(kind, folder)
    meta = _read_meta(path)
    if not meta:
        return ["Produkt nemá soubor listing_data.json."]
    url = url.strip()
    if url and not re.match(r"^https?://\S+$", url):
        return ["Odkaz musí začínat http:// nebo https:// a nesmí obsahovat mezery."]
    delivery = meta.setdefault("delivery", {})
    if url:
        delivery["download_url"] = url
    else:
        delivery.pop("download_url", None)
    target = path / "03_Metadata" / "listing_data.json"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)
    return []


def save_product(kind: str, folder: str, form) -> List[str]:
    """Zvaliduje a uloží úpravy. Vrací seznam chyb (prázdný = uloženo)."""
    path = product_dir(kind, folder)
    meta = _read_meta(path)
    if not meta:
        return ["Produkt nemá soubor listing_data.json, nelze ho upravit."]

    errors: List[str] = []
    title = " ".join(str(form.get("title", "")).split())
    if not title:
        errors.append("Titulek nesmí být prázdný.")
    elif len(title) > TITLE_MAX:
        errors.append(f"Titulek má {len(title)} znaků, Etsy povoluje max. {TITLE_MAX}.")

    tags: List[str] = []
    for raw in str(form.get("tags", "")).split(","):
        tag = raw.strip()
        if not tag:
            continue
        if len(tag) > TAG_MAX_LEN:
            errors.append(f"Tag „{tag}“ má {len(tag)} znaků, max. je {TAG_MAX_LEN}.")
        elif tag.lower() not in [t.lower() for t in tags]:
            tags.append(tag)
    if len(tags) > TAG_MAX_COUNT:
        errors.append(f"Tagů je {len(tags)}, Etsy povoluje max. {TAG_MAX_COUNT}.")

    price_raw = str(form.get("price", "")).strip().replace(",", ".")
    price: Optional[float] = None
    try:
        price = float(price_raw)
        if price < 0.2:
            errors.append("Cena musí být alespoň 0.20.")
    except ValueError:
        errors.append(f"Cena „{price_raw}“ není platné číslo.")

    if errors:
        return errors

    meta["title"] = title
    meta["description_generated"] = str(form.get("description", "")).strip()
    meta["seo_tags"] = tags
    meta.setdefault("pricing", {})["currency"] = "EUR"  # obchod počítá v EUR (X-1)
    meta["pricing"]["amount"] = price
    target = path / "03_Metadata" / "listing_data.json"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)
    return []


def delete_product(kind: str, folder: str) -> None:
    """Smaže složku produktu včetně metadat (lokálně; listing na Etsy zůstává)."""
    path = product_dir(kind, folder)
    shutil.rmtree(path)


def health_report() -> List[Dict[str, Any]]:
    """V-5: produkty, které nejsou zcela hotové (SEO, varování, chybějící soubory, odkaz bundlu)."""
    items: List[Dict[str, Any]] = []
    links = core.db_links()
    for kind_key, (kind_label, base) in kinds().items():
        if not base.is_dir():
            continue
        for folder in base.iterdir():
            if not folder.is_dir():
                continue
            meta = _read_meta(folder)
            etsy = meta.get("etsy") or {}
            issues: List[str] = []
            if not meta:
                issues.append("Chybí nebo je poškozený soubor 03_Metadata/listing_data.json.")
            if meta and meta.get("seo_generated") is False:
                issues.append("Obecné SEO (nevygenerované) — před publikací uprav titulek, popis a tagy.")
            warnings = meta.get("warnings")
            if isinstance(warnings, list):
                issues.extend(str(w) for w in warnings if w)
            if etsy.get("state") and not etsy.get("files_uploaded"):
                issues.append("Digitální soubory se na Etsy nenahrály — draft nelze zveřejnit.")
            sku = meta.get("sku", "") or folder.name.split("_")[0]
            db_link = core.db_link_for(links, sku, folder.name)
            registry_id = registry_listing_id(str(sku))
            if not etsy.get("listing_id") and (
                    registry_id or (db_link and db_link.get("etsy_listing_id"))):
                issues.append(
                    "Nesrovnalost vazby: listing_id "
                    f"{registry_id or db_link.get('etsy_listing_id')} je jen "
                    "v databázi/registru, v metadatech chybí — produkt "
                    "není nový a nahrání dalšího draftu je zablokované.")
            warning = core.link_warning(etsy, db_link, registry_id)
            if warning:
                issues.append(f"{warning[0].upper() + warning[1:]} (listing_id "
                              f"{etsy.get('listing_id') or registry_id or db_link.get('etsy_listing_id')}).")
            if not _marketing_images(folder):
                issues.append("Produkt nemá žádné mockup obrázky (02_Marketing_Assets).")
            download_url = str((meta.get("delivery") or {}).get("download_url", "")).strip()
            if kind_key == "bundle" and not re.match(r"^https?://\S+$", download_url):
                issues.append("Bundle nemá platný odkaz ke stažení — připrav ZIP v detailu produktu, "
                              "nahraj ho na Drive/Dropbox a vlož odkaz; bez něj se draft nevytvoří.")
            if issues:
                items.append({
                    "kind": kind_key,
                    "kind_label": kind_label,
                    "folder": folder.name,
                    "title": meta.get("title") or folder.name,
                    "issues": issues,
                })
    return items


def export_csv() -> str:
    """V-9: přehled všech produktů jako CSV (utf-8) pro obchodní/daňové výpisy."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(["typ", "slozka", "sku", "titulek", "cena", "mena", "stav", "tagy", "listing_id", "zmeneno"])
    for p in list_products():
        writer.writerow([
            p["kind_label"], p["folder"], p["sku"], p["title"], p["price"], p["currency"], p["status"],
            ", ".join(p["tags"]), p["effective_listing_id"] or "", datetime.fromtimestamp(p["mtime"]).strftime("%d.%m.%Y %H:%M"),
        ])
    return buffer.getvalue()


def delivery_file_path(kind: str, folder: str, filename: str) -> Path:
    path = product_dir(kind, folder)
    if not _safe_name(filename) or Path(filename).suffix.lower() not in DELIVERY_EXTS:
        raise FileNotFoundError("Soubor nenalezen.")
    file = path / "04_Delivery" / filename
    if not file.is_file():
        raise FileNotFoundError("Soubor nenalezen.")
    return file


def media_path(kind: str, folder: str, filename: str) -> Path:
    path = product_dir(kind, folder)
    if not _safe_name(filename) or Path(filename).suffix.lower() not in MEDIA_EXTS:
        raise FileNotFoundError("Soubor nenalezen.")
    file = path / "02_Marketing_Assets" / filename
    if not file.is_file():
        raise FileNotFoundError("Soubor nenalezen.")
    return file
