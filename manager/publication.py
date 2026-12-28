"""Publikační brána řídicí vrstvy (body 57, 96 a 125).

Bez úplné licenční evidence produktu a bez schválení publikace
majitelem listing bránou neprojde. Od bodu 96 brána ověřuje obsah
evidence, ne jen vyplněnost polí:

- doklad (``proof_path``) musí na disku skutečně existovat (absolutní
  cesta, nebo relativní ke složce produktu, resp. ke kořeni projektu),
- ``allowed_use`` musí být jedna z povolených hodnot komerčního
  prodeje (viz :data:`ALLOWED_USE_VALUES`); volný text typu „x“ nebo
  „nekomerční použití“ neprojde,
- doklad musí být vázaný na konkrétní assety produktu
  (``covered_assets``) a dohromady musí platné doklady krýt všechny
  finální soubory produktu z ``product_files`` (is_final=1); jeden
  doklad bez vazby nekryje nic,
- u produktu přímého generování (bod 125) musí platný záznam
  ``generated_image`` krýt i SHA-256 každého finálního souboru;
  změna finálního souboru po evidenci proto bránu znovu zavře.
  Legacy produkty bez hashů zůstávají posuzované podle cest, ale
  stav pokrytí hashů se hlásí zvlášť.

``publication_blockers`` navíc kontroluje nahrané digitální soubory
(``listings.files_uploaded``), platnou cenu a readiness checklist
(je-li pro produkt založený, musí být splněný; bez checklistu se
připravenost neblokuje — checklisty patří novým typům produktů).

Listing už publikovaný/aktivní (stav 'published' i 'active' z Etsy)
je blocker. Schválení publikace je jednorázové: publikace ho
spotřebuje (záznam v change_log s approval_id a field='state',
stejně jako brána ceny v pricing.py), další publikace vyžaduje nové
schválení. Samotná publikace na Etsy se zde neprovádí; funkce jen
ověřují bránu a zapisují lokální stav po ověřené publikaci.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import unicodedata
from pathlib import Path

from manager import audit

_LICENSE_FIELDS = ("source", "license", "proof_path", "allowed_use",
                   "covered_assets")

# Povolené hodnoty allowed_use (bod 96): jen komerční prodej.
# Porovnání je po normalizaci (malá písmena, bez diakritiky, sjednocené
# mezery), takže "Komerční prodej" i "komercni prodej" projdou, ale
# "nekomerční použití", "osobní použití" ani libovolný jiný text ne.
# Novou hodnotu sem přidává majitel vědomě, ne volným vstupem.
ALLOWED_USE_VALUES = (
    "komerční prodej",
    "komerční prodej na Etsy",
    "prodej na Etsy",
    "prodej digitálního produktu",
    "prodej digitálního wall-art produktu",
    "commercial sale",
    "commercial use - sale of digital product",
)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _normalize_use(value) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    return " ".join(text.replace("_", " ").replace("-", " - ").split())


_ALLOWED_USE_NORMALIZED = {_normalize_use(v) for v in ALLOWED_USE_VALUES}


def allowed_use_ok(value) -> bool:
    """True, jen když allowed_use je povolená hodnota komerčního prodeje."""
    return _normalize_use(value) in _ALLOWED_USE_NORMALIZED


def parse_covered_assets(raw) -> list[str]:
    """covered_assets z DB (JSON seznam) nebo vstupu (seznam/řetězec).

    Řetězec se bere jako jeden asset, případně seznam oddělený čárkami
    či středníky. Neplatný JSON v DB = prázdný seznam (doklad nekryje
    nic, brána blokuje — fail closed).
    """
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        return [str(item).strip() for item in raw if str(item).strip()]
    text = str(raw).strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            return []
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
        return []
    parts = text.replace(";", ",").split(",")
    return [part.strip() for part in parts if part.strip()]


def _asset_key(value) -> str:
    """Klíč assetu pro porovnání pokrytí: cesta s '/' i samotný název."""
    return str(value or "").strip().replace("\\", "/").strip("/").lower()


def _proof_exists(proof_path: str, product_folder: str | None) -> bool:
    """Existuje doklad na disku? Relativní cesta ke složce produktu,
    jinak ke kořeni projektu; absolutní cesta přímo."""
    raw = str(proof_path or "").strip()
    if not raw:
        return False
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        return candidate.is_file()
    bases = []
    if product_folder:
        folder = Path(product_folder)
        bases.append(folder)
        # Uložená cesta může být relativní ke kořeni skladu
        # (Singles/<produkt>/...), i když sklad není na výchozí
        # cestě projektu.
        if folder.parent.name in {"Singles", "Bundles"}:
            bases.append(folder.parent.parent)
        bases.append(folder.parent)
    bases.append(_PROJECT_ROOT)
    bases.append(Path.cwd())
    return any((base / candidate).is_file() for base in bases)


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def parse_covered_sha256(raw) -> list[str]:
    """covered_sha256 z DB/vstupu jako seznam platných SHA-256.

    Neplatné hodnoty se zahodí; u přímého generování pak hash není
    krytý a brána blokuje (fail closed).
    """
    values = parse_covered_assets(raw)
    result = []
    for value in values:
        normalized = value.strip().lower()
        if _SHA256_RE.fullmatch(normalized) and normalized not in result:
            result.append(normalized)
    return result


def sha256_file(path: str | Path) -> str:
    """SHA-256 souboru po blocích (velké ZIPy se nenačítají celé)."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_asset_path(raw, product_folder: str | None = None) -> Path | None:
    """Najde existující soubor assetu podle uložené cesty.

    product_files.path může být absolutní, relativní ke složce
    produktu, relativní ke skladu ``automation/02_Warehouse`` nebo
    ke kořeni projektu/CWD. Vrací první existující soubor.
    """
    text = str(raw or "").strip()
    if not text:
        return None
    candidate = Path(text).expanduser()
    if candidate.is_absolute():
        return candidate if candidate.is_file() else None
    bases = []
    if product_folder:
        folder = Path(product_folder)
        bases.append(folder)
        if folder.parent.name in {"Singles", "Bundles"}:
            bases.append(folder.parent.parent)
        bases.append(folder.parent)
    bases.extend([
        _PROJECT_ROOT / "automation" / "02_Warehouse",
        _PROJECT_ROOT,
        Path.cwd(),
    ])
    for base in bases:
        path = base / candidate
        if path.is_file():
            return path
    return None


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,)).fetchone() is not None


def direct_generation_required(conn: sqlite3.Connection,
                               product_id: int) -> bool:
    """True pro produkt přímého generování nebo s vazbou na běh/kandidáta."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(products)")}
    if "evidence_profile" in columns:
        row = conn.execute(
            "SELECT evidence_profile FROM products WHERE id = ?",
            (product_id,)).fetchone()
        if row and row[0] == "direct_generation":
            return True
    for table in ("generation_runs", "generation_candidates"):
        if _table_exists(conn, table) and conn.execute(
                f"SELECT 1 FROM {table} WHERE product_id = ? LIMIT 1",
                (product_id,)).fetchone():
            return True
    return False


def _is_delivery_zip(path: str) -> bool:
    """True pro obalový ZIP v 04_Delivery (není finální asset licence).

    Delivery ZIP je jen obal tiskových souborů, které licence kryje
    jednotlivě; jeho hash se mění každým rebuildem, takže nesmí
    blokovat licenční bránu (bug Galentine's 28. 12. 2026).
    """
    normalized = str(path or "").replace("\\", "/")
    return "/04_Delivery/" in f"/{normalized}" and normalized.lower().endswith(".zip")


def final_asset_details(conn: sqlite3.Connection, product_id: int,
                        product_folder: str | None = None) -> list[dict]:
    """Finální soubory s uloženým i aktuálně spočítaným SHA-256."""
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(product_files)")}
    sha_expr = "sha256" if "sha256" in columns else "NULL"
    try:
        rows = conn.execute(
            "SELECT path, file_name, size_bytes, "
            f"{sha_expr} FROM product_files "
            "WHERE product_id = ? AND is_final = 1 ORDER BY path",
            (product_id,)).fetchall()
    except sqlite3.Error:
        return []
    details = []
    for path, file_name, size_bytes, stored_sha in rows:
        stored_path = str(path or file_name or "")
        if not stored_path or _is_delivery_zip(stored_path):
            continue
        resolved = resolve_asset_path(stored_path, product_folder)
        computed_sha = None
        actual_size = None
        if resolved is not None:
            try:
                computed_sha = sha256_file(resolved)
                actual_size = resolved.stat().st_size
            except OSError:
                computed_sha = None
        normalized_stored = str(stored_sha or "").strip().lower()
        if not _SHA256_RE.fullmatch(normalized_stored):
            normalized_stored = None
        details.append({
            "path": stored_path,
            "file_name": file_name,
            "resolved_path": str(resolved) if resolved else None,
            "exists": resolved is not None,
            "size_bytes": actual_size if actual_size is not None else size_bytes,
            "stored_sha256": normalized_stored,
            "sha256": computed_sha or normalized_stored,
            "hash_matches_stored": (
                computed_sha == normalized_stored
                if computed_sha and normalized_stored else None),
        })
    return details


def marketing_asset_details(conn: sqlite3.Connection, product_id: int,
                            product_folder: str | None = None) -> list[dict]:
    """Marketingové/mockup soubory s aktuálním SHA-256 (bod 127)."""
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(product_files)")}
    sha_expr = "sha256" if "sha256" in columns else "NULL"
    try:
        rows = conn.execute(
            "SELECT path, file_name, size_bytes, "
            f"{sha_expr} FROM product_files "
            "WHERE product_id = ? AND file_type = 'marketing' "
            "ORDER BY path", (product_id,)).fetchall()
    except sqlite3.Error:
        return []
    details = []
    for path, file_name, size_bytes, stored_sha in rows:
        stored_path = str(path or file_name or "")
        if not stored_path:
            continue
        resolved = resolve_asset_path(stored_path, product_folder)
        computed_sha = None
        actual_size = None
        if resolved is not None:
            try:
                computed_sha = sha256_file(resolved)
                actual_size = resolved.stat().st_size
            except OSError:
                computed_sha = None
        normalized_stored = str(stored_sha or "").strip().lower()
        if not _SHA256_RE.fullmatch(normalized_stored):
            normalized_stored = None
        details.append({
            "path": stored_path,
            "file_name": file_name,
            "resolved_path": str(resolved) if resolved else None,
            "exists": resolved is not None,
            "size_bytes": actual_size if actual_size is not None else size_bytes,
            "stored_sha256": normalized_stored,
            "sha256": computed_sha or normalized_stored,
            "hash_matches_stored": (
                computed_sha == normalized_stored
                if computed_sha and normalized_stored else None),
        })
    return details


def _final_assets(conn: sqlite3.Connection, product_id: int) -> list[str]:
    """Finální soubory produktu (is_final=1), které musí licence krýt."""
    try:
        rows = conn.execute(
            "SELECT path, file_name FROM product_files "
            "WHERE product_id = ? AND is_final = 1 ORDER BY path",
            (product_id,)).fetchall()
    except sqlite3.Error:
        return []
    return [str(row[0] or row[1]) for row in rows
            if (row[0] or row[1]) and not _is_delivery_zip(str(row[0] or row[1]))]


def license_evidence_status(conn: sqlite3.Connection, product_id: int) -> dict:
    """Stav licenční evidence s ověřením obsahu (body 96 a 125).

    complete=True jen když existuje aspoň jeden platný doklad (všechna
    pole, existující proof soubor, povolené allowed_use, vazba na
    assety) a platné doklady dohromady kryjí všechny finální soubory
    produktu. U přímého generování musí navíc záznam generated_image
    krýt SHA-256 každého finálního souboru a finální soubory musí
    existovat, aby šel aktuální hash ověřit. ``missing`` drží strojové
    kódy, ``problems`` české důvody.
    """
    product_columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(products)")}
    profile_expr = ("evidence_profile" if "evidence_profile" in product_columns
                    else "'legacy'")
    product = conn.execute(
        f"SELECT product_folder_path, {profile_expr} FROM products "
        "WHERE id = ?", (product_id,)).fetchone()
    product_folder = product[0] if product else None
    direct_required = direct_generation_required(conn, product_id)
    final_details = final_asset_details(conn, product_id, product_folder)
    final_assets = [item["path"] for item in final_details]
    final_hashes = [item["sha256"] for item in final_details
                    if item["sha256"]]
    marketing_details = marketing_asset_details(
        conn, product_id, product_folder)
    marketing_hashes = [item["sha256"] for item in marketing_details
                        if item["sha256"]]
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(licenses_assets)")}
    covered_expr = "covered_assets" if "covered_assets" in columns else "NULL"
    sha_expr = ("covered_sha256" if "covered_sha256" in columns else "NULL")
    kind_expr = "asset_kind" if "asset_kind" in columns else "NULL"
    rows = conn.execute(
        "SELECT source, license, proof_path, allowed_use, "
        f"{covered_expr}, {sha_expr}, {kind_expr} "
        "FROM licenses_assets WHERE product_id = ?",
        (product_id,)).fetchall()
    if not rows:
        missing = list(_LICENSE_FIELDS)
        problems = ["chybí záznam licenční evidence"]
        if direct_required:
            missing.append("covered_sha256")
            problems.append(
                "přímé generování vyžaduje licenční záznam generated_image "
                "kryjící SHA-256 finálních souborů")
        return {"complete": False, "records": 0, "valid_records": 0,
                "missing": missing, "problems": problems,
                "uncovered_assets": final_assets,
                "final_assets": final_details,
                "final_hashes": final_hashes,
                "covered_sha256": [],
                "uncovered_hashes": final_hashes,
                "hash_coverage_complete": False,
                "direct_generation_required": direct_required,
                "valid_asset_kinds": [],
                "valid_asset_hashes": {},
                "marketing_assets": marketing_details,
                "marketing_hashes": marketing_hashes}
    problems: list[str] = []
    missing: set[str] = set()
    covered: set[str] = set()
    covered_hashes: set[str] = set()
    generated_image_hashes: set[str] = set()
    valid_kinds: set[str] = set()
    valid_asset_hashes: dict[str, set[str]] = {}
    valid_records = 0
    for (source, license_name, proof_path, allowed_use, covered_raw,
         covered_sha_raw, asset_kind) in rows:
        record_problems: list[str] = []
        for field, value in (("source", source), ("license", license_name),
                             ("proof_path", proof_path),
                             ("allowed_use", allowed_use)):
            if not str(value or "").strip():
                missing.add(field)
                record_problems.append(f"chybí pole {field}")
        if str(proof_path or "").strip() and not _proof_exists(
                proof_path, product_folder):
            missing.add("proof_path")
            record_problems.append(
                f"doklad proof_path neexistuje na disku: {proof_path}")
        if str(allowed_use or "").strip() and not allowed_use_ok(allowed_use):
            missing.add("allowed_use")
            record_problems.append(
                "allowed_use není povolená hodnota komerčního prodeje: "
                f"{allowed_use!r} (povolené: {', '.join(ALLOWED_USE_VALUES)})")
        assets = parse_covered_assets(covered_raw)
        if not assets:
            missing.add("covered_assets")
            record_problems.append(
                "doklad není vázaný na konkrétní assety (covered_assets)")
        if record_problems:
            problems.extend(record_problems)
            continue
        valid_records += 1
        kind = str(asset_kind or "").strip()
        if kind:
            valid_kinds.add(kind)
        for asset in assets:
            covered.add(_asset_key(asset))
            covered.add(_asset_key(Path(asset).name))
        hashes = parse_covered_sha256(covered_sha_raw)
        covered_hashes.update(hashes)
        if kind:
            valid_asset_hashes.setdefault(kind, set()).update(hashes)
        if kind == "generated_image":
            generated_image_hashes.update(hashes)
    uncovered = []
    for asset in final_assets:
        if _asset_key(asset) not in covered \
                and _asset_key(Path(asset).name) not in covered:
            uncovered.append(asset)
    if uncovered:
        missing.add("covered_assets")
        problems.append(
            "licenční doklady nekryjí finální soubory produktu: "
            + ", ".join(uncovered))
    uncovered_hashes = [item["sha256"] for item in final_details
                        if item["sha256"]
                        and item["sha256"] not in covered_hashes]
    unknown_hash_assets = [item["path"] for item in final_details
                           if not item["sha256"]]
    missing_final_files = [item["path"] for item in final_details
                           if not item["exists"]]
    mismatched_hash_assets = [
        item["path"] for item in final_details
        if item["hash_matches_stored"] is False]
    hash_coverage_complete = bool(final_details) \
        and not uncovered_hashes and not unknown_hash_assets \
        and not missing_final_files and not mismatched_hash_assets
    if direct_required:
        if not final_details:
            missing.add("covered_sha256")
            problems.append(
                "přímé generování nemá evidované finální soubory "
                "(product_files is_final=1), jejich hashe nelze krýt")
        if missing_final_files:
            missing.add("covered_sha256")
            problems.append(
                "finální soubory přímého generování chybí na disku, "
                "aktuální SHA-256 nelze ověřit: "
                + ", ".join(missing_final_files))
        if unknown_hash_assets:
            missing.add("covered_sha256")
            problems.append(
                "finální soubory nemají známý SHA-256: "
                + ", ".join(unknown_hash_assets))
        if mismatched_hash_assets:
            missing.add("covered_sha256")
            problems.append(
                "SHA-256 finálních souborů se liší od evidence "
                "v product_files: " + ", ".join(mismatched_hash_assets))
        generated_uncovered = [
            item["sha256"] for item in final_details
            if item["sha256"]
            and item["sha256"] not in generated_image_hashes]
        if generated_uncovered:
            missing.add("covered_sha256")
            problems.append(
                "licenční záznam generated_image nekryje SHA-256 "
                "finálních souborů: " + ", ".join(generated_uncovered))
    if valid_records == 0 and not problems:
        problems.append("žádný licenční doklad není platný")
    complete = valid_records > 0 and not uncovered
    if direct_required:
        complete = complete and hash_coverage_complete \
            and bool(final_hashes) \
            and all(item["sha256"] in generated_image_hashes
                    for item in final_details if item["sha256"])
    return {"complete": complete, "records": len(rows),
            "valid_records": valid_records,
            "missing": [] if complete else sorted(missing),
            "problems": [] if complete else problems,
            "uncovered_assets": uncovered,
            "final_assets": final_details,
            "final_hashes": final_hashes,
            "covered_sha256": sorted(covered_hashes),
            "uncovered_hashes": uncovered_hashes,
            "hash_coverage_complete": hash_coverage_complete,
            "direct_generation_required": direct_required,
            "valid_asset_kinds": sorted(valid_kinds),
            "valid_asset_hashes": {
                kind: sorted(hashes)
                for kind, hashes in sorted(valid_asset_hashes.items())},
            "marketing_assets": marketing_details,
            "marketing_hashes": marketing_hashes}

def _available_publication_approval(conn: sqlite3.Connection,
                                    listing_id: int) -> int | None:
    """Id platného nespotřebovaného schválení publikace (audit, vylepšení 2)."""
    return audit.available_approval(
        conn, approval_type="publication", entity_type="listings",
        entity_id=listing_id)


def autonomy_allow(conn: sqlite3.Connection, listing_id: int,
                   action: str) -> dict | None:
    """Ověřené evidované allow aktivní autonomní politiky (bod 135).

    Není to schválení majitele a nevytváří ho; jen ověří poslední
    autonomy_decision proti stále použitelné politice. Chybějící
    tabulka/politika/kill switch vrací None (fail-closed).
    """
    try:
        from manager import autonomy

        row = conn.execute(
            "SELECT id FROM autonomy_decisions WHERE action = ? "
            "AND entity_type = 'listings' AND entity_id = ? "
            "AND decision = 'allow' ORDER BY id DESC LIMIT 1",
            (action, listing_id)).fetchone()
        if row is None:
            return None
        return autonomy.verify_policy_decision(
            conn, int(row[0]), action=action, listing_id=listing_id)
    except Exception:  # noqa: BLE001 - brána musí zůstat fail-closed
        return None


def _readiness_blockers(conn: sqlite3.Connection, product_id: int) -> list[str]:
    """Nesplněný readiness checklist produktu blokuje publikaci (bod 96).

    Bez založeného checklistu se neblokuje (checklisty patří novým
    typům produktů bodů 51–53); založený checklist musí být ready.
    """
    try:
        checklists = conn.execute(
            "SELECT id FROM production_checklists WHERE product_id = ?",
            (product_id,)).fetchall()
    except sqlite3.Error:
        return []
    if not checklists:
        return []
    from manager import product_types

    blockers: list[str] = []
    for (checklist_id,) in checklists:
        try:
            state = product_types.readiness(conn, checklist_id)
        except Exception as exc:  # noqa: BLE001 - fail closed
            blockers.append(
                f"readiness checklist {checklist_id} nelze ověřit: {exc}")
            continue
        if not state["ready"]:
            reasons = state["missing_items"] + state["blockers"]
            blockers.append(
                "readiness checklist není splněný (chybí: "
                + ", ".join(reasons) + ")")
    return blockers


def publication_blockers(conn: sqlite3.Connection, listing_id: int) -> list[str]:
    """Důvody, proč listing nesmí do publikace (prázdný seznam = smí)."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(listings)")}
    files_expr = "files_uploaded" if "files_uploaded" in columns else "NULL"
    row = conn.execute(
        "SELECT product_id, state, price, currency, "
        f"{files_expr} FROM listings WHERE id = ?",
        (listing_id,)).fetchone()
    if row is None:
        raise ValueError(f"Listing {listing_id} neexistuje.")
    product_id, state, price, currency, files_uploaded = row
    blockers: list[str] = []
    if state == "published":
        blockers.append("listing už je publikovaný")
    elif state == "active":
        blockers.append("listing už je publikovaný (aktivní na Etsy, stav active)")
    status = license_evidence_status(conn, product_id)
    if not status["complete"]:
        detail = "; ".join(status["problems"]) or (
            "chybí: " + ", ".join(status["missing"]))
        blockers.append(f"chybí úplná licenční evidence produktu ({detail})")
    if not files_uploaded:
        blockers.append(
            "digitální soubory nejsou nahrané na Etsy "
            "(files_uploaded není potvrzené)")
    try:
        price_value = float(price) if price is not None else None
    except (TypeError, ValueError):
        price_value = None
    if price_value is None or not math.isfinite(price_value) \
            or price_value < 0.2:
        blockers.append(
            "chybí platná cena listingu (min. 0.20; evidovaná cena: "
            f"{price!r})")
    if not str(currency or "").strip():
        blockers.append("chybí měna ceny listingu")
    # Bod 125: přímé generování musí mít úplný původ, výběr majitele,
    # provenance.json, kryté hashe a AI disclosure. Licenční detail
    # už hlásí blok výše, tady se přidávají ostatní důvody.
    try:
        from manager import generation_evidence

        generation = generation_evidence.generation_evidence_status(
            conn, product_id, listing_id=listing_id)
        if generation["required"]:
            blockers.extend(
                blocker for blocker in generation["blockers"]
                if not blocker.startswith("licenční evidence není úplná"))
    except Exception as exc:  # noqa: BLE001 - fail closed
        if direct_generation_required(conn, product_id):
            blockers.append(
                f"evidenci přímého generování nelze ověřit: {exc}")
    blockers.extend(_readiness_blockers(conn, product_id))
    if _available_publication_approval(conn, listing_id) is None \
            and autonomy_allow(conn, listing_id, "publish") is None:
        if conn.execute(
                "SELECT 1 FROM approvals WHERE approval_type = 'publication' "
                "AND entity_type = 'listings' AND entity_id = ? "
                "AND decision = 'approved' LIMIT 1",
                (listing_id,)).fetchone():
            blockers.append(
                "schválení publikace už bylo použito nebo expirovalo; "
                "je potřeba nové schválení majitele nebo platné "
                "rozhodnutí autonomní politiky")
        else:
            blockers.append(
                "chybí schválení publikace majitelem nebo platné "
                "rozhodnutí autonomní politiky")
    return blockers


def assert_can_publish(conn: sqlite3.Connection, listing_id: int) -> None:
    """Vynucení brány: bez licence a schválení vyhodí PermissionError."""
    blockers = publication_blockers(conn, listing_id)
    if blockers:
        raise PermissionError(
            "Listing nelze publikovat: " + "; ".join(blockers) + ".")


def mark_listing_published(conn: sqlite3.Connection, listing_id: int,
                           *, actor: str = "owner",
                           final_state: str = "published") -> dict:
    """Zapíše lokální stav po průchodu bránou (body 57 a 103).

    Nevolá Etsy API. ``final_state='active'`` použije aktivace přes
    API, aby DB po zveřejnění ukazovala tentýž stav jako Etsy
    a metadata produktu; výchozí 'published' drží původní význam
    lokálního označení publikace.
    """
    if final_state not in ("published", "active"):
        raise ValueError(f"Neplatný cílový stav publikace: {final_state!r}")
    assert_can_publish(conn, listing_id)
    approval_id = _available_publication_approval(conn, listing_id)
    old_state = conn.execute(
        "SELECT state FROM listings WHERE id = ?", (listing_id,)).fetchone()[0]
    conn.execute(
        "UPDATE listings SET state = ?, "
        "published_at = COALESCE(published_at, datetime('now')), "
        "updated_at = datetime('now') WHERE id = ?",
        (final_state, listing_id))
    # Spotřebování schválení: druhá publikace týmž schválením
    # už bránou neprojde.
    audit.consume_approval(
        conn, approval_id, actor=actor, entity_type="listings",
        entity_id=listing_id, field="state", old_value=old_state,
        new_value=final_state,
        reason="Publikační brána splněna: licenční evidence "
               "i schválení majitele v evidenci.")
    row = conn.execute(
        "SELECT id, product_id, state, published_at FROM listings WHERE id = ?",
        (listing_id,)).fetchone()
    return {"id": row[0], "product_id": row[1], "state": row[2],
            "published_at": row[3]}
