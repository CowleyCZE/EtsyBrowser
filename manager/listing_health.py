"""Read-only health přehled evidovaných produktů a listingů (bod 134).

Výpočet čte jen lokální SQLite evidenci přes předané spojení: nic
nezapisuje, nevolá síť ani živé Etsy a žádné metriky nevymýšlí.
Chybějící tabulka, sloupec nebo hodnota se hlásí explicitně jako
``unknown`` (nikdy jako nula nebo „v pořádku“). Volitelné tabulky
(``traffic_analytics``, ``listing_api_snapshots``, ``fee_rates`` …)
a sloupce (``link_verified_at``, ``files_uploaded`` …) se zjišťují
přes ``PRAGMA table_info``, takže starší schéma výpočet neshodí.

Kontroluje se licence (přes :mod:`manager.publication`), delivery
URL a soubory, obrázky/finální soubory, vazba na Etsy a její ověření
(sync), stav draft/active, cena a existence sazeb poplatků,
návštěvnost/snapshoty a záloha. Delivery URL není v DB (žije
v ``listing_data.json`` produktu) a stav zálohy také ne, proto je
volající může předat parametry ``delivery_urls`` a ``backup_status``;
bez nich jsou tyto kontroly poctivě ``unknown``.

Výstup obsahuje prioritizované ``next_actions`` s důvodem a odkazem
na nástroj/GUI. Jsou to jen návrhy pro majitele — modul sám žádnou
akci neprovádí (``automatic_actions`` je vždy ``False``).
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections.abc import Mapping
from datetime import date

from manager import listing_snapshots

# Pořadí závažnosti; celkový stav je nejhorší z kontrol.
_STATUS_RANK = {"ok": 0, "unknown": 1, "attention": 2, "blocked": 3}
_FEE_TYPES = ("listing", "transaction", "payment_processing",
              "regulatory", "vat_on_fees")
_URL_RE = re.compile(r"^https?://\S+$")
_IMAGE_TYPES = {"marketing", "mockup", "image", "preview"}
_FINAL_TYPES = {"print", "delivery"}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in conn.execute(
            f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _query(conn: sqlite3.Connection, sql: str,
           params: tuple = ()) -> list[dict]:
    cursor = conn.execute(sql, params)
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row, strict=True))
            for row in cursor.fetchall()]


def _select(conn, table: str, wanted: tuple[str, ...], *,
            where: str = "", params: tuple = (),
            order: str = "") -> list[dict] | None:
    """Řádky tabulky; chybějící sloupce jako None, chybějící tabulka None."""
    columns = _columns(conn, table)
    if not columns:
        return None
    parts = [name if name in columns else f"NULL AS {name}"
             for name in wanted]
    sql = f"SELECT {', '.join(parts)} FROM {table}"
    if where:
        sql += f" WHERE {where}"
    if order:
        sql += f" ORDER BY {order}"
    try:
        return _query(conn, sql, params)
    except sqlite3.Error:
        return None


def _check(status: str, summary: str, details: dict | None = None,
           unknown: list[str] | None = None) -> dict:
    return {"status": status, "summary": summary,
            "details": details or {}, "unknown": unknown or []}


def _worst(statuses) -> str:
    return max(statuses, key=lambda s: _STATUS_RANK.get(s, 1),
               default="unknown")


def _action(priority: int, code: str, action: str, reason: str, *,
            tool: str | None = None, gui: str | None = None,
            product: dict | None = None,
            listing: dict | None = None) -> dict:
    return {
        "priority": priority,
        "code": code,
        "action": action,
        "reason": reason,
        "tool": tool,
        "gui": gui,
        "product_id": product.get("id") if product else None,
        "sku": product.get("sku") if product else None,
        "listing_id": listing.get("id") if listing else None,
        "etsy_listing_id": (listing.get("etsy_listing_id")
                            if listing else None),
        "automatic": False,
    }


# --- jednotlivé kontroly -------------------------------------------------

def _license_check(conn, product: dict) -> tuple[dict, dict | None]:
    if not _columns(conn, "licenses_assets"):
        check = _check(
            "unknown", "Tabulka licenses_assets chybí; licenci nelze "
            "ověřit.", unknown=["licenční evidence (chybí tabulka)"])
        return check, _action(
            2, "license_unknown",
            "Ověřit licenční evidenci produktu.",
            check["summary"], tool="manager_license_evidence_verify",
            gui="/manager", product=product)
    try:
        from manager import publication

        status = publication.license_evidence_status(conn, product["id"])
    except Exception as exc:  # noqa: BLE001 - health nesmí spadnout
        check = _check(
            "unknown", f"Licenční evidenci nelze ověřit: {exc}",
            unknown=["licenční evidence"])
        return check, _action(
            2, "license_unknown",
            "Ověřit licenční evidenci produktu.", check["summary"],
            tool="manager_license_evidence_verify", gui="/manager",
            product=product)
    details = {
        "complete": bool(status.get("complete")),
        "records": status.get("records"),
        "valid_records": status.get("valid_records"),
        "missing": status.get("missing") or [],
        "problems": status.get("problems") or [],
        "uncovered_assets": status.get("uncovered_assets") or [],
        "hash_coverage_complete":
            status.get("hash_coverage_complete"),
        "direct_generation_required":
            status.get("direct_generation_required"),
    }
    if details["complete"]:
        return _check("ok", "Licenční evidence je úplná.", details), None
    summary = ("Licenční evidence není úplná: "
               + ("; ".join(details["problems"])
                  or "chybí " + ", ".join(details["missing"])
                  or "bez platného dokladu"))
    return _check("blocked", summary, details), _action(
        1, "license_incomplete",
        "Doplnit licenční evidenci (doklad, povolené použití, vazba "
        "na assety); bez ní se nepublikuje.", summary,
        tool="manager_license_evidence_add", gui="/manager",
        product=product)


def _files_check(conn, product: dict) -> tuple[dict, list[dict], list[dict]]:
    rows = _select(conn, "product_files",
                   ("id", "file_name", "file_type", "path",
                    "size_bytes", "is_final"),
                   where="product_id = ?", params=(product["id"],),
                   order="path")
    if rows is None:
        check = _check(
            "unknown", "Tabulka product_files chybí; soubory nelze "
            "ověřit.", unknown=["soubory produktu (chybí tabulka)"])
        return check, [], [_action(
            2, "files_unknown", "Ověřit soubory produktu ve skladu.",
            check["summary"], tool="warehouse_health", gui="/",
            product=product)]
    counts: dict[str, int] = {}
    for row in rows:
        kind = str(row.get("file_type") or "other").strip().lower()
        counts[kind] = counts.get(kind, 0) + 1
    images = sum(n for kind, n in counts.items() if kind in _IMAGE_TYPES)
    finals = [row for row in rows if row.get("is_final")]
    delivery = counts.get("delivery", 0)
    details = {"total_files": len(rows), "by_type": counts,
               "images": images, "final_files": len(finals),
               "delivery_files": delivery}
    actions = []
    problems = []
    if not rows:
        problems.append("produkt nemá evidované žádné soubory")
    if images == 0:
        problems.append("chybí marketingové obrázky/mockupy")
        actions.append(_action(
            2, "images_missing",
            "Připravit marketingové obrázky/mockupy produktu.",
            "V product_files není žádný soubor typu marketing/mockup.",
            tool="product_media_list", gui="/", product=product))
    if not finals:
        problems.append("chybí finální soubory (is_final=1)")
        actions.append(_action(
            1, "final_files_missing",
            "Připravit a evidovat finální soubory produktu.",
            "V product_files není žádný finální soubor; není co "
            "dodat kupujícímu ani krýt licencí.",
            tool="warehouse_health", gui="/", product=product))
    if problems:
        return _check("blocked", "; ".join(problems) + ".",
                      details), rows, actions
    return _check("ok", f"Obrázky ({images}) i finální soubory "
                  f"({len(finals)}) jsou evidované.", details), rows, actions


def _delivery_check(product: dict, file_rows: list[dict],
                    delivery_urls: Mapping | None,
                    listings: list[dict]) -> tuple[dict, dict | None]:
    product_type = str(product.get("product_type") or "").strip().lower()
    is_bundle = product_type == "bundle" or str(
        product.get("sku") or "").endswith("-B")
    delivery_files = sum(
        1 for row in file_rows
        if str(row.get("file_type") or "").strip().lower() == "delivery")
    url = None
    url_known = False
    for source in (product, *listings):
        for key in ("delivery_url", "download_url"):
            if source.get(key):
                url, url_known = str(source[key]).strip(), True
    if delivery_urls is not None:
        for key in (product.get("id"), product.get("sku")):
            if key in delivery_urls:
                value = delivery_urls[key]
                url = str(value).strip() if value else None
                url_known = True
                break
    details = {"is_bundle": is_bundle, "delivery_files": delivery_files,
               "delivery_url": url, "delivery_url_known": url_known}
    if url_known and url and _URL_RE.match(url):
        return _check("ok", "Delivery URL je evidovaná a platná.",
                      details), None
    if url_known and url:
        summary = f"Delivery URL nemá platný tvar http(s)://…: {url!r}"
        return _check("blocked", summary, details), _action(
            1, "delivery_url_invalid",
            "Opravit delivery URL produktu.", summary,
            tool="product_delivery_url_set", gui="/", product=product)
    if is_bundle:
        if url_known:
            summary = ("Bundle nemá delivery URL; plné soubory nelze "
                       "kupujícímu doručit odkazem.")
            return _check("blocked", summary, details), _action(
                1, "delivery_url_missing",
                "Nahrát delivery ZIP a nastavit delivery URL bundlu.",
                summary, tool="product_delivery_url_set", gui="/",
                product=product)
        summary = ("Delivery URL není v DB (je v listing_data.json) "
                   "a volající ji nedodal; stav je neznámý.")
        return _check("unknown", summary, details,
                      unknown=["delivery URL bundlu"]), _action(
            2, "delivery_url_unknown",
            "Ověřit delivery URL bundlu ve skladu/GUI a předat ji "
            "health výpočtu.", summary, tool="warehouse_health",
            gui="/", product=product)
    if delivery_files:
        return _check(
            "ok", "Single má evidované delivery soubory; externí "
            "delivery URL není povinná.", details), None
    if url_known and not url:
        summary = "Produkt nemá delivery soubory ani delivery URL."
        return _check("blocked", summary, details), _action(
            1, "delivery_missing",
            "Připravit delivery soubory, nebo nastavit delivery URL.",
            summary, tool="product_delivery_url_set", gui="/",
            product=product)
    summary = ("Produkt nemá evidované delivery soubory a delivery "
               "URL není v DB; stav doručení je neznámý.")
    return _check("unknown", summary, details,
                  unknown=["delivery soubory/URL"]), _action(
        2, "delivery_unknown",
        "Ověřit delivery soubory/URL produktu ve skladu.",
        summary, tool="warehouse_health", gui="/", product=product)


def _fee_rates_check(conn, today: date) -> tuple[dict, dict | None]:
    rows = _select(conn, "fee_rates",
                   ("fee_type", "country", "rate_percent",
                    "fixed_amount", "currency", "valid_from",
                    "valid_to", "source"))
    if rows is None:
        check = _check(
            "unknown", "Tabulka fee_rates chybí; sazby poplatků nelze "
            "ověřit a žádné se nevymýšlí.",
            {"table_exists": False, "present_types": [],
             "missing_types": list(_FEE_TYPES)},
            unknown=["sazby poplatků (chybí tabulka fee_rates)"])
        return check, _action(
            2, "fee_rates_unknown",
            "Zapsat potvrzené sazby poplatků do fee_rates.",
            check["summary"], tool="manager_fee_rate_add",
            gui="/manager")
    present = set()
    for row in rows:
        valid_from = str(row.get("valid_from") or "")[:10]
        valid_to = str(row.get("valid_to") or "")[:10]
        if valid_from and valid_from > today.isoformat():
            continue
        if valid_to and valid_to < today.isoformat():
            continue
        if row.get("fee_type"):
            present.add(str(row["fee_type"]).strip())
    missing = [name for name in _FEE_TYPES if name not in present]
    details = {"table_exists": True,
               "present_types": sorted(present & set(_FEE_TYPES)),
               "missing_types": missing, "records": len(rows)}
    if missing:
        summary = ("V fee_rates chybí platné sazby: "
                   + ", ".join(missing)
                   + "; čistý výnos nelze spočítat.")
        return _check("attention", summary, details,
                      unknown=[f"sazba poplatku {name}"
                               for name in missing]), _action(
            2, "fee_rates_missing",
            "Doplnit chybějící potvrzené sazby poplatků se zdrojem.",
            summary, tool="manager_fee_rates_seed_cz", gui="/manager/health")
    return _check("ok", "Všechny povinné sazby poplatků jsou "
                  "v fee_rates evidované.", details), None


def _backup_check(backup_status: Mapping | None) -> tuple[dict, dict | None]:
    if backup_status is None:
        check = _check(
            "unknown", "Stav zálohy nebyl předán a v DB není; "
            "neznámý.", {"provided": False},
            unknown=["stav zálohy"])
        return check, _action(
            3, "backup_unknown",
            "Ověřit stav cloud zálohy a předat ho health výpočtu.",
            check["summary"], tool="manager_cloud_backup_status",
            gui="/manager/monitoring")
    status = dict(backup_status)
    last_success = status.get("last_success_at")
    last_error = str(status.get("last_error") or "").strip()
    details = {"provided": True,
               "last_success_at": last_success,
               "last_attempt_at": status.get("last_attempt_at"),
               "last_failure_at": status.get("last_failure_at"),
               "last_error": last_error or None,
               "last_bundle": status.get("last_bundle"),
               "last_restore_test_at":
                   status.get("last_restore_test_at")}
    if last_error:
        summary = f"Poslední záloha hlásí chybu: {last_error}"
        return _check("attention", summary, details), _action(
            2, "backup_error", "Vyřešit chybu zálohy a zálohu "
            "zopakovat.", summary,
            tool="manager_cloud_backup_status",
            gui="/manager/monitoring")
    if not last_success:
        summary = ("Stav zálohy byl předán, ale úspěšná záloha "
                   "(last_success_at) v něm chybí.")
        return _check("attention", summary, details,
                      unknown=["datum poslední úspěšné zálohy"]), _action(
            2, "backup_no_success",
            "Spustit/ověřit zálohu; úspěšná záloha není evidovaná.",
            summary, tool="manager_cloud_backup_status",
            gui="/manager/monitoring")
    return _check("ok", f"Poslední úspěšná záloha: {last_success}.",
                  details), None


def _traffic_check(conn, product: dict, listing: dict) -> dict:
    rows = _select(
        conn, "traffic_analytics",
        ("period_start", "period_end", "visits", "views", "favorites",
         "dimension", "etsy_listing_id", "source", "imported_at"),
        where="listing_id = ? OR (etsy_listing_id IS NOT NULL "
              "AND etsy_listing_id = ?)",
        params=(listing["id"], listing.get("etsy_listing_id")),
        order="period_end DESC, imported_at DESC")
    if rows is None:
        # Starší schéma bez etsy_listing_id/dimension: zkus jen listing_id.
        rows = _select(
            conn, "traffic_analytics",
            ("period_start", "period_end", "visits", "views",
             "favorites", "source", "imported_at"),
            where="listing_id = ?", params=(listing["id"],),
            order="period_end DESC, imported_at DESC")
    if rows is None:
        return _check(
            "unknown", "Tabulka traffic_analytics chybí; návštěvnost "
            "je neznámá.", {"table_exists": False},
            unknown=["návštěvnost (chybí tabulka traffic_analytics)"])
    listing_rows = [row for row in rows
                    if row.get("dimension") in (None, "listing",
                                                "listing_source")]
    if not listing_rows:
        return _check(
            "unknown", "Pro listing není importovaná návštěvnost.",
            {"table_exists": True, "records": 0},
            unknown=["návštěvnost listingu"])
    latest = listing_rows[0]
    details = {"table_exists": True, "records": len(listing_rows),
               "latest_period_start": latest.get("period_start"),
               "latest_period_end": latest.get("period_end"),
               "visits": latest.get("visits"),
               "views": latest.get("views"),
               "favorites": latest.get("favorites"),
               "source": latest.get("source")}
    unknown = [name for name in ("visits", "views", "favorites")
               if latest.get(name) is None]
    if unknown:
        return _check(
            "unknown", "Nejnovější návštěvnost má chybějící metriky: "
            + ", ".join(unknown) + ".", details,
            unknown=[f"návštěvnost: {name}" for name in unknown])
    return _check("ok", "Návštěvnost listingu je importovaná "
                  f"({details['latest_period_start']} – "
                  f"{details['latest_period_end']}).", details)


def _snapshot_check(conn, listing: dict) -> dict:
    if not _columns(conn, listing_snapshots.TABLE):
        return _check(
            "unknown", "Tabulka listing_api_snapshots chybí "
            "(migrace v14); denní čítače jsou neznámé.",
            {"table_exists": False},
            unknown=["denní snapshoty čítačů (chybí tabulka)"])
    if not listing.get("etsy_listing_id"):
        return _check(
            "unknown", "Listing nemá etsy_listing_id; snapshoty "
            "nelze přiřadit.", {"table_exists": True},
            unknown=["snapshoty listingu bez Etsy ID"])
    try:
        rows = listing_snapshots.list_snapshots(
            conn, listing["etsy_listing_id"])
        increments = listing_snapshots.compute_increments(rows)
    except Exception as exc:  # noqa: BLE001 - health nesmí spadnout
        return _check(
            "unknown", f"Snapshoty nelze přečíst: {exc}",
            {"table_exists": True}, unknown=["denní snapshoty čítačů"])
    if not rows:
        return _check(
            "unknown", "Pro listing zatím není žádný denní snapshot "
            "čítačů.", {"table_exists": True, "snapshots": 0},
            unknown=["denní snapshoty čítačů listingu"])
    latest = rows[-1]
    details = {"table_exists": True, "snapshots": len(rows),
               "latest_date": latest["snapshot_date"],
               "latest_views": latest["views"],
               "latest_num_favorers": latest["num_favorers"],
               "latest_increment": increments[-1] if increments else None}
    unknown = []
    if latest["views"] is None:
        unknown.append("views v posledním snapshotu")
    if latest["num_favorers"] is None:
        unknown.append("num_favorers v posledním snapshotu")
    if not increments:
        unknown.append("přírůstek čítačů (chybí srovnatelný předchozí "
                       "active snapshot)")
    elif increments[-1]["status"] != "ok":
        unknown.append(
            f"přírůstek čítačů ({increments[-1]['status']})")
    if unknown:
        return _check("unknown",
                      "Snapshoty existují, ale část hodnot je "
                      "neznámá: " + "; ".join(unknown) + ".",
                      details, unknown=unknown)
    return _check("ok", f"Denní snapshoty čítačů jsou evidované "
                  f"(poslední {latest['snapshot_date']}).", details)


def _listing_checks(conn, product: dict, listing: dict,
                    fee_check: dict) -> tuple[dict, list[dict]]:
    actions: list[dict] = []
    checks: dict[str, dict] = {}
    state = str(listing.get("state") or "").strip().lower() or None
    etsy_id = listing.get("etsy_listing_id")

    # Vazba na Etsy / ověření synchronizací.
    if not etsy_id:
        summary = ("Listing nemá etsy_listing_id; na Etsy zatím "
                   "neexistuje, nebo není spárovaný.")
        checks["link"] = _check(
            "attention" if state in ("draft", "active", "published")
            else "unknown", summary,
            {"etsy_listing_id": None, "link_verified": None},
            unknown=["vazba na Etsy"])
        actions.append(_action(
            3, "link_missing",
            "Vytvořit draft na Etsy, nebo listing spárovat "
            "synchronizací (jen se schválením majitele).", summary,
            tool="start_etsy_sync", gui="/etsy",
            product=product, listing=listing))
    elif listing.get("link_verified_at"):
        checks["link"] = _check(
            "ok", "Vazba na Etsy je ověřená "
            f"({listing.get('link_source') or 'neznámý zdroj'}, "
            f"{listing['link_verified_at']}).",
            {"etsy_listing_id": etsy_id, "link_verified": True,
             "link_source": listing.get("link_source"),
             "link_verified_at": listing["link_verified_at"],
             "url": listing.get("url")})
    elif "link_verified_at" not in _columns(conn, "listings"):
        summary = ("Schéma nemá link_verified_at; ověření vazby na "
                   "Etsy je neznámé.")
        checks["link"] = _check(
            "unknown", summary,
            {"etsy_listing_id": etsy_id, "link_verified": None},
            unknown=["ověření vazby na Etsy (chybí sloupec)"])
        actions.append(_action(
            3, "link_verification_unknown",
            "Ověřit vazbu listingu synchronizací s Etsy.", summary,
            tool="manager_listing_links_list", gui="/etsy",
            product=product, listing=listing))
    else:
        summary = ("etsy_listing_id je jen tvrzení lokálních metadat; "
                   "vazba není ověřená synchronizací/API.")
        checks["link"] = _check(
            "attention", summary,
            {"etsy_listing_id": etsy_id, "link_verified": False,
             "link_source": listing.get("link_source")},
            unknown=["ověřená vazba na Etsy"])
        actions.append(_action(
            2, "link_unverified",
            "Ověřit vazbu listingu synchronizací s Etsy; do té doby "
            "URL ani stav nebrat jako ověřené.", summary,
            tool="start_etsy_sync", gui="/etsy",
            product=product, listing=listing))

    # Stav draft/active.
    if state in ("active", "published"):
        checks["state"] = _check(
            "ok", f"Listing je {state} (publikovaný).",
            {"state": state, "published_at":
             listing.get("published_at")})
    elif state == "draft":
        checks["state"] = _check(
            "attention", "Listing je draft; není publikovaný.",
            {"state": state})
        actions.append(_action(
            3, "listing_draft",
            "Po splnění licence/souborů a schválení majitelem "
            "publikovat draft.", checks["state"]["summary"],
            tool="etsy_activate_listing", gui="/etsy",
            product=product, listing=listing))
    elif state:
        checks["state"] = _check(
            "attention", f"Listing má stav {state!r}; není aktivní.",
            {"state": state})
        actions.append(_action(
            3, "listing_not_active",
            "Zkontrolovat stav listingu na Etsy a v evidenci.",
            checks["state"]["summary"], tool="start_etsy_sync",
            gui="/etsy", product=product, listing=listing))
    else:
        checks["state"] = _check(
            "unknown", "Stav listingu v evidenci chybí.",
            {"state": None}, unknown=["stav listingu"])

    # Nahrané digitální soubory.
    files_uploaded = listing.get("files_uploaded")
    if files_uploaded:
        checks["files_uploaded"] = _check(
            "ok", "Digitální soubory jsou evidované jako nahrané "
            "na Etsy.", {"files_uploaded": True})
    elif files_uploaded is None:
        summary = ("files_uploaded není potvrzené (NULL/chybí "
                   "sloupec); nahrané soubory jsou neznámé.")
        checks["files_uploaded"] = _check(
            "unknown", summary, {"files_uploaded": None},
            unknown=["nahrané digitální soubory na Etsy"])
        if state in ("active", "published"):
            actions.append(_action(
                2, "files_uploaded_unknown",
                "Ověřit nahrané digitální soubory aktivního "
                "listingu.", summary, tool="etsy_listing_files",
                gui="/etsy", product=product, listing=listing))
    else:
        summary = "Digitální soubory nejsou nahrané na Etsy."
        checks["files_uploaded"] = _check(
            "blocked" if state in ("active", "published")
            else "attention", summary, {"files_uploaded": False})
        actions.append(_action(
            1 if state in ("active", "published") else 2,
            "files_not_uploaded",
            "Nahrát digitální soubory k listingu na Etsy.", summary,
            tool="etsy_listing_files", gui="/etsy",
            product=product, listing=listing))

    # Cena a poplatky (jen existence sazeb, žádný vymyšlený výnos).
    price = listing.get("price")
    try:
        price_value = float(price) if price is not None else None
    except (TypeError, ValueError):
        price_value = None
    currency = str(listing.get("currency") or "").strip() or None
    price_details = {"price": price_value, "currency": currency,
                     "fee_rates_status": fee_check["status"],
                     "fee_rates_missing":
                         fee_check["details"].get("missing_types")}
    if price_value is None or not math.isfinite(price_value) \
            or price_value < 0.2 or not currency:
        summary = (f"Chybí platná cena/měna listingu "
                   f"(cena: {price!r}, měna: {currency!r}).")
        checks["price_fees"] = _check(
            "blocked", summary, price_details,
            unknown=["platná cena listingu"] if price_value is None
            else [])
        actions.append(_action(
            2, "price_missing",
            "Nastavit platnou cenu a měnu listingu (změna ceny jen "
            "se schválením majitele).", summary,
            tool="manager_price_simulate", gui="/manager",
            product=product, listing=listing))
    elif fee_check["status"] != "ok":
        checks["price_fees"] = _check(
            fee_check["status"],
            f"Cena {price_value} {currency} je evidovaná, ale "
            + fee_check["summary"], price_details,
            unknown=list(fee_check["unknown"]))
    else:
        checks["price_fees"] = _check(
            "ok", f"Cena {price_value} {currency} i sazby poplatků "
            "jsou evidované.", price_details)

    checks["traffic"] = _traffic_check(conn, product, listing)
    if checks["traffic"]["status"] == "unknown" \
            and state in ("active", "published"):
        actions.append(_action(
            3, "traffic_unknown",
            "Importovat návštěvnost ze Shop Manager Stats.",
            checks["traffic"]["summary"],
            tool="manager_analytics_import_traffic",
            gui="/manager/analytics", product=product,
            listing=listing))
    checks["snapshots"] = _snapshot_check(conn, listing)
    if checks["snapshots"]["status"] == "unknown" \
            and state in ("active", "published"):
        actions.append(_action(
            3, "snapshots_unknown",
            "Zaznamenat denní snapshot čítačů aktivního listingu "
            "(views/num_favorers z Etsy API).",
            checks["snapshots"]["summary"], tool="manager_listing_api_snapshots_collect",
            gui="/manager/analytics", product=product,
            listing=listing))
    return checks, actions


# --- hlavní API -----------------------------------------------------------

def listing_health(conn: sqlite3.Connection, *,
                   backup_status: Mapping | None = None,
                   delivery_urls: Mapping | None = None,
                   product_id: int | None = None,
                   sku: str | None = None,
                   today: date | None = None) -> dict:
    """Health přehled evidovaných produktů/listingů z lokální DB.

    Volitelně omezí na jeden produkt (``product_id``/``sku``).
    ``backup_status`` je slovník stavu zálohy (např. z
    ``manager.cloud_backup_sync.backup_status``) a ``delivery_urls``
    mapování ``product_id|sku -> URL|None``; bez nich jsou záloha a
    delivery URL explicitně neznámé. Nic nezapisuje a žádné akce
    sám neprovádí.
    """
    today = today or date.today()
    fee_check, fee_action = _fee_rates_check(conn, today)
    backup_check, backup_action = _backup_check(backup_status)
    global_actions = [a for a in (fee_action, backup_action) if a]
    global_unknown: list[str] = []
    for check in (fee_check, backup_check):
        global_unknown.extend(check["unknown"])

    products = _select(
        conn, "products",
        ("id", "sku", "name", "product_type", "production_status",
         "product_folder_path", "evidence_profile",
         "delivery_url", "download_url"),
        order="sku")
    if products is None:
        unknown = ["produkty (chybí tabulka products)"]
        return {
            "status": "unknown", "automatic_actions": False,
            "source": "local_db_only",
            "summary": {"products": 0, "listings": 0,
                        "by_status": {}},
            "fee_rates": fee_check, "backup": backup_check,
            "products": [],
            "next_actions": sorted(
                global_actions + [_action(
                    1, "products_table_missing",
                    "Zkontrolovat databázi řídicí vrstvy a migrace.",
                    "Tabulka products v DB chybí; health nelze "
                    "spočítat.", tool="manager_overview",
                    gui="/manager")],
                key=lambda a: (a["priority"], a["code"])),
            "unknown": unknown + global_unknown,
        }
    if product_id is not None:
        products = [p for p in products if p["id"] == product_id]
    if sku is not None:
        products = [p for p in products if p.get("sku") == sku]

    listings_all = _select(
        conn, "listings",
        ("id", "product_id", "etsy_listing_id", "url", "title",
         "price", "currency", "state", "published_at",
         "link_verified_at", "link_source", "files_uploaded",
         "delivery_url", "download_url"),
        order="id")
    listings_known = listings_all is not None
    listings_by_product: dict[int, list[dict]] = {}
    for listing in listings_all or []:
        listings_by_product.setdefault(
            listing.get("product_id"), []).append(listing)

    product_reports = []
    all_actions = list(global_actions)
    for product in products:
        actions: list[dict] = []
        license_check, license_action = _license_check(conn, product)
        if license_action:
            actions.append(license_action)
        files_check, file_rows, file_actions = _files_check(conn, product)
        actions.extend(file_actions)
        product_listings = listings_by_product.get(product["id"], [])
        delivery_check, delivery_action = _delivery_check(
            product, file_rows, delivery_urls, product_listings)
        if delivery_action:
            actions.append(delivery_action)

        listing_reports = []
        if not listings_known:
            listing_check = _check(
                "unknown", "Tabulka listings chybí; listingy nelze "
                "ověřit.", unknown=["listingy (chybí tabulka)"])
            actions.append(_action(
                2, "listings_unknown",
                "Zkontrolovat databázi řídicí vrstvy a migrace.",
                listing_check["summary"], tool="manager_overview",
                gui="/manager", product=product))
        elif not product_listings:
            listing_check = _check(
                "attention", "Produkt nemá evidovaný žádný listing.",
                {"listings": 0}, unknown=["listing produktu"])
            actions.append(_action(
                3, "listing_missing",
                "Vytvořit evidovaný listing/draft produktu (jen se "
                "schválením majitele).", listing_check["summary"],
                tool="start_etsy_draft", gui="/etsy", product=product))
        else:
            listing_check = None
        for listing in product_listings:
            checks, listing_actions = _listing_checks(
                conn, product, listing, fee_check)
            actions.extend(listing_actions)
            listing_unknown = sorted({
                item for check in checks.values()
                for item in check["unknown"]})
            listing_reports.append({
                "listing_id": listing["id"],
                "etsy_listing_id": listing.get("etsy_listing_id"),
                "title": listing.get("title"),
                "state": listing.get("state"),
                "price": listing.get("price"),
                "currency": listing.get("currency"),
                "status": _worst(
                    check["status"] for check in checks.values()),
                "checks": checks,
                "unknown": listing_unknown,
            })

        checks = {"license": license_check, "files": files_check,
                  "delivery": delivery_check}
        if listing_check is not None:
            checks["listings"] = listing_check
        statuses = [check["status"] for check in checks.values()]
        statuses += [report["status"] for report in listing_reports]
        unknown = sorted({
            item for check in checks.values()
            for item in check["unknown"]}
            | {item for report in listing_reports
               for item in report["unknown"]})
        actions.sort(key=lambda a: (a["priority"], a["code"]))
        all_actions.extend(actions)
        product_reports.append({
            "product_id": product["id"],
            "sku": product.get("sku"),
            "name": product.get("name"),
            "product_type": product.get("product_type"),
            "production_status": product.get("production_status"),
            "status": _worst(statuses),
            "checks": checks,
            "listings": listing_reports,
            "unknown": unknown,
            "next_actions": actions,
        })

    all_actions.sort(key=lambda a: (
        a["priority"], a["sku"] or "", a["code"]))
    by_status: dict[str, int] = {}
    for report in product_reports:
        by_status[report["status"]] = \
            by_status.get(report["status"], 0) + 1
    overall = _worst(
        [report["status"] for report in product_reports]
        + [fee_check["status"], backup_check["status"]]) \
        if product_reports else _worst(
            [fee_check["status"], backup_check["status"], "unknown"])
    unknown = sorted(set(global_unknown) | {
        item for report in product_reports for item in report["unknown"]})
    if not product_reports:
        unknown.append("žádný evidovaný produkt pro zadaný filtr")
    return {
        "status": overall,
        "automatic_actions": False,
        "source": "local_db_only",
        "summary": {
            "products": len(product_reports),
            "listings": sum(len(r["listings"])
                            for r in product_reports),
            "by_status": by_status,
            "next_actions": len(all_actions),
        },
        "fee_rates": fee_check,
        "backup": backup_check,
        "products": product_reports,
        "next_actions": all_actions,
        "unknown": unknown,
    }


def product_health(conn: sqlite3.Connection, product_id: int, *,
                   backup_status: Mapping | None = None,
                   delivery_urls: Mapping | None = None,
                   today: date | None = None) -> dict:
    """Health jednoho produktu; viz :func:`listing_health`."""
    return listing_health(
        conn, backup_status=backup_status,
        delivery_urls=delivery_urls, product_id=product_id,
        today=today)
