"""Objednávky, recenze a účetní export z Etsy Open API v3 (bod 139).

Modul je samostatná vrstva nad novými tabulkami migrace v15
(:data:`SCHEMA_V15_ORDERS_SQL`; migraci do ``manager/db.py`` přidává
koordinátor). Nečte tajemství, sám nevolá síť a nikdy nic neodesílá
kupujícím: přístup k Etsy jde výhradně přes injektovatelný fetcher
``fetcher(endpoint, params) -> dict`` (koordinátor ho napojí na
``automation.etsy_api.EtsyClient``, který řeší token i obnovu), nebo
přímo přes objekt klienta s metodou ``_request``.

Zásady (stejné jako ``manager/analytics.py``):

- import je idempotentní upsert podle Etsy ID, opakovaný import
  aktualizuje a nevytváří duplicity,
- chybějící hodnota zůstává neznámá (``None``), nikdy se nedopočítává
  jako nula; poplatky se v účetnictví objeví jen, když jsou evidované,
- peníze se ukládají v minor units spolu s divisorem a měnou z Etsy
  Money objektu (``{amount, divisor, currency_code}``),
- osobní údaje (e-mail, adresa, telefon, platební údaje, zprávy) se
  do databáze nedostanou: ``raw_json_sanitized`` je maskovaný a jméno
  kupujícího se ukládá jen jako iniciály,
- navržené odpovědi u problémů jsou jen text k ručnímu schválení,
  modul je nikdy neodesílá.

Endpointy Etsy Open API v3 (relativní cesty, fetcher je doplní o
``https://openapi.etsy.com/v3``):

- ``GET /application/shops/{shop_id}/receipts`` (getShopReceipts,
  scope ``transactions_r``),
- ``GET /application/shops/{shop_id}/receipts/{receipt_id}/transactions``
  (getShopReceiptTransactions, scope ``transactions_r``),
- ``GET /application/shops/{shop_id}/reviews`` (getReviewsByShop).

Chyba oprávnění (401/403, chybějící scope) se hlásí jako
:class:`OrdersScopeError` s ``blocker`` popisem pro majitele; žádná
data se v takovém případě nevymýšlejí.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import time
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

# --- Schéma migrace v15 (koordinátor přidá do manager/db.py) ---

SCHEMA_V15_ORDERS_SQL = """
CREATE TABLE IF NOT EXISTS etsy_receipts (
    id INTEGER PRIMARY KEY,
    etsy_receipt_id INTEGER NOT NULL UNIQUE CHECK (etsy_receipt_id > 0),
    shop_id INTEGER,
    status TEXT,
    is_paid INTEGER CHECK (is_paid IS NULL OR is_paid IN (0, 1)),
    is_shipped INTEGER CHECK (is_shipped IS NULL OR is_shipped IN (0, 1)),
    buyer_user_id INTEGER,
    buyer_name_masked TEXT,
    currency TEXT,
    grandtotal_minor INTEGER,
    grandtotal_divisor INTEGER CHECK (
        grandtotal_divisor IS NULL OR grandtotal_divisor > 0),
    subtotal_minor INTEGER,
    subtotal_divisor INTEGER CHECK (
        subtotal_divisor IS NULL OR subtotal_divisor > 0),
    total_tax_minor INTEGER,
    total_tax_divisor INTEGER CHECK (
        total_tax_divisor IS NULL OR total_tax_divisor > 0),
    total_vat_minor INTEGER,
    total_vat_divisor INTEGER CHECK (
        total_vat_divisor IS NULL OR total_vat_divisor > 0),
    total_shipping_minor INTEGER,
    total_shipping_divisor INTEGER CHECK (
        total_shipping_divisor IS NULL OR total_shipping_divisor > 0),
    discount_minor INTEGER,
    discount_divisor INTEGER CHECK (
        discount_divisor IS NULL OR discount_divisor > 0),
    created_timestamp INTEGER,
    updated_timestamp INTEGER,
    raw_json_sanitized TEXT,
    imported_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_etsy_receipts_shop_created
    ON etsy_receipts(shop_id, created_timestamp);
CREATE INDEX IF NOT EXISTS idx_etsy_receipts_paid_shipped
    ON etsy_receipts(is_paid, is_shipped, created_timestamp);
CREATE TABLE IF NOT EXISTS etsy_receipt_transactions (
    id INTEGER PRIMARY KEY,
    etsy_transaction_id INTEGER NOT NULL UNIQUE
        CHECK (etsy_transaction_id > 0),
    receipt_id INTEGER REFERENCES etsy_receipts(id) ON DELETE SET NULL,
    etsy_listing_id INTEGER,
    sku TEXT,
    title TEXT,
    quantity INTEGER CHECK (quantity IS NULL OR quantity > 0),
    price_minor INTEGER,
    price_divisor INTEGER CHECK (price_divisor IS NULL OR price_divisor > 0),
    currency TEXT,
    created_timestamp INTEGER,
    raw_json_sanitized TEXT
);
CREATE INDEX IF NOT EXISTS idx_etsy_receipt_transactions_receipt
    ON etsy_receipt_transactions(receipt_id);
CREATE INDEX IF NOT EXISTS idx_etsy_receipt_transactions_listing
    ON etsy_receipt_transactions(etsy_listing_id);
CREATE TABLE IF NOT EXISTS etsy_reviews (
    id INTEGER PRIMARY KEY,
    etsy_review_id INTEGER UNIQUE CHECK (
        etsy_review_id IS NULL OR etsy_review_id > 0),
    shop_id INTEGER,
    etsy_listing_id INTEGER,
    rating INTEGER CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
    review_text TEXT,
    language TEXT,
    created_timestamp INTEGER,
    raw_json_sanitized TEXT,
    imported_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_etsy_reviews_shop_created
    ON etsy_reviews(shop_id, created_timestamp);
CREATE INDEX IF NOT EXISTS idx_etsy_reviews_listing_rating
    ON etsy_reviews(etsy_listing_id, rating);
CREATE TABLE IF NOT EXISTS order_issues (
    id INTEGER PRIMARY KEY,
    receipt_id INTEGER REFERENCES etsy_receipts(id) ON DELETE SET NULL,
    etsy_receipt_id INTEGER,
    issue_type TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'medium'
        CHECK (severity IN ('low', 'medium', 'high')),
    detail TEXT,
    suggested_reply TEXT,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'acknowledged', 'resolved')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (etsy_receipt_id, issue_type)
);
CREATE INDEX IF NOT EXISTS idx_order_issues_status
    ON order_issues(status, severity, created_at);
"""

RECEIPTS_ENDPOINT = "/application/shops/{shop_id}/receipts"
RECEIPT_TRANSACTIONS_ENDPOINT = (
    "/application/shops/{shop_id}/receipts/{receipt_id}/transactions")
REVIEWS_ENDPOINT = "/application/shops/{shop_id}/reviews"

ISSUE_PAID_UNSHIPPED = "paid_unshipped_digital"
ISSUE_MISSING_TRANSACTIONS = "missing_transactions"
ISSUE_REFUND = "refund_status"
ISSUE_CANCELLED = "cancelled_status"
ISSUE_LOW_REVIEW = "low_review"

_MASKED = "[masked]"
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# Dlouhá souvislá řada číslic (telefon/karta/účet) v volném textu.
_LONG_DIGITS_RE = re.compile(r"(?<!\d)(?:\+?\d[\s-]?){9,}\d(?!\d)")

_SENSITIVE_KEYS = frozenset({
    "email", "buyer_email", "seller_email", "payment_email", "name",
    "buyer_name", "first_line", "second_line", "address", "address1",
    "address2", "street", "city", "state", "zip", "zip_code",
    "postal_code", "phone", "telephone", "mobile", "payment_method",
    "payment_details", "card", "card_number", "iban", "bank_account",
    "gift_message", "message_from_buyer", "message_from_seller",
    "message_from_payment", "message", "ip_address",
})
_SENSITIVE_SUBSTRINGS = ("email", "phone", "password", "token", "secret",
                         "card_number", "iban")


class OrdersScopeError(RuntimeError):
    """Etsy odmítlo přístup (401/403 / chybějící scope).

    ``blocker`` je popis pro majitele, co je potřeba udělat (typicky
    znovu autorizovat aplikaci se scope ``transactions_r``).
    ``report`` nese částečný výsledek sběru před chybou, pokud nějaký
    vznikl; data se nikdy nedopočítávají.
    """

    def __init__(self, message, *, endpoint=None, status_code=None,
                 report=None):
        super().__init__(message)
        self.endpoint = endpoint
        self.status_code = status_code
        self.report = report
        self.blocker = (
            "Etsy API odmítlo čtení objednávek/recenzí"
            + (f" (HTTP {status_code})" if status_code else "")
            + (f" na {endpoint}" if endpoint else "")
            + ". Pravděpodobně chybí OAuth scope transactions_r nebo "
              "je token neplatný; je potřeba znovu autorizovat Etsy "
              "aplikaci (oauth/get_etsy_token.py) se scope "
              "transactions_r. Do té doby se objednávky neimportují "
              "a žádná data se nevymýšlejí.")


class OrdersFetchError(RuntimeError):
    """Fetcher selhal jinak než oprávněním (síť, 5xx, špatný tvar)."""

    def __init__(self, message, *, endpoint=None, status_code=None,
                 report=None):
        super().__init__(message)
        self.endpoint = endpoint
        self.status_code = status_code
        self.report = report


def ensure_orders_schema(conn: sqlite3.Connection) -> None:
    """Vytvoří tabulky v15, pokud chybí (idempotentní).

    Koordinátor totéž SQL přidá jako migraci v15 do ``manager/db.py``;
    ``IF NOT EXISTS`` zajistí, že se obě cesty nesrazí. Funkce modulu
    schéma samy zajišťují, aby šly používat i před nasazením migrace.
    """
    if conn.row_factory is None:
        conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_V15_ORDERS_SQL)


# --- Pomocné parsování ---

def _positive_int(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        return int(value) if value.is_integer() and value > 0 else None
    text = str(value).strip()
    return int(text) if text.isdigit() and int(text) > 0 else None


def _bool_or_none(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(bool(value)) if value in (0, 1) else None
    text = str(value).strip().lower()
    if text in ("true", "yes", "1"):
        return 1
    if text in ("false", "no", "0"):
        return 0
    return None


def _timestamp(value):
    """Epoch sekundy (UTC) z epoch čísla, ISO textu nebo datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = int(value)
        # Milisekundy poznáme podle řádu; Etsy vrací sekundy.
        if number > 10_000_000_000:
            number //= 1000
        return number if number > 0 else None
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=UTC)
        return int(moment.timestamp())
    if isinstance(value, date):
        return int(datetime(value.year, value.month, value.day,
                            tzinfo=UTC).timestamp())
    text = str(value).strip()
    if text.isdigit():
        return _timestamp(int(text))
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return int(moment.timestamp())


def _first(payload: Mapping, *keys):
    for key in keys:
        if key in payload and payload[key] not in (None, ""):
            return payload[key]
    return None


def _clean_text(value, limit=1000):
    if value is None:
        return None
    text = " ".join(str(value).strip().split())
    return text[:limit] or None


def mask_name(name) -> str | None:
    """Jméno kupujícího jen jako iniciály (``Jan Novák`` -> ``J. N.``)."""
    text = _clean_text(name, 200)
    if not text:
        return None
    initials = [part[0].upper() + "." for part in text.split()
                if part and part[0].isalpha()]
    return " ".join(initials[:3]) or None


def sanitize_payload(value):
    """Hluboká kopie payloadu bez osobních a platebních údajů.

    Citlivé klíče (e-mail, adresa, telefon, platba, zprávy, jméno) se
    maskují, e-maily a dlouhé číselné řady se maskují i uvnitř volného
    textu. Ostatní hodnoty (částky, ID, stavy) zůstávají.
    """
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            key_text = str(key)
            lowered = key_text.lower()
            if lowered in _SENSITIVE_KEYS or any(
                    part in lowered for part in _SENSITIVE_SUBSTRINGS):
                result[key_text] = _MASKED if item not in (None, "") else item
            else:
                result[key_text] = sanitize_payload(item)
        return result
    if isinstance(value, (list, tuple)):
        return [sanitize_payload(item) for item in value]
    if isinstance(value, str):
        text = _EMAIL_RE.sub(_MASKED, value)
        return _LONG_DIGITS_RE.sub(_MASKED, text)
    return value


def _sanitized_json(payload) -> str:
    return json.dumps(sanitize_payload(payload), ensure_ascii=False,
                      sort_keys=True, default=str)


def parse_money(value, default_currency=None) -> dict | None:
    """Etsy Money objekt -> ``{minor, divisor, currency, major}``.

    Přijímá ``{amount, divisor, currency_code}`` (Etsy v3), varianty
    s ``currency`` a prosté číslo/text v major units (divisor 100).
    Nevalidní nebo chybějící hodnota vrací ``None`` (neznámé, ne nula).
    """
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, Mapping):
        amount = _first(value, "amount", "minor", "value")
        divisor = _positive_int(_first(value, "divisor")) or 100
        currency = _first(value, "currency_code", "currency") \
            or default_currency
        if amount is None or isinstance(amount, bool):
            return None
        try:
            minor = int(Decimal(str(amount)).to_integral_value())
        except (InvalidOperation, ValueError):
            return None
        # Decimal(str) u necelého amount tiše zaokrouhlí; necelé minor
        # units jsou chyba dat, ne důvod k hádání.
        try:
            if Decimal(str(amount)) != minor:
                return None
        except InvalidOperation:
            return None
    else:
        divisor = 100
        currency = default_currency
        try:
            major = Decimal(str(value).strip().replace(",", "."))
        except (InvalidOperation, ValueError, AttributeError):
            return None
        if not major.is_finite():
            return None
        minor = int((major * divisor).to_integral_value())
    currency_text = _clean_text(currency, 10)
    return {
        "minor": minor,
        "divisor": divisor,
        "currency": currency_text.upper() if currency_text else None,
        "major": minor / divisor,
    }


def money_major(minor, divisor) -> float | None:
    """Minor units + divisor -> major units (nebo ``None``)."""
    if minor is None:
        return None
    return minor / (divisor or 100)


# --- Normalizace payloadů ---

_MONEY_FIELDS = (
    ("grandtotal", ("grandtotal", "grand_total", "total", "total_price")),
    ("subtotal", ("subtotal", "sub_total")),
    ("total_tax", ("total_tax_cost", "total_tax", "tax_cost", "tax")),
    ("total_vat", ("total_vat_cost", "total_vat", "vat_cost", "vat")),
    ("total_shipping", ("total_shipping_cost", "total_shipping",
                        "shipping_cost")),
    ("discount", ("discount_amt", "discount_amount", "discount")),
)


def normalize_transaction(payload, etsy_receipt_id=None) -> dict | None:
    """Etsy ShopReceiptTransaction -> řádek tabulky transakcí.

    Bez platného ``transaction_id`` vrací ``None`` (položku nelze
    idempotentně evidovat).
    """
    if not isinstance(payload, Mapping):
        return None
    transaction_id = _positive_int(_first(
        payload, "transaction_id", "etsy_transaction_id", "id"))
    if transaction_id is None:
        return None
    price = parse_money(_first(payload, "price", "unit_price"))
    sku = _first(payload, "sku")
    if isinstance(sku, (list, tuple)):
        sku = sku[0] if sku else None
    quantity = _positive_int(_first(payload, "quantity"))
    return {
        "etsy_transaction_id": transaction_id,
        "etsy_receipt_id": _positive_int(
            etsy_receipt_id or _first(payload, "receipt_id",
                                      "etsy_receipt_id")),
        "etsy_listing_id": _positive_int(_first(
            payload, "listing_id", "etsy_listing_id")),
        "sku": _clean_text(sku, 100),
        "title": _clean_text(_first(payload, "title", "name"), 500),
        "quantity": quantity,
        "price_minor": price["minor"] if price else None,
        "price_divisor": price["divisor"] if price else None,
        "currency": price["currency"] if price else None,
        "created_timestamp": _timestamp(_first(
            payload, "created_timestamp", "create_timestamp",
            "created_at")),
        "is_digital": _bool_or_none(payload.get("is_digital")),
        "raw_json_sanitized": _sanitized_json(payload),
    }


def normalize_receipt(payload, shop_id=None) -> dict | None:
    """Etsy ShopReceipt -> řádek tabulky receipts + transakce.

    Tolerantní k tvarům Etsy Open API v3 (``receipt_id``,
    ``created_timestamp``/``create_timestamp``, Money objekty
    ``grandtotal``/``total_tax_cost``/``discount_amt`` …) i k
    zjednodušeným záznamům. Bez ``receipt_id`` vrací ``None``.
    """
    if not isinstance(payload, Mapping):
        return None
    receipt_id = _positive_int(_first(
        payload, "receipt_id", "etsy_receipt_id", "id"))
    if receipt_id is None:
        return None
    currency_hint = _first(payload, "currency_code", "currency")
    row = {
        "etsy_receipt_id": receipt_id,
        "shop_id": _positive_int(shop_id or _first(payload, "shop_id")),
        "status": _clean_text(_first(payload, "status", "receipt_status"),
                              60),
        "is_paid": _bool_or_none(_first(payload, "is_paid", "was_paid",
                                        "paid")),
        "is_shipped": _bool_or_none(_first(payload, "is_shipped",
                                           "was_shipped", "shipped")),
        "buyer_user_id": _positive_int(_first(payload, "buyer_user_id")),
        "buyer_name_masked": mask_name(_first(
            payload, "name", "buyer_name")),
        "currency": None,
        "created_timestamp": _timestamp(_first(
            payload, "created_timestamp", "create_timestamp",
            "created_at", "order_date")),
        "updated_timestamp": _timestamp(_first(
            payload, "updated_timestamp", "update_timestamp",
            "updated_at")),
        "raw_json_sanitized": _sanitized_json(payload),
    }
    if row["status"]:
        row["status"] = row["status"].lower()
    for field, aliases in _MONEY_FIELDS:
        money = parse_money(_first(payload, *aliases),
                            default_currency=currency_hint)
        row[f"{field}_minor"] = money["minor"] if money else None
        row[f"{field}_divisor"] = money["divisor"] if money else None
        if money and money["currency"] and not row["currency"]:
            row["currency"] = money["currency"]
    if not row["currency"] and currency_hint:
        row["currency"] = str(currency_hint).strip().upper() or None
    transactions = []
    raw_transactions = payload.get("transactions") or []
    if isinstance(raw_transactions, Iterable) \
            and not isinstance(raw_transactions, (str, Mapping)):
        for item in raw_transactions:
            normalized = normalize_transaction(item, receipt_id)
            if normalized:
                transactions.append(normalized)
    row["transactions"] = transactions
    return row


def normalize_review(payload, shop_id=None) -> dict | None:
    """Etsy ShopReview -> řádek tabulky recenzí.

    Etsy u recenzí obchodu nemusí vracet vlastní ID; pak zůstává
    ``etsy_review_id`` NULL a idempotence stojí na shodě obsahu
    (obchod, listing, hodnocení, text, čas). Bez hodnocení i textu
    vrací ``None``.
    """
    if not isinstance(payload, Mapping):
        return None
    rating_raw = _first(payload, "rating", "stars")
    rating = None
    if rating_raw is not None and not isinstance(rating_raw, bool):
        try:
            rating_value = float(rating_raw)
        except (TypeError, ValueError):
            rating_value = None
        if rating_value is not None and rating_value.is_integer() \
                and 1 <= rating_value <= 5:
            rating = int(rating_value)
    text = _clean_text(_first(payload, "review", "review_text", "text"),
                       5000)
    if text:
        text = _LONG_DIGITS_RE.sub(_MASKED, _EMAIL_RE.sub(_MASKED, text))
    if rating is None and not text:
        return None
    return {
        "etsy_review_id": _positive_int(_first(
            payload, "review_id", "etsy_review_id", "id")),
        "shop_id": _positive_int(shop_id or _first(payload, "shop_id")),
        "etsy_listing_id": _positive_int(_first(
            payload, "listing_id", "etsy_listing_id")),
        "rating": rating,
        "review_text": text,
        "language": _clean_text(_first(payload, "language", "locale"), 20),
        "created_timestamp": _timestamp(_first(
            payload, "created_timestamp", "create_timestamp",
            "created_at")),
        "raw_json_sanitized": _sanitized_json(payload),
    }


# --- Import (idempotentní upsert) ---

_RECEIPT_COLUMNS = (
    "etsy_receipt_id", "shop_id", "status", "is_paid", "is_shipped",
    "buyer_user_id", "buyer_name_masked", "currency",
    "grandtotal_minor", "grandtotal_divisor", "subtotal_minor",
    "subtotal_divisor", "total_tax_minor", "total_tax_divisor",
    "total_vat_minor", "total_vat_divisor", "total_shipping_minor",
    "total_shipping_divisor", "discount_minor", "discount_divisor",
    "created_timestamp", "updated_timestamp", "raw_json_sanitized",
)
_TRANSACTION_COLUMNS = (
    "etsy_transaction_id", "receipt_id", "etsy_listing_id", "sku",
    "title", "quantity", "price_minor", "price_divisor", "currency",
    "created_timestamp", "raw_json_sanitized",
)
_REVIEW_COLUMNS = (
    "etsy_review_id", "shop_id", "etsy_listing_id", "rating",
    "review_text", "language", "created_timestamp", "raw_json_sanitized",
)


def _upsert(conn, table, columns, row, existing_id):
    """Insert/update; nová neznámá hodnota nemaže dříve známou."""
    values = [row.get(column) for column in columns]
    if existing_id is None:
        cursor = conn.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' * len(columns))})", values)
        return cursor.lastrowid, True
    assignments = ", ".join(
        f"{column}=COALESCE(?, {column})" for column in columns)
    conn.execute(f"UPDATE {table} SET {assignments} WHERE id=?",
                 (*values, existing_id))
    return existing_id, False


def _import_transaction_row(conn, row, receipt_internal_id):
    existing = conn.execute(
        "SELECT id, receipt_id FROM etsy_receipt_transactions "
        "WHERE etsy_transaction_id=?",
        (row["etsy_transaction_id"],)).fetchone()
    stored = {**row, "receipt_id": receipt_internal_id
              or (existing[1] if existing else None)}
    if stored["receipt_id"] is None and row.get("etsy_receipt_id"):
        found = conn.execute(
            "SELECT id FROM etsy_receipts WHERE etsy_receipt_id=?",
            (row["etsy_receipt_id"],)).fetchone()
        stored["receipt_id"] = found[0] if found else None
    _, inserted = _upsert(conn, "etsy_receipt_transactions",
                          _TRANSACTION_COLUMNS, stored,
                          existing[0] if existing else None)
    return inserted


def import_transactions(conn: sqlite3.Connection, payloads,
                        etsy_receipt_id=None) -> dict:
    """Idempotentní import transakcí (samostatně i z receiptu)."""
    ensure_orders_schema(conn)
    report = {"inserted": 0, "updated": 0, "skipped": 0, "errors": []}
    with conn:
        for payload in payloads or []:
            try:
                row = normalize_transaction(payload, etsy_receipt_id)
                if row is None:
                    report["skipped"] += 1
                    continue
                inserted = _import_transaction_row(conn, row, None)
                report["inserted" if inserted else "updated"] += 1
            except Exception as exc:  # noqa: BLE001 - jedna vadná položka
                report["skipped"] += 1
                report["errors"].append(str(exc)[:300])
    return report


def import_receipts(conn: sqlite3.Connection, payloads,
                    shop_id=None) -> dict:
    """Idempotentní import objednávek včetně vložených transakcí.

    Vrací počty ``inserted``/``updated``/``skipped`` a ``errors``
    (texty bez osobních údajů) plus počty transakcí. Vadná položka
    dávku neshodí, jen se přeskočí.
    """
    ensure_orders_schema(conn)
    report = {"inserted": 0, "updated": 0, "skipped": 0, "errors": [],
              "transactions_inserted": 0, "transactions_updated": 0,
              "transactions_skipped": 0}
    with conn:
        for payload in payloads or []:
            try:
                row = normalize_receipt(payload, shop_id=shop_id)
                if row is None:
                    report["skipped"] += 1
                    continue
                existing = conn.execute(
                    "SELECT id FROM etsy_receipts WHERE etsy_receipt_id=?",
                    (row["etsy_receipt_id"],)).fetchone()
                internal_id, inserted = _upsert(
                    conn, "etsy_receipts", _RECEIPT_COLUMNS, row,
                    existing[0] if existing else None)
                conn.execute(
                    "UPDATE etsy_receipts SET imported_at=datetime('now') "
                    "WHERE id=?", (internal_id,))
                report["inserted" if inserted else "updated"] += 1
                raw_transactions = payload.get("transactions") \
                    if isinstance(payload, Mapping) else None
                if isinstance(raw_transactions, Iterable) and not isinstance(
                        raw_transactions, (str, Mapping)):
                    report["transactions_skipped"] += max(
                        0, len(list(raw_transactions))
                        - len(row["transactions"]))
                for transaction in row["transactions"]:
                    was_inserted = _import_transaction_row(
                        conn, transaction, internal_id)
                    report["transactions_inserted" if was_inserted
                           else "transactions_updated"] += 1
            except Exception as exc:  # noqa: BLE001 - jedna vadná položka
                report["skipped"] += 1
                report["errors"].append(str(exc)[:300])
    return report


def import_reviews(conn: sqlite3.Connection, payloads,
                   shop_id=None) -> dict:
    """Idempotentní import recenzí (podle ID, jinak podle obsahu)."""
    ensure_orders_schema(conn)
    report = {"inserted": 0, "updated": 0, "skipped": 0, "errors": []}
    with conn:
        for payload in payloads or []:
            try:
                row = normalize_review(payload, shop_id=shop_id)
                if row is None:
                    report["skipped"] += 1
                    continue
                existing = None
                if row["etsy_review_id"] is not None:
                    existing = conn.execute(
                        "SELECT id FROM etsy_reviews "
                        "WHERE etsy_review_id=?",
                        (row["etsy_review_id"],)).fetchone()
                if existing is None:
                    existing = conn.execute(
                        "SELECT id FROM etsy_reviews WHERE "
                        "COALESCE(shop_id, -1)=COALESCE(?, -1) AND "
                        "COALESCE(etsy_listing_id, -1)=COALESCE(?, -1) AND "
                        "COALESCE(rating, -1)=COALESCE(?, -1) AND "
                        "COALESCE(review_text, '')=COALESCE(?, '') AND "
                        "COALESCE(created_timestamp, -1)="
                        "COALESCE(?, -1) ORDER BY id LIMIT 1",
                        (row["shop_id"], row["etsy_listing_id"],
                         row["rating"], row["review_text"],
                         row["created_timestamp"])).fetchone()
                internal_id, inserted = _upsert(
                    conn, "etsy_reviews", _REVIEW_COLUMNS, row,
                    existing[0] if existing else None)
                conn.execute(
                    "UPDATE etsy_reviews SET imported_at=datetime('now') "
                    "WHERE id=?", (internal_id,))
                report["inserted" if inserted else "updated"] += 1
            except Exception as exc:  # noqa: BLE001 - jedna vadná položka
                report["skipped"] += 1
                report["errors"].append(str(exc)[:300])
    return report


def sync_to_analytics(conn: sqlite3.Connection) -> dict:
    """Promítne receipts do analytických ``orders``/``order_items``.

    Volitelné napojení na KPI (``manager.analytics.import_orders``):
    hrubá částka a sleva z Etsy, poplatky/refundy/čistý příjem
    zůstávají neznámé (``None``), dokud je neeviduje jiný zdroj.
    Zrušené/refundované objednávky se do KPI nepromítají. Když
    analytické tabulky v DB nejsou, vrátí ``{"synced": 0, ...}``.
    """
    ensure_orders_schema(conn)
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"orders", "order_items"} <= tables:
        return {"synced": 0, "skipped": 0,
                "note": "analytické tabulky orders/order_items chybí"}
    from manager import analytics

    receipts = conn.execute(
        "SELECT * FROM etsy_receipts ORDER BY etsy_receipt_id").fetchall()
    orders = []
    skipped = 0
    for receipt in receipts:
        status = (receipt["status"] or "").lower()
        if "refund" in status or "cancel" in status:
            skipped += 1
            continue
        items = []
        for item in conn.execute(
                "SELECT * FROM etsy_receipt_transactions "
                "WHERE receipt_id=? ORDER BY etsy_transaction_id",
                (receipt["id"],)):
            items.append({
                "etsy_listing_id": item["etsy_listing_id"],
                "sku": item["sku"],
                "title": item["title"],
                "quantity": item["quantity"] or 1,
                "unit_price": money_major(item["price_minor"],
                                          item["price_divisor"]),
                "external_key": f"etsy_transaction:"
                                f"{item['etsy_transaction_id']}",
            })
        created = receipt["created_timestamp"]
        orders.append({
            "receipt_id": receipt["etsy_receipt_id"],
            "order_date": (datetime.fromtimestamp(created, UTC)
                           .date().isoformat() if created else None),
            "currency": receipt["currency"],
            "gross_amount": money_major(receipt["grandtotal_minor"],
                                        receipt["grandtotal_divisor"]),
            "discounts": money_major(receipt["discount_minor"],
                                     receipt["discount_divisor"]),
            "fees": None, "refunds": None, "net_income": None,
            "items": items,
        })
    report = analytics.import_orders(conn, orders, source="etsy_api")
    return {"synced": len(orders), "skipped_refund_cancelled": skipped,
            "analytics": report}


# --- Sběr přes injektovatelný fetcher / EtsyClient ---

def _status_of(exc) -> int | None:
    for candidate in (getattr(exc, "status_code", None),
                      getattr(exc, "status", None),
                      getattr(getattr(exc, "response", None),
                              "status_code", None)):
        if isinstance(candidate, int):
            return candidate
    return None


def _is_scope_failure(status, text) -> bool:
    if status in (401, 403):
        return True
    lowered = str(text or "").lower()
    return any(marker in lowered for marker in (
        "insufficient_scope", "insufficient scope", "missing scope",
        "scope", "unauthorized", "forbidden", "permission denied",
        "not authorized")) and status in (None, 400, 401, 403)


def _call_fetcher(client_or_fetcher, endpoint, params):
    """Jedno volání fetcheru/klienta; chyby normalizuje na výjimky."""
    try:
        if callable(client_or_fetcher):
            result = client_or_fetcher(endpoint, params)
        elif hasattr(client_or_fetcher, "_request"):
            # automation.etsy_api.EtsyClient: token řeší klient sám.
            base = getattr(client_or_fetcher, "BASE_URL",
                           "https://openapi.etsy.com/v3")
            response = client_or_fetcher._request(
                "GET", f"{base}{endpoint}", params=params)
            status = getattr(response, "status_code", None)
            if status is not None and status >= 400:
                text = getattr(response, "text", "")
                if _is_scope_failure(status, text):
                    raise OrdersScopeError(
                        f"Etsy odmítlo {endpoint} (HTTP {status}).",
                        endpoint=endpoint, status_code=status)
                raise OrdersFetchError(
                    f"Etsy vrátilo HTTP {status} pro {endpoint}: "
                    f"{str(text)[:200]}",
                    endpoint=endpoint, status_code=status)
            result = response.json()
        else:
            method = None
            for name in ("fetch", "get_json", "request_json", "get"):
                candidate = getattr(client_or_fetcher, name, None)
                if callable(candidate):
                    method = candidate
                    break
            if method is None:
                raise OrdersFetchError(
                    "Fetcher musí být callable(endpoint, params), "
                    "EtsyClient, nebo objekt s fetch/get_json.",
                    endpoint=endpoint)
            result = method(endpoint, params)
    except (OrdersScopeError, OrdersFetchError):
        raise
    except Exception as exc:
        status = _status_of(exc)
        if _is_scope_failure(status, exc):
            raise OrdersScopeError(
                f"Etsy odmítlo {endpoint}"
                + (f" (HTTP {status})" if status else "")
                + f": {str(exc)[:200]}",
                endpoint=endpoint, status_code=status) from exc
        raise OrdersFetchError(
            f"Volání {endpoint} selhalo: {str(exc)[:300]}",
            endpoint=endpoint, status_code=status) from exc
    if isinstance(result, Mapping):
        status = result.get("status_code") or result.get("status")
        status = status if isinstance(status, int) else None
        error = result.get("error") or result.get("error_description")
        if error and "results" not in result:
            if _is_scope_failure(status, error):
                raise OrdersScopeError(
                    f"Etsy odmítlo {endpoint}: {str(error)[:200]}",
                    endpoint=endpoint, status_code=status)
            raise OrdersFetchError(
                f"Etsy vrátilo chybu pro {endpoint}: {str(error)[:200]}",
                endpoint=endpoint, status_code=status)
    return result


def _results_of(payload, endpoint) -> tuple[list, int | None]:
    if isinstance(payload, list):
        return payload, len(payload)
    if isinstance(payload, Mapping):
        results = payload.get("results")
        if results is None:
            results = payload.get("data") or []
        if not isinstance(results, list):
            raise OrdersFetchError(
                f"Odpověď {endpoint} nemá seznam results.",
                endpoint=endpoint)
        count = payload.get("count")
        return results, count if isinstance(count, int) else None
    raise OrdersFetchError(
        f"Odpověď {endpoint} má neočekávaný tvar "
        f"({type(payload).__name__}).", endpoint=endpoint)


def _fetch_pages(client_or_fetcher, endpoint, base_params, *,
                 limit, max_pages):
    """Stránkování limit/offset; vrací (položky, počet stránek)."""
    items: list = []
    pages = 0
    offset = 0
    while pages < max_pages:
        params = {**base_params, "limit": limit, "offset": offset}
        payload = _call_fetcher(client_or_fetcher, endpoint, params)
        results, total = _results_of(payload, endpoint)
        pages += 1
        items.extend(results)
        offset += len(results)
        if not results or len(results) < limit:
            break
        if total is not None and offset >= total:
            break
    return items, pages


def collect_orders(client_or_fetcher, conn: sqlite3.Connection,
                   shop_id=None, *, limit=100, max_pages=10, pages=None,
                   include_reviews=True, fetch_transactions=True,
                   min_created=None, max_created=None, was_paid=None,
                   was_shipped=None, sync_analytics=False) -> dict:
    """Stáhne a naimportuje objednávky (+ transakce, recenze).

    ``client_or_fetcher`` je callable ``(endpoint, params) -> dict``,
    ``EtsyClient`` (použije se jeho ``_request`` a případně
    ``shop_id``), nebo objekt s ``fetch``/``get_json``. Stránkuje
    přes ``limit``/``offset`` (limit se omezí na 1–100 dle Etsy),
    nejvýš ``max_pages`` stránek na endpoint (``pages`` je alias).
    Transakce vložené v receiptu se použijí rovnou; chybějící se
    dotáhnou z getShopReceiptTransactions. Při 401/403/scope chybě
    vyhodí :class:`OrdersScopeError` s částečným reportem v
    ``exc.report``; už naimportovaná data zůstávají, nic se
    nevymýšlí.
    """
    ensure_orders_schema(conn)
    if shop_id is None:
        shop_id = getattr(client_or_fetcher, "shop_id", None)
    shop_id = _positive_int(shop_id)
    if shop_id is None:
        raise ValueError("shop_id je povinné (parametr nebo klient).")
    page_limit = max(1, min(100, int(limit or 100)))
    page_cap = max(1, int(pages if pages is not None else max_pages))
    report = {
        "shop_id": shop_id, "receipts_fetched": 0, "receipt_pages": 0,
        "transactions_fetched": 0, "transaction_pages": 0,
        "reviews_fetched": 0, "review_pages": 0,
        "receipts": None, "transactions": None, "reviews": None,
        "endpoints": [],
    }
    try:
        params = {}
        if min_created is not None:
            params["min_created"] = _timestamp(min_created)
        if max_created is not None:
            params["max_created"] = _timestamp(max_created)
        if was_paid is not None:
            params["was_paid"] = bool(was_paid)
        if was_shipped is not None:
            params["was_shipped"] = bool(was_shipped)
        endpoint = RECEIPTS_ENDPOINT.format(shop_id=shop_id)
        report["endpoints"].append(endpoint)
        receipts, report["receipt_pages"] = _fetch_pages(
            client_or_fetcher, endpoint, params,
            limit=page_limit, max_pages=page_cap)
        report["receipts_fetched"] = len(receipts)
        report["receipts"] = import_receipts(conn, receipts,
                                             shop_id=shop_id)

        if fetch_transactions:
            tx_report = {"inserted": 0, "updated": 0, "skipped": 0,
                         "errors": []}
            for receipt in receipts:
                if not isinstance(receipt, Mapping):
                    continue
                embedded = receipt.get("transactions")
                if embedded:
                    continue
                receipt_id = _positive_int(_first(
                    receipt, "receipt_id", "etsy_receipt_id", "id"))
                if receipt_id is None:
                    continue
                tx_endpoint = RECEIPT_TRANSACTIONS_ENDPOINT.format(
                    shop_id=shop_id, receipt_id=receipt_id)
                if tx_endpoint not in report["endpoints"]:
                    report["endpoints"].append(tx_endpoint)
                items, tx_pages = _fetch_pages(
                    client_or_fetcher, tx_endpoint, {},
                    limit=page_limit, max_pages=page_cap)
                report["transaction_pages"] += tx_pages
                report["transactions_fetched"] += len(items)
                part = import_transactions(conn, items,
                                           etsy_receipt_id=receipt_id)
                for key in ("inserted", "updated", "skipped"):
                    tx_report[key] += part[key]
                tx_report["errors"].extend(part["errors"])
            report["transactions"] = tx_report

        if include_reviews:
            endpoint = REVIEWS_ENDPOINT.format(shop_id=shop_id)
            report["endpoints"].append(endpoint)
            reviews, report["review_pages"] = _fetch_pages(
                client_or_fetcher, endpoint, {},
                limit=page_limit, max_pages=page_cap)
            report["reviews_fetched"] = len(reviews)
            report["reviews"] = import_reviews(conn, reviews,
                                               shop_id=shop_id)
    except (OrdersScopeError, OrdersFetchError) as exc:
        exc.report = report
        raise
    if sync_analytics:
        report["analytics_sync"] = sync_to_analytics(conn)
    return report


# --- Detekce problémů s doručením ---

_REPLIES = {
    ISSUE_PAID_UNSHIPPED: (
        ("Dobrý den, děkujeme za objednávku. Omlouváme se za zdržení "
        "s doručením digitálního souboru; právě to prověřujeme a "
        "dáme vědět, jakmile bude vše v pořádku. Děkujeme za trpělivost."),
        ("Hello, thank you for your order. We are sorry for the delay "
        "with delivering your digital file; we are checking it now "
        "and will let you know as soon as everything is in order. "
        "Thank you for your patience.")),
    ISSUE_MISSING_TRANSACTIONS: (
        ("Dobrý den, děkujeme za objednávku. Prověřujeme její položky, "
        "abychom se ujistili, že máte k dispozici vše, co jste si "
        "objednal/a. Děkujeme za trpělivost."),
        ("Hello, thank you for your order. We are checking its items "
        "to make sure you have access to everything you ordered. "
        "Thank you for your patience.")),
    ISSUE_REFUND: (
        ("Dobrý den, děkujeme za zprávu. Vaši objednávku prověřujeme "
        "a ozveme se s dalším postupem. Děkujeme za trpělivost."),
        ("Hello, thank you for your message. We are reviewing your "
        "order and will get back to you with the next steps. "
        "Thank you for your patience.")),
    ISSUE_CANCELLED: (
        ("Dobrý den, děkujeme za zprávu. Stav vaší objednávky "
        "prověřujeme a ozveme se s dalším postupem. Děkujeme za "
        "trpělivost."),
        ("Hello, thank you for your message. We are checking the "
        "status of your order and will get back to you with the "
        "next steps. Thank you for your patience.")),
    ISSUE_LOW_REVIEW: (
        ("Dobrý den, děkujeme za zpětnou vazbu a omlouváme se, že "
        "produkt nesplnil vaše očekávání. Budeme rádi, když nám "
        "napíšete, co bychom mohli zlepšit."),
        ("Hello, thank you for your feedback and we are sorry the "
        "product did not meet your expectations. We would be glad "
        "to hear what we could improve.")),
}


def _suggested_reply(issue_type, language="both"):
    czech, english = _REPLIES[issue_type]
    if language == "cs":
        return czech
    if language == "en":
        return english
    return f"CZ: {czech}\nEN: {english}"


def _upsert_issue(conn, *, receipt_internal_id, etsy_receipt_id,
                  issue_type, severity, detail, language,
                  identity_prefix=None):
    """Vytvoří/aktualizuje issue; stav (open/ack/resolved) zachová."""
    existing = None
    if etsy_receipt_id is not None:
        existing = conn.execute(
            "SELECT id FROM order_issues WHERE etsy_receipt_id=? "
            "AND issue_type=?", (etsy_receipt_id, issue_type)).fetchone()
    elif identity_prefix:
        existing = conn.execute(
            "SELECT id FROM order_issues WHERE issue_type=? "
            "AND detail LIKE ? ORDER BY id LIMIT 1",
            (issue_type, identity_prefix + "%")).fetchone()
    reply = _suggested_reply(issue_type, language)
    if existing:
        conn.execute(
            "UPDATE order_issues SET receipt_id=COALESCE(?, receipt_id), "
            "severity=?, detail=?, suggested_reply=?, "
            "updated_at=datetime('now') WHERE id=?",
            (receipt_internal_id, severity, detail, reply, existing[0]))
        return existing[0], False
    cursor = conn.execute(
        "INSERT INTO order_issues (receipt_id, etsy_receipt_id, "
        "issue_type, severity, detail, suggested_reply) "
        "VALUES (?,?,?,?,?,?)",
        (receipt_internal_id, etsy_receipt_id, issue_type, severity,
         detail, reply))
    return cursor.lastrowid, True


def _receipt_is_digital(conn, receipt) -> bool | None:
    """True/False podle transakcí, ``None`` když to data neříkají."""
    flags = []
    for item in conn.execute(
            "SELECT raw_json_sanitized FROM etsy_receipt_transactions "
            "WHERE receipt_id=?", (receipt["id"],)):
        try:
            raw = json.loads(item[0] or "{}")
        except ValueError:
            continue
        flag = _bool_or_none(raw.get("is_digital"))
        if flag is not None:
            flags.append(flag)
    if not flags:
        try:
            raw = json.loads(receipt["raw_json_sanitized"] or "{}")
        except ValueError:
            raw = {}
        flag = _bool_or_none(raw.get("is_digital"))
        return bool(flag) if flag is not None else None
    return any(flags)


def detect_delivery_issues(conn: sqlite3.Connection, *, now=None,
                           unshipped_after_hours=24,
                           low_review_rating=3, language="both",
                           auto_resolve=True) -> dict:
    """Najde problémy objednávek a zapíše je do ``order_issues``.

    Pravidla: zaplacená a dosud neodeslaná (digitální) objednávka
    starší než ``unshipped_after_hours``, objednávka bez transakcí,
    refund/zrušení ve statusu a recenze s hodnocením nejvýš
    ``low_review_rating``. Ke každému problému uloží neutrální návrh
    odpovědi (``language``: ``cs``/``en``/``both``); nic neodesílá.
    Opakované spuštění issue aktualizuje a zachová jejich stav;
    vyřešené podmínky (odesláno, transakce doplněny) při
    ``auto_resolve`` otevřené issue uzavřou.
    """
    ensure_orders_schema(conn)
    now_ts = _timestamp(now) or int(time.time())
    threshold_seconds = max(0, float(unshipped_after_hours)) * 3600
    report = {"created": 0, "updated": 0, "auto_resolved": 0,
              "checked_receipts": 0, "checked_reviews": 0, "issues": []}
    active_keys = set()

    def record(**kwargs):
        issue_id, inserted = _upsert_issue(conn, language=language,
                                           **kwargs)
        report["created" if inserted else "updated"] += 1
        report["issues"].append({
            "id": issue_id, "issue_type": kwargs["issue_type"],
            "etsy_receipt_id": kwargs["etsy_receipt_id"],
            "severity": kwargs["severity"], "detail": kwargs["detail"],
            "created": inserted})
        if kwargs["etsy_receipt_id"] is not None:
            active_keys.add((kwargs["etsy_receipt_id"],
                             kwargs["issue_type"]))

    with conn:
        receipts = conn.execute(
            "SELECT r.*, (SELECT COUNT(*) FROM "
            "etsy_receipt_transactions t WHERE t.receipt_id=r.id) "
            "AS tx_count FROM etsy_receipts r "
            "ORDER BY r.etsy_receipt_id").fetchall()
        for receipt in receipts:
            report["checked_receipts"] += 1
            receipt_id = receipt["etsy_receipt_id"]
            status = (receipt["status"] or "").lower()
            created = receipt["created_timestamp"]
            age_hours = ((now_ts - created) / 3600
                         if created else None)
            if "refund" in status:
                record(receipt_internal_id=receipt["id"],
                       etsy_receipt_id=receipt_id,
                       issue_type=ISSUE_REFUND, severity="high",
                       detail=f"Objednávka {receipt_id} má status "
                              f"'{status}' (refund v datech).")
            if "cancel" in status:
                record(receipt_internal_id=receipt["id"],
                       etsy_receipt_id=receipt_id,
                       issue_type=ISSUE_CANCELLED, severity="medium",
                       detail=f"Objednávka {receipt_id} má status "
                              f"'{status}' (zrušení v datech).")
            if receipt["tx_count"] == 0:
                record(receipt_internal_id=receipt["id"],
                       etsy_receipt_id=receipt_id,
                       issue_type=ISSUE_MISSING_TRANSACTIONS,
                       severity="medium",
                       detail=f"Objednávka {receipt_id} nemá žádné "
                              "evidované transakce; položky nelze "
                              "ověřit.")
            if (receipt["is_paid"] == 1 and receipt["is_shipped"] != 1
                    and age_hours is not None
                    and (now_ts - created) > threshold_seconds
                    and "refund" not in status
                    and "cancel" not in status):
                digital = _receipt_is_digital(conn, receipt)
                if digital is not False:
                    record(
                        receipt_internal_id=receipt["id"],
                        etsy_receipt_id=receipt_id,
                        issue_type=ISSUE_PAID_UNSHIPPED,
                        severity="high" if age_hours >= 72 else "medium",
                        detail=f"Objednávka {receipt_id} je zaplacená, "
                               f"ale {age_hours:.1f} h neodeslaná "
                               f"(práh {unshipped_after_hours} h; "
                               "digitální: "
                               + ("ano" if digital else "neznámé")
                               + ").")
        reviews = conn.execute(
            "SELECT * FROM etsy_reviews WHERE rating IS NOT NULL "
            "AND rating <= ? ORDER BY id",
            (int(low_review_rating),)).fetchall()
        for review in reviews:
            report["checked_reviews"] += 1
            record(receipt_internal_id=None, etsy_receipt_id=None,
                   issue_type=ISSUE_LOW_REVIEW,
                   severity="high" if review["rating"] <= 2 else "medium",
                   detail=f"review_id={review['id']} listing="
                          f"{review['etsy_listing_id']} hodnocení "
                          f"{review['rating']}/5.",
                   identity_prefix=f"review_id={review['id']} ")
        if auto_resolve:
            for issue in conn.execute(
                    "SELECT id, etsy_receipt_id, issue_type "
                    "FROM order_issues WHERE status IN "
                    "('open', 'acknowledged') AND issue_type IN (?, ?) "
                    "AND etsy_receipt_id IS NOT NULL",
                    (ISSUE_PAID_UNSHIPPED,
                     ISSUE_MISSING_TRANSACTIONS)).fetchall():
                if (issue["etsy_receipt_id"],
                        issue["issue_type"]) not in active_keys:
                    conn.execute(
                        "UPDATE order_issues SET status='resolved', "
                        "updated_at=datetime('now') WHERE id=?",
                        (issue["id"],))
                    report["auto_resolved"] += 1
    return report


# --- Přehledy bez osobních údajů ---

def _clamp_limit(limit, default=50):
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = default
    return max(1, min(500, value))


def list_orders(conn: sqlite3.Connection, *, limit=50, offset=0,
                status=None, shop_id=None) -> list[dict]:
    """Souhrn objednávek bez osobních údajů (bez jména/ID kupujícího)."""
    ensure_orders_schema(conn)
    clauses, params = [], []
    if status:
        clauses.append("r.status=?")
        params.append(str(status).lower())
    if shop_id is not None:
        clauses.append("r.shop_id=?")
        params.append(_positive_int(shop_id))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        "SELECT r.etsy_receipt_id, r.shop_id, r.status, r.is_paid, "
        "r.is_shipped, r.currency, r.grandtotal_minor, "
        "r.grandtotal_divisor, r.discount_minor, r.discount_divisor, "
        "r.created_timestamp, r.updated_timestamp, "
        "(SELECT COUNT(*) FROM etsy_receipt_transactions t "
        "WHERE t.receipt_id=r.id) AS items_count, "
        "(SELECT COALESCE(SUM(t.quantity), 0) FROM "
        "etsy_receipt_transactions t WHERE t.receipt_id=r.id) "
        "AS quantity_total FROM etsy_receipts r "
        f"{where} ORDER BY r.created_timestamp DESC, "
        "r.etsy_receipt_id DESC LIMIT ? OFFSET ?",
        (*params, _clamp_limit(limit), max(0, int(offset or 0)))).fetchall()
    return [{
        "etsy_receipt_id": row["etsy_receipt_id"],
        "shop_id": row["shop_id"],
        "status": row["status"],
        "is_paid": bool(row["is_paid"]) if row["is_paid"] is not None
        else None,
        "is_shipped": bool(row["is_shipped"])
        if row["is_shipped"] is not None else None,
        "currency": row["currency"],
        "grandtotal": money_major(row["grandtotal_minor"],
                                  row["grandtotal_divisor"]),
        "discount": money_major(row["discount_minor"],
                                row["discount_divisor"]),
        "items_count": row["items_count"],
        "quantity_total": row["quantity_total"],
        "created_timestamp": row["created_timestamp"],
        "updated_timestamp": row["updated_timestamp"],
    } for row in rows]


def list_reviews(conn: sqlite3.Connection, *, limit=50, offset=0,
                 max_rating=None, shop_id=None) -> list[dict]:
    """Souhrn recenzí bez osobních údajů."""
    ensure_orders_schema(conn)
    clauses, params = [], []
    if max_rating is not None:
        clauses.append("rating IS NOT NULL AND rating <= ?")
        params.append(int(max_rating))
    if shop_id is not None:
        clauses.append("shop_id=?")
        params.append(_positive_int(shop_id))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        "SELECT etsy_review_id, shop_id, etsy_listing_id, rating, "
        "review_text, language, created_timestamp FROM etsy_reviews "
        f"{where} ORDER BY created_timestamp DESC, id DESC "
        "LIMIT ? OFFSET ?",
        (*params, _clamp_limit(limit), max(0, int(offset or 0)))).fetchall()
    return [dict(row) for row in rows]


def list_issues(conn: sqlite3.Connection, *, status="open", limit=50,
                offset=0) -> list[dict]:
    """Problémy k řešení; ``status=None`` vrátí všechny stavy."""
    ensure_orders_schema(conn)
    clauses, params = [], []
    if status:
        clauses.append("status=?")
        params.append(str(status).lower())
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        "SELECT id, etsy_receipt_id, issue_type, severity, detail, "
        "suggested_reply, status, created_at, updated_at "
        f"FROM order_issues {where} ORDER BY "
        "CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 "
        "ELSE 2 END, created_at, id LIMIT ? OFFSET ?",
        (*params, _clamp_limit(limit), max(0, int(offset or 0)))).fetchall()
    return [dict(row) for row in rows]


# --- Účetní export ---

def _period_bound(value, *, end=False):
    """Hranice období jako epoch; datum bez času = celý den (UTC)."""
    if isinstance(value, (date,)) and not isinstance(value, datetime):
        moment = datetime(value.year, value.month, value.day, tzinfo=UTC)
        return int(moment.timestamp()) + (86399 if end else 0)
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}",
                                                value.strip()):
        return _period_bound(date.fromisoformat(value.strip()), end=end)
    return _timestamp(value)


def _sum_money(rows, field):
    """(součet major | None, známý součet, počet chybějících)."""
    known = Decimal(0)
    missing = 0
    for row in rows:
        minor = row[f"{field}_minor"]
        if minor is None:
            missing += 1
        else:
            known += Decimal(minor) / Decimal(row[f"{field}_divisor"]
                                                or 100)
    known_float = float(known.quantize(Decimal("0.01")))
    return (None if missing else known_float), known_float, missing


def accounting_export(conn: sqlite3.Connection, date_from, date_to,
                      format="csv") -> str | dict:
    """Účetní souhrn za období podle měn.

    ``format='json'`` vrací dict, ``format='csv'`` CSV text (jeden
    řádek na měnu). Příjmy (grandtotal), subtotal, daň, DPH, doprava
    a slevy se sčítají z evidovaných Money hodnot; chybí-li hodnota
    u části objednávek, je součet ``None``/``unknown`` a vedle je
    známý dílčí součet s počtem chybějících. Poplatky a refundy se
    berou jen z evidované analytiky (``orders.fees``/``refunds``),
    jinak jsou neznámé s poznámkou — nikdy se neodhadují.
    """
    ensure_orders_schema(conn)
    fmt = str(format).lower()
    if fmt not in ("csv", "json"):
        raise ValueError("format musí být 'csv' nebo 'json'.")
    start = _period_bound(date_from)
    end = _period_bound(date_to, end=True)
    if start is None or end is None or end < start:
        raise ValueError("Neplatné období účetního exportu.")
    receipts = conn.execute(
        "SELECT * FROM etsy_receipts WHERE created_timestamp "
        "BETWEEN ? AND ? ORDER BY created_timestamp, etsy_receipt_id",
        (start, end)).fetchall()
    unknown_date = conn.execute(
        "SELECT COUNT(*) FROM etsy_receipts "
        "WHERE created_timestamp IS NULL").fetchone()[0]

    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    evidenced = {}
    if "orders" in tables:
        for row in conn.execute(
                "SELECT etsy_receipt_id, fees, refunds FROM orders "
                "WHERE etsy_receipt_id IS NOT NULL"):
            evidenced[row["etsy_receipt_id"]] = row

    by_currency: dict[str, list] = {}
    for receipt in receipts:
        by_currency.setdefault(receipt["currency"] or "unknown",
                               []).append(receipt)

    notes = []
    if unknown_date:
        notes.append(f"{unknown_date} objednávek bez data vytvoření "
                     "není v exportu zahrnuto.")
    breakdown = []
    for currency in sorted(by_currency):
        rows = by_currency[currency]
        entry = {"currency": currency, "orders_count": len(rows)}
        entry["items_count"] = conn.execute(
            "SELECT COUNT(*) FROM etsy_receipt_transactions t "
            "JOIN etsy_receipts r ON r.id=t.receipt_id "
            "WHERE r.etsy_receipt_id IN ({})".format(",".join("?" * len(rows))),
            [row["etsy_receipt_id"] for row in rows]).fetchone()[0]
        for field, label in (("grandtotal", "gross"),
                             ("subtotal", "subtotal"),
                             ("total_tax", "tax"),
                             ("total_vat", "vat"),
                             ("total_shipping", "shipping"),
                             ("discount", "discounts")):
            total, known, missing = _sum_money(rows, field)
            entry[label] = total
            entry[f"{label}_known"] = known
            entry[f"{label}_missing_count"] = missing
        for label in ("fees", "refunds"):
            values = []
            missing = 0
            for row in rows:
                source = evidenced.get(row["etsy_receipt_id"])
                value = source[label] if source else None
                if value is None:
                    missing += 1
                else:
                    values.append(Decimal(str(value)))
            # sum([]) je int 0 bez quantize; start Decimal drží typ
            # i pro prázdnou evidenci (všechny hodnoty chybí).
            known_total = sum(values, Decimal(0))
            entry[label] = (float(known_total.quantize(
                Decimal("0.01"))) if not missing else None)
            entry[f"{label}_known"] = float(
                known_total.quantize(Decimal("0.01")))
            entry[f"{label}_missing_count"] = missing
        breakdown.append(entry)

    if any(entry["fees"] is None for entry in breakdown):
        notes.append("Poplatky nejsou u všech objednávek evidované; "
                     "neevidované poplatky jsou unknown, neodhadují se.")
    if any(entry["refunds"] is None for entry in breakdown):
        notes.append("Refundy nejsou u všech objednávek evidované; "
                     "neevidované refundy jsou unknown.")
    if not breakdown:
        notes.append("Za období nejsou evidované žádné objednávky.")

    result = {
        "date_from": datetime.fromtimestamp(start, UTC).date().isoformat(),
        "date_to": datetime.fromtimestamp(end, UTC).date().isoformat(),
        "orders_count": len(receipts),
        "items_count": sum(entry["items_count"] for entry in breakdown),
        "by_currency": breakdown,
        "fees": (breakdown[0]["fees"] if len(breakdown) == 1 else None),
        "notes": notes,
    }
    if fmt == "json":
        return result

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "date_from", "date_to", "currency", "orders_count",
        "items_count", "gross", "subtotal", "tax", "vat", "shipping",
        "discounts", "fees", "refunds", "notes"])

    def cell(value):
        return "unknown" if value is None else f"{value:.2f}"

    if breakdown:
        for entry in breakdown:
            writer.writerow([
                result["date_from"], result["date_to"], entry["currency"],
                entry["orders_count"], entry["items_count"],
                cell(entry["gross"]), cell(entry["subtotal"]),
                cell(entry["tax"]), cell(entry["vat"]),
                cell(entry["shipping"]), cell(entry["discounts"]),
                cell(entry["fees"]), cell(entry["refunds"]),
                "; ".join(notes)])
    else:
        writer.writerow([result["date_from"], result["date_to"],
                         "unknown", 0, 0, "unknown", "unknown",
                         "unknown", "unknown", "unknown", "unknown",
                         "unknown", "unknown", "; ".join(notes)])
    return buffer.getvalue()


__all__ = [
    "RECEIPTS_ENDPOINT",
    "RECEIPT_TRANSACTIONS_ENDPOINT",
    "REVIEWS_ENDPOINT",
    "SCHEMA_V15_ORDERS_SQL",
    "OrdersFetchError",
    "OrdersScopeError",
    "accounting_export",
    "collect_orders",
    "detect_delivery_issues",
    "ensure_orders_schema",
    "import_receipts",
    "import_reviews",
    "import_transactions",
    "list_issues",
    "list_orders",
    "list_reviews",
    "mask_name",
    "money_major",
    "normalize_receipt",
    "normalize_review",
    "normalize_transaction",
    "parse_money",
    "sanitize_payload",
    "sync_to_analytics",
]
