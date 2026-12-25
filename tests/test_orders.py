"""Offline testy objednávek/recenzí/účetnictví (bod 139).

Jen mock payloady a injektovaný fetcher; žádná síť ani živé Etsy.
"""

import csv
import io
import json
import sqlite3

import pytest

from manager import db, orders

NOW = 1_800_000_000  # pevný čas pro detekci problémů


def money(amount, currency="EUR", divisor=100):
    return {"amount": amount, "divisor": divisor,
            "currency_code": currency}


def receipt(receipt_id=1001, *, created=NOW - 3600, paid=True,
            shipped=True, status=None, transactions="default",
            grandtotal=790):
    payload = {
        "receipt_id": receipt_id,
        "shop_id": 42,
        "buyer_user_id": 777,
        "buyer_email": "jan.novak@example.com",
        "name": "Jan Novák",
        "first_line": "Dlouhá 12",
        "city": "Praha",
        "zip": "11000",
        "payment_method": "cc",
        "payment_email": "platba@example.com",
        "message_from_buyer": "Zavolejte +420 777 123 456",
        "is_paid": paid,
        "is_shipped": shipped,
        "created_timestamp": created,
        "updated_timestamp": created + 60,
        "grandtotal": money(grandtotal),
        "subtotal": money(700),
        "total_tax_cost": money(90),
        "total_vat_cost": money(90),
        "total_shipping_cost": money(0),
        "discount_amt": money(0),
    }
    if status:
        payload["status"] = status
    if transactions == "default":
        payload["transactions"] = [{
            "transaction_id": receipt_id * 10,
            "receipt_id": receipt_id,
            "listing_id": 555,
            "sku": "SP-1",
            "title": "Obraz",
            "quantity": 1,
            "is_digital": True,
            "price": money(700),
            "created_timestamp": created,
        }]
    elif transactions:
        payload["transactions"] = transactions
    return payload


def review(rating=5, *, listing_id=555, created=NOW - 1800,
           text="Krásný obraz.", review_id=None):
    payload = {
        "shop_id": 42, "listing_id": listing_id, "rating": rating,
        "review": text, "language": "cs",
        "create_timestamp": created, "buyer_user_id": 777,
    }
    if review_id:
        payload["review_id"] = review_id
    return payload


@pytest.fixture()
def conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    orders.ensure_orders_schema(connection)
    yield connection
    connection.close()


@pytest.fixture()
def bare_conn():
    connection = sqlite3.connect(":memory:")
    yield connection
    connection.close()


# --- Money a normalizace ---

def test_parse_money_etsy_object_and_variants():
    parsed = orders.parse_money(money(790))
    assert parsed == {"minor": 790, "divisor": 100, "currency": "EUR",
                      "major": 7.9}
    # Jiný divisor (např. měna bez haléřů) se zachová.
    parsed = orders.parse_money(
        {"amount": 1200, "divisor": 1, "currency_code": "JPY"})
    assert parsed["minor"] == 1200 and parsed["major"] == 1200
    assert orders.parse_money("7,90", default_currency="eur")["minor"] == 790
    assert orders.parse_money(7.9)["minor"] == 790
    # Chybějící/nevalidní zůstává neznámé, ne nula.
    assert orders.parse_money(None) is None
    assert orders.parse_money({"amount": "abc"}) is None
    assert orders.parse_money({"amount": 7.5, "divisor": 100}) is None
    assert orders.money_major(None, 100) is None
    assert orders.money_major(790, 100) == 7.9


def test_normalize_receipt_tolerant_shapes():
    row = orders.normalize_receipt({
        "etsy_receipt_id": "2002", "create_timestamp": NOW,
        "was_paid": "true", "was_shipped": 0,
        "grand_total": money(1000, "USD"),
        "discount_amount": money(100, "USD"),
    }, shop_id=42)
    assert row["etsy_receipt_id"] == 2002
    assert row["is_paid"] == 1 and row["is_shipped"] == 0
    assert row["grandtotal_minor"] == 1000
    assert row["grandtotal_divisor"] == 100
    assert row["discount_minor"] == 100
    assert row["currency"] == "USD"
    assert row["total_tax_minor"] is None  # neznámé, ne nula
    assert orders.normalize_receipt({"grandtotal": money(1)}) is None
    assert orders.normalize_receipt("neplatné") is None


def test_sanitization_masks_personal_and_payment_data(conn):
    orders.import_receipts(conn, [receipt()])
    raw = conn.execute(
        "SELECT raw_json_sanitized, buyer_name_masked FROM etsy_receipts"
    ).fetchone()
    stored = raw["raw_json_sanitized"]
    for secret in ("jan.novak@example.com", "Jan Novák", "Dlouhá 12",
                   "Praha", "11000", "platba@example.com", "777 123 456"):
        assert secret not in stored
    assert "[masked]" in stored
    assert raw["buyer_name_masked"] == "J. N."
    # Částky a ID v sanitizovaném JSON zůstávají.
    parsed = json.loads(stored)
    assert parsed["grandtotal"]["amount"] == 790
    assert parsed["receipt_id"] == 1001
    # E-mail uvnitř volného textu recenze se maskuje také.
    orders.import_reviews(conn, [review(
        text="Pište na nekdo@example.com, prosím.")])
    text = conn.execute(
        "SELECT review_text FROM etsy_reviews").fetchone()[0]
    assert "nekdo@example.com" not in text and "[masked]" in text


# --- Import a idempotence ---

def test_import_receipts_idempotent_upsert(conn):
    first = orders.import_receipts(conn, [receipt(), receipt(1002),
                                          {"bez_id": True}])
    assert first["inserted"] == 2 and first["skipped"] == 1
    assert first["transactions_inserted"] == 2
    assert first["errors"] == []

    changed = receipt(shipped=False)
    changed["grandtotal"] = money(890)
    second = orders.import_receipts(conn, [changed, receipt(1002)])
    assert second["inserted"] == 0 and second["updated"] == 2
    assert second["transactions_inserted"] == 0
    assert second["transactions_updated"] == 2
    assert conn.execute("SELECT COUNT(*) FROM etsy_receipts").fetchone()[0] == 2
    assert conn.execute(
        "SELECT COUNT(*) FROM etsy_receipt_transactions").fetchone()[0] == 2
    row = conn.execute(
        "SELECT grandtotal_minor, is_shipped FROM etsy_receipts "
        "WHERE etsy_receipt_id=1001").fetchone()
    assert row["grandtotal_minor"] == 890 and row["is_shipped"] == 0

    # Nová neznámá hodnota nemaže dříve známou.
    sparse = {"receipt_id": 1001, "is_paid": True}
    orders.import_receipts(conn, [sparse])
    row = conn.execute(
        "SELECT grandtotal_minor FROM etsy_receipts "
        "WHERE etsy_receipt_id=1001").fetchone()
    assert row["grandtotal_minor"] == 890


def test_import_reviews_idempotent_with_and_without_id(conn):
    first = orders.import_reviews(
        conn, [review(), review(review_id=900, text="Super.")])
    second = orders.import_reviews(
        conn, [review(), review(review_id=900, text="Super.")])
    assert first["inserted"] == 2
    assert second["inserted"] == 0 and second["updated"] == 2
    assert conn.execute("SELECT COUNT(*) FROM etsy_reviews").fetchone()[0] == 2
    assert orders.import_reviews(conn, [{"rating": 9}])["skipped"] == 1


def test_schema_creates_tables_on_bare_connection(bare_conn):
    report = orders.import_receipts(bare_conn, [receipt()])
    assert report["inserted"] == 1
    tables = {row[0] for row in bare_conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"etsy_receipts", "etsy_receipt_transactions", "etsy_reviews",
            "order_issues"} <= tables
    # Bez analytických tabulek sync nic nevymýšlí.
    sync = orders.sync_to_analytics(bare_conn)
    assert sync["synced"] == 0 and "chybí" in sync["note"]


def test_sync_to_analytics_feeds_kpi_without_invented_fees(conn):
    orders.import_receipts(conn, [receipt(),
                                  receipt(1003, status="cancelled")])
    sync = orders.sync_to_analytics(conn)
    assert sync["synced"] == 1 and sync["skipped_refund_cancelled"] == 1
    orders.sync_to_analytics(conn)  # idempotentní
    row = conn.execute(
        "SELECT gross_amount, fees, net_income FROM orders "
        "WHERE etsy_receipt_id=1001").fetchone()
    assert row["gross_amount"] == 7.9
    assert row["fees"] is None and row["net_income"] is None
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM order_items").fetchone()[0] == 1


# --- Sběr přes fetcher ---

def test_collect_orders_pagination_and_transactions(conn):
    all_receipts = [receipt(1001, transactions=None),
                    receipt(1002), receipt(1003)]
    calls = []

    def fetcher(endpoint, params):
        calls.append((endpoint, dict(params)))
        if endpoint.endswith("/receipts"):
            offset, limit = params["offset"], params["limit"]
            return {"count": len(all_receipts),
                    "results": all_receipts[offset:offset + limit]}
        if endpoint.endswith("/transactions"):
            return {"count": 1, "results": [{
                "transaction_id": 9999, "listing_id": 555,
                "title": "Obraz", "quantity": 1, "is_digital": True,
                "price": money(700), "created_timestamp": NOW}]}
        if endpoint.endswith("/reviews"):
            return {"count": 1, "results": [review()]}
        raise AssertionError(endpoint)

    report = orders.collect_orders(fetcher, conn, 42, limit=2)
    assert report["receipts_fetched"] == 3
    assert report["receipt_pages"] == 2
    assert report["receipts"]["inserted"] == 3
    # Transakce se dotáhly jen pro receipt bez vložených položek.
    assert report["transactions_fetched"] == 1
    assert report["transactions"]["inserted"] == 1
    assert report["reviews"]["inserted"] == 1
    receipt_calls = [c for c in calls if c[0].endswith("/receipts")]
    assert [c[1]["offset"] for c in receipt_calls] == [0, 2]
    assert all(c[1]["limit"] == 2 for c in receipt_calls)
    assert ("/application/shops/42/receipts/1001/transactions"
            in report["endpoints"])
    assert "/application/shops/42/reviews" in report["endpoints"]
    # Opakovaný sběr je idempotentní.
    again = orders.collect_orders(fetcher, conn, 42, limit=2)
    assert again["receipts"]["inserted"] == 0
    assert again["receipts"]["updated"] == 3


def test_collect_orders_scope_error_is_blocker(conn):
    def forbidden(endpoint, params):
        error = RuntimeError("insufficient_scope: transactions_r")
        error.status_code = 403
        raise error

    with pytest.raises(orders.OrdersScopeError) as caught:
        orders.collect_orders(forbidden, conn, 42)
    assert caught.value.status_code == 403
    assert "transactions_r" in caught.value.blocker
    assert caught.value.report["receipts_fetched"] == 0
    # Žádná vymyšlená data.
    assert conn.execute("SELECT COUNT(*) FROM etsy_receipts").fetchone()[0] == 0


def test_collect_orders_scope_error_dict_and_client_object(conn):
    def error_dict(endpoint, params):
        return {"error": "Unauthorized", "status_code": 401}

    with pytest.raises(orders.OrdersScopeError):
        orders.collect_orders(error_dict, conn, 42)

    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class FakeClient:
        BASE_URL = "https://openapi.etsy.com/v3"
        shop_id = "42"

        def _request(self, method, url, params=None):
            assert method == "GET"
            if url.endswith("/receipts"):
                return FakeResponse({"count": 1, "results": [receipt()]})
            return FakeResponse({"count": 0, "results": []})

    report = orders.collect_orders(FakeClient(), conn)
    assert report["shop_id"] == 42
    assert report["receipts"]["inserted"] == 1


# --- Detekce problémů ---

def test_detect_delivery_issues(conn):
    old = NOW - 100 * 3600
    orders.import_receipts(conn, [
        receipt(1001, created=old, shipped=False),          # neodeslaná
        receipt(1002, created=NOW - 3600, shipped=False),   # čerstvá
        receipt(1003, transactions=None),                   # bez položek
        receipt(1004, status="refunded"),
        receipt(1005, status="cancelled"),
        receipt(1006),                                      # v pořádku
    ])
    orders.import_reviews(conn, [review(rating=2), review(rating=5)])
    report = orders.detect_delivery_issues(conn, now=NOW)
    types = {(issue["etsy_receipt_id"], issue["issue_type"])
             for issue in report["issues"]}
    assert (1001, "paid_unshipped_digital") in types
    assert (1002, "paid_unshipped_digital") not in types
    assert (1003, "missing_transactions") in types
    assert (1004, "refund_status") in types
    assert (1005, "cancelled_status") in types
    assert (None, "low_review") in types
    assert report["created"] == 5

    issues = orders.list_issues(conn)
    assert len(issues) == 5
    unshipped = next(i for i in issues
                     if i["issue_type"] == "paid_unshipped_digital")
    assert unshipped["severity"] == "high"
    assert "CZ:" in unshipped["suggested_reply"]
    assert "EN:" in unshipped["suggested_reply"]

    # Opakovaná detekce nevytváří duplicity a zachová stav.
    conn.execute("UPDATE order_issues SET status='acknowledged' "
                 "WHERE issue_type='low_review'")
    conn.commit()
    again = orders.detect_delivery_issues(conn, now=NOW)
    assert again["created"] == 0 and again["updated"] == 5
    assert conn.execute(
        "SELECT COUNT(*) FROM order_issues").fetchone()[0] == 5
    assert conn.execute(
        "SELECT status FROM order_issues WHERE issue_type='low_review'"
    ).fetchone()[0] == "acknowledged"

    # Po odeslání se otevřený problém sám uzavře.
    orders.import_receipts(conn, [receipt(1001, created=old, shipped=True)])
    resolved = orders.detect_delivery_issues(conn, now=NOW)
    assert resolved["auto_resolved"] == 1
    assert conn.execute(
        "SELECT status FROM order_issues "
        "WHERE issue_type='paid_unshipped_digital'").fetchone()[0] \
        == "resolved"


def test_list_summaries_have_no_personal_data(conn):
    orders.import_receipts(conn, [receipt()])
    orders.import_reviews(conn, [review(rating=4)])
    listed = orders.list_orders(conn)
    assert listed[0]["etsy_receipt_id"] == 1001
    assert listed[0]["grandtotal"] == 7.9
    assert listed[0]["items_count"] == 1
    for key in ("buyer_user_id", "buyer_name_masked", "raw_json_sanitized"):
        assert key not in listed[0]
    reviews = orders.list_reviews(conn, max_rating=4)
    assert reviews[0]["rating"] == 4
    assert "buyer_user_id" not in reviews[0]


# --- Účetnictví ---

def test_accounting_export_json_and_csv(conn):
    day = "2027-01-15"
    created = orders._timestamp(day + "T12:00:00Z")
    orders.import_receipts(conn, [
        receipt(1001, created=created, grandtotal=790),
        receipt(1002, created=created + 60, grandtotal=1210),
        receipt(1003, created=created - 40 * 86400),  # mimo období
    ])
    # Poplatky evidované jen u jedné objednávky -> celek unknown.
    conn.execute(
        "INSERT INTO orders (etsy_receipt_id, order_date, currency, "
        "gross_amount, fees, refunds) VALUES (1001, ?, 'EUR', 7.9, 1.2, 0)",
        (day,))
    conn.commit()

    data = orders.accounting_export(conn, day, day, format="json")
    assert data["orders_count"] == 2
    assert data["items_count"] == 2
    eur = data["by_currency"][0]
    assert eur["currency"] == "EUR"
    assert eur["gross"] == 20.0
    assert eur["tax"] == 1.8 and eur["vat"] == 1.8
    assert eur["shipping"] == 0.0 and eur["discounts"] == 0.0
    assert eur["fees"] is None and eur["fees_known"] == 1.2
    assert eur["fees_missing_count"] == 1
    assert data["fees"] is None
    assert any("Poplatky" in note for note in data["notes"])

    # Po doplnění evidence jsou poplatky známé.
    conn.execute(
        "INSERT INTO orders (etsy_receipt_id, order_date, currency, "
        "gross_amount, fees, refunds) VALUES (1002, ?, 'EUR', 12.1, 1.8, 0)",
        (day,))
    conn.commit()
    data = orders.accounting_export(conn, day, day, format="json")
    assert data["by_currency"][0]["fees"] == 3.0
    assert data["fees"] == 3.0

    text = orders.accounting_export(conn, day, day, format="csv")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 1
    assert rows[0]["currency"] == "EUR"
    assert rows[0]["orders_count"] == "2"
    assert rows[0]["gross"] == "20.00"
    assert rows[0]["fees"] == "3.00"

    # Bez jakékoli evidence poplatků/refundů export nesmí padnout
    # na prázdném součtu; hodnoty jsou unknown, známý součet 0.
    conn.execute("DELETE FROM orders")
    conn.commit()
    no_evidence = orders.accounting_export(conn, day, day, format="json")
    eur = no_evidence["by_currency"][0]
    assert eur["fees"] is None and eur["fees_known"] == 0.0
    assert eur["fees_missing_count"] == 2
    assert eur["refunds"] is None and eur["refunds_known"] == 0.0
    assert eur["refunds_missing_count"] == 2

    empty = orders.accounting_export(conn, "2020-01-01", "2020-01-31",
                                     format="json")
    assert empty["orders_count"] == 0 and empty["by_currency"] == []
    with pytest.raises(ValueError):
        orders.accounting_export(conn, day, day, format="xml")
