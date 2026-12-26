"""Import stávajících dat EtsyBrowser do databáze řídicí vrstvy (body 23–25).

Import je idempotentní a pouze čte zdrojové složky: nikdy nemaže ani
nepřesouvá produktové soubory. Nesrovnalosti se vrací v reportu, aby je
mohl posoudit majitel (docs/navrh-ridici-vrstvy.md, kapitola 2.2).

Cenu/měnu a stav existujícího listingu řízeného bránami (schválení
price_change/publication, záznam změny ceny/stavu v change_log, nebo
už publikovaný/aktivní stav) import tiše nepřepíše: ponechá hodnoty
z databáze a rozdíl ohlásí jako konflikt v reportu. Záporná cena se
odmítne a ohlásí; chybějící cena/stav v metadatech existující hodnoty
nemaže.

etsy.listing_id z metadat je jen tvrzení lokálního souboru, ne důkaz
existence listingu na Etsy: import ho zapisuje jako neověřenou vazbu
(link_source='metadata_import', bez URL) a hlásí v reportu, včetně
podezření na zástupná ID, když 3+ importovaných ID tvoří souvislou
řadu. Ověřenou vazbu (manager.listing_links) import ruší jen při
změně ID; stejné už ověřené ID ověření ponechává.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from pathlib import Path

from manager import listing_links, publication

SKU_RE = re.compile(r"^(SP-\d{6}-\d{2}-[SB])(?:_(.*))?$")
_KIND_DIRS = (("Singles", "single"), ("Bundles", "bundle"))


def _issue(report: dict, kind: str, path: Path | str, detail: str) -> None:
    report["issues"].append({"kind": kind, "path": str(path), "detail": detail})


def _read_listing_data(folder: Path, report: dict) -> dict:
    metadata = folder / "03_Metadata" / "listing_data.json"
    if not metadata.is_file():
        _issue(report, "missing_listing_data", folder, "Chybí 03_Metadata/listing_data.json.")
        return {}
    try:
        data = json.loads(metadata.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _issue(report, "corrupt_listing_data", metadata, f"listing_data.json nelze načíst: {exc}")
        return {}
    if not isinstance(data, dict):
        _issue(report, "corrupt_listing_data", metadata, "listing_data.json není JSON objekt.")
        return {}
    return data


def _production_status(data: dict) -> str:
    etsy_state = str((data.get("etsy") or {}).get("state") or "").lower()
    if etsy_state == "active":
        return "published"
    if data.get("incomplete"):
        return "quality_check"
    return "ready_for_listing"


def _gate_governed(conn: sqlite3.Connection, listing_id: int,
                   approval_type: str, field: str) -> bool:
    """True, pokud cenu/stav listingu už řídí schvalovací brána.

    Důkazem je čekající/schválené schválení daného typu nebo záznam
    provedené změny v change_log.
    """
    row = conn.execute(
        "SELECT 1 FROM approvals WHERE approval_type = ? "
        "AND entity_type = 'listings' AND entity_id = ? "
        "AND decision IN ('pending', 'approved') "
        "UNION SELECT 1 FROM change_log WHERE entity_type = 'listings' "
        "AND entity_id = ? AND field = ? LIMIT 1",
        (approval_type, listing_id, listing_id, field)).fetchone()
    return row is not None


def _upsert_listing(conn: sqlite3.Connection, product_id: int, data: dict,
                    folder: Path, report: dict) -> tuple[str, int | None]:
    """Vytvoří/aktualizuje jeden listing produktu z listing_data.json.

    Vrací (výsledný stav listingu, importované etsy_listing_id).
    U existujícího listingu řízeného bránami se cena/měna a stav
    z importu nepřepisují — rozdíl se ohlásí jako konflikt a zůstávají
    hodnoty z databáze. Vazba z metadat je neověřená, dokud ji
    nepotvrdí synchronizace s Etsy nebo skutečné nahrání přes API.
    """
    etsy = data.get("etsy") or {}
    etsy_listing_id = etsy.get("listing_id")
    if etsy_listing_id is not None:
        try:
            etsy_listing_id = int(etsy_listing_id)
        except (TypeError, ValueError):
            _issue(report, "invalid_etsy_listing_id", folder,
                   f"etsy.listing_id není číslo: {etsy_listing_id!r}")
            etsy_listing_id = None
    if etsy_listing_id is not None and etsy_listing_id <= 0:
        _issue(report, "invalid_etsy_listing_id", folder,
               f"etsy.listing_id není kladné ID: {etsy_listing_id}")
        etsy_listing_id = None
    if etsy_listing_id is not None:
        other = conn.execute(
            "SELECT product_id FROM listings WHERE etsy_listing_id = ?", (etsy_listing_id,)
        ).fetchone()
        if other and other[0] != product_id:
            _issue(report, "duplicate_etsy_listing_id", folder,
                   f"etsy_listing_id {etsy_listing_id} už patří jinému produktu; "
                   "listing se importuje bez něj.")
            etsy_listing_id = None
    pricing = data.get("pricing") or {}
    price = pricing.get("amount")
    try:
        price = float(price) if price is not None else None
    except (TypeError, ValueError):
        _issue(report, "invalid_price", folder, f"pricing.amount není číslo: {price!r}")
        price = None
    if price is not None and (not math.isfinite(price) or price < 0):
        _issue(report, "negative_price", folder,
               f"pricing.amount je záporná/neplatná cena {price}; "
               "cena se neimportuje.")
        price = None
    currency = pricing.get("currency") or "EUR"
    imported_state = str(etsy["state"]).lower() if etsy.get("state") else None
    columns = {row[1] for row in conn.execute("PRAGMA table_info(listings)")}
    files_expr = "files_uploaded" if "files_uploaded" in columns else "NULL"
    existing = conn.execute(
        "SELECT id, price, currency, state, etsy_listing_id, "
        f"link_verified_at, link_source, {files_expr} FROM listings "
        "WHERE product_id = ? ORDER BY id LIMIT 1", (product_id,)
    ).fetchone()
    # files_uploaded z metadat (bod 96/103): jen skutečný bool; chybějící
    # hodnota existující evidenci nemaže, neznámá zůstává NULL (brána blokuje).
    imported_files = etsy.get("files_uploaded")
    files_uploaded = (1 if imported_files else 0) \
        if isinstance(imported_files, bool) else None
    if existing:
        (listing_id, old_price, old_currency, old_state, old_etsy_id,
         old_verified_at, old_link_source, old_files_uploaded) = existing
        if files_uploaded is None:
            files_uploaded = old_files_uploaded
        live = old_state in ("published", "active")
        # Chybějící/odmítnutá cena existující cenu ani měnu nemaže.
        if price is None:
            price, currency = old_price, old_currency
        elif (price != old_price or currency != old_currency) and (
                live or _gate_governed(conn, listing_id, "price_change", "price")):
            _issue(report, "listing_price_conflict", folder,
                   f"Importovaná cena {price} {currency} se liší od ceny "
                   f"{old_price} {old_currency} řízené branou price_change; "
                   "ponechána cena z databáze, konflikt musí posoudit majitel.")
            price, currency = old_price, old_currency
        if imported_state is None:
            state = old_state
        elif imported_state != old_state and (
                live or _gate_governed(conn, listing_id, "publication", "state")):
            _issue(report, "listing_state_conflict", folder,
                   f"Importovaný stav '{imported_state}' se liší od stavu "
                   f"'{old_state}' řízeného publikační branou; ponechán stav "
                   "z databáze, konflikt musí posoudit majitel.")
            state = old_state
        else:
            state = imported_state
    else:
        state = imported_state or "draft"
    tags = data.get("seo_tags") or data.get("tags") or []
    imported_etsy_id = etsy_listing_id
    if existing and not etsy_listing_id and old_etsy_id:
        etsy_listing_id = old_etsy_id
        _issue(report, "listing_id_preserved", folder,
               "Importovaná metadata nemají etsy_listing_id; ponechána existující vazba "
               f"{etsy_listing_id} z databáze.")
    # Ověření vazby: stejné ID, které už potvrdila synchronizace/API,
    # si ověření ponechává. Nová nebo změněná vazba z metadat (i vazba
    # ponechaná z databáze bez ověření) je neověřená a hlásí se.
    if etsy_listing_id and existing and old_etsy_id == etsy_listing_id \
            and old_verified_at:
        link_verified_at, link_source = old_verified_at, old_link_source
    elif etsy_listing_id:
        link_verified_at, link_source = None, "metadata_import"
        _issue(report, "unverified_etsy_link", folder,
               f"Vazba na Etsy listing {etsy_listing_id} pochází jen "
               "z lokálních metadat a není ověřená proti Etsy "
               f"({listing_links.UNVERIFIED_WARNING}). Nahrání dalšího "
               "draftu zůstává zablokované, dokud vazbu nepotvrdí "
               "synchronizace s Etsy, nebo se neprokáže jako chybná "
               "a majitel ji ručně neodstraní.")
    else:
        link_verified_at, link_source = None, None
    values = (
        etsy_listing_id,
        # URL jen u ověřené vazby; z neověřeného ID se nesmí
        # prezentovat jako skutečný odkaz na Etsy.
        f"https://www.etsy.com/listing/{etsy_listing_id}"
        if etsy_listing_id and link_verified_at else None,
        data.get("title") or None,
        data.get("description_generated") or data.get("description") or None,
        json.dumps(tags, ensure_ascii=False) if isinstance(tags, list) else str(tags),
        data.get("language") or "en",
        price,
        currency,
        state,
        link_verified_at,
        link_source,
        files_uploaded,
    )
    if "files_uploaded" in columns:
        if existing:
            conn.execute(
                "UPDATE listings SET etsy_listing_id = ?, url = ?, title = ?, "
                "description = ?, tags = ?, language = ?, price = ?, "
                "currency = ?, state = ?, link_verified_at = ?, "
                "link_source = ?, files_uploaded = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (*values, existing[0]),
            )
        else:
            conn.execute(
                "INSERT INTO listings (product_id, etsy_listing_id, url, title, "
                "description, tags, language, price, currency, state, "
                "link_verified_at, link_source, files_uploaded) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (product_id, *values),
            )
    elif existing:  # schéma před v9
        conn.execute(
            "UPDATE listings SET etsy_listing_id = ?, url = ?, title = ?, description = ?, "
            "tags = ?, language = ?, price = ?, currency = ?, state = ?, "
            "link_verified_at = ?, link_source = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (*values[:-1], existing[0]),
        )
    else:
        conn.execute(
            "INSERT INTO listings (product_id, etsy_listing_id, url, title, description, "
            "tags, language, price, currency, state, link_verified_at, link_source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (product_id, *values[:-1]),
        )
    return state, imported_etsy_id


def import_products(conn: sqlite3.Connection, warehouse_root: str | Path) -> dict:
    """Importuje produktové složky Singles/Bundles do products/listings (bod 23).

    Klíčem je SKU; opakovaný import aktualizuje metadata a nevytváří
    duplicity. Vrací report s počty a seznamem nesrovnalostí.
    """
    root = Path(warehouse_root)
    report = {"created": 0, "updated": 0, "skipped": 0, "issues": []}
    seen_skus: dict[str, Path] = {}
    imported_links: list[tuple[str, int]] = []
    for dir_name, product_type in _KIND_DIRS:
        kind_dir = root / dir_name
        if not kind_dir.is_dir():
            _issue(report, "missing_directory", kind_dir, f"Složka {dir_name} neexistuje.")
            continue
        for folder in sorted(p for p in kind_dir.iterdir() if p.is_dir()):
            match = SKU_RE.match(folder.name)
            if not match:
                report["skipped"] += 1
                _issue(report, "invalid_folder_name", folder,
                       "Název složky neodpovídá formátu SKU SP-YYMMDD-SEQ-TYPE.")
                continue
            sku, suffix = match.group(1), match.group(2) or ""
            if sku in seen_skus:
                report["skipped"] += 1
                _issue(report, "duplicate_sku_folder", folder,
                       f"SKU {sku} už má složku {seen_skus[sku]}; duplicitní složka se přeskočila.")
                continue
            seen_skus[sku] = folder
            data = _read_listing_data(folder, report)
            data_sku = data.get("sku")
            if data_sku and data_sku != sku:
                _issue(report, "sku_mismatch", folder,
                       f"SKU ve složce ({sku}) se liší od listing_data.json ({data_sku}); "
                       "použilo se SKU složky.")
            if data and not data.get("title"):
                _issue(report, "missing_title", folder, "listing_data.json nemá title.")
            name = data.get("title") or suffix.replace("_", " ").strip() or sku
            existing = conn.execute("SELECT id FROM products WHERE sku = ?", (sku,)).fetchone()
            values = (str(folder), name, product_type, data.get("language") or "en",
                      _production_status(data))
            if existing:
                product_id = existing[0]
                conn.execute(
                    "UPDATE products SET product_folder_path = ?, name = ?, product_type = ?, "
                    "language = ?, production_status = ?, updated_at = datetime('now') "
                    "WHERE id = ?",
                    (*values, product_id),
                )
                report["updated"] += 1
            else:
                cursor = conn.execute(
                    "INSERT INTO products (sku, product_folder_path, name, product_type, "
                    "language, production_status) VALUES (?, ?, ?, ?, ?, ?)",
                    (sku, *values),
                )
                product_id = cursor.lastrowid
                report["created"] += 1
            if data:
                final_state, imported_id = _upsert_listing(
                    conn, product_id, data, folder, report)
                if imported_id:
                    imported_links.append((sku, imported_id))
                if final_state in ("published", "active"):
                    # Stav produktu nesmí odporovat ponechanému stavu
                    # listingu po konfliktu s publikační branou.
                    conn.execute(
                        "UPDATE products SET production_status = 'published', "
                        "updated_at = datetime('now') WHERE id = ?", (product_id,))
    for run in listing_links.sequential_runs(
            [etsy_id for _sku, etsy_id in imported_links]):
        skus = [sku for sku, etsy_id in imported_links if etsy_id in run]
        _issue(report, "suspicious_sequential_listing_ids", root,
               "Importovaná etsy_listing_id tvoří souvislou řadu "
               f"{run[0]}–{run[-1]} ({len(run)} ID, produkty "
               f"{', '.join(skus)}). Skutečná ID přiděluje Etsy napříč "
               "celým tržištěm, souvislá řada jednoho obchodu proto "
               "vypadá jako zástupná/vymyšlená ID v metadatech. "
               "Vazby jsou neověřené – ověřit proti Etsy, nenahrávat "
               "znovu a ID v listing_data.json opravit podle "
               "skutečných draftů, případně je odstranit.")
    conn.commit()
    # Reconciliace (bod 107): čekající pending-sync záznamy (Etsy akce
    # proběhla, evidence selhala) se při importu ohlásí, aby nesoulad
    # nezůstal tichý; import je sám neuzavírá.
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        db_file = row[2] if row and len(row) > 2 else None
        if db_file:
            from manager import pending_sync

            for entry in pending_sync.list_pending_sync(db_path=db_file):
                _issue(report, "pending_sync", root,
                       "Čeká reconciliace vícekrokové operace "
                       f"{entry.get('action')} (záznam {entry.get('id')}, "
                       f"detail {entry.get('detail')}); ověř stav na "
                       "Etsy i v lokální evidenci a záznam uzavři přes "
                       "manager.pending_sync.resolve_pending_sync.")
    except Exception:  # noqa: BLE001 - report importu nesmí spadnout
        pass
    return report


# Klasifikace souborů produktu podle struktury složek (pravidla.md).
_FILE_KINDS = (
    ("00_Master", "master"),
    ("01_Print_Files", "print"),
    ("01_Print_Files_Ready", "print"),
    ("02_Marketing_Assets", "marketing"),
    ("03_Metadata", "metadata"),
    ("04_Delivery", "delivery"),
)
_FINAL_KINDS = {"print", "delivery"}
_VERSION_RE = re.compile(r"[_-]v(\d+)(?:[_.-]|$)", re.IGNORECASE)


def _classify_file(relative: Path) -> str:
    for part in relative.parts:
        for prefix, kind in _FILE_KINDS:
            if part.startswith(prefix):
                return kind
    if relative.suffix.lower() in {".zip", ".pdf"}:
        return "delivery"
    return "other"


def import_product_files(conn: sqlite3.Connection, warehouse_root: str | Path) -> dict:
    """Skenuje složky produktů a importuje soubory do product_files (bod 24).

    Předpokládá produkty naimportované bodem 23. Idempotentní podle
    (product_id, path); soubory v databázi, které na disku chybí, se
    hlásí jako nesrovnalost, ale nemažou se.
    """
    root = Path(warehouse_root)
    report = {"created": 0, "updated": 0, "issues": []}
    products = conn.execute(
        "SELECT id, sku, product_folder_path FROM products ORDER BY sku").fetchall()
    for product in products:
        product_id, sku, folder_path = product[0], product[1], product[2]
        folder = Path(folder_path) if folder_path else None
        if folder is None or not folder.is_dir():
            _issue(report, "missing_product_folder", folder_path or sku,
                   f"Složka produktu {sku} neexistuje; soubory se neimportovaly.")
            continue
        seen_paths = set()
        for file_path in sorted(p for p in folder.rglob("*") if p.is_file()):
            if file_path.name.endswith(".tmp") or "__pycache__" in file_path.parts:
                continue
            relative_to_product = file_path.relative_to(folder)
            try:
                stored_path = str(file_path.relative_to(root))
            except ValueError:
                stored_path = str(file_path)
            seen_paths.add(stored_path)
            kind = _classify_file(relative_to_product)
            version_match = _VERSION_RE.search(file_path.stem)
            version = version_match.group(1) if version_match else "1"
            # Bod 125: SHA-256 finálních, marketingových a master
            # souborů, aby licenční evidence kryla konkrétní obsah,
            # ne jen cestu. Metadata se nehashují (mění se často).
            sha256 = None
            if kind in _FINAL_KINDS or kind in {"master", "marketing"}:
                try:
                    sha256 = publication.sha256_file(file_path)
                except OSError as exc:
                    _issue(report, "file_hash_failed", stored_path,
                           f"SHA-256 souboru {stored_path} nelze spočítat: {exc}")
            values = (file_path.name, kind, file_path.stat().st_size, version,
                      1 if kind in _FINAL_KINDS else 0, sha256)
            existing = conn.execute(
                "SELECT id FROM product_files WHERE product_id = ? AND path = ?",
                (product_id, stored_path)).fetchone()
            columns = {row[1] for row in conn.execute(
                "PRAGMA table_info(product_files)")}
            if existing:
                if "sha256" in columns:
                    conn.execute(
                        "UPDATE product_files SET file_name = ?, file_type = ?, "
                        "size_bytes = ?, version = ?, is_final = ?, sha256 = ?, "
                        "updated_at = datetime('now') WHERE id = ?",
                        (*values, existing[0]))
                else:
                    conn.execute(
                        "UPDATE product_files SET file_name = ?, file_type = ?, "
                        "size_bytes = ?, version = ?, is_final = ?, "
                        "updated_at = datetime('now') WHERE id = ?",
                        (*values[:5], existing[0]))
                report["updated"] += 1
            elif "sha256" in columns:
                conn.execute(
                    "INSERT INTO product_files (product_id, file_name, file_type, "
                    "path, size_bytes, version, is_final, sha256) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (product_id, values[0], values[1], stored_path, values[2],
                     values[3], values[4], values[5]))
                report["created"] += 1
            else:
                conn.execute(
                    "INSERT INTO product_files (product_id, file_name, file_type, path, "
                    "size_bytes, version, is_final) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (product_id, values[0], values[1], stored_path, values[2],
                     values[3], values[4]))
                report["created"] += 1
        stale = conn.execute(
            "SELECT path FROM product_files WHERE product_id = ?", (product_id,)).fetchall()
        for row in stale:
            if row[0] not in seen_paths:
                _issue(report, "file_missing_on_disk", row[0],
                       f"Soubor produktu {sku} je v databázi, ale na disku chybí; záznam zůstává.")
    conn.commit()
    return report


_RESEARCH_ID_RE = re.compile(r"^(\d{6})-(\d{6})-")


def _research_run_at(path: Path, data: dict) -> str:
    """Datum běhu výzkumu: z dat, jinak z názvu souboru, jinak z mtime."""
    researched = str(data.get("researched_at") or data.get("date") or "").strip()
    if researched:
        return researched
    match = _RESEARCH_ID_RE.match(path.stem)
    if match:
        yymmdd, hhmmss = match.groups()
        return (f"20{yymmdd[:2]}-{yymmdd[2:4]}-{yymmdd[4:]} "
                f"{hhmmss[:2]}:{hhmmss[2:4]}:{hhmmss[4:]}")
    from datetime import datetime
    return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")


def upsert_research_run(conn: sqlite3.Connection, *, query: str,
                        parameters: str, result_file_path: str,
                        source: str, run_at: str,
                        update_existing: bool = True) -> dict:
    """Sdílený idempotentní zápis do research_runs (body 25 a 144).

    Klíčem je (result_file_path, run_at) — u souborových výzkumů cesta
    k JSON, u ručních rešerší (Gemini Deep Research) hash obsahu.
    S ``update_existing`` se existující záznam aktualizuje (re-import
    souboru), bez něj se vrátí beze změny jako duplicita. Commit je na
    volajícím (dávkový import commitne jednou na konci).
    """
    existing = conn.execute(
        "SELECT id FROM research_runs WHERE result_file_path = ? AND run_at = ?",
        (result_file_path, run_at)).fetchone()
    if existing:
        if update_existing:
            conn.execute(
                "UPDATE research_runs SET query = ?, parameters = ?, source = ? "
                "WHERE id = ?",
                (query, parameters, source, existing[0]))
            return {"id": existing[0], "created": False, "duplicate": False,
                    "updated": True}
        return {"id": existing[0], "created": False, "duplicate": True,
                "updated": False}
    cursor = conn.execute(
        "INSERT INTO research_runs (query, parameters, result_file_path, source, run_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (query, parameters, result_file_path, source, run_at))
    return {"id": cursor.lastrowid, "created": True, "duplicate": False,
            "updated": False}


def import_research_runs(conn: sqlite3.Connection, directory: str | Path) -> dict:
    """Importuje uložené JSON výzkumy market_research do research_runs (bod 25).

    Klíčem idempotence je (result_file_path, run_at). Každý běh má zdroj
    (data_source, jinak 'file_import') a datum. Poškozené soubory se
    hlásí v reportu a přeskočí.
    """
    folder = Path(directory)
    report = {"created": 0, "updated": 0, "skipped": 0, "issues": []}
    if not folder.is_dir():
        _issue(report, "missing_directory", folder, "Složka výzkumů neexistuje.")
        return report
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            report["skipped"] += 1
            _issue(report, "corrupt_research", path, f"Výzkum nelze načíst: {exc}")
            continue
        if not isinstance(data, dict):
            report["skipped"] += 1
            _issue(report, "corrupt_research", path, "Výzkum není JSON objekt.")
            continue
        run_at = _research_run_at(path, data)
        source = str(data.get("data_source") or "file_import")
        query = str(data.get("bundle_theme") or path.stem)
        parameters = json.dumps({
            "confidence": data.get("confidence"),
            "recommended_price": data.get("recommended_price"),
            "recommended_image_count": data.get("recommended_image_count"),
            "currency": data.get("currency"),
            "keywords": data.get("keywords") or [],
            "schema_version": data.get("schema_version"),
        }, ensure_ascii=False)
        result = upsert_research_run(
            conn, query=query, parameters=parameters,
            result_file_path=str(path), source=source, run_at=run_at)
        if result["created"]:
            report["created"] += 1
        else:
            report["updated"] += 1
    conn.commit()
    return report
