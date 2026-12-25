"""Operace s listingy nad Etsy v3: sekce, inventář, média, renew, FX (bod 142).

Modul je záměrně bez přímé závislosti na ``automation.etsy_api`` i na
MCP vrstvě: koordinátor ho napojí dvoufázově (dry-run plán → živé
provedení po ``confirm_token``) přes injektovatelný *fetcher* a
*client*:

- **fetcher** pro čtení a sekce: ``fetcher(method, path, params=None,
  data=None)`` vrací dict, ``(status, dict)`` nebo response-like objekt
  (``status_code`` + ``json()``). Adaptér na existující klient je
  triviální, např. ``lambda m, p, params=None, data=None:
  client._request(m, client.BASE_URL + p, params=params, data=data)``.
  Cesty jsou relativní k ``https://openapi.etsy.com/v3``.
- **client** pro živé zápisy inventáře/médií/renew: callable
  ``client(plan)`` nebo objekt s metodami. Existující ``EtsyClient``
  už umí ``upload_listing_image(listing_id, path, rank, sku=...)``,
  ``upload_listing_file(...)`` a ``update_listing_state(id, "active")``
  (renew); mazání/rerank obrázků a souborů a ``update_listing_inventory``
  zatím nemá — chybějící metoda se poctivě hlásí jako ``needs_owner``
  (``client_method_missing``), nikdy jako falešný úspěch. Koordinátor
  je doplní do ``EtsyClient`` podle endpointů v :data:`ENDPOINTS`.

Bezpečnostní model (fail-closed, shodný s body 95/116/135):

- Živý zápis proběhne jen při rozhodnutí ``allow`` z
  :func:`narrow_scope_decision`. Vstupem je ``policy_evaluation``
  z ``manager.autonomy.evaluate`` (dict s ``decision``/``reasons``/
  ``policy_version``), případně prostý řetězec rozhodnutí.
- Úzké bezpečné akce (rerank obrázku, přiřazení sekce, renew v rámci
  politiky) smí politika povolit sama. Destruktivní akce (mazání
  obrázku/souboru/sekce) politika sama **nikdy** nepovolí — vždy je
  potřeba výslovné schválení majitele (``owner_approved=True``, v MCP
  vrstvě admin scope + dvoufázové potvrzení).
- Bez politiky / při ``needs_owner`` se nic nevolá a operace se
  eviduje se stavem ``needs_owner``; při ``deny`` jako ``failed``
  s důvodem v detailu.
- Tajemství se do evidence ani chybových hlášek nedostanou: detail se
  sanitizuje (klíče token/secret/password/api_key/authorization se
  mažou, texty se zkracují).

Tabulky přidává migrace v15 koordinátora; doporučené DDL je
:data:`SCHEMA_V15_LISTING_OPS_SQL` (``IF NOT EXISTS``, lze použít
i přes :func:`ensure_schema` jako u ``manager.autonomy``).

FX kurz USD/EUR se bere z bezplatného zdroje bez klíče (ECB
eurofxref-daily.xml, záložně Frankfurter JSON). Kurz je evidovaný
v ``fx_rates`` se zdrojem a časem stažení; prošlý kurz se vždy
označuje ``stale`` a offline/chyba bez čerstvé cache vrací
``unknown`` s ``rate=None`` — starý kurz se nikdy nevydává za čerstvý
a žádný kurz se nevymýšlí.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path

# ---------------------------------------------------------------------------
# Konstanty a schéma v15
# ---------------------------------------------------------------------------

MEDIA_OPERATIONS = (
    "upload_image", "delete_image", "rerank_image",
    "upload_file", "delete_file",
)
MEDIA_STATUSES = ("planned", "completed", "failed", "needs_owner")
DECISIONS = ("allow", "deny", "needs_owner")

# Akce, které smí autonomní politika povolit sama (úzký scope).
NARROW_SAFE_ACTIONS = frozenset({
    "rerank_image", "assign_section", "section_assign",
    "assign_listing_section", "renew", "renew_listing",
})
# Akce vyžadující politiku allow nebo majitele (nedestruktivní zápisy).
POLICY_ACTIONS = frozenset({
    "upload_image", "upload_file", "create_section", "update_section",
    "update_inventory", "update_listing_inventory",
})
# Destruktivní akce: vždy jen majitel/admin, politika sama nestačí.
DESTRUCTIVE_ACTIONS = frozenset({
    "delete_image", "delete_file", "delete_section", "delete_media",
})

# Etsy v3 endpointy (relativně k https://openapi.etsy.com/v3).
# Rerank = uploadListingImage s listing_image_id + rank bez souboru.
ENDPOINTS = {
    "list_sections": "GET /application/shops/{shop_id}/sections",
    "create_section": "POST /application/shops/{shop_id}/sections",
    "update_section":
        "PUT /application/shops/{shop_id}/sections/{shop_section_id}",
    "delete_section":
        "DELETE /application/shops/{shop_id}/sections/{shop_section_id}",
    "assign_section":
        "PATCH /application/shops/{shop_id}/listings/{listing_id}"
        " (shop_section_id)",
    "get_inventory": "GET /application/listings/{listing_id}/inventory",
    "update_inventory": "PUT /application/listings/{listing_id}/inventory",
    "upload_image":
        "POST /application/shops/{shop_id}/listings/{listing_id}/images",
    "rerank_image":
        "POST /application/shops/{shop_id}/listings/{listing_id}/images"
        " (listing_image_id + rank, bez souboru)",
    "delete_image":
        "DELETE /application/shops/{shop_id}/listings/{listing_id}"
        "/images/{listing_image_id}",
    "upload_file":
        "POST /application/shops/{shop_id}/listings/{listing_id}/files",
    "delete_file":
        "DELETE /application/shops/{shop_id}/listings/{listing_id}"
        "/files/{listing_file_id}",
    "renew":
        "PATCH /application/shops/{shop_id}/listings/{listing_id}"
        " (state=active; účtuje se listing fee, prochází publikační"
        " bránou update_listing_state)",
}

MAX_IMAGE_RANK = 20       # Etsy povoluje max. 20 obrázků na listing
MAX_FILE_RANK = 5         # a max. 5 digitálních souborů
MAX_LISTING_FILE_BYTES = 20 * 1024 * 1024
MAX_SECTION_TITLE = 55
MAX_QUANTITY = 999
_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".gif"})

SCHEMA_V15_LISTING_OPS_SQL = """
CREATE TABLE IF NOT EXISTS fx_rates (
    id INTEGER PRIMARY KEY,
    base_currency TEXT NOT NULL CHECK (length(base_currency) = 3),
    quote_currency TEXT NOT NULL CHECK (length(quote_currency) = 3),
    rate REAL NOT NULL CHECK (rate > 0),
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    expires_at TEXT,
    raw_json_sanitized TEXT,
    UNIQUE (base_currency, quote_currency, fetched_at)
);
CREATE INDEX IF NOT EXISTS idx_fx_rates_pair_fetched
    ON fx_rates(base_currency, quote_currency, fetched_at DESC);
CREATE TABLE IF NOT EXISTS listing_media_operations (
    id INTEGER PRIMARY KEY,
    etsy_listing_id INTEGER NOT NULL CHECK (etsy_listing_id > 0),
    operation TEXT NOT NULL CHECK (operation IN (
        'upload_image', 'delete_image', 'rerank_image',
        'upload_file', 'delete_file')),
    target_id INTEGER CHECK (target_id IS NULL OR target_id > 0),
    rank INTEGER CHECK (rank IS NULL OR rank BETWEEN 1 AND 20),
    status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN (
        'planned', 'completed', 'failed', 'needs_owner')),
    policy_version INTEGER,
    idempotency_key TEXT UNIQUE,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_listing_media_ops_listing
    ON listing_media_operations(etsy_listing_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_listing_media_ops_status
    ON listing_media_operations(status, created_at DESC);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Vytvoří tabulky v15 (listing ops), pokud chybí.

    Hlavní cestou je migrace v15 koordinátora v ``manager.db``;
    tohle je pojistka pro samostatné použití modulu (jako autonomy).
    """
    conn.executescript(SCHEMA_V15_LISTING_OPS_SQL)
    conn.commit()


class ListingOpsError(RuntimeError):
    """Chyba fetcheru/Etsy odpovědi (bez tajemství v hlášce)."""

    def __init__(self, message: str, *, status: int | None = None):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Pomocné funkce: čas, validace, sanitizace, fetcher
# ---------------------------------------------------------------------------

def _moment(now=None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if isinstance(now, datetime):
        return now if now.tzinfo else now.replace(tzinfo=UTC)
    if isinstance(now, (int, float)) and not isinstance(now, bool):
        return datetime.fromtimestamp(now, tz=UTC)
    if isinstance(now, str):
        parsed = _parse_datetime(now)
        if parsed is not None:
            return parsed
    raise ValueError(f"Neplatný čas: {now!r}")


def _parse_datetime(value) -> datetime | None:
    """ISO text / unix timestamp / datetime → aware datetime, jinak None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if re.fullmatch(r"\d+(\.\d+)?", text):
            return _parse_datetime(float(text))
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(
            tzinfo=UTC)
    return None


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _positive_int(value, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} musí být kladné celé číslo.")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"{field} musí být kladné celé číslo: {value!r}") from None
    if isinstance(value, float) and value != number:
        raise ValueError(f"{field} musí být celé číslo: {value!r}")
    if number < 1:
        raise ValueError(f"{field} musí být alespoň 1 (zadáno {number}).")
    return number


_SECRET_KEY_RE = re.compile(
    r"token|secret|password|passwd|api[_-]?key|authorization|credential",
    re.IGNORECASE)
_SECRET_TEXT_RE = re.compile(
    r"(token|password|passwd|secret|api[_-]?key|credential)\s*[:=]\s*\S+"
    r"|bearer\s+\S+", re.IGNORECASE)


def _sanitize(value, *, _depth: int = 0):
    """Kopie hodnoty bez tajemství, s omezenou velikostí (evidence/chyby)."""
    if _depth > 6:
        return "…"
    if isinstance(value, dict):
        return {
            str(key): ("[redacted]" if _SECRET_KEY_RE.search(str(key))
                       else _sanitize(item, _depth=_depth + 1))
            for key, item in list(value.items())[:50]
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize(item, _depth=_depth + 1)
                for item in list(value)[:50]]
    if isinstance(value, str):
        return _SECRET_TEXT_RE.sub("[redacted]", value)[:500]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _sanitize(str(value), _depth=_depth + 1)


def _policy_decision(policy_evaluation) -> tuple[str | None, int | None]:
    """(decision, policy_version) z autonomy.evaluate výstupu / řetězce."""
    if policy_evaluation is None:
        return None, None
    if isinstance(policy_evaluation, str):
        decision = policy_evaluation.strip().lower()
        return (decision if decision in DECISIONS else None), None
    if isinstance(policy_evaluation, dict):
        decision = str(policy_evaluation.get("decision") or "").lower()
        version = policy_evaluation.get("policy_version")
        try:
            version = int(version) if version is not None else None
        except (TypeError, ValueError):
            version = None
        return (decision if decision in DECISIONS else None), version
    return None, None


def narrow_scope_decision(action: str, policy_evaluation=None,
                          owner_approved: bool = False) -> dict:
    """Rozhodne, zda úzká akce smí proběhnout automaticky.

    Vrací ``{decision, action, reason, reasons, destructive,
    requires_owner, policy_version}`` kde decision je
    ``allow``/``needs_owner``/``deny``:

    - destruktivní (delete image/file/section): bez výslovného
      schválení majitele vždy ``needs_owner`` — ani politika ``allow``
      nestačí; s ním ``allow``.
    - úzké bezpečné (rerank, přiřazení sekce, renew) a nedestruktivní
      zápisy (upload, create/update sekce, inventář): ``allow`` jen
      při politice ``allow`` nebo schválení majitele; politika
      ``deny`` znamená ``deny`` (majitelovo schválení ji přebíjí,
      protože majitel je nad politikou), chybějící/``needs_owner``
      politika znamená ``needs_owner``.
    - neznámá akce: ``deny`` (fail-closed; koordinátor musí akci
      nejdřív zařadit do některé z kategorií výše).
    """
    action = str(action or "").strip().lower()
    decision, version = _policy_decision(policy_evaluation)
    destructive = action in DESTRUCTIVE_ACTIONS

    def result(outcome: str, reason: str) -> dict:
        return {
            "decision": outcome, "action": action, "reason": reason,
            "reasons": [reason], "destructive": destructive,
            "requires_owner": outcome == "needs_owner",
            "policy_version": version,
        }

    if destructive:
        if owner_approved:
            return result("allow", "owner_approved_destructive_action")
        return result(
            "needs_owner",
            "destructive_action_requires_owner_or_admin_scope")
    if action not in NARROW_SAFE_ACTIONS and action not in POLICY_ACTIONS:
        return result("deny", "unknown_action_fail_closed")
    if owner_approved:
        return result("allow", "owner_approved")
    if decision == "allow":
        return result("allow", "policy_allows_narrow_action")
    if decision == "deny":
        return result("deny", "policy_denies_action")
    return result("needs_owner", "policy_decision_missing_or_needs_owner")


def _call_fetcher(fetcher, method: str, path: str, *,
                  params: dict | None = None,
                  data: dict | None = None) -> dict:
    """Zavolá injektovaný fetcher a normalizuje odpověď na dict.

    Podporuje callable ``fetcher(method, path, params=, data=)``
    i objekt s metodou ``request``/``get``/``post``/``put``/``delete``.
    Odpověď smí být dict, ``(status, dict)`` nebo response-like
    (``status_code`` + ``json()``). HTTP >= 400 a výjimka fetcheru
    se mění na :class:`ListingOpsError` se sanitizovanou hláškou.
    """
    if fetcher is None:
        raise ListingOpsError(
            "Chybí fetcher: koordinátor musí předat adaptér na "
            "EtsyClient (živé Etsy se z tohoto modulu přímo nevolá).")
    try:
        if callable(fetcher):
            raw = fetcher(method, path, params=params, data=data)
        else:
            handler = getattr(fetcher, "request", None) or getattr(
                fetcher, method.lower(), None)
            if handler is None:
                raise ListingOpsError(
                    "Fetcher nemá callable ani metodu request/"
                    f"{method.lower()}.")
            raw = handler(method, path, params=params, data=data) \
                if handler.__name__ == "request" else handler(
                    path, params=params, data=data)
    except ListingOpsError:
        raise
    except Exception as exc:
        raise ListingOpsError(
            f"Fetcher selhal pro {method} {path}: "
            f"{_sanitize(str(exc))}") from exc

    status = None
    payload = raw
    if isinstance(raw, tuple) and len(raw) == 2:
        status, payload = raw
    elif hasattr(raw, "status_code"):
        status = raw.status_code
        try:
            payload = raw.json()
        except Exception:  # noqa: BLE001 - tělo nemusí být JSON
            payload = {"text": _sanitize(getattr(raw, "text", ""))}
    if status is not None:
        try:
            status = int(status)
        except (TypeError, ValueError):
            status = None
    if status is not None and status >= 400:
        raise ListingOpsError(
            f"Etsy {method} {path} vrátilo HTTP {status}: "
            f"{_sanitize(payload)}", status=status)
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        return {"results": payload}
    return payload


def _results(payload: dict) -> list:
    results = payload.get("results")
    if isinstance(results, list):
        return results
    if isinstance(payload.get("result"), list):
        return payload["result"]
    return []


# ---------------------------------------------------------------------------
# Sekce obchodu (shop sections)
# ---------------------------------------------------------------------------

def _validate_section_title(title) -> str:
    text = str(title or "").strip()
    if not text:
        raise ValueError("Název sekce nesmí být prázdný.")
    if len(text) > MAX_SECTION_TITLE:
        raise ValueError(
            f"Název sekce má {len(text)} znaků, Etsy povoluje "
            f"max. {MAX_SECTION_TITLE}.")
    return text


def list_shop_sections(fetcher, shop_id) -> dict:
    """Sekce obchodu z Etsy (živé čtení přes fetcher).

    ``GET /application/shops/{shop_id}/sections``; vrací normalizované
    ``{shop_id, count, sections: [{shop_section_id, title, rank,
    active_listing_count}]}``.
    """
    shop = _positive_int(shop_id, "shop_id")
    payload = _call_fetcher(
        fetcher, "GET", f"/application/shops/{shop}/sections")
    sections = []
    for item in _results(payload):
        if not isinstance(item, dict):
            continue
        sections.append({
            "shop_section_id": item.get("shop_section_id"),
            "title": item.get("title"),
            "rank": item.get("rank"),
            "active_listing_count": item.get("active_listing_count"),
        })
    return {"shop_id": shop, "count": len(sections), "sections": sections}


def section_plan(action: str, shop_id, *, title=None, section_id=None,
                 listing_id=None) -> dict:
    """Plán operace se sekcí (dry-run; nic nevolá).

    Akce: ``create_section`` (title), ``update_section``
    (section_id + title), ``delete_section`` (section_id,
    destruktivní — provedení jen majitel/admin) a ``assign_section``
    (listing_id + section_id; úzká bezpečná akce přes PATCH
    ``shop_section_id``, stejné pole umí i ``EtsyClient.update_listing``).
    """
    action = str(action or "").strip().lower()
    shop = _positive_int(shop_id, "shop_id")
    if action == "create_section":
        return {
            "action": action, "shop_id": shop, "method": "POST",
            "path": f"/application/shops/{shop}/sections",
            "payload": {"title": _validate_section_title(title)},
            "destructive": False, "requires_owner": False,
            "endpoint": ENDPOINTS[action],
        }
    if action == "update_section":
        section = _positive_int(section_id, "section_id")
        return {
            "action": action, "shop_id": shop, "section_id": section,
            "method": "PUT",
            "path": f"/application/shops/{shop}/sections/{section}",
            "payload": {"title": _validate_section_title(title)},
            "destructive": False, "requires_owner": False,
            "endpoint": ENDPOINTS[action],
        }
    if action == "delete_section":
        section = _positive_int(section_id, "section_id")
        return {
            "action": action, "shop_id": shop, "section_id": section,
            "method": "DELETE",
            "path": f"/application/shops/{shop}/sections/{section}",
            "payload": {}, "destructive": True, "requires_owner": True,
            "endpoint": ENDPOINTS[action],
            "warnings": [
                ("Smazání sekce je destruktivní: listingy v ní sekci "
                 "ztratí. Provedení jen se schválením majitele/admin "
                 "scope, politika sama nestačí.")],
        }
    if action in ("assign_section", "section_assign",
                  "assign_listing_section"):
        section = _positive_int(section_id, "section_id")
        listing = _positive_int(listing_id, "listing_id")
        return {
            "action": "assign_section", "shop_id": shop,
            "section_id": section, "listing_id": listing,
            "method": "PATCH",
            "path": f"/application/shops/{shop}/listings/{listing}",
            "payload": {"shop_section_id": section},
            "destructive": False, "requires_owner": False,
            "endpoint": ENDPOINTS["assign_section"],
        }
    raise ValueError(
        f"Neznámá akce sekce: {action!r} (create_section, "
        "update_section, delete_section, assign_section).")


def execute_section_plan(fetcher, plan: dict, policy_evaluation=None,
                         owner_approved: bool = False) -> dict:
    """Provede plán sekce přes fetcher, jen při rozhodnutí ``allow``.

    Bez allow se fetcher vůbec nevolá a vrací se
    ``{executed: False, status: needs_owner|denied, decision, plan}``.
    """
    if not isinstance(plan, dict) or not plan.get("action"):
        raise ValueError("plan musí být dict ze section_plan().")
    decision = narrow_scope_decision(
        plan["action"], policy_evaluation,
        owner_approved=owner_approved)
    if decision["decision"] != "allow":
        return {
            "executed": False,
            "status": ("needs_owner"
                       if decision["decision"] == "needs_owner"
                       else "denied"),
            "decision": decision, "plan": plan,
        }
    payload = _call_fetcher(
        fetcher, plan["method"], plan["path"],
        data=plan.get("payload") or None)
    return {
        "executed": True, "status": "completed", "decision": decision,
        "plan": plan, "result": _sanitize(payload),
    }


# ---------------------------------------------------------------------------
# Inventář listingu (varianty / offerings)
# ---------------------------------------------------------------------------

def _normalize_price(value, field: str = "price") -> float:
    """Cena jako číslo nebo Etsy money dict {amount, divisor} → float."""
    if isinstance(value, dict):
        try:
            amount = float(value.get("amount"))
            divisor = float(value.get("divisor") or 100)
        except (TypeError, ValueError):
            raise ValueError(
                f"{field} není platný money objekt: {value!r}") from None
        if divisor == 0:
            raise ValueError(f"{field} má nulový divisor.")
        value = amount / divisor
    try:
        price = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} není číslo: {value!r}") from None
    if not math.isfinite(price) or price < 0.2:
        raise ValueError(
            f"{field} musí být alespoň 0.20 (zadáno {price}).")
    return round(price, 2)


def _normalize_offering(offering, index: int) -> dict:
    if not isinstance(offering, dict):
        raise ValueError(f"offerings[{index}] musí být objekt.")
    quantity = offering.get("quantity")
    if isinstance(quantity, bool):
        raise ValueError(f"offerings[{index}].quantity musí být celé číslo.")
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        raise ValueError(
            f"offerings[{index}].quantity není celé číslo: "
            f"{offering.get('quantity')!r}") from None
    if quantity < 0 or quantity > MAX_QUANTITY:
        raise ValueError(
            f"offerings[{index}].quantity musí být 0–{MAX_QUANTITY} "
            f"(zadáno {quantity}).")
    is_enabled = offering.get("is_enabled", True)
    if not isinstance(is_enabled, bool):
        raise ValueError(
            f"offerings[{index}].is_enabled musí být true/false.")
    normalized = {
        "price": _normalize_price(
            offering.get("price"), f"offerings[{index}].price"),
        "quantity": quantity,
        "is_enabled": is_enabled,
    }
    if offering.get("offering_id") is not None:
        normalized["offering_id"] = _positive_int(
            offering["offering_id"], f"offerings[{index}].offering_id")
    return normalized


def validate_inventory_products(products) -> list:
    """Zvaliduje a normalizuje ``products`` pro PUT inventory.

    Každý produkt musí mít neprázdná ``offerings`` (price >= 0.20,
    quantity 0–999, is_enabled bool); ``sku`` je volitelné (max. 32
    znaků), ``property_values`` volitelný seznam objektů
    s ``property_id`` a neprázdnými ``values``. Nevalidní vstup je
    ValueError s českým důvodem — na Etsy se nic neposílá.
    """
    if not isinstance(products, (list, tuple)) or not products:
        raise ValueError("products musí být neprázdný seznam produktů.")
    normalized = []
    for index, product in enumerate(products):
        if not isinstance(product, dict):
            raise ValueError(f"products[{index}] musí být objekt.")
        offerings = product.get("offerings")
        if not isinstance(offerings, (list, tuple)) or not offerings:
            raise ValueError(
                f"products[{index}].offerings musí být neprázdný seznam.")
        item: dict = {
            "offerings": [
                _normalize_offering(offering, pos)
                for pos, offering in enumerate(offerings)],
        }
        if product.get("product_id") is not None:
            item["product_id"] = _positive_int(
                product["product_id"], f"products[{index}].product_id")
        sku = product.get("sku")
        if sku is not None:
            sku = str(sku).strip()
            if len(sku) > 32:
                raise ValueError(
                    f"products[{index}].sku má víc než 32 znaků.")
            item["sku"] = sku
        property_values = product.get("property_values")
        if property_values is not None:
            if not isinstance(property_values, (list, tuple)):
                raise ValueError(
                    f"products[{index}].property_values musí být seznam.")
            values = []
            for pos, entry in enumerate(property_values):
                if not isinstance(entry, dict) or not entry.get("values"):
                    raise ValueError(
                        f"products[{index}].property_values[{pos}] musí "
                        "mít property_id a neprázdné values.")
                values.append({
                    "property_id": _positive_int(
                        entry.get("property_id"),
                        f"property_values[{pos}].property_id"),
                    "values": [str(v) for v in entry["values"]],
                })
            item["property_values"] = values
        normalized.append(item)
    return normalized


def get_listing_inventory(fetcher, listing_id) -> dict:
    """Inventář listingu z Etsy (živé čtení přes fetcher).

    ``GET /application/listings/{listing_id}/inventory``; ceny
    z money objektů se normalizují na float, chybějící hodnoty
    zůstávají None (neznámé, nikdy nula).
    """
    listing = _positive_int(listing_id, "listing_id")
    payload = _call_fetcher(
        fetcher, "GET", f"/application/listings/{listing}/inventory")
    products = []
    for product in payload.get("products") or []:
        if not isinstance(product, dict):
            continue
        offerings = []
        for offering in product.get("offerings") or []:
            if not isinstance(offering, dict):
                continue
            price = offering.get("price")
            try:
                price = (_normalize_price(price)
                         if price is not None else None)
            except ValueError:
                price = None
            currency = (price_currency(offering.get("price")))
            offerings.append({
                "offering_id": offering.get("offering_id"),
                "quantity": offering.get("quantity"),
                "is_enabled": offering.get("is_enabled"),
                "price": price, "currency_code": currency,
            })
        products.append({
            "product_id": product.get("product_id"),
            "sku": product.get("sku"),
            "is_deleted": product.get("is_deleted"),
            "property_values": product.get("property_values") or [],
            "offerings": offerings,
        })
    return {
        "listing_id": payload.get("listing_id", listing),
        "products": products,
        "price_on_property": payload.get("price_on_property") or [],
        "quantity_on_property": payload.get("quantity_on_property") or [],
        "sku_on_property": payload.get("sku_on_property") or [],
    }


def price_currency(value) -> str | None:
    if isinstance(value, dict):
        code = value.get("currency_code")
        return str(code) if code else None
    return None


def update_listing_inventory_plan(listing_id, products, *,
                                  price_on_property=None,
                                  quantity_on_property=None,
                                  sku_on_property=None) -> dict:
    """Plán PUT inventory (dry-run; nic nevolá).

    Validace přes :func:`validate_inventory_products`. Pozor:
    změna ceny v offerings je cenová změna — koordinátor ji musí
    navíc pustit přes bránu ``price_change`` (bod 59/116), tenhle
    plán ji sám neschvaluje, jen na to upozorní ve ``warnings``.
    """
    listing = _positive_int(listing_id, "listing_id")

    def property_list(value, field):
        if value is None:
            return []
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"{field} musí být seznam property_id.")
        return [_positive_int(item, field) for item in value]

    payload = {
        "products": validate_inventory_products(products),
        "price_on_property": property_list(
            price_on_property, "price_on_property"),
        "quantity_on_property": property_list(
            quantity_on_property, "quantity_on_property"),
        "sku_on_property": property_list(
            sku_on_property, "sku_on_property"),
    }
    return {
        "action": "update_inventory", "listing_id": listing,
        "method": "PUT",
        "path": f"/application/listings/{listing}/inventory",
        "payload": payload, "destructive": False,
        "requires_owner": False, "endpoint": ENDPOINTS["update_inventory"],
        "warnings": [
            ("Ceny v offerings jsou cenová změna: před živým PUT "
             "ověř bránu price_change pro přesné ceny (bod 59/116).")],
    }


def _client_call(client, plan: dict, method_names: tuple,
                 args: tuple, kwargs: dict):
    """Zavolá client callback/metodu; vrací (called, result, method).

    ``called=False`` znamená, že client žádnou použitelnou metodu
    nemá (koordinátor ji teprve doplní) — volající to eviduje jako
    needs_owner, ne jako úspěch.
    """
    if client is None:
        return False, None, None
    if callable(client):
        return True, client(plan), "callback"
    for name in method_names:
        method = getattr(client, name, None)
        if callable(method):
            return True, method(*args, **kwargs), name
    return False, None, None


def _call_succeeded(result) -> bool:
    if result is False:
        return False
    if isinstance(result, dict) and result.get("ok") is False:
        return False
    return result is not None


def execute_inventory_plan(plan: dict, client, policy_evaluation=None,
                           owner_approved: bool = False) -> dict:
    """Provede plán inventáře přes client callback, jen při ``allow``.

    Client smí být callable ``client(plan)`` nebo objekt
    s ``update_listing_inventory(listing_id, payload)`` (EtsyClient
    ji zatím nemá — pak ``needs_owner``/``client_method_missing``).
    Bez allow se client vůbec nevolá.
    """
    if not isinstance(plan, dict) or plan.get("action") != "update_inventory":
        raise ValueError(
            "plan musí být dict z update_listing_inventory_plan().")
    decision = narrow_scope_decision(
        "update_inventory", policy_evaluation,
        owner_approved=owner_approved)
    if decision["decision"] != "allow":
        return {
            "executed": False,
            "status": ("needs_owner"
                       if decision["decision"] == "needs_owner"
                       else "denied"),
            "decision": decision, "plan": plan,
        }
    called, result, method = _client_call(
        client, plan,
        ("update_listing_inventory", "put_listing_inventory"),
        (plan["listing_id"], plan["payload"]), {})
    if not called:
        return {
            "executed": False, "status": "needs_owner",
            "decision": decision, "plan": plan,
            "reason": "client_method_missing",
            "detail": "Client nemá update_listing_inventory; "
                      "koordinátor ji doplní podle ENDPOINTS.",
        }
    if not _call_succeeded(result):
        return {
            "executed": True, "status": "failed", "decision": decision,
            "plan": plan, "method": method,
            "result": _sanitize(result),
        }
    return {
        "executed": True, "status": "completed", "decision": decision,
        "plan": plan, "method": method, "result": _sanitize(result),
    }


# ---------------------------------------------------------------------------
# Média listingu (obrázky a digitální soubory)
# ---------------------------------------------------------------------------

def media_plan(operation: str, listing_id, *, target_id=None, rank=None,
               file_path=None, sku=None, shop_id=None) -> dict:
    """Plán mediální operace (dry-run; nic nevolá ani nezapisuje).

    - ``upload_image``: ``file_path`` (jpg/jpeg/png/gif), rank 1–20.
    - ``upload_file``: ``file_path``, rank 1–5; existující soubor
      nad 20 MB se odmítne hned v plánu (limit Etsy).
    - ``rerank_image``: ``target_id`` (listing_image_id) + rank 1–20.
    - ``delete_image``/``delete_file``: ``target_id`` povinné,
      destruktivní (provedení jen majitel/admin).

    Existence souboru se v plánu nevyžaduje (soubor může vzniknout
    až před provedením), eviduje se ``file_exists``; neexistující
    soubor při provedení selže v clientovi a operace se zapíše
    jako ``failed``.
    """
    operation = str(operation or "").strip().lower()
    if operation not in MEDIA_OPERATIONS:
        raise ValueError(
            f"Neznámá mediální operace: {operation!r} "
            f"(povolené: {', '.join(MEDIA_OPERATIONS)}).")
    listing = _positive_int(listing_id, "listing_id")
    shop = (_positive_int(shop_id, "shop_id")
            if shop_id is not None else None)
    shop_part = shop if shop is not None else "{shop_id}"
    plan: dict = {
        "action": operation, "operation": operation,
        "listing_id": listing, "etsy_listing_id": listing,
        "shop_id": shop, "target_id": None, "rank": None,
        "file_path": None, "sku": (str(sku).strip() if sku else None),
        "destructive": operation in DESTRUCTIVE_ACTIONS,
        "requires_owner": operation in DESTRUCTIVE_ACTIONS,
        "endpoint": ENDPOINTS[operation],
    }
    if operation in ("upload_image", "upload_file"):
        if target_id is not None:
            raise ValueError(f"{operation} nemá target_id.")
        if not file_path or not str(file_path).strip():
            raise ValueError(f"{operation} vyžaduje file_path.")
        path = Path(str(file_path))
        if not path.name or path.name in (".", ".."):
            raise ValueError(f"Neplatná cesta souboru: {file_path!r}")
        max_rank = (MAX_IMAGE_RANK if operation == "upload_image"
                    else MAX_FILE_RANK)
        plan["rank"] = (_positive_int(rank, "rank")
                        if rank is not None else 1)
        if plan["rank"] > max_rank:
            raise ValueError(
                f"rank pro {operation} musí být 1–{max_rank} "
                f"(zadáno {plan['rank']}).")
        if operation == "upload_image" and \
                path.suffix.lower() not in _IMAGE_EXTENSIONS:
            raise ValueError(
                "Obrázek pro Etsy musí být jpg/jpeg/png/gif "
                f"(zadáno {path.name}).")
        exists = path.is_file()
        if path.exists() and not exists:
            raise ValueError(f"{file_path} není soubor.")
        if exists and operation == "upload_file" and \
                path.stat().st_size > MAX_LISTING_FILE_BYTES:
            raise ValueError(
                f"Soubor {path.name} má přes 20 MB (limit Etsy).")
        plan["file_path"] = str(path)
        plan["file_name"] = path.name
        plan["file_exists"] = exists
        kind = "images" if operation == "upload_image" else "files"
        plan["method"] = "POST"
        plan["path"] = (f"/application/shops/{shop_part}"
                        f"/listings/{listing}/{kind}")
    elif operation == "rerank_image":
        if file_path is not None:
            raise ValueError("rerank_image nemá file_path.")
        plan["target_id"] = _positive_int(target_id, "target_id")
        plan["rank"] = _positive_int(rank, "rank")
        if plan["rank"] > MAX_IMAGE_RANK:
            raise ValueError(
                f"rank musí být 1–{MAX_IMAGE_RANK} "
                f"(zadáno {plan['rank']}).")
        plan["method"] = "POST"
        plan["path"] = (f"/application/shops/{shop_part}"
                        f"/listings/{listing}/images")
        plan["payload"] = {"listing_image_id": plan["target_id"],
                           "rank": plan["rank"]}
    else:  # delete_image / delete_file
        if file_path is not None or rank is not None:
            raise ValueError(f"{operation} nemá file_path ani rank.")
        plan["target_id"] = _positive_int(target_id, "target_id")
        kind = "images" if operation == "delete_image" else "files"
        plan["method"] = "DELETE"
        plan["path"] = (f"/application/shops/{shop_part}"
                        f"/listings/{listing}/{kind}/{plan['target_id']}")
        plan["warnings"] = [
            ("Mazání média je destruktivní a nevratné; provedení jen "
             "se schválením majitele/admin scope.")]
    return plan


def _media_row_dict(row) -> dict:
    detail = {}
    try:
        detail = json.loads(row["detail_json"] or "{}")
    except (TypeError, ValueError):
        detail = {}
    return {
        "id": row["id"], "etsy_listing_id": row["etsy_listing_id"],
        "operation": row["operation"], "target_id": row["target_id"],
        "rank": row["rank"], "status": row["status"],
        "policy_version": row["policy_version"],
        "idempotency_key": row["idempotency_key"],
        "detail": detail, "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _find_media_operation(conn, idempotency_key: str):
    row = conn.execute(
        "SELECT * FROM listing_media_operations "
        "WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
    return _media_row_dict(row) if row is not None else None


def _check_idempotent_replay(existing: dict, plan: dict) -> dict:
    same = (
        existing["operation"] == plan["operation"]
        and existing["etsy_listing_id"] == plan["listing_id"]
        and existing["target_id"] == plan.get("target_id")
        and existing["rank"] == plan.get("rank"))
    if not same:
        raise ValueError(
            "Idempotency konflikt: klíč už patří jiné mediální "
            f"operaci (#{existing['id']} {existing['operation']} "
            f"listing {existing['etsy_listing_id']}).")
    return {**existing, "idempotent_replay": True, "executed": False}


def _record_media_operation(conn, plan: dict, status: str, detail: dict,
                            *, policy_version=None,
                            idempotency_key=None, now=None) -> dict:
    moment = _iso(_moment(now))
    cursor = conn.execute(
        "INSERT INTO listing_media_operations "
        "(etsy_listing_id, operation, target_id, rank, status, "
        "policy_version, idempotency_key, detail_json, created_at, "
        "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (plan["listing_id"], plan["operation"], plan.get("target_id"),
         plan.get("rank"), status, policy_version,
         idempotency_key or None,
         json.dumps(_sanitize(detail), ensure_ascii=False),
         moment, moment))
    conn.commit()
    row = conn.execute(
        "SELECT * FROM listing_media_operations WHERE id = ?",
        (cursor.lastrowid,)).fetchone()
    return _media_row_dict(row)


def record_media_plan(conn, plan: dict, *, idempotency_key: str = "",
                      policy_evaluation=None, now=None) -> dict:
    """Zapíše plán jako ``planned`` (dry-run evidence pro MCP fázi 1).

    Stejný idempotency klíč + stejný plán vrací původní záznam
    (``idempotent_replay``), stejný klíč + jiný plán je ValueError.
    """
    if not isinstance(plan, dict) or plan.get("operation") \
            not in MEDIA_OPERATIONS:
        raise ValueError("plan musí být dict z media_plan().")
    ensure_schema(conn)
    key = str(idempotency_key or "").strip()
    if key:
        existing = _find_media_operation(conn, key)
        if existing is not None:
            return _check_idempotent_replay(existing, plan)
    _decision, version = _policy_decision(policy_evaluation)
    return _record_media_operation(
        conn, plan, "planned",
        {"plan": plan, "phase": "dry_run"},
        policy_version=version, idempotency_key=key or None, now=now)


def _execute_media_with_client(plan: dict, client):
    """(called, result, method) pro mediální operaci přes clienta.

    Pořadí metod: existující EtsyClient uploady (vč. sku brány
    bodu 95), pak delete/rerank metody, které koordinátor doplní.
    Callable client dostane celý plán.
    """
    operation = plan["operation"]
    listing = plan["listing_id"]
    if operation == "upload_image":
        kwargs = {"rank": plan["rank"]}
        if plan.get("sku"):
            kwargs["sku"] = plan["sku"]
        return _client_call(
            client, plan, ("upload_listing_image", "upload_image"),
            (listing, plan["file_path"]), kwargs)
    if operation == "upload_file":
        kwargs = {"rank": plan["rank"]}
        if plan.get("sku"):
            kwargs["sku"] = plan["sku"]
        return _client_call(
            client, plan, ("upload_listing_file", "upload_file"),
            (listing, plan["file_path"]), kwargs)
    if operation == "rerank_image":
        return _client_call(
            client, plan,
            ("rerank_listing_image", "update_listing_image_rank",
             "rerank_image"),
            (listing, plan["target_id"], plan["rank"]), {})
    if operation == "delete_image":
        return _client_call(
            client, plan, ("delete_listing_image", "delete_image"),
            (listing, plan["target_id"]), {})
    return _client_call(
        client, plan, ("delete_listing_file", "delete_file"),
        (listing, plan["target_id"]), {})


def execute_media_operation(conn, plan: dict, client,
                            policy_evaluation=None,
                            idempotency_key: str = "",
                            owner_approved: bool = False,
                            now=None) -> dict:
    """Provede mediální operaci a zaeviduje ji (jedna řádka na pokus).

    - Bez rozhodnutí ``allow`` (viz :func:`narrow_scope_decision`)
      se client nevolá; operace se zapíše jako ``needs_owner``
      (resp. ``failed`` při ``deny``) a vrátí se záznam.
    - Mazání vyžaduje ``owner_approved=True`` i při politice allow.
    - Chybějící metoda clienta → ``needs_owner``
      (``client_method_missing``), ne falešný úspěch.
    - Idempotence: stejný klíč + stejný plán vrací původní záznam
      bez opakovaného volání clienta; jiný plán se stejným klíčem
      je ValueError.
    - ``conn`` smí být None (bez evidence), pak se jen provede
      a vrátí výsledek bez ``id``.
    """
    if not isinstance(plan, dict) or plan.get("operation") \
            not in MEDIA_OPERATIONS:
        raise ValueError("plan musí být dict z media_plan().")
    key = str(idempotency_key or "").strip()
    if conn is not None:
        ensure_schema(conn)
        if key:
            existing = _find_media_operation(conn, key)
            if existing is not None and existing["status"] != "planned":
                return _check_idempotent_replay(existing, plan)
            if existing is not None:
                _check_idempotent_replay(existing, plan)
    decision = narrow_scope_decision(
        plan["operation"], policy_evaluation,
        owner_approved=owner_approved)

    def finish(status: str, detail: dict, *, executed: bool) -> dict:
        detail = {"plan": plan, "decision": decision, **detail}
        if conn is None:
            return {
                "id": None, "etsy_listing_id": plan["listing_id"],
                "operation": plan["operation"],
                "target_id": plan.get("target_id"),
                "rank": plan.get("rank"), "status": status,
                "policy_version": decision["policy_version"],
                "idempotency_key": key or None,
                "detail": _sanitize(detail), "executed": executed,
                "idempotent_replay": False,
            }
        # Plán z dry-run fáze se stejným klíčem se uzavře na místě,
        # nevzniká druhá řádka téže operace.
        if key:
            existing = _find_media_operation(conn, key)
            if existing is not None and existing["status"] == "planned":
                moment = _iso(_moment(now))
                conn.execute(
                    "UPDATE listing_media_operations SET status = ?, "
                    "policy_version = ?, detail_json = ?, "
                    "updated_at = ? WHERE id = ?",
                    (status, decision["policy_version"],
                     json.dumps(_sanitize(detail), ensure_ascii=False),
                     moment, existing["id"]))
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM listing_media_operations WHERE id = ?",
                    (existing["id"],)).fetchone()
                return {**_media_row_dict(row), "executed": executed,
                        "idempotent_replay": False}
        record = _record_media_operation(
            conn, plan, status, detail,
            policy_version=decision["policy_version"],
            idempotency_key=key or None, now=now)
        return {**record, "executed": executed,
                "idempotent_replay": False}

    if decision["decision"] != "allow":
        status = ("needs_owner" if decision["decision"] == "needs_owner"
                  else "failed")
        return finish(status, {"reason": decision["reason"]},
                      executed=False)
    try:
        called, result, method = _execute_media_with_client(plan, client)
    except Exception as exc:  # noqa: BLE001 - evidence selhání, ne pád
        return finish(
            "failed",
            {"reason": "client_error", "error": _sanitize(str(exc))},
            executed=True)
    if not called:
        return finish(
            "needs_owner",
            {"reason": "client_method_missing",
             "detail": f"Client nemá metodu pro {plan['operation']}; "
                       "koordinátor ji doplní podle ENDPOINTS."},
            executed=False)
    if not _call_succeeded(result):
        return finish(
            "failed",
            {"reason": "client_returned_failure", "method": method,
             "result": _sanitize(result)},
            executed=True)
    return finish(
        "completed", {"method": method, "result": _sanitize(result)},
        executed=True)


# ---------------------------------------------------------------------------
# Renew / expirace listingu
# ---------------------------------------------------------------------------

def renew_plan(listing: dict, now=None, policy: dict | None = None) -> dict:
    """Plán obnovení listingu podle expirace a stavu (dry-run).

    ``listing``: dict s ``etsy_listing_id``/``listing_id``, ``state``,
    expirací v ``ending_timestamp``/``ending_tsz``/``expires_at``/
    ``ending_at`` a ``should_auto_renew``. ``policy``: volitelně
    ``renew_within_days`` (výchozí 7), ``allow_auto_renew`` (bool)
    a/nebo ``policy_evaluation`` z autonomy.evaluate.

    Výsledek ``action``: ``none`` (není čas / Etsy auto-renew zapnuté /
    draft/inactive/sold_out), ``renew`` (aktivní, blíží se expirace,
    politika dovoluje), ``needs_owner`` (chybí politika, neznámá
    expirace, nebo expired — reaktivace účtuje listing fee a musí
    znovu projít publikační/licenční bránou, proto opatrně).
    Samotný plán nic neprovádí; provedení je
    :func:`execute_renew_plan`.
    """
    if not isinstance(listing, dict):
        raise ValueError("listing musí být dict.")
    listing_id = listing.get("etsy_listing_id") or listing.get("listing_id")
    listing_id = (_positive_int(listing_id, "listing_id")
                  if listing_id is not None else None)
    state = str(listing.get("state") or "").strip().lower() or None
    expiry_raw = None
    for field in ("ending_timestamp", "ending_tsz", "expires_at",
                  "ending_at", "expiry"):
        if listing.get(field) is not None:
            expiry_raw = listing[field]
            break
    expiry = _parse_datetime(expiry_raw)
    moment = _moment(now)
    policy = policy if isinstance(policy, dict) else {}
    try:
        within_days = float(policy.get("renew_within_days", 7))
    except (TypeError, ValueError):
        within_days = 7.0
    within_days = max(0.0, min(within_days, 120.0))
    auto_renew = listing.get("should_auto_renew")
    if isinstance(auto_renew, str):
        auto_renew = auto_renew.strip().lower() in ("true", "1", "yes")
    days_left = ((expiry - moment).total_seconds() / 86400.0
                 if expiry is not None else None)
    plan = {
        "action": "none", "listing_id": listing_id,
        "etsy_listing_id": listing_id, "state": state,
        "expires_at": _iso(expiry) if expiry else None,
        "days_until_expiry": (round(days_left, 3)
                              if days_left is not None else None),
        "should_auto_renew": (bool(auto_renew)
                              if auto_renew is not None else None),
        "renew_within_days": within_days,
        "endpoint": ENDPOINTS["renew"], "warnings": [], "blockers": [],
        "requires_owner": False,
    }
    if state in ("draft", "inactive", "sold_out"):
        plan["reason"] = f"state_{state}_not_renewed"
        plan["warnings"].append(
            f"Listing ve stavu {state} se neobnovuje: draft patří "
            "publikační bráně, inactive majitel skryl záměrně, "
            "sold_out potřebuje nejdřív množství.")
        return plan
    if state == "expired" or (state == "active" and days_left is not None
                              and days_left < 0):
        plan["action"] = "needs_owner"
        plan["reason"] = "expired_reactivation_needs_owner"
        plan["requires_owner"] = True
        plan["warnings"].append(
            "Expirovaný listing: reaktivace (state=active) účtuje "
            "nový listing fee a musí znovu projít licenční/"
            "publikační bránou; automaticky se neprovádí.")
        return plan
    if state != "active":
        plan["action"] = "needs_owner"
        plan["reason"] = "unknown_state"
        plan["requires_owner"] = True
        plan["blockers"].append(
            f"Neznámý stav listingu {state!r}; nejdřív synchronizace "
            "s Etsy.")
        return plan
    if expiry is None:
        plan["action"] = "needs_owner"
        plan["reason"] = "unknown_expiry"
        plan["requires_owner"] = True
        plan["blockers"].append(
            "Expirace listingu není známá (chybí ending_timestamp); "
            "renew se neplánuje naslepo.")
        return plan
    if days_left > within_days:
        plan["reason"] = "not_due"
        return plan
    if auto_renew:
        plan["reason"] = "auto_renew_enabled_on_etsy"
        plan["warnings"].append(
            "should_auto_renew je zapnuté: Etsy listing obnoví samo "
            "a zaúčtuje listing fee; jen sledovat.")
        return plan
    decision = narrow_scope_decision(
        "renew_listing", policy.get("policy_evaluation"))
    if policy.get("allow_auto_renew") is True or \
            decision["decision"] == "allow":
        plan["action"] = "renew"
        plan["reason"] = "expiry_within_policy_window"
    elif decision["decision"] == "deny":
        plan["action"] = "none"
        plan["reason"] = "policy_denies_renew"
    else:
        plan["action"] = "needs_owner"
        plan["reason"] = "expiry_within_window_policy_missing"
        plan["requires_owner"] = True
    return plan


def execute_renew_plan(plan: dict, client, policy_evaluation=None,
                       owner_approved: bool = False) -> dict:
    """Provede renew plán přes client callback, jen při ``allow``.

    Client: callable ``client(plan)``, ``renew_listing(listing_id)``,
    nebo existující ``update_listing_state(listing_id, "active")``
    (prochází publikační bránou EtsyClientu). Plán ``none`` se
    neprovádí; ``needs_owner`` (vč. expired) jen se schválením
    majitele. Bez allow se client nevolá.
    """
    if not isinstance(plan, dict) or "action" not in plan:
        raise ValueError("plan musí být dict z renew_plan().")
    if plan["action"] == "none":
        return {"executed": False, "status": "skipped", "plan": plan,
                "reason": plan.get("reason")}
    if plan.get("listing_id") is None:
        return {"executed": False, "status": "needs_owner",
                "plan": plan, "reason": "missing_listing_id"}
    # Expired/unknown plán politika sama nikdy nepřebije: reaktivace
    # účtuje listing fee a musí projít bránami, takže majitel vždy.
    # (Plán needs_owner jen kvůli chybějící politice naproti tomu
    # allow při provedení vyléčí — dvoufázové vyhodnocení.)
    if plan["action"] == "needs_owner" and not owner_approved and \
            plan.get("reason") in (
                "expired_reactivation_needs_owner", "unknown_state",
                "unknown_expiry"):
        return {"executed": False, "status": "needs_owner",
                "plan": plan, "reason": plan.get("reason")}
    decision = narrow_scope_decision(
        "renew_listing", policy_evaluation,
        owner_approved=owner_approved)
    if decision["decision"] != "allow":
        return {
            "executed": False,
            "status": ("needs_owner"
                       if decision["decision"] == "needs_owner"
                       else "denied"),
            "decision": decision, "plan": plan,
        }
    listing = plan["listing_id"]
    called, result, method = _client_call(
        client, plan, ("renew_listing",), (listing,), {})
    if not called and client is not None and not callable(client):
        state_method = getattr(client, "update_listing_state", None)
        if callable(state_method):
            called, result, method = (
                True, state_method(str(listing), "active"),
                "update_listing_state")
    if not called:
        return {"executed": False, "status": "needs_owner",
                "decision": decision, "plan": plan,
                "reason": "client_method_missing"}
    if not _call_succeeded(result):
        return {"executed": True, "status": "failed",
                "decision": decision, "plan": plan, "method": method,
                "result": _sanitize(result)}
    return {"executed": True, "status": "completed",
            "decision": decision, "plan": plan, "method": method,
            "result": _sanitize(result)}


# ---------------------------------------------------------------------------
# FX kurz USD/EUR (ECB / Frankfurter, bez klíče, s cache evidencí)
# ---------------------------------------------------------------------------

ECB_DAILY_URL = (
    "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml")
FRANKFURTER_URL = (
    "https://api.frankfurter.dev/v1/latest?from=EUR&to=USD")
FX_SOURCE_ECB = "ecb_eurofxref_daily"
FX_SOURCE_FRANKFURTER = "frankfurter"
FX_DEFAULT_TTL_HOURS = 24.0


def parse_ecb_xml(text) -> dict:
    """Parsuje ECB eurofxref-daily.xml → kurz EUR→USD + datum kurzu.

    ECB publikuje referenční kurz jako USD za 1 EUR v Cube
    ``currency="USD" rate="1.08..."`` uvnitř Cube s ``time``.
    """
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    try:
        root = ET.fromstring(str(text))
    except ET.ParseError as exc:
        raise ValueError(f"ECB XML nelze parsovat: {exc}") from exc
    rate_date = None
    rate = None
    for element in root.iter():
        if element.get("time"):
            rate_date = element.get("time")
        if element.get("currency") == "USD" and element.get("rate"):
            try:
                rate = float(element.get("rate"))
            except ValueError:
                rate = None
    if rate is None or not math.isfinite(rate) or rate <= 0:
        raise ValueError("ECB XML neobsahuje platný USD kurz.")
    return {"rate": rate, "rate_date": rate_date,
            "source": FX_SOURCE_ECB}


def parse_frankfurter_json(payload) -> dict:
    """Parsuje Frankfurter JSON ``{base, date, rates: {USD: ...}}``."""
    if isinstance(payload, (str, bytes)):
        try:
            payload = json.loads(payload)
        except ValueError as exc:
            raise ValueError(
                f"Frankfurter JSON nelze parsovat: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("Frankfurter odpověď není objekt.")
    rates = payload.get("rates") or {}
    try:
        rate = float(rates.get("USD"))
    except (TypeError, ValueError):
        raise ValueError(
            "Frankfurter odpověď neobsahuje platný USD kurz.") from None
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError("Frankfurter USD kurz není kladný.")
    return {"rate": rate, "rate_date": payload.get("date"),
            "source": FX_SOURCE_FRANKFURTER}


def _default_fx_fetcher(url: str) -> str:
    """Výchozí síťový fetcher (urllib, bez klíče); testy injektují mock."""
    import urllib.request

    request = urllib.request.Request(
        url, headers={"User-Agent": "EtsyBrowser listing_ops FX"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read().decode("utf-8", errors="replace")


def _fx_record(rate, *, source, fetched_at: datetime,
               ttl_hours: float, rate_date=None, status="ok",
               error=None) -> dict:
    expires = fetched_at + timedelta(hours=max(0.0, ttl_hours))
    return {
        "status": status,
        "base_currency": "EUR", "quote_currency": "USD",
        # rate = USD za 1 EUR (ECB reference); eur_per_usd je převrácená
        # hodnota pro přepočet USD poplatků na EUR.
        "rate": rate,
        "eur_per_usd": (round(1.0 / rate, 10) if rate else None),
        "source": source, "rate_date": rate_date,
        "fetched_at": _iso(fetched_at), "expires_at": _iso(expires),
        "stale": status == "stale", "error": error,
    }


def fetch_usd_eur_rate(fetcher=None, now=None,
                       ttl_hours: float = FX_DEFAULT_TTL_HOURS) -> dict:
    """Stáhne čerstvý kurz EUR→USD z bezplatného zdroje bez klíče.

    ``fetcher(url)`` je injektovatelný (testy mock XML/JSON, žádná
    síť); bez něj se použije urllib na ECB, při chybě Frankfurter.
    Odpověď fetcheru smí být text/bytes/dict/response-like; formát
    se pozná podle obsahu. Offline/chyba → ``status="unknown"``,
    ``rate=None`` a sanitizovaná chyba — kurz se nevymýšlí.
    """
    moment = _moment(now)
    fetch = fetcher or _default_fx_fetcher
    errors = []
    for url, parser in ((ECB_DAILY_URL, parse_ecb_xml),
                        (FRANKFURTER_URL, parse_frankfurter_json)):
        try:
            raw = fetch(url)
            if hasattr(raw, "status_code"):
                if int(raw.status_code) >= 400:
                    raise ValueError(f"HTTP {raw.status_code}")
                raw = (raw.text if hasattr(raw, "text")
                       else raw.json())
            parsed = parser(raw)
            return _fx_record(
                parsed["rate"], source=parsed["source"],
                fetched_at=moment, ttl_hours=ttl_hours,
                rate_date=parsed.get("rate_date"))
        except Exception as exc:  # noqa: BLE001 - záložní zdroj/unknown
            errors.append(f"{url.split('/')[2]}: {_sanitize(str(exc))}")
            if fetcher is not None and url == ECB_DAILY_URL:
                # Injektovaný fetcher může umět jen jeden formát;
                # druhý pokus je v pořádku, mock v testech rozhodne.
                continue
    return _fx_record(
        None, source=None, fetched_at=moment, ttl_hours=ttl_hours,
        status="unknown", error="; ".join(errors)[:500])


# Srozumitelnější alias: rate je USD za 1 EUR.
fetch_eur_usd_rate = fetch_usd_eur_rate


def store_fx(conn, record: dict) -> dict:
    """Uloží FX záznam do ``fx_rates`` (evidence zdroje a času).

    ``raw_json_sanitized`` drží jen sanitizovaný výtah (zdroj, datum
    kurzu, pár, kurz), ne surovou odpověď. Stejný pár + fetched_at
    řádek aktualizuje (UNIQUE), nevzniká duplicita. Záznam bez
    kurzu (unknown) se neukládá — ValueError.
    """
    if not isinstance(record, dict) or not record.get("rate"):
        raise ValueError("FX záznam bez kurzu se do cache neukládá.")
    ensure_schema(conn)
    base = str(record.get("base_currency") or "EUR").upper()
    quote = str(record.get("quote_currency") or "USD").upper()
    raw = json.dumps(_sanitize({
        "source": record.get("source"),
        "rate_date": record.get("rate_date"),
        "base_currency": base, "quote_currency": quote,
        "rate": record["rate"],
    }), ensure_ascii=False)
    conn.execute(
        "INSERT INTO fx_rates (base_currency, quote_currency, rate, "
        "source, fetched_at, expires_at, raw_json_sanitized) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (base_currency, quote_currency, fetched_at) "
        "DO UPDATE SET rate = excluded.rate, source = excluded.source, "
        "expires_at = excluded.expires_at, "
        "raw_json_sanitized = excluded.raw_json_sanitized",
        (base, quote, float(record["rate"]),
         str(record.get("source") or "unknown"),
         record["fetched_at"], record.get("expires_at"), raw))
    conn.commit()
    return get_cached_fx(conn, base, quote,
                         now=_parse_datetime(record["fetched_at"]))


def get_cached_fx(conn, base_currency: str = "EUR",
                  quote_currency: str = "USD", now=None) -> dict:
    """Nejnovější cache kurz páru; prošlý je vždy označený ``stale``.

    Bez záznamu vrací ``status="unknown"``, ``rate=None``. Čerstvost
    se řídí ``expires_at`` (fetched_at + TTL při uložení); starý
    kurz se nikdy nevrací jako čerstvý.
    """
    ensure_schema(conn)
    base = str(base_currency).upper()
    quote = str(quote_currency).upper()
    row = conn.execute(
        "SELECT * FROM fx_rates WHERE base_currency = ? "
        "AND quote_currency = ? ORDER BY fetched_at DESC, id DESC "
        "LIMIT 1", (base, quote)).fetchone()
    moment = _moment(now)
    if row is None:
        return {
            "status": "unknown", "base_currency": base,
            "quote_currency": quote, "rate": None, "eur_per_usd": None,
            "source": None, "rate_date": None, "fetched_at": None,
            "expires_at": None, "stale": False,
            "error": "fx_cache_empty",
        }
    fetched = _parse_datetime(row["fetched_at"])
    expires = _parse_datetime(row["expires_at"])
    if expires is None and fetched is not None:
        expires = fetched + timedelta(hours=FX_DEFAULT_TTL_HOURS)
    stale = expires is None or moment >= expires
    rate_date = None
    try:
        raw = json.loads(row["raw_json_sanitized"] or "{}")
        rate_date = raw.get("rate_date")
    except (TypeError, ValueError):
        rate_date = None
    record = _fx_record(
        float(row["rate"]), source=row["source"],
        fetched_at=fetched or moment, ttl_hours=0,
        rate_date=rate_date, status="stale" if stale else "ok")
    record["base_currency"] = base
    record["quote_currency"] = quote
    record["expires_at"] = _iso(expires) if expires else None
    record["stale"] = stale
    record["age_hours"] = (
        round((moment - fetched).total_seconds() / 3600.0, 3)
        if fetched is not None else None)
    return record


def get_usd_eur_rate(conn=None, fetcher=None, now=None,
                     ttl_hours: float = FX_DEFAULT_TTL_HOURS,
                     allow_stale: bool = True) -> dict:
    """Kurz EUR→USD: čerstvá cache → stažení+uložení → stale/unknown.

    Čerstvá cache se vrátí bez sítě. Jinak se stáhne nový kurz a
    uloží. Když stažení selže (offline), vrátí se prošlá cache
    výslovně jako ``status="stale"`` (jen při ``allow_stale``),
    jinak ``unknown`` s ``rate=None`` a stale záznamem v
    ``stale_cached`` pro informaci — nikdy jako čerstvý kurz.
    """
    moment = _moment(now)
    cached = get_cached_fx(conn, now=moment) if conn is not None else None
    if cached is not None and cached["status"] == "ok":
        return {**cached, "from_cache": True}
    fresh = fetch_usd_eur_rate(fetcher=fetcher, now=moment,
                               ttl_hours=ttl_hours)
    if fresh["status"] == "ok":
        if conn is not None:
            stored = store_fx(conn, fresh)
            return {**stored, "from_cache": False}
        return {**fresh, "from_cache": False}
    if cached is not None and cached.get("rate"):
        if allow_stale:
            return {**cached, "from_cache": True,
                    "error": fresh.get("error")}
        return {
            **fresh, "from_cache": False, "stale_cached": cached,
        }
    return {**fresh, "from_cache": False}
