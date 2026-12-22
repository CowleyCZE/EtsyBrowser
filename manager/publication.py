"""Publikační brána řídicí vrstvy (body 57 a 96).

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
  doklad bez vazby nekryje nic.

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

import json
import math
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
        bases.append(Path(product_folder))
    bases.append(_PROJECT_ROOT)
    bases.append(Path.cwd())
    return any((base / candidate).is_file() for base in bases)


def _final_assets(conn: sqlite3.Connection, product_id: int) -> list[str]:
    """Finální soubory produktu (is_final=1), které musí licence krýt."""
    try:
        rows = conn.execute(
            "SELECT path, file_name FROM product_files "
            "WHERE product_id = ? AND is_final = 1 ORDER BY path",
            (product_id,)).fetchall()
    except sqlite3.Error:
        return []
    return [str(row[0] or row[1]) for row in rows if row[0] or row[1]]


def license_evidence_status(conn: sqlite3.Connection, product_id: int) -> dict:
    """Stav licenční evidence s ověřením obsahu (bod 96).

    complete=True jen když existuje aspoň jeden platný doklad (všechna
    pole, existující proof soubor, povolené allowed_use, vazba na
    assety) a platné doklady dohromady kryjí všechny finální soubory
    produktu. ``missing`` drží strojové kódy chybějících/platných
    částí pro zpětnou kompatibilitu, ``problems`` české důvody.
    """
    product = conn.execute(
        "SELECT product_folder_path FROM products WHERE id = ?",
        (product_id,)).fetchone()
    product_folder = product[0] if product else None
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(licenses_assets)")}
    covered_expr = "covered_assets" if "covered_assets" in columns else "NULL"
    rows = conn.execute(
        "SELECT source, license, proof_path, allowed_use, "
        f"{covered_expr} FROM licenses_assets WHERE product_id = ?",
        (product_id,)).fetchall()
    final_assets = _final_assets(conn, product_id)
    if not rows:
        return {"complete": False, "records": 0,
                "missing": list(_LICENSE_FIELDS),
                "problems": ["chybí záznam licenční evidence"],
                "uncovered_assets": final_assets}
    problems: list[str] = []
    missing: set[str] = set()
    covered: set[str] = set()
    valid_records = 0
    for source, license_name, proof_path, allowed_use, covered_raw in rows:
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
        for asset in assets:
            covered.add(_asset_key(asset))
            covered.add(_asset_key(Path(asset).name))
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
    if valid_records == 0 and not problems:
        problems.append("žádný licenční doklad není platný")
    complete = valid_records > 0 and not uncovered
    return {"complete": complete, "records": len(rows),
            "valid_records": valid_records,
            "missing": [] if complete else sorted(missing),
            "problems": [] if complete else problems,
            "uncovered_assets": uncovered}


def _available_publication_approval(conn: sqlite3.Connection,
                                    listing_id: int) -> int | None:
    """Id platného nespotřebovaného schválení publikace (audit, vylepšení 2)."""
    return audit.available_approval(
        conn, approval_type="publication", entity_type="listings",
        entity_id=listing_id)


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
    blockers.extend(_readiness_blockers(conn, product_id))
    if _available_publication_approval(conn, listing_id) is None:
        if conn.execute(
                "SELECT 1 FROM approvals WHERE approval_type = 'publication' "
                "AND entity_type = 'listings' AND entity_id = ? "
                "AND decision = 'approved' LIMIT 1",
                (listing_id,)).fetchone():
            blockers.append(
                "schválení publikace už bylo použito nebo expirovalo; "
                "je potřeba nové schválení majitele")
        else:
            blockers.append("chybí schválení publikace majitelem")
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
