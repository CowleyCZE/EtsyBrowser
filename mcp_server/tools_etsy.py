"""MCP nástroje bodu 116: živý Etsy a ostatní (nastavení, CSV, migrace…).

Modul se importuje na konci ``mcp_server.service_layer``; registrace
nástrojů, risk tříd, confirm a open-world seznamů do
``access.py``/``service_layer.py`` dělá integrační krok (hlavní agent)
podle konstant ``TOOLS_116``, ``RISK_116``, ``CONFIRM_116`` a
``OPEN_WORLD_116`` na konci tohoto souboru.

Zásady (shodné se zbytkem MCP vrstvy):

- živé Etsy zápisy (update/deaktivace/Selenium) jsou dvoufázové:
  ``dry_run=True`` je výchozí předkontrola s blokery a vydá
  ``confirm_token`` (dekorátor ``mcp_tool``), živé provedení bez
  tokenu a s blokery se odmítne;
- živá změna ceny jde jen přes schvalovací bránu ``price_change``
  pro přesně tuto cenu a úplnou licenční evidenci (jako aktivace);
  neevidovaný/neověřený listing se přes MCP vůbec nemění
  (fail-closed, přísnější než varování v ``automation/etsy_api.py``);
- tajemství nikdy ven ani dovnitř: nastavení se čte maskovaně a
  zapisují se jen netajné volby z whitelistu odvozeného od
  ``gui.core.apply_settings``; heslo Selenium uploaderu zůstává
  v lokálním .env/configu na notebooku;
- Selector Recorder nástroj nemá: vyžaduje interaktivní prohlížeč
  a ruční přihlášení na notebooku (zdokumentovaná výjimka
  v ``docs/mcp-pokryti-gui.md``), číst jde jen ``selectors_status``.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

from mcp_server.service_layer import (
    _connect_existing_db,
    _connect_readonly_db,
    _db_path,
    _refresh_paths,
    _validate_allowed_path,
    logger,
    mcp_tool,
)

# ---------------------------------------------------------------------------
# Živý Etsy: společný kontext evidovaného listingu
# ---------------------------------------------------------------------------

# Whitelist polí úpravy = EtsyClient.UPDATABLE_LISTING_FIELDS (bod 59).
# state sem záměrně nepatří: aktivace/deaktivace mají vlastní nástroje
# a brány, přes update se stav měnit nesmí.
UPDATABLE_FIELDS = (
    "title", "description", "tags", "price", "quantity", "who_made",
    "when_made", "taxonomy_id", "shop_section_id", "is_digital",
    "materials", "should_auto_renew",
)


def _listing_context(etsy_listing_id: int) -> dict:
    """Kontext živého zápisu: evidence v DB, ověřená vazba, složka, blokery.

    Bez DB / bez evidence / bez ověřené vazby je akce zablokovaná
    (fail-closed): MCP nesmí měnit listing jen podle zadaného ID,
    protože překlep by upravil cizí/neověřený listing a obešel
    schvalovací i licenční brány řídicí vrstvy.
    """
    context: dict = {
        "evidenced": False, "internal_listing_id": None,
        "product_id": None, "sku": None, "state": None,
        "title": None, "description": None, "tags": None,
        "price": None, "currency": None, "files_uploaded": None,
        "link_verified": False, "product_dir": None, "blockers": [],
    }
    try:
        conn = _connect_existing_db()
    except Exception as exc:  # noqa: BLE001 - dry-run hlásí blocker, ne výjimku
        context["blockers"].append(
            f"databázi řídicí vrstvy nelze použít ({exc}); nejdřív "
            "importuj produkty a synchronizuj s Etsy")
        return context
    try:
        columns = {row[1] for row in conn.execute(
            "PRAGMA table_info(listings)")}
        files_expr = "files_uploaded" if "files_uploaded" in columns else "NULL"
        verified_expr = ("link_verified_at"
                         if "link_verified_at" in columns else "NULL")
        row = conn.execute(
            "SELECT l.id, l.product_id, l.state, l.title, l.description, "
            f"l.tags, l.price, l.currency, {files_expr}, {verified_expr}, "
            "p.sku, p.product_folder_path "
            "FROM listings l JOIN products p ON p.id = l.product_id "
            "WHERE l.etsy_listing_id = ?", (int(etsy_listing_id),)).fetchone()
    except Exception as exc:  # noqa: BLE001 - fail-closed
        context["blockers"].append(
            f"databázi řídicí vrstvy nelze přečíst ({exc})")
        return context
    finally:
        conn.close()
    if row is None:
        context["blockers"].append(
            "listing není evidovaný v řídicí vrstvě — živý zápis se "
            "neprovádí (nejdřív import/synchronizace s Etsy)")
        return context
    (internal, product_id, state, title, description, tags, price,
     currency, files_uploaded, verified_at, sku, folder_path) = row
    context.update({
        "evidenced": True, "internal_listing_id": internal,
        "product_id": product_id, "sku": sku, "state": state,
        "title": title, "description": description, "tags": tags,
        "price": price, "currency": currency,
        "files_uploaded": (bool(files_uploaded)
                           if files_uploaded is not None else None),
        "link_verified": bool(verified_at),
    })
    if not verified_at:
        context["blockers"].append(
            "vazba na Etsy není ověřená synchronizací/API; nejdřív "
            "spusť synchronizaci s Etsy (start_etsy_sync)")
    folder = None
    if folder_path and Path(folder_path).is_dir():
        folder = Path(folder_path)
    else:
        try:
            from gui import products as gui_products
            for item in gui_products.list_products():
                if str(item.get("effective_listing_id")) == str(etsy_listing_id):
                    folder = gui_products.product_dir(
                        item["kind"], item["folder"])
                    break
        except Exception:  # noqa: BLE001 - složka je jen evidence navíc
            folder = None
    context["product_dir"] = str(folder) if folder else None
    return context


def _price_gate_blockers(context: dict, new_price: float) -> tuple:
    """Blokery brány živé ceny; vrací (blockers, approval_id, price_changed).

    Stejná cena jako evidovaná není změna a bránu nepotřebuje. Jiná
    cena vyžaduje úplnou licenční evidenci a platné nespotřebované
    schválení ``price_change`` majitele pro přesně tuto cenu, bez
    slevy a nad stejnou původní cenou (jinak by lokální evidence po
    úspěšném PATCHi selhala v ``pricing.apply_price_change``).
    """
    current = context.get("price")
    try:
        current_value = float(current) if current is not None else None
    except (TypeError, ValueError):
        current_value = None
    if current_value is not None and abs(new_price - current_value) <= 1e-9:
        return [], None, False
    blockers: list = []
    internal = context.get("internal_listing_id")
    product_id = context.get("product_id")
    if internal is None or product_id is None:
        return ([("změna ceny neevidovaného listingu se neprovádí "
                  "(brána price_change + licence)")], None, True)
    from manager import audit, pricing, publication

    conn = _connect_readonly_db()
    try:
        status = publication.license_evidence_status(conn, product_id)
        if not status["complete"]:
            detail = "; ".join(status["problems"]) or (
                "chybí: " + ", ".join(status["missing"]))
            blockers.append(
                "živá změna ceny vyžaduje úplnou licenční evidenci "
                f"produktu ({detail})")
        approval_id = None
        for candidate in conn.execute(
                "SELECT id FROM approvals WHERE "
                "approval_type = 'price_change' AND "
                "entity_type = 'listings' AND entity_id = ? ORDER BY id",
                (internal,)):
            available = audit.available_approval(
                conn, approval_type="price_change",
                entity_type="listings", entity_id=internal,
                approval_id=candidate[0])
            if available is None:
                continue
            row = conn.execute(
                "SELECT * FROM approvals WHERE id = ?",
                (available,)).fetchone()
            try:
                proposal = pricing._load_price_proposal(conn, row)
                if abs(float(proposal["new_price"]) - new_price) > 1e-9:
                    continue
                if float(proposal.get("discount_percent") or 0):
                    blockers.append(
                        "schválený návrh ceny obsahuje slevu, kterou "
                        "živá změna neumí provést; navrhni výslednou "
                        "cenu bez slevy a nech ji znovu schválit")
                    continue
                old_price = proposal.get("old_price")
                if old_price is not None and (
                        current_value is None
                        or abs(float(old_price) - current_value) > 1e-9):
                    blockers.append(
                        "schválení změny ceny je zastaralé: cena "
                        "listingu se od návrhu změnila; je třeba nový "
                        "návrh a nové schválení majitele")
                    continue
            except Exception:  # noqa: BLE001, S112 - neplatný návrh není schválení
                continue
            approval_id = available
            break
        if approval_id is None and not any(
                "návrh" in b or "schválení změny ceny je zastaralé" in b
                for b in blockers):
            blockers.append(
                "chybí platné schválení majitele pro přesně cenu "
                f"{new_price} (brána price_change; návrh přes "
                "manager nástroje, rozhodnutí jen majitel v GUI)")
    finally:
        conn.close()
    return blockers, approval_id, True


def _validate_update_fields(fields: dict) -> dict:
    """Normalizuje a zvaliduje pole úpravy; nepovolené pole = ValueError."""
    if not isinstance(fields, dict) or not fields:
        raise ValueError(
            "fields musí být neprázdný objekt s poli k úpravě; "
            f"povolená pole: {', '.join(UPDATABLE_FIELDS)}")
    unknown = sorted(set(fields) - set(UPDATABLE_FIELDS))
    if unknown:
        hint = (" Stav se mění jen přes etsy_activate_listing / "
                "etsy_deactivate_listing." if "state" in unknown else "")
        raise ValueError(
            f"Nepovolená pole úpravy listingu: {', '.join(unknown)}. "
            f"Povolená pole: {', '.join(UPDATABLE_FIELDS)}.{hint}")
    data: dict = {}
    for key, value in fields.items():
        if key in ("title", "description", "who_made", "when_made"):
            text = str(value or "").strip()
            if key != "description" and not text:
                raise ValueError(f"Pole {key} nesmí být prázdné.")
            if key == "title" and len(text) > 140:
                raise ValueError(
                    f"Titulek má {len(text)} znaků, Etsy povoluje max. 140.")
            data[key] = text
        elif key in ("tags", "materials"):
            items = ([part.strip() for part in str(value).split(",")]
                     if isinstance(value, str)
                     else [str(part).strip() for part in value]
                     if isinstance(value, (list, tuple)) else None)
            if items is None:
                raise ValueError(f"Pole {key} musí být seznam nebo text "
                                 "oddělený čárkami.")
            items = [item for item in items if item]
            if key == "tags":
                if len(items) > 13:
                    raise ValueError(
                        f"Tagů je {len(items)}, Etsy povoluje max. 13.")
                if any(len(item) > 20 for item in items):
                    raise ValueError("Některý tag má víc než 20 znaků.")
            data[key] = ",".join(items)
        elif key == "price":
            try:
                price = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"Cena není číslo: {value!r}") from None
            if not math.isfinite(price) or price < 0.2:
                raise ValueError(
                    f"Cena musí být alespoň 0.20 (zadáno {price}).")
            data[key] = price
        elif key in ("quantity", "taxonomy_id", "shop_section_id"):
            try:
                number = int(value)
            except (TypeError, ValueError):
                raise ValueError(
                    f"Pole {key} musí být celé číslo: {value!r}") from None
            if isinstance(value, bool) or number < 1:
                raise ValueError(f"Pole {key} musí být alespoň 1.")
            data[key] = number
        elif key in ("is_digital", "should_auto_renew"):
            if not isinstance(value, bool):
                raise ValueError(f"Pole {key} musí být true/false.")
            data[key] = "true" if value else "false"
    return data


def _record_pending(action: str, detail: dict, error) -> str | None:
    """Pending-sync záznam po úspěšné Etsy akci a selhané evidenci (107)."""
    try:
        from manager import pending_sync

        entry = pending_sync.record_pending_sync(
            action, detail, error=error, db_path=_db_path())
        return entry.get("id")
    except Exception:  # noqa: BLE001 - původní výsledek se nemění
        logger.exception("MCP %s: pending-sync záznam nelze zapsat", action)
        return None


def _update_local_evidence(context: dict, etsy_listing_id: int,
                           data: dict, *, new_state: str = "") -> dict:
    """Po úspěšné Etsy akci srovná DB, metadata a registr; vrací report.

    Selhání evidence Etsy akci neruší: vznikne pending-sync záznam
    a varování ve výsledku (bod 107), schválení se tiše znovu
    nepoužije. Cena se do DB nepíše podruhé, když ji už zapsala
    brána v ``etsy_api.update_listing`` (spotřeba schválení) —
    zápis téže hodnoty je ale idempotentní srovnání evidence.
    """
    report: dict = {"db_updated": False, "metadata_updated": False,
                    "registry_updated": False, "warnings": []}
    internal = context.get("internal_listing_id")
    assignments: list = []
    params: list = []
    for column in ("title", "description", "tags", "price"):
        if column in data:
            assignments.append(f"{column} = ?")
            params.append(data[column])
    if new_state:
        assignments.append("state = ?")
        params.append(new_state)
    if internal is not None and assignments:
        try:
            conn = _connect_existing_db()
            try:
                conn.execute(
                    "UPDATE listings SET " + ", ".join(assignments) +
                    ", updated_at = datetime('now') WHERE id = ?",
                    (*params, internal))
                conn.commit()
            finally:
                conn.close()
            report["db_updated"] = True
        except Exception as exc:  # noqa: BLE001 - evidence po Etsy akci
            pending_id = _record_pending(
                "mcp_listing_update_evidence",
                {"etsy_listing_id": etsy_listing_id,
                 "internal_listing_id": internal,
                 "expected": "DB evidence po MCP úpravě/deaktivaci"},
                exc)
            report["warnings"].append(
                f"Etsy je změněné, ale DB evidenci se nepodařilo "
                f"srovnat ({exc}); pending-sync záznam {pending_id}, "
                "srovnej synchronizací před další akcí.")
    folder = context.get("product_dir")
    if folder:
        meta_path = Path(folder) / "03_Metadata" / "listing_data.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if "title" in data:
                meta["title"] = data["title"]
            if "description" in data:
                meta["description_generated"] = data["description"]
            if "tags" in data:
                meta["seo_tags"] = [t for t in data["tags"].split(",") if t]
            if "price" in data:
                pricing = meta.get("pricing")
                pricing = pricing if isinstance(pricing, dict) else {}
                pricing["amount"] = data["price"]
                pricing.setdefault("currency", context.get("currency") or "EUR")
                meta["pricing"] = pricing
            if new_state:
                etsy_meta = meta.get("etsy")
                etsy_meta = etsy_meta if isinstance(etsy_meta, dict) else {}
                etsy_meta["listing_id"] = etsy_listing_id
                etsy_meta["state"] = new_state
                meta["etsy"] = etsy_meta
            from manager.atomic_json import atomic_write_json

            atomic_write_json(meta_path, meta, indent=2)
            report["metadata_updated"] = True
        except Exception as exc:  # noqa: BLE001 - evidence po Etsy akci
            pending_id = _record_pending(
                "mcp_listing_metadata_evidence",
                {"etsy_listing_id": etsy_listing_id,
                 "product_dir": folder,
                 "expected": "metadata po MCP úpravě/deaktivaci"},
                exc)
            report["warnings"].append(
                f"Etsy je změněné, ale metadata produktu se "
                f"nepodařilo srovnat ({exc}); pending-sync záznam "
                f"{pending_id}, srovnej synchronizací.")
    if new_state and context.get("sku"):
        try:
            from gui import core
            from manager.atomic_json import atomic_write_json

            registry_path = core.PROJECT_ROOT / "data" / "listing_registry.json"
            registry: dict = {}
            if registry_path.is_file():
                registry = json.loads(
                    registry_path.read_text(encoding="utf-8"))
                if not isinstance(registry, dict) or not isinstance(
                        registry.get("listings", {}), dict):
                    raise ValueError("registr listingů má neočekávaný formát")
            entries = registry.get("listings") or {}
            from datetime import datetime

            entries[str(context["sku"])] = {
                "listing_id": etsy_listing_id, "state": new_state,
                "updated": datetime.now().isoformat(timespec="seconds")}
            registry["listings"] = entries
            atomic_write_json(registry_path, registry, indent=2)
            report["registry_updated"] = True
        except Exception as exc:  # noqa: BLE001 - evidence po Etsy akci
            pending_id = _record_pending(
                "mcp_listing_registry_evidence",
                {"etsy_listing_id": etsy_listing_id,
                 "sku": context.get("sku"),
                 "expected": "registr po MCP deaktivaci"},
                exc)
            report["warnings"].append(
                f"Etsy je změněné, ale registr listingů se "
                f"nepodařilo srovnat ({exc}); pending-sync záznam "
                f"{pending_id}.")
    return report


@mcp_tool("etsy_update_listing")
def etsy_update_listing(etsy_listing_id: int, fields: dict,
                        dry_run: bool = True, confirm_token: str = "",
                        idempotency_key: str = "") -> dict:
    """Upraví živý listing na Etsy (whitelist polí, state zakázaný).

    dry_run=True (výchozí) nic nevolá na Etsy: vrátí blokery
    (evidence, ověřená vazba, brána ceny) a diff proti lokální
    evidenci. Živá změna ceny jde jen přes schvalovací bránu
    ``price_change`` pro přesně tuto cenu a úplnou licenční
    evidenci — bez ní se odmítne i při platném confirm_tokenu.
    Po úspěchu se srovná DB i metadata produktu.
    """
    data = _validate_update_fields(fields)
    context = _listing_context(etsy_listing_id)
    blockers = list(context["blockers"])
    approval_id = None
    price_changed = False
    if "price" in data and context["evidenced"]:
        gate_blockers, approval_id, price_changed = _price_gate_blockers(
            context, data["price"])
        blockers.extend(gate_blockers)
    elif "price" in data:
        price_changed = True
    diff = {}
    for key, value in data.items():
        old = context.get(key) if key in context else None
        diff[key] = {"old": old, "new": value,
                     "old_source": "lokální evidence (DB)"
                     if key in context else "lokálně neevidováno"}
    plan = {"action": "update_listing",
            "etsy_listing_id": int(etsy_listing_id),
            "evidenced": context["evidenced"],
            "internal_listing_id": context["internal_listing_id"],
            "sku": context["sku"], "state": context["state"],
            "link_verified": context["link_verified"],
            "fields": data, "diff": diff,
            "price_changed": price_changed,
            "price_approval_id": approval_id,
            "blockers": blockers, "ready": not blockers}
    if dry_run:
        plan["dry_run"] = True
        return plan
    if blockers:
        raise PermissionError(
            "Úprava listingu odmítnuta předkontrolou: "
            + "; ".join(blockers))
    from automation.etsy_api import EtsyClient

    client = EtsyClient.from_env()
    if not client.update_listing(str(etsy_listing_id), data):
        raise RuntimeError(
            "Úprava listingu na Etsy selhala (podrobnosti v logu); "
            "lokální evidence se neměnila.")
    evidence = _update_local_evidence(context, int(etsy_listing_id), data)
    return {**plan, "updated": True, "evidence": evidence}


@mcp_tool("etsy_deactivate_listing")
def etsy_deactivate_listing(etsy_listing_id: int, dry_run: bool = True,
                            confirm_token: str = "",
                            idempotency_key: str = "") -> dict:
    """Deaktivuje aktivní listing (state=inactive) přes bránu evidence.

    Jen evidovaný listing s ověřenou vazbou a evidovaným stavem
    active; draft/inactive se odmítne (draft maže etsy_delete_draft
    se schválením mazání). Licenční ani publikační schválení se
    nevyžaduje — skrytí listingu je bezpečný směr — dvoufázové
    potvrzení confirm_tokenem ale ano. Po úspěchu se jako u
    aktivace srovná DB, metadata i registr.
    """
    context = _listing_context(etsy_listing_id)
    blockers = list(context["blockers"])
    if context["evidenced"] and context["state"] != "active":
        blockers.append(
            f"evidovaný stav listingu je {context['state']!r}, ne "
            "'active'; deaktivovat lze jen aktivní listing "
            "(po synchronizaci s Etsy)")
    plan = {"action": "deactivate_listing",
            "etsy_listing_id": int(etsy_listing_id),
            "evidenced": context["evidenced"],
            "internal_listing_id": context["internal_listing_id"],
            "sku": context["sku"], "state": context["state"],
            "target_state": "inactive",
            "link_verified": context["link_verified"],
            "blockers": blockers, "ready": not blockers}
    if dry_run:
        plan["dry_run"] = True
        return plan
    if blockers:
        raise PermissionError(
            "Deaktivace odmítnuta předkontrolou: " + "; ".join(blockers))
    from automation.etsy_api import EtsyClient

    client = EtsyClient.from_env()
    if not client.update_listing_state(str(etsy_listing_id), "inactive"):
        raise RuntimeError(
            "Deaktivace listingu na Etsy selhala (podrobnosti v logu); "
            "lokální evidence se neměnila.")
    evidence = _update_local_evidence(
        context, int(etsy_listing_id), {}, new_state="inactive")
    return {**plan, "deactivated": True, "state": "inactive",
            "evidence": evidence}


@mcp_tool("etsy_listing_files")
def etsy_listing_files(etsy_listing_id: int) -> dict:
    """Digitální soubory listingu z Etsy API (živé čtení, bez URL)."""
    from automation.etsy_api import EtsyClient

    client = EtsyClient.from_env()
    files = client.get_listing_files(str(etsy_listing_id))
    if files is None:
        raise RuntimeError(
            "Etsy nevrátilo soubory listingu (chyba API/tokenu; "
            "podrobnosti v logu).")
    allowed = ("listing_file_id", "listing_id", "rank", "filename",
               "filesize", "size_bytes", "filetype", "create_timestamp",
               "created_timestamp")
    clean = [{key: item.get(key) for key in allowed if key in item}
             if isinstance(item, dict) else {"filename": str(item)}
             for item in files]
    return {"etsy_listing_id": int(etsy_listing_id),
            "count": len(clean), "files": clean}


@mcp_tool("etsy_taxonomy")
def etsy_taxonomy(path: list[str] | None = None,
                  full: bool = False) -> dict:
    """Taxonomie Etsy (živé čtení); s path vrátí i nalezené taxonomy_id.

    Bez ``full`` vrací jen kořenové kategorie (id, název, počet
    dětí), aby výsledek nebyl celý strom; ``full=True`` vrátí
    kompletní strom z API.
    """
    from automation.etsy_api import EtsyClient

    client = EtsyClient.from_env()
    nodes = client.get_taxonomy_nodes()
    if not nodes:
        raise RuntimeError(
            "Etsy nevrátilo taxonomii (chyba API/tokenu; "
            "podrobnosti v logu).")
    result: dict = {"count": len(nodes)}
    if path:
        result["path"] = list(path)
        result["taxonomy_id"] = client.find_taxonomy_id(list(path))
    if full:
        result["nodes"] = nodes
    else:
        result["nodes"] = [
            {"id": node.get("id"), "name": node.get("name"),
             "children": len(node.get("children") or [])}
            if isinstance(node, dict) else {"name": str(node)}
            for node in nodes]
    return result


@mcp_tool("etsy_test_connection")
def etsy_test_connection() -> dict:
    """Test připojení k Etsy: shop info + stav tokenu/OAuth bez tajemství.

    Živé volání get_shop_info jako GUI /etsy/test; hodnoty tokenů,
    klíčů ani OAuth log se nevrací, jen stavy a shop_id/shop_name.
    """
    from gui import core

    result = core.test_etsy_connection()
    oauth = core.oauth_snapshot()
    oauth_result = oauth.get("result") if isinstance(
        oauth.get("result"), dict) else {}
    return {
        "ok": bool(result.get("ok")),
        "message": result.get("message", ""),
        "shop_name": result.get("shop_name"),
        "shop_id": result.get("shop_id") or core.read_env(
            core.ENV_PATH).get("ETSY_SHOP_ID", "") or None,
        "token": core.token_status(),
        "oauth": {"running": bool(oauth.get("running")),
                  "done": bool(oauth.get("done")),
                  "error": oauth.get("error"),
                  "shop_id": oauth_result.get("shop_id")},
    }


# ---------------------------------------------------------------------------
# Nastavení: maskované čtení a zápis jen netajných voleb
# ---------------------------------------------------------------------------

# Whitelist odvozený z gui.core.apply_settings (formulářová pole) a
# ENV_FIELDS (netajné env volby). Tajné klíče (hesla, API klíče,
# shared secret) a přihlašovací e-mail přes MCP nejdou ani číst,
# ani zapisovat — patří jen do GUI Nastavení na notebooku.
_SETTINGS_BOOL_FIELDS = ("headless", "auto_queue", "mcp_health",
                         "openrouter_enabled")
_SETTINGS_NUMBER_FIELDS = {
    "price_single": 0.2, "price_bundle": 0.2,
    "delay_min": 0.0, "delay_max": 0.0, "max_products_per_hour": 1,
    "groq_timeout": 5.0, "groq_max_retries": 0,
    "openrouter_timeout": 5.0,
    "image_width": 256, "image_height": 256,
    "image_upscaler_timeout": 1.0, "image_upscaler_gpu": 0,
    "research_min_price": 0.01, "research_max_price": 0.01,
    "research_candidates": 1,
    "cloudflare_daily_internal_cap_neurons": 0,
    "cloudflare_timeout_seconds": 10,
    "cloudflare_max_attempts": 1,
    "research_fx_USD": 0.0, "research_fx_GBP": 0.0,
    "research_fx_CAD": 0.0, "research_fx_AUD": 0.0,
    "research_fx_CHF": 0.0,
}
_SETTINGS_INT_FIELDS = frozenset({
    "max_products_per_hour", "groq_max_retries", "image_width",
    "image_height", "image_upscaler_gpu", "research_candidates",
    "cloudflare_max_attempts"})
_SETTINGS_STRING_FIELDS = (
    "groq_model", "openrouter_model", "etsy_url",
    "image_upscaler", "image_upscaler_model", "image_upscaler_path",
    "image_upscaler_expected_param_sha256",
    "image_upscaler_expected_bin_sha256",
    "image_upscaler_license_proof_path",
    "paths__input_queue", "paths__warehouse", "paths__archive",
    "env__POLLINATIONS_SEED", "env__POLLINATIONS_MODEL",
    "env__ETSY_SHOP_ID", "env__ETSY_TAXONOMY_ID", "env__TEST_ART_PATH",
)
SETTINGS_ALLOWED_FIELDS = tuple(sorted(
    _SETTINGS_BOOL_FIELDS + tuple(_SETTINGS_NUMBER_FIELDS)
    + _SETTINGS_STRING_FIELDS + ("print_size",)))
_SETTINGS_SECRET_NAMES = frozenset({
    "ETSY_EMAIL", "ETSY_PASSWORD", "GROQ_API_KEY",
    "OPENROUTER_API_KEY", "POLLINATIONS_API_KEY", "ETSY_API_KEY",
    "ETSY_SHARED_SECRET", "CLOUDFLARE_ACCOUNT_ID",
    "CLOUDFLARE_API_TOKEN", "email", "password",
})


class _SettingsForm(dict):
    """Formulář pro apply_settings: dict + getlist (print_size)."""

    def getlist(self, name):
        value = self.get(name)
        if isinstance(value, list):
            return value
        return [value] if value not in (None, "") else []


def _cfg_section(cfg: dict, name: str) -> dict:
    section = cfg.get(name)
    return section if isinstance(section, dict) else {}


def _settings_form_current(cfg: dict, include_openrouter: bool) -> _SettingsForm:
    """Úplný formulář ze současného nastavení (částečný by mazal hodnoty).

    apply_settings je formulářová funkce GUI: chybějící pole cest,
    upscaleru, print sizes a checkboxů bere jako „vyčistit/vypnout“.
    MCP proto vždy posílá úplný formulář složený ze současných
    hodnot a přepíše jen pole, o která klient požádal. Tajná pole
    ve formuláři nejsou vůbec, takže se nemění.
    """
    from gui import core

    prices = _cfg_section(cfg, "prices")
    groq = _cfg_section(cfg, "groq")
    openrouter = _cfg_section(cfg, "openrouter")
    image = _cfg_section(cfg, "image")
    research = _cfg_section(cfg, "research")
    cloudflare = _cfg_section(cfg, "cloudflare")
    fx = research.get("fx_to_eur")
    fx = fx if isinstance(fx, dict) else {}
    paths = _cfg_section(cfg, "paths")
    env = core.read_env(core.ENV_PATH)

    def text(value) -> str:
        return "" if value is None else str(value)

    def expected_hash(suffix: str) -> str:
        expected = image.get("upscaler_expected_sha256")
        if not isinstance(expected, dict):
            return ""
        model = text(image.get("upscaler_model")) or "realesrgan-x4plus"
        return text(expected.get(suffix) or expected.get(model + suffix))

    form = _SettingsForm({
        "price_single": text(prices.get("single")),
        "price_bundle": text(prices.get("bundle")),
        "delay_min": text(cfg.get("delay_min")),
        "delay_max": text(cfg.get("delay_max")),
        "max_products_per_hour": text(cfg.get("max_products_per_hour")),
        "groq_model": text(groq.get("model")),
        "groq_timeout": text(groq.get("timeout")),
        "groq_max_retries": text(groq.get("max_retries")),
        "image_width": text(image.get("width")),
        "image_height": text(image.get("height")),
        "image_upscaler": text(image.get("upscaler")),
        "image_upscaler_model": text(image.get("upscaler_model")),
        "image_upscaler_path": text(image.get("upscaler_path")),
        "image_upscaler_timeout": text(image.get("upscaler_timeout")),
        "image_upscaler_gpu": text(image.get("upscaler_gpu")),
        "image_upscaler_expected_param_sha256": expected_hash(".param"),
        "image_upscaler_expected_bin_sha256": expected_hash(".bin"),
        "image_upscaler_license_proof_path": text(
            image.get("upscaler_license_proof_path")),
        "research_min_price": text(research.get("min_price")),
        "research_max_price": text(research.get("max_price")),
        "research_candidates": text(research.get("candidates")),
        "cloudflare_daily_internal_cap_neurons": text(
            cloudflare.get("daily_internal_cap_neurons")),
        "cloudflare_timeout_seconds": text(
            cloudflare.get("timeout_seconds")),
        "cloudflare_max_attempts": text(
            cloudflare.get("max_attempts")),
        "etsy_url": text(cfg.get("etsy_url")),
        "headless": "on" if cfg.get("headless") else "",
        "auto_queue": "on" if cfg.get("auto_queue") else "",
        "mcp_health_present": "1",
        "mcp_health": "on" if cfg.get("mcp_health") else "",
        "print_size": list(core.print_sizes_settings(cfg)["selected"]),
    })
    for code in core.FX_CODES:
        form[f"research_fx_{code}"] = text(fx.get(code))
    for key, _label in core.PATH_FIELDS:
        form[f"paths__{key}"] = text(paths.get(key))
    for field in _SETTINGS_STRING_FIELDS:
        if field.startswith("env__"):
            form[field] = env.get(field[len("env__"):], "")
    if include_openrouter:
        # Výchozí enabled je True (super_robot); chybějící sekce se
        # bez dotyku klienta vůbec nezakládá.
        form["openrouter_enabled"] = (
            "on" if openrouter.get("enabled", True) else "")
        form["openrouter_model"] = text(openrouter.get("model"))
        form["openrouter_timeout"] = text(openrouter.get("timeout"))
    return form


def _normalize_settings_values(values: dict) -> dict:
    """Whitelist + typy; tajné/neznámé pole = ValueError (fail-closed)."""
    if not isinstance(values, dict) or not values:
        raise ValueError(
            "values musí být neprázdný objekt netajných voleb; "
            f"povolená pole: {', '.join(SETTINGS_ALLOWED_FIELDS)}")
    normalized: dict = {}
    for raw_key, value in values.items():
        key = str(raw_key).strip()
        bare = key.split("__", 1)[-1]
        if bare in _SETTINGS_SECRET_NAMES or any(
                mark in key.lower() for mark in
                ("password", "secret", "api_key", "token", "credential")):
            raise ValueError(
                f"Pole {key} je tajné/přihlašovací a přes MCP se "
                "nezapisuje (jen GUI Nastavení na notebooku). "
                f"Povolená pole: {', '.join(SETTINGS_ALLOWED_FIELDS)}")
        if key not in SETTINGS_ALLOWED_FIELDS:
            alias = f"env__{key}"
            if alias in SETTINGS_ALLOWED_FIELDS:
                key = alias
            else:
                raise ValueError(
                    f"Nepovolené pole nastavení: {key}. Povolená "
                    f"pole: {', '.join(SETTINGS_ALLOWED_FIELDS)}")
        if key in _SETTINGS_BOOL_FIELDS:
            if not isinstance(value, bool):
                raise ValueError(f"Pole {key} musí být true/false.")
            normalized[key] = value
        elif key == "print_size":
            if value is None:
                normalized[key] = []
            elif isinstance(value, (list, tuple)):
                normalized[key] = [str(item).strip() for item in value
                                   if str(item).strip()]
            else:
                raise ValueError(
                    "Pole print_size musí být seznam tokenů velikostí "
                    "(prázdný = výchozí sada).")
        elif key in _SETTINGS_NUMBER_FIELDS:
            if value is None or (isinstance(value, str)
                                 and not value.strip()):
                normalized[key] = None  # vyčistit na výchozí
                continue
            try:
                number = float(str(value).replace(",", "."))
            except (TypeError, ValueError):
                raise ValueError(
                    f"Pole {key} musí být číslo: {value!r}") from None
            minimum = _SETTINGS_NUMBER_FIELDS[key]
            fx_field = key.startswith("research_fx_")
            if not math.isfinite(number) or number < minimum or (
                    fx_field and number <= 0):
                raise ValueError(
                    f"Pole {key} musí být "
                    f"{'kladné' if fx_field else f'alespoň {minimum}'} "
                    f"(zadáno {number}).")
            cloudflare_max = {
                "cloudflare_daily_internal_cap_neurons": 10000,
                "cloudflare_timeout_seconds": 600,
                "cloudflare_max_attempts": 5,
            }.get(key)
            if cloudflare_max is not None and number > cloudflare_max:
                raise ValueError(
                    f"Pole {key} musí být nejvýše {cloudflare_max} "
                    f"(zadáno {number}).")
            normalized[key] = (int(number) if key in _SETTINGS_INT_FIELDS
                               else number)
        else:
            if value is None:
                normalized[key] = ""
            elif isinstance(value, (dict, list)):
                raise ValueError(f"Pole {key} musí být text.")
            else:
                normalized[key] = str(value).strip()
    return normalized


def _settings_old_value(form: _SettingsForm, key: str):
    raw = form.get(key)
    if key in _SETTINGS_BOOL_FIELDS:
        return raw == "on"
    if key == "print_size":
        return list(raw or [])
    return raw if raw not in (None, "") else None


@mcp_tool("settings_get")
def settings_get() -> dict:
    """Nastavení maskovaně: tajné hodnoty jen jako nastaveno/nenastaveno.

    Vrací i ``allowed_update_fields`` pro settings_update. Surový
    config.json se nevrací (mohl by obsahovat přihlašovací údaje
    z příkladu), jen whitelistované sekce a pole.
    """
    from gui import core

    view = core.settings_view()
    fields = []
    for field in view["fields"]:
        item = {"name": field["name"], "label": field["label"],
                "secret": field["secret"], "is_set": field["is_set"]}
        if field["secret"] or field["name"] == "env__ETSY_EMAIL":
            item["masked"] = field["masked"] or (
                "nastaveno" if field["is_set"] else "nenastaveno")
            item["value"] = ""
        else:
            item["value"] = field["value"]
        fields.append(item)
    cfg = core.read_config()

    def pick(section: str, keys: tuple) -> dict:
        data = _cfg_section(cfg, section)
        return {key: data[key] for key in keys if key in data}

    return {
        "fields": fields,
        "prices": pick("prices", ("single", "bundle")),
        "groq": pick("groq", ("model", "timeout", "max_retries")),
        "openrouter": pick("openrouter",
                           ("enabled", "model", "timeout")),
        "image": pick("image", ("width", "height", "upscaler",
                                "upscaler_model", "upscaler_path",
                                "upscaler_timeout", "upscaler_gpu",
                                "upscaler_expected_sha256",
                                "upscaler_license_proof_path")),
        "research": {
            **pick("research", ("min_price", "max_price", "candidates")),
            "fx_to_eur": _cfg_section(cfg, "research").get("fx_to_eur", {}),
        },
        "cloudflare": pick(
            "cloudflare",
            ("daily_internal_cap_neurons", "timeout_seconds",
             "max_attempts")),
        "paths": view["paths"],
        "delay_min": cfg.get("delay_min"),
        "delay_max": cfg.get("delay_max"),
        "max_products_per_hour": cfg.get("max_products_per_hour"),
        "etsy_url": cfg.get("etsy_url", ""),
        "headless": bool(cfg.get("headless", False)),
        "auto_queue": bool(cfg.get("auto_queue", False)),
        "mcp_health": bool(cfg.get("mcp_health", False)),
        "print_sizes": view["print_sizes"],
        "allowed_update_fields": list(SETTINGS_ALLOWED_FIELDS),
        "secret_fields_not_exposed": sorted(_SETTINGS_SECRET_NAMES),
    }


def _apply_settings_values(normalized: dict) -> dict:
    """Zapíše normalizované volby přes apply_settings + refresh cest."""
    from gui import core

    cfg = core.read_config()
    include_openrouter = (
        "openrouter" in cfg
        or any(key.startswith("openrouter_") for key in normalized))
    form = _settings_form_current(cfg, include_openrouter)
    diff = {key: {"old": _settings_old_value(form, key), "new": value}
            for key, value in normalized.items()}
    for key, value in normalized.items():
        if key in _SETTINGS_BOOL_FIELDS:
            form[key] = "on" if value else ""
            if key == "mcp_health":
                form["mcp_health_present"] = "1"
        elif key == "print_size":
            form[key] = list(value)
        elif value is None:
            form[key] = ""
        else:
            form[key] = str(value)
    errors = core.apply_settings(form)
    if errors:
        raise ValueError("Nastavení se neuložilo: " + "; ".join(errors))
    # Bod 102: cesty skladu/fronty/archivu se po zápisu sjednotí
    # v tomto procesu (apply_paths v apply_settings + refresh
    # super_robotu, je-li načtený).
    _refresh_paths()
    watchdog_note = ""
    if any(key in normalized for key in ("auto_queue", "mcp_health")):
        try:
            from gui import watchdog

            if watchdog.running():
                watchdog.restart()
            elif normalized.get("auto_queue") or normalized.get("mcp_health"):
                watchdog_note = (
                    "Watchdog běží v procesu GUI; zapnutí auto_queue/"
                    "mcp_health se projeví po restartu GUI, resp. po "
                    "uložení Nastavení v GUI.")
        except Exception:  # noqa: BLE001 - nastavení už je uložené
            logger.exception("settings_update: watchdog nelze restartovat")
    resolved = core.configured_paths(core.read_config())
    return {"diff": diff, "watchdog_note": watchdog_note,
            "effective_paths": {key: str(value)
                                for key, value in resolved.items()}}


@mcp_tool("settings_update")
def settings_update(values: dict, dry_run: bool = False,
                    idempotency_key: str = "") -> dict:
    """Zapíše jen netajné volby nastavení (whitelist, fail-closed).

    Pole jsou formulářová jména z apply_settings (price_single,
    groq_model, paths__warehouse, auto_queue, env__POLLINATIONS_MODEL
    apod.; seznam vrací settings_get). Pokus o zápis tajného klíče
    nebo neznámého pole se odmítne celý, nic se nezapíše. Hodnota
    null/prázdný text volbu vyčistí na výchozí. Cesty skladu se po
    zápisu obnoví podle bodu 102 bez restartu MCP.
    """
    normalized = _normalize_settings_values(values)
    if dry_run:
        from gui import core

        cfg = core.read_config()
        form = _settings_form_current(
            cfg, "openrouter" in cfg or any(
                key.startswith("openrouter_") for key in normalized))
        return {"dry_run": True, "action": "settings_update",
                "diff": {key: {"old": _settings_old_value(form, key),
                               "new": value}
                         for key, value in normalized.items()}}
    result = _apply_settings_values(normalized)
    return {"action": "settings_update", "updated": sorted(normalized),
            **result}


# ---------------------------------------------------------------------------
# CSV produkty (vstup Selenium uploaderu) a Etsy CSV export
# ---------------------------------------------------------------------------

def _normalize_csv_rows(rows, columns: list) -> list:
    if not isinstance(rows, (list, tuple)):
        raise ValueError(  # noqa: TRY004 - chyba nástroje, ne typu volání
            "rows musí být seznam objektů řádků CSV.")
    from gui import csvtools

    if len(rows) > csvtools.MAX_ROWS:
        raise ValueError(
            f"Řádků je {len(rows)}, maximum je {csvtools.MAX_ROWS}.")
    normalized = []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(  # noqa: TRY004 - chyba nástroje
                f"Řádek {index} není objekt sloupců.")
        unknown = sorted(set(row) - set(columns))
        if unknown:
            raise ValueError(
                f"Řádek {index} má nepovolené sloupce: "
                f"{', '.join(unknown)}. Povolené sloupce: "
                f"{', '.join(columns)}")
        clean = {column: str(row.get(column, "") or "")
                 .replace("\r\n", "\n").strip() for column in columns}
        clean["price"] = clean.get("price", "").replace(",", ".")
        if any(clean.values()):
            normalized.append(clean)
    return normalized


@mcp_tool("csv_products_get")
def csv_products_get() -> dict:
    """Řádky products.csv vč. validace a varování na chybějící soubory."""
    from gui import csvtools

    columns, rows = csvtools.read_rows()
    return {"path": str(csvtools.CSV_PATH), "columns": columns,
            "editable_columns": list(csvtools.EDIT_KEYS),
            "extra_columns": csvtools.extra_columns(columns),
            "count": len(rows), "rows": rows,
            "errors": csvtools.validate_rows(rows),
            "warnings": csvtools.image_warnings(rows)}


@mcp_tool("csv_products_save")
def csv_products_save(rows: list, columns: list[str] | None = None,
                      dry_run: bool = False,
                      idempotency_key: str = "") -> dict:
    """Přepíše products.csv řádky po validaci (jako GUI editor).

    Bez ``columns`` se zachovají sloupce současného souboru vč.
    extra sloupců; řádky s cizím sloupcem se odmítnou celé.
    Nevalidní řádky se neuloží (chyby vrací dry-run i ostrý běh).
    """
    from gui import csvtools

    current_columns, _current_rows = csvtools.read_rows()
    use_columns = [str(column).strip() for column in columns
                   if str(column).strip()] if columns else current_columns
    if not use_columns or len(set(use_columns)) != len(use_columns):
        raise ValueError("columns musí být neprázdný seznam bez duplicit.")
    missing_editable = [key for key in csvtools.EDIT_KEYS
                        if key not in use_columns]
    if missing_editable:
        raise ValueError(
            "columns musí obsahovat editovatelné sloupce: "
            + ", ".join(missing_editable))
    normalized = _normalize_csv_rows(rows, use_columns)
    errors = csvtools.validate_rows(normalized)
    warnings = csvtools.image_warnings(normalized)
    plan = {"action": "csv_products_save", "columns": use_columns,
            "count": len(normalized), "errors": errors,
            "warnings": warnings, "ready": not errors}
    if dry_run:
        plan["dry_run"] = True
        return plan
    if errors:
        raise ValueError(
            "products.csv se neuložilo, validace řádků: "
            + "; ".join(errors))
    csvtools.write_rows(use_columns, normalized)
    return {**plan, "saved": True, "path": str(csvtools.CSV_PATH)}


@mcp_tool("csv_import_warehouse")
def csv_import_warehouse(dry_run: bool = False,
                         idempotency_key: str = "") -> dict:
    """Doplní products.csv o produkty skladu, které v něm chybí.

    Duplicity se poznají podle titulku jako v GUI. dry_run jen
    spočítá, kolik řádků by přibylo, nic nezapisuje.
    """
    from gui import csvtools

    columns, rows = csvtools.read_rows()
    if dry_run:
        have = {" ".join(row.get("title", "").split()).lower()
                for row in rows if row.get("title")}
        warehouse_rows = csvtools.rows_from_warehouse()
        would_add = [row for row in warehouse_rows
                     if " ".join(row.get("title", "").split()).lower()
                     not in have]
        return {"dry_run": True, "action": "csv_import_warehouse",
                "existing": len(rows),
                "warehouse_total": len(warehouse_rows),
                "would_add": len(would_add),
                "titles": [row.get("title", "") for row in would_add]}
    added, warehouse_total = csvtools.append_warehouse_rows(columns, rows)
    _columns, after = csvtools.read_rows()
    return {"action": "csv_import_warehouse", "added": added,
            "warehouse_total": warehouse_total, "count": len(after),
            "errors": csvtools.validate_rows(after),
            "warnings": csvtools.image_warnings(after)}


@mcp_tool("csv_etsy_export")
def csv_etsy_export(dry_run: bool = False,
                    idempotency_key: str = "") -> dict:
    """Vygeneruje etsy_listings.csv z products.csv (state vždy draft).

    Přes src/fill_csv.py; stav je vynuceně draft (bod 94), CSV
    nikdy samo nepublikuje. Nevalidní products.csv se odmítne.
    """
    from gui import core, csvtools

    _columns, rows = csvtools.read_rows()
    errors = csvtools.validate_rows(rows)
    output = core.PROJECT_ROOT / "etsy_listings.csv"
    plan = {"action": "csv_etsy_export", "count": len(rows),
            "errors": errors, "output_path": str(output),
            "state": "draft", "ready": bool(rows) and not errors}
    if dry_run:
        plan["dry_run"] = True
        return plan
    if not rows:
        raise ValueError("products.csv neobsahuje žádné produkty.")
    if errors:
        raise ValueError(
            "Etsy CSV se negeneruje, products.csv má chyby: "
            + "; ".join(errors))
    from src.fill_csv import generate_etsy_csv

    generate_etsy_csv(rows, str(output))
    return {**plan, "saved": True}


# ---------------------------------------------------------------------------
# Migrace starých produktů, dashboard, print sizes, fallback log
# ---------------------------------------------------------------------------

def _migration_source(source: str):
    """Zdroj migrace uvnitř povolených kořenů (jako importy, bod 102)."""
    from automation import migrate_products

    raw = str(source or "").strip() or migrate_products.default_source()
    return _validate_allowed_path(raw, raw, "Zdrojová složka migrace")


@mcp_tool("migration_preview")
def migration_preview(source: str = "") -> dict:
    """Plán migrace starých produktů do skladu (jen čtení).

    Zdroj musí být uvnitř povolených kořenů (nastavení cest /
    ETSYBROWSER_ALLOWED_ROOTS), jinak se odmítne s návodem.
    """
    from automation import migrate_products
    from gui import core

    source_path = _migration_source(source)
    exists = source_path.is_dir()
    plan = migrate_products.plan_migration(str(source_path)) if exists else []
    return {"source": str(source_path), "exists": exists,
            "target_warehouse": str(core.WAREHOUSE_DIR),
            "total": len(plan),
            "to_migrate": sum(1 for item in plan
                              if not item["already_migrated"]),
            "already_migrated": sum(1 for item in plan
                                    if item["already_migrated"]),
            "plan": plan}


@mcp_tool("migration_start")
def migration_start(source: str = "", dry_run: bool = False,
                    idempotency_key: str = "") -> dict:
    """Spustí migraci starých produktů do skladu jako úlohu; vrací job_id.

    Cíl je sklad z nastavení GUI (bod 102), ne pevná cesta.
    Původní složky se nemění (kopíruje se), už migrované se
    přeskočí. dry_run vrátí plán bez spuštění úlohy.
    """
    preview = migration_preview(source)
    if not preview.ok:
        raise ValueError(preview.error or "Plán migrace nelze sestavit.")
    plan = preview.data
    if dry_run:
        return {"dry_run": True, "action": "migration_start", **plan}
    if not plan["exists"]:
        raise ValueError(
            f"Zdrojová složka migrace neexistuje: {plan['source']}")
    if not plan["to_migrate"]:
        raise ValueError(
            "Není co migrovat: ve zdrojové složce nejsou žádné "
            "dosud nezmigrované produkty.")
    from gui import core
    from src import jobs

    source_path = plan["source"]
    target = str(core.WAREHOUSE_DIR)

    def run() -> dict:
        from automation import migrate_products

        result = migrate_products.run_migration(
            source_path, target_dir=target, dry_run=False)
        migrated = result["singles"] + result["bundles"]
        if result["failed"] and not migrated:
            raise RuntimeError(
                f"Migrace selhala (přeskočeno {result['skipped']}, "
                f"selhalo {result['failed']}).")
        return result

    job = jobs.get_manager().submit(
        f"MCP: migrace starých produktů z {source_path}", run)
    return {"action": "migration_start", "job_id": job.id,
            "source": source_path, "target_warehouse": target,
            "to_migrate": plan["to_migrate"]}


@mcp_tool("dashboard")
def dashboard() -> dict:
    """Agregace dashboardu GUI: sklad, fronta, token, úlohy, watchdog.

    Stejná čísla jako stránka Přehled (gui.core.dashboard_data)
    plus souhrn úloh a stav watchdogu/fallbacku; bez tajemství.
    """
    from gui import core

    data = core.dashboard_data()
    jobs_summary = {"running": 0, "queued": 0, "stuck": 0, "active": 0}
    recent_jobs: list = []
    try:
        from src.jobs import get_manager

        manager = get_manager()
        recent_jobs = manager.list(limit=5)
        for job in manager.list(limit=100):
            status = job.get("status")
            if status in jobs_summary:
                jobs_summary[status] += 1
        jobs_summary["active"] = manager.active_count()
    except Exception:  # noqa: BLE001 - dashboard nesmí spadnout na úlohách
        logger.exception("dashboard: úlohy nelze přečíst")
    watchdog_info = {"auto_queue": bool(core.read_config().get("auto_queue")),
                     "mcp_health": bool(core.read_config().get("mcp_health")),
                     "running_in_this_process": False}
    try:
        report_path = core.PROJECT_ROOT / "data" / "sync_report.json"
        sync_report = json.loads(report_path.read_text(encoding="utf-8")) \
            if report_path.is_file() else None
        if not isinstance(sync_report, dict):
            sync_report = None
    except Exception:  # noqa: BLE001 - dashboard nesmí spadnout na reportu
        logger.exception("dashboard: sync report nelze přečíst")
        sync_report = None
    try:
        from gui import watchdog

        watchdog_info["running_in_this_process"] = watchdog.running()
    except Exception:  # noqa: BLE001
        logger.exception("dashboard: watchdog nelze přečíst")
    return {**data, "jobs": jobs_summary, "recent_jobs": recent_jobs,
            "watchdog": watchdog_info, "etsy_sync_report": sync_report,
            "selectors": _selectors_status(),
            "fallback": _fallback_summary()}


def _selectors_status() -> dict:
    from gui import csvtools

    return csvtools.selectors_status()


@mcp_tool("selectors_status")
def selectors_status() -> dict:
    """Stav zaznamenaných selektorů Selenium (kolik je vyplněných).

    Samotný Selector Recorder nástroj nemá (interaktivní
    prohlížeč na notebooku, zdokumentovaná výjimka); tohle je
    jeho čtecí protějšek.
    """
    return _selectors_status()


@mcp_tool("print_sizes_get")
def print_sizes_get() -> dict:
    """Katalog tiskových velikostí a vybraná vyráběná sada z configu."""
    from gui import core

    return core.print_sizes_settings(core.read_config())


@mcp_tool("print_sizes_update")
def print_sizes_update(selected: list[str], dry_run: bool = False,
                       idempotency_key: str = "") -> dict:
    """Nastaví vyráběné tiskové velikosti (tokeny z katalogu).

    Prázdný seznam = výchozí sada podle orientace. Neznámý token
    se odmítne celý. Zápis jde přes apply_settings (úplný
    formulář), takže ostatní nastavení se nemění.
    """
    from gui import core

    catalogue = core.print_sizes_settings(core.read_config())["catalogue"]
    valid = {row["token"] for row in catalogue}
    chosen = list(dict.fromkeys(
        str(item).strip() for item in (selected or []) if str(item).strip()))
    unknown = sorted(set(chosen) - valid)
    if unknown:
        raise ValueError(
            f"Neznámé tokeny tiskových velikostí: {', '.join(unknown)}. "
            f"Povolené: {', '.join(sorted(valid))}")
    if dry_run:
        current = core.print_sizes_settings(core.read_config())["selected"]
        return {"dry_run": True, "action": "print_sizes_update",
                "old": current, "new": chosen}
    result = _apply_settings_values({"print_size": chosen})
    return {"action": "print_sizes_update",
            "selected": print_sizes_get().data["selected"],
            "diff": result["diff"]}


def _fallback_log_path() -> Path:
    from gui import core

    return core.PROJECT_ROOT / "logs" / "selenium_fallback_usage.jsonl"


def _fallback_summary() -> dict:
    from src.fallback_log import fallback_usage_summary

    return fallback_usage_summary(_fallback_log_path())


@mcp_tool("fallback_log_list")
def fallback_log_list(limit: int = 50) -> dict:
    """Souhrn a poslední záznamy použití Selenium fallbacku (bod 60).

    Jen čas, akce a důvod; log neobsahuje přihlašovací údaje ani
    obsah produktů a nástroj z něj nic jiného nevrací.
    """
    limit = max(1, min(int(limit), 200))
    path = _fallback_log_path()
    entries: list = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8",
                                   errors="replace").splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                entries.append({
                    "timestamp": item.get("timestamp"),
                    "action": item.get("action"),
                    "reason": item.get("reason")})
    return {"summary": _fallback_summary(), "count": len(entries),
            "entries": entries[-limit:]}


# ---------------------------------------------------------------------------
# Selenium uploader (omezený fallback, jen drafty dle bodu 94)
# ---------------------------------------------------------------------------

def _selenium_precheck(headless: bool | None) -> dict:
    """Předkontrola CSV a configu uploaderu bez hodnot tajemství."""
    from gui import core, csvtools

    cfg = core.read_config()
    _columns, rows = csvtools.read_rows()
    blockers: list = []
    if not rows:
        blockers.append("products.csv neobsahuje žádné produkty")
    blockers.extend(csvtools.validate_rows(rows))
    warnings = csvtools.image_warnings(rows)
    if warnings:
        blockers.append(
            "chybějící obrázky/digitální soubory z CSV: "
            + "; ".join(warnings[:5]))
    if cfg.get("publish_listings"):
        blockers.append(
            "publish_listings=true je zakázáno: Selenium fallback "
            "ukládá jen koncepty (draft, bod 94); nastav false")
    env = core.read_env(core.ENV_PATH)
    creds = {
        "ETSY_EMAIL": bool(env.get("ETSY_EMAIL")
                           or os.environ.get("ETSY_EMAIL")
                           or cfg.get("email")),
        "ETSY_PASSWORD": bool(env.get("ETSY_PASSWORD")
                              or os.environ.get("ETSY_PASSWORD")
                              or cfg.get("password")),
    }
    missing = [key for key, present in creds.items() if not present]
    if missing:
        blockers.append(
            "chybí přihlašovací údaje uploaderu v lokálním .env/"
            f"configu na notebooku: {', '.join(missing)} "
            "(heslo se přes MCP nikdy neposílá)")
    # Duplicitní draft: titulek řádku už má evidovanou vazbu na Etsy.
    try:
        from gui import products as gui_products

        linked_titles = {
            " ".join(str(item.get("title", "")).split()).lower()
            for item in gui_products.list_products()
            if item.get("effective_listing_id")}
        for row in rows:
            title_key = " ".join(row.get("title", "").split()).lower()
            if title_key and title_key in linked_titles:
                blockers.append(
                    f"produkt „{row.get('title', '')}“ už má "
                    "evidovanou vazbu na Etsy; Selenium upload by "
                    "vytvořil duplicitní draft")
    except Exception:  # noqa: BLE001 - kontrola duplicit je navíc
        logger.exception("selenium precheck: sklad nelze přečíst")
    effective_headless = (bool(cfg.get("headless", False))
                          if headless is None else bool(headless))
    return {
        "rows": len(rows),
        "titles": [row.get("title", "") for row in rows],
        "headless": effective_headless,
        "credentials_configured": creds,
        "selectors": _selectors_status(),
        "fallback": _fallback_summary(),
        "blockers": blockers,
        "warnings": ([("režim bez okna neumí dokončit 2FA/captchu; "
                      "při výzvě Etsy upload selže")]
                     if effective_headless else []),
    }


@mcp_tool("selenium_uploader_start")
def selenium_uploader_start(headless: bool | None = None,
                            dry_run: bool = True,
                            confirm_token: str = "",
                            idempotency_key: str = "") -> dict:
    """Spustí Selenium upload z products.csv jako úlohu (jen drafty).

    Omezený fallback (bod 94): ukládá výhradně koncepty,
    publish_listings=true se odmítne už v předkontrole. dry_run
    (výchozí) vrátí plán a blokery (CSV, chybějící soubory,
    duplicitní tituly, chybějící lokální přihlašovací údaje).
    Heslo ani e-mail se přes MCP nikdy neposílají — uploader si
    je bere z lokálního .env/configu na notebooku a případné
    2FA/captchu majitel dokončí v okně prohlížeče (proto je
    výchozí viditelné okno dle configu).
    """
    precheck = _selenium_precheck(headless)
    plan = {"action": "selenium_uploader_start",
            "mode": "draft_only", **precheck,
            "ready": not precheck["blockers"]}
    if dry_run:
        plan["dry_run"] = True
        return plan
    if precheck["blockers"]:
        raise PermissionError(
            "Selenium upload odmítnut předkontrolou: "
            + "; ".join(precheck["blockers"]))
    from gui import tasks
    from src import jobs

    job = jobs.get_manager().submit(
        "MCP: Selenium upload na Etsy (jen drafty)",
        lambda: tasks.run_uploader(precheck["headless"]))
    return {**plan, "job_id": job.id}


# ---------------------------------------------------------------------------
# Registrace pro integraci (access.py / service_layer.py)
# ---------------------------------------------------------------------------

TOOLS_116: dict[str, Any] = {
    "etsy_update_listing": etsy_update_listing,
    "etsy_deactivate_listing": etsy_deactivate_listing,
    "etsy_listing_files": etsy_listing_files,
    "etsy_taxonomy": etsy_taxonomy,
    "etsy_test_connection": etsy_test_connection,
    "settings_get": settings_get,
    "settings_update": settings_update,
    "csv_products_get": csv_products_get,
    "csv_products_save": csv_products_save,
    "csv_import_warehouse": csv_import_warehouse,
    "csv_etsy_export": csv_etsy_export,
    "migration_preview": migration_preview,
    "migration_start": migration_start,
    "dashboard": dashboard,
    "print_sizes_get": print_sizes_get,
    "print_sizes_update": print_sizes_update,
    "fallback_log_list": fallback_log_list,
    "selectors_status": selectors_status,
    "selenium_uploader_start": selenium_uploader_start,
}

RISK_116: dict[str, str] = {
    "etsy_update_listing": "X",
    "etsy_deactivate_listing": "X",
    "etsy_listing_files": "R",
    "etsy_taxonomy": "R",
    "etsy_test_connection": "R",
    "settings_get": "R",
    "settings_update": "W",
    "csv_products_get": "R",
    "csv_products_save": "W",
    "csv_import_warehouse": "W",
    "csv_etsy_export": "W",
    "migration_preview": "R",
    "migration_start": "W",
    "dashboard": "R",
    "print_sizes_get": "R",
    "print_sizes_update": "W",
    "fallback_log_list": "R",
    "selectors_status": "R",
    "selenium_uploader_start": "X",
}

# Dvoufázové potvrzení: živé Etsy zápisy vč. Selenium fallbacku.
CONFIRM_116 = frozenset({
    "etsy_update_listing",
    "etsy_deactivate_listing",
    "selenium_uploader_start",
})

OPEN_WORLD_116 = frozenset({
    "etsy_update_listing",
    "etsy_deactivate_listing",
    "etsy_listing_files",
    "etsy_taxonomy",
    "etsy_test_connection",
    "selenium_uploader_start",
})
