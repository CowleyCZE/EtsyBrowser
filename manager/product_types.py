"""Nové typy produktů, lokalizace a verze listingů (body 51–56).

Checklisty pro PDF plánovače, editovatelné šablony (Canva) a grafické
prvky; připravenost k listingu blokuje nesplněná povinná položka,
nefunkční přístupový odkaz šablony a chybějící skutečná licenční
evidence v licenses_assets (u všech typů, pouhé odškrtnutí položky
checklistu nestačí). Lokalizace vyžaduje lidskou kontrolu a spočítanou
ekonomiku před schválením; francouzština/nizozemština navíc podklad
o ověřené poptávce. Překlad ani kontrolu kód nenahrazuje — ty zůstávají
na majiteli (manuální body 54–55).

Cena a měna nejsou volně měnitelná pole verze listingu: mění se jen
branou price_change (pricing.apply_price_change), proto je
update_listing_versioned/restore_listing_version odmítnou, resp.
ponechají současnou cenu i měnu beze změny.
"""

from __future__ import annotations

import json
import math
import sqlite3

from manager import audit, publication
from manager.text import clean_text as _clean

CHECKLISTS: dict[str, list[tuple[str, str]]] = {
    "pdf_planner": [
        ("research", "Výzkum a skóre příležitosti doloženy"),
        ("approval", "Schválení výroby majitelem"),
        ("content", "Obsah plánovače hotový (stránky, kalendář, tiskové okraje)"),
        ("pdf_export", "Finální PDF export (vložené fonty, správná velikost stránky)"),
        ("quality_check", "Kontrola kvality: náhled, odkazy, tisková zkouška"),
        ("delivery", "Dodávané soubory a instrukce pro kupujícího"),
        ("license", "Licenční evidence použitých fontů a assetů"),
    ],
    "canva_template": [
        ("research", "Výzkum a skóre příležitosti doloženy"),
        ("approval", "Schválení výroby majitelem"),
        ("template", "Šablona hotová a otestovaná v kopii"),
        ("access_link", "Přístupový odkaz nastaven (sdílení jako šablona)"),
        ("instructions", "Instrukce pro kupujícího (otevření, úpravy, export)"),
        ("quality_check", "Kontrola kvality: texty, fonty dostupné v Canvě"),
        ("license", "Licenční evidence použitých prvků a fontů"),
    ],
    "graphic_elements": [
        ("research", "Výzkum a skóre příležitosti doloženy"),
        ("approval", "Schválení výroby majitelem"),
        ("files", "Finální soubory PNG/SVG (rozlišení, průhlednost, názvy)"),
        ("quality_check", "Kontrola kvality: náhledy, ořezy, barevný profil"),
        ("delivery", "Dodávaný balíček a popis obsahu"),
        ("license", "Licenční evidence každého prvku"),
    ],
}

# Jazyky, u kterých bod 55 vyžaduje podklad o ověřené poptávce.
DEMAND_GATED_LANGUAGES = ("fr", "nl")

# Whitelist jazyků lokalizace (evropský trh + čeština/slovenština).
# Nový jazyk se přidává sem vědomě, ne libovolným vstupem.
SUPPORTED_LANGUAGES = ("cs", "de", "en", "es", "fr", "it", "nl", "pl",
                       "pt", "sk")




def _normalize_language(language) -> str:
    """Normalizuje jazyk na primární subtag a ověří whitelist.

    'fr-CA', 'FR_ca' i 'fr' znamenají francouzštinu, takže brána
    poptávky (bod 55) platí i pro regionální varianty.
    """
    primary = _clean(language).lower().replace("_", "-").split("-")[0]
    if primary not in SUPPORTED_LANGUAGES:
        raise ValueError(
            f"Nepodporovaný jazyk lokalizace: {language!r}. "
            f"Povolené jazyky: {', '.join(SUPPORTED_LANGUAGES)}.")
    return primary


def _product(conn, product_id):
    row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if row is None:
        raise ValueError(f"Produkt {product_id} neexistuje.")
    return row


def _checklist(conn, checklist_id):
    row = conn.execute(
        "SELECT * FROM production_checklists WHERE id = ?", (checklist_id,)).fetchone()
    if row is None:
        raise ValueError(f"Checklist {checklist_id} neexistuje.")
    return row


def create_checklist(conn: sqlite3.Connection, product_id: int,
                     product_type: str) -> int:
    """Založí checklist typu produktu (idempotentně) a nastaví typ produktu."""
    if product_type not in CHECKLISTS:
        raise ValueError(f"Neznámý typ produktu: {product_type}")
    _product(conn, product_id)
    existing = conn.execute(
        "SELECT id FROM production_checklists WHERE product_id = ? AND product_type = ?",
        (product_id, product_type)).fetchone()
    if existing:
        return existing[0]
    cursor = conn.execute(
        "INSERT INTO production_checklists (product_id, product_type) VALUES (?, ?)",
        (product_id, product_type))
    checklist_id = cursor.lastrowid
    conn.executemany(
        "INSERT INTO checklist_items (checklist_id, item_key, label) VALUES (?, ?, ?)",
        [(checklist_id, key, label) for key, label in CHECKLISTS[product_type]])
    conn.execute(
        "UPDATE products SET product_type = ?, updated_at = datetime('now') WHERE id = ?",
        (product_type, product_id))
    conn.commit()
    return checklist_id


def complete_item(conn: sqlite3.Connection, checklist_id: int, item_key: str,
                  *, evidence: str, checked_by: str = "owner") -> None:
    """Označí položku checklistu jako splněnou; evidence je povinná."""
    _checklist(conn, checklist_id)
    if not _clean(evidence):
        raise ValueError("Splnění položky vyžaduje evidenci (odkaz/cesta/poznámka).")
    cursor = conn.execute(
        "UPDATE checklist_items SET done = 1, evidence = ?, checked_by = ?, "
        "checked_at = datetime('now') WHERE checklist_id = ? AND item_key = ?",
        (evidence, checked_by, checklist_id, item_key))
    conn.commit()
    if cursor.rowcount == 0:
        raise ValueError(f"Položka {item_key} v checklistu {checklist_id} není.")


def record_access_link(conn: sqlite3.Connection, checklist_id: int, url: str,
                       *, ok: bool, checked_at: str, note: str | None = None) -> None:
    """Zaznamená výsledek ruční kontroly přístupového odkazu šablony (bod 52).

    Kód odkaz živě nevolá; ok je výsledek kontroly majitelem/offline
    testem. Nefunkční odkaz blokuje připravenost v readiness().
    """
    row = _checklist(conn, checklist_id)
    if row["product_type"] != "canva_template":
        raise ValueError("Přístupový odkaz patří jen k checklistu šablony (Canva).")
    if not _clean(url) or not _clean(checked_at):
        raise ValueError("Odkaz i datum kontroly jsou povinné.")
    conn.execute(
        "UPDATE production_checklists SET access_url = ?, access_ok = ?, "
        "access_checked_at = ?, access_note = ?, status = 'in_progress', "
        "updated_at = datetime('now') WHERE id = ?",
        (url, 1 if ok else 0, checked_at, note, checklist_id))
    conn.commit()


def add_license_evidence(conn: sqlite3.Connection, product_id: int, *,
                         source: str, license_name: str, proof_path: str,
                         allowed_use: str, author: str | None = None,
                         restrictions: str | None = None,
                         covered_assets=None, covered_sha256=None,
                         asset_kind: str | None = None,
                         license_url: str | None = None,
                         verified_on: str | None = None,
                         evidence_key: str | None = None,
                         generation_run_id: int | None = None,
                         generation_candidate_id: int | None = None) -> int:
    """Zapíše/aktualizuje doklad o licenci vázaný na assety (body 96, 125).

    Bez zdroje, licence, dokladu, povoleného komerčního použití
    (publication.ALLOWED_USE_VALUES) a vazby na assety záznam
    nevznikne (licence se nevymýšlí). Existenci proof souboru na disku
    ověřuje až publikační brána, takže evidenci lze zapsat před
    synchronizací dokladu, publikace ale bez souboru neprojde.

    ``evidence_key`` dělá automatické záznamy idempotentní: opakovaný
    zápis téhož klíče aktualizuje kryté assety/hashe místo duplicity.
    """
    _product(conn, product_id)
    missing = [name for name, value in (
        ("zdroj", source), ("licence", license_name),
        ("doklad (proof_path)", proof_path), ("povolené použití", allowed_use))
        if not _clean(value)]
    assets = publication.parse_covered_assets(covered_assets)
    if not assets:
        missing.append("vazba na assety (covered_assets)")
    hashes = publication.parse_covered_sha256(covered_sha256)
    raw_hashes = publication.parse_covered_assets(covered_sha256)
    if raw_hashes and len(hashes) != len(raw_hashes):
        raise ValueError("covered_sha256 musí obsahovat jen platné SHA-256.")
    if missing:
        raise ValueError(f"Licenční evidence chybí: {', '.join(missing)}.")
    if not publication.allowed_use_ok(allowed_use):
        raise ValueError(
            "allowed_use musí být povolená hodnota komerčního prodeje "
            f"({', '.join(publication.ALLOWED_USE_VALUES)}), "
            f"ne {allowed_use!r}.")
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(licenses_assets)")}
    values = {
        "product_id": product_id,
        "source": source,
        "author": author,
        "license": license_name,
        "proof_path": proof_path,
        "allowed_use": allowed_use,
        "restrictions": restrictions,
        "covered_assets": json.dumps(assets, ensure_ascii=False),
        "asset_kind": _clean(asset_kind) or None,
        "covered_sha256": json.dumps(hashes, ensure_ascii=False),
        "license_url": _clean(license_url) or None,
        "verified_on": _clean(verified_on) or None,
        "evidence_key": _clean(evidence_key) or None,
        "generation_run_id": generation_run_id,
        "generation_candidate_id": generation_candidate_id,
    }
    values = {key: value for key, value in values.items() if key in columns}
    existing_id = None
    if values.get("evidence_key") and "evidence_key" in columns:
        row = conn.execute(
            "SELECT id, product_id FROM licenses_assets "
            "WHERE evidence_key = ?", (values["evidence_key"],)).fetchone()
        if row:
            if int(row[1]) != int(product_id):
                raise ValueError(
                    "evidence_key už patří jinému produktu; záznam se "
                    "nepřepíše.")
            existing_id = int(row[0])
    if existing_id is not None:
        assignments = ", ".join(
            f"{key} = ?" for key in values if key != "product_id")
        params = [value for key, value in values.items()
                  if key != "product_id"]
        conn.execute(
            f"UPDATE licenses_assets SET {assignments}, "
            "updated_at = datetime('now') WHERE id = ?",
            (*params, existing_id))
        conn.commit()
        return existing_id
    keys = list(values)
    cursor = conn.execute(
        f"INSERT INTO licenses_assets ({', '.join(keys)}) "
        f"VALUES ({', '.join('?' for _ in keys)})",
        [values[key] for key in keys])
    conn.commit()
    return cursor.lastrowid

def add_pollinations_evidence(conn: sqlite3.Connection, product_id: int, *,
                              metadata: dict, proof_path: str) -> int:
    """Zapíše evidenci původu AI výstupu (Pollinations) do licenses_assets.

    metadata je doklad z generate_image (poskytovatel, kanonický model, seed,
    prompt, datum, podmínky); proof_path míří na sidecar
    <obraz>.pollinations.json. Bez kanonického modelu a dokladu záznam
    nevznikne — alias typu "flux" licenci nedokládá. Publikační brána
    (manager.publication) bez úplné evidence publikaci nepovolí.
    """
    model = _clean((metadata or {}).get("model"))
    if not model or model == "flux":
        raise ValueError(
            "Evidence původu musí uvádět kanonický model (např. "
            "black-forest-labs/flux.1-schnell), ne alias.")
    license_name = _clean(metadata.get("model_license"))
    if not license_name or license_name.startswith("neověřeno"):
        raise ValueError(
            f"Licence modelu {model} není doložená; před zápisem evidence ji ověř.")
    restrictions = (
        f"seed={metadata.get('seed')}; prompt={_clean(metadata.get('prompt'))}; "
        f"vygenerováno={_clean(metadata.get('generated_at'))}; "
        f"podmínky={_clean(metadata.get('terms_url'))}")
    return add_license_evidence(
        conn, product_id,
        source=_clean(metadata.get("provider")) or "Pollinations (gen.pollinations.ai)",
        license_name=f"{license_name}; model {model}",
        proof_path=proof_path,
        allowed_use="prodej digitálního wall-art produktu",
        author=model, restrictions=restrictions,
        covered_assets=[str(proof_path).removesuffix(".pollinations.json")])


def _has_license_evidence(conn, product_id: int) -> bool:
    """Úplná licenční evidence podle obsahu (bod 96), ne jen vyplněnost."""
    return publication.license_evidence_status(conn, product_id)["complete"]


def readiness(conn: sqlite3.Connection, checklist_id: int) -> dict:
    """Připravenost k listingu: povinné položky + typové brány."""
    row = _checklist(conn, checklist_id)
    items = [dict(item) for item in conn.execute(
        "SELECT * FROM checklist_items WHERE checklist_id = ? ORDER BY id",
        (checklist_id,))]
    missing = [item["item_key"] for item in items if item["required"] and not item["done"]]
    blockers: list[str] = []
    if row["product_type"] == "canva_template":
        if not row["access_url"]:
            blockers.append("chybí přístupový odkaz šablony")
        elif not row["access_ok"]:
            blockers.append("přístupový odkaz není funkční (poslední kontrola)")
    # Skutečná licenční evidence v licenses_assets je povinná pro
    # všechny typy; odškrtnutá položka 'license' ji nenahrazuje.
    if not _has_license_evidence(conn, row["product_id"]):
        status = publication.license_evidence_status(conn, row["product_id"])
        detail = "; ".join(status["problems"])
        blockers.append(
            "chybí úplná licenční evidence v licenses_assets"
            + (f" ({detail})" if detail else ""))
    return {"checklist_id": checklist_id, "product_id": row["product_id"],
            "product_type": row["product_type"], "status": row["status"],
            "items": items, "missing_items": missing, "blockers": blockers,
            "ready": not missing and not blockers}


def mark_ready(conn: sqlite3.Connection, checklist_id: int,
               *, actor: str = "owner") -> dict:
    """Označí produkt jako připravený; nesplněné brány akci odmítnou."""
    state = readiness(conn, checklist_id)
    if not state["ready"]:
        reasons = state["missing_items"] + state["blockers"]
        raise PermissionError(
            "Produkt nelze označit jako připravený; chybí: " + ", ".join(reasons))
    conn.execute(
        "UPDATE production_checklists SET status = 'ready', "
        "updated_at = datetime('now') WHERE id = ?", (checklist_id,))
    conn.execute(
        "UPDATE products SET production_status = 'ready', "
        "updated_at = datetime('now') WHERE id = ?", (state["product_id"],))
    conn.commit()
    audit.log_change(conn, actor=actor, entity_type="production_checklists",
                     entity_id=checklist_id, field="status",
                     old_value=state["status"], new_value="ready",
                     reason=f"Checklist {state['product_type']} splněn včetně bran.")
    return readiness(conn, checklist_id)


# --- Body 54–55: lokalizace (offline evidence a brány) --------------------

def create_localization(conn: sqlite3.Connection, listing_id: int, language: str,
                        *, title: str, description: str, tags: str,
                        demand_evidence: str | None = None) -> int:
    """Založí návrh lokalizace; fr/nl vyžadují podklad o poptávce (bod 55).

    Jazyk se normalizuje na primární subtag (fr-CA = fr) a musí být
    na whitelistu SUPPORTED_LANGUAGES; tagy nesmí být prázdné.
    """
    if conn.execute("SELECT 1 FROM listings WHERE id = ?", (listing_id,)).fetchone() is None:
        raise ValueError(f"Listing {listing_id} neexistuje.")
    language = _normalize_language(language)
    if not (_clean(title) and _clean(description)):
        raise ValueError("Název i popis lokalizace jsou povinné.")
    if not any(tag.strip() for tag in _clean(tags).split(",")):
        raise ValueError("Tagy lokalizace nesmí být prázdné.")
    existing = conn.execute(
        "SELECT id, demand_evidence FROM listing_localizations "
        "WHERE listing_id = ? AND language = ?",
        (listing_id, language)).fetchone()
    # Podklad o poptávce stačí mít uložený z dřívějška; opakované
    # uložení návrhu ho nemusí předávat znovu.
    if language in DEMAND_GATED_LANGUAGES and not _clean(demand_evidence) \
            and not (existing and _clean(existing[1])):
        raise ValueError(
            f"Lokalizace do '{language}' vyžaduje podklad o ověřené poptávce "
            "z analytiky (bod 55); bez dat se nezakládá.")
    if existing:
        conn.execute(
            "UPDATE listing_localizations SET title = ?, description = ?, tags = ?, "
            "demand_evidence = COALESCE(?, demand_evidence), status = 'draft', "
            "reviewed_by = NULL, reviewed_at = NULL, updated_at = datetime('now') "
            "WHERE id = ?", (title, description, tags, demand_evidence, existing[0]))
        conn.commit()
        return existing[0]
    cursor = conn.execute(
        "INSERT INTO listing_localizations (listing_id, language, title, description, "
        "tags, demand_evidence) VALUES (?, ?, ?, ?, ?, ?)",
        (listing_id, language, title, description, tags, demand_evidence))
    conn.commit()
    return cursor.lastrowid


def record_human_review(conn: sqlite3.Connection, localization_id: int, *,
                        reviewed_by: str, economics_note: str) -> None:
    """Zapíše lidskou kontrolu překladu a spočítanou ekonomiku (bod 54)."""
    if not (_clean(reviewed_by) and _clean(economics_note)):
        raise ValueError("Kontrolující osoba i poznámka o ekonomice jsou povinné.")
    cursor = conn.execute(
        "UPDATE listing_localizations SET status = 'human_reviewed', reviewed_by = ?, "
        "reviewed_at = datetime('now'), economics_note = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (reviewed_by, economics_note, localization_id))
    conn.commit()
    if cursor.rowcount == 0:
        raise ValueError(f"Lokalizace {localization_id} neexistuje.")


def approve_localization(conn: sqlite3.Connection, localization_id: int,
                         *, actor: str = "owner") -> dict:
    """Schválí lokalizaci jen po lidské kontrole s ekonomikou."""
    row = conn.execute(
        "SELECT * FROM listing_localizations WHERE id = ?", (localization_id,)).fetchone()
    if row is None:
        raise ValueError(f"Lokalizace {localization_id} neexistuje.")
    if row["status"] != "human_reviewed" or not row["reviewed_by"] \
            or not _clean(row["economics_note"]):
        raise PermissionError(
            "Lokalizaci nelze schválit bez lidské kontroly překladu "
            "a spočítané ekonomiky (bod 54).")
    conn.execute(
        "UPDATE listing_localizations SET status = 'approved', "
        "updated_at = datetime('now') WHERE id = ?", (localization_id,))
    conn.commit()
    audit.log_change(conn, actor=actor, entity_type="listing_localizations",
                     entity_id=localization_id, field="status",
                     old_value=row["status"], new_value="approved",
                     reason=f"Lokalizace {row['language']} po kontrole {row['reviewed_by']}.")
    return dict(conn.execute(
        "SELECT * FROM listing_localizations WHERE id = ?", (localization_id,)).fetchone())


# --- Bod 56: historie verzí listingů ---------------------------------------

# Pole ukládaná do snímku verze (včetně ceny/měny pro historii).
_VERSION_FIELDS = ("title", "description", "tags", "price", "currency", "language")
# Volně měnitelná pole verze. Cena a měna sem záměrně nepatří: mění se
# jen branou price_change (pricing.apply_price_change), jinak by šlo
# schválení změny ceny obejít verzováním nebo návratem na starší verzi.
_EDITABLE_FIELDS = ("title", "description", "tags", "language")
_PRICE_FIELDS = ("price", "currency")


def _listing(conn, listing_id):
    row = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
    if row is None:
        raise ValueError(f"Listing {listing_id} neexistuje.")
    return row


def _snapshot(conn, row, *, reason: str, actor: str) -> int:
    cursor = conn.execute(
        "INSERT OR IGNORE INTO listing_versions (listing_id, version, title, description, "
        "tags, price, currency, language, change_reason, created_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (row["id"], row["version"], row["title"], row["description"], row["tags"],
         row["price"], row["currency"], row["language"], reason, actor))
    return cursor.lastrowid


def list_listing_versions(conn: sqlite3.Connection, listing_id: int) -> list[dict]:
    _listing(conn, listing_id)
    return [dict(row) for row in conn.execute(
        "SELECT * FROM listing_versions WHERE listing_id = ? ORDER BY version",
        (listing_id,))]


def update_listing_versioned(conn: sqlite3.Connection, listing_id: int, *,
                             reason: str, actor: str = "owner", **changes) -> dict:
    """Změní obsah listingu jako novou verzi; předchozí stav jde do historie.

    Cenu ani měnu tudy měnit nelze (brána price_change v pricing.py);
    jejich předání akci odmítne a nic se nezmění.
    """
    unknown = set(changes) - set(_VERSION_FIELDS)
    if unknown:
        raise ValueError(f"Nepovolená pole změny listingu: {sorted(unknown)}")
    if "price" in changes:
        try:
            price = float(changes["price"])
        except (TypeError, ValueError):
            raise ValueError(
                f"Cena listingu není číslo: {changes['price']!r}") from None
        if not math.isfinite(price) or price < 0:
            raise ValueError("Cena listingu nesmí být záporná.")
    price_fields = [name for name in _PRICE_FIELDS if name in changes]
    if price_fields:
        raise PermissionError(
            f"Pole {', '.join(price_fields)} nelze měnit verzováním; "
            "změna ceny vyžaduje schválení price_change "
            "(pricing.apply_price_change).")
    if "title" in changes and not _clean(changes["title"]):
        raise ValueError("Název listingu nesmí být prázdný.")
    if "language" in changes:
        changes["language"] = _normalize_language(changes["language"])
    if not changes or not _clean(reason):
        raise ValueError("Změna i její důvod jsou povinné.")
    row = _listing(conn, listing_id)
    _snapshot(conn, row, reason="Stav před změnou.", actor=actor)
    new_version = int(row["version"]) + 1
    assignments = ", ".join(f"{name} = ?" for name in changes)
    conn.execute(
        f"UPDATE listings SET {assignments}, version = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (*changes.values(), new_version, listing_id))
    updated = _listing(conn, listing_id)
    _snapshot(conn, updated, reason=reason, actor=actor)
    conn.commit()
    audit.log_change(conn, actor=actor, entity_type="listings", entity_id=listing_id,
                     field="version", old_value=row["version"],
                     new_value=new_version, reason=reason)
    return dict(updated)


def restore_listing_version(conn: sqlite3.Connection, listing_id: int, version: int,
                            *, actor: str = "owner") -> dict:
    """Vrátí obsah starší verze jako novou verzi (historie se nemaže).

    Obnovuje se jen obsah (název, popis, tagy, jazyk); současná cena
    a měna zůstávají, protože jejich změna patří bráně price_change.
    Snímek nové verze proto ukazuje skutečnou (současnou) cenu.
    """
    target = conn.execute(
        "SELECT * FROM listing_versions WHERE listing_id = ? AND version = ?",
        (listing_id, version)).fetchone()
    if target is None:
        raise ValueError(f"Verze {version} listingu {listing_id} neexistuje.")
    # Prázdný název/jazyk ve starém snímku se neobnovuje (validace by
    # návrat odmítla); současné hodnoty těchto polí zůstanou.
    changes = {name: target[name] for name in _EDITABLE_FIELDS
               if name not in ("title", "language") or _clean(target[name])}
    return update_listing_versioned(
        conn, listing_id, reason=f"Návrat na verzi {version}.", actor=actor,
        **changes)
