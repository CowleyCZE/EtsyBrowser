"""Offline testy read-only health přehledu produktů/listingů (bod 134)."""

import json
import sqlite3
from datetime import date

import pytest

from manager import db, listing_health, listing_snapshots

TODAY = date(2026, 12, 24)
BACKUP_OK = {"last_success_at": "2026-12-23T03:00:00",
             "last_error": "", "last_bundle": "zaloha.zip.enc"}


@pytest.fixture()
def conn(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    connection = db.connect(path)
    yield connection
    connection.close()


def _complete_product(conn, tmp_path):
    proof = tmp_path / "licence.txt"
    proof.write_text("doklad", encoding="utf-8")
    conn.execute(
        "INSERT INTO products (sku, name, product_type, "
        "production_status) VALUES ('SP-261224-01-S', 'Obraz', "
        "'single', 'ready')")
    for name, kind, final in (
            ("mockup.jpg", "marketing", 0),
            ("print.jpg", "print", 1),
            ("delivery.zip", "delivery", 1)):
        conn.execute(
            "INSERT INTO product_files (product_id, file_name, "
            "file_type, path, is_final) VALUES (1, ?, ?, ?, ?)",
            (name, kind, name, final))
    conn.execute(
        "INSERT INTO licenses_assets (product_id, source, license, "
        "proof_path, allowed_use, covered_assets) VALUES "
        "(1, 'test', 'test licence', ?, 'komerční prodej', ?)",
        (str(proof), json.dumps(["print.jpg", "delivery.zip"])))
    conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, url, "
        "title, price, currency, state, link_verified_at, "
        "link_source, files_uploaded) VALUES (1, 111, "
        "'https://www.etsy.com/listing/111', 'Obraz', 7.9, 'EUR', "
        "'active', '2026-12-23 08:00:00', 'etsy_sync', 1)")
    for fee_type in ("listing", "transaction", "payment_processing",
                     "regulatory", "vat_on_fees"):
        conn.execute(
            "INSERT INTO fee_rates (fee_type, country, rate_percent, "
            "currency, valid_from, source) VALUES (?, 'CZ', 1, 'EUR', "
            "'2026-01-01', 'test')", (fee_type,))
    conn.execute(
        "INSERT INTO traffic_analytics (listing_id, period_start, "
        "period_end, visits, views, favorites, traffic_source, "
        "source, dimension, etsy_listing_id) VALUES (1, "
        "'2026-12-01', '2026-12-23', 10, 12, 2, '', 'test', "
        "'listing', 111)")
    conn.executescript(listing_snapshots.SNAPSHOT_TABLE_SQL)
    for day, views, favorers in (("2026-12-23", 100, 5),
                                 ("2026-12-24", 115, 6)):
        listing_snapshots.record_snapshot(
            conn, {"listing_id": 111, "state": "active",
                   "views": views, "num_favorers": favorers},
            snapshot_date=day, captured_at=f"{day}T08:00:00Z")
    conn.commit()


def test_health_complete_product_is_ok(conn, tmp_path):
    _complete_product(conn, tmp_path)
    changes = conn.total_changes

    report = listing_health.listing_health(
        conn, backup_status=BACKUP_OK, today=TODAY)

    assert conn.total_changes == changes  # read-only
    assert report["status"] == "ok"
    assert report["automatic_actions"] is False
    assert report["summary"] == {"products": 1, "listings": 1,
                                 "by_status": {"ok": 1},
                                 "next_actions": 0}
    assert report["next_actions"] == []
    assert report["unknown"] == []
    product = report["products"][0]
    assert product["checks"]["license"]["status"] == "ok"
    assert product["checks"]["delivery"]["status"] == "ok"
    listing = product["listings"][0]
    assert listing["checks"]["snapshots"]["details"][
        "latest_increment"]["views_increment"] == 15


def test_health_empty_database_is_explicitly_unknown(conn):
    report = listing_health.listing_health(conn, today=TODAY)

    assert report["products"] == []
    assert report["status"] in ("attention", "unknown")
    assert "stav zálohy" in report["unknown"]
    assert any("fee_rates" in item or "sazba" in item
               for item in report["unknown"])
    codes = [action["code"] for action in report["next_actions"]]
    assert "backup_unknown" in codes
    assert "fee_rates_missing" in codes
    assert all(action["automatic"] is False
               for action in report["next_actions"])


def test_health_incomplete_product_prioritizes_actions(conn):
    conn.execute(
        "INSERT INTO products (sku, name, product_type) VALUES "
        "('SP-261224-02-B', 'Bundle', 'bundle')")
    conn.execute(
        "INSERT INTO listings (product_id, etsy_listing_id, title, "
        "state, files_uploaded) VALUES (1, 222, 'Bundle', 'draft', 0)")
    conn.commit()

    report = listing_health.listing_health(
        conn, delivery_urls={"SP-261224-02-B": None}, today=TODAY)

    product = report["products"][0]
    assert report["status"] == "blocked"
    assert product["checks"]["license"]["status"] == "blocked"
    assert product["checks"]["files"]["status"] == "blocked"
    assert product["checks"]["delivery"]["status"] == "blocked"
    listing = product["listings"][0]
    assert listing["checks"]["link"]["status"] == "attention"
    assert listing["checks"]["state"]["status"] == "attention"
    assert listing["checks"]["price_fees"]["status"] == "blocked"
    # Chybějící návštěvnost/snapshoty jsou neznámé, ne nula.
    assert listing["checks"]["traffic"]["status"] == "unknown"
    assert listing["checks"]["snapshots"]["status"] == "unknown"
    priorities = [a["priority"] for a in report["next_actions"]]
    assert priorities == sorted(priorities)
    first_codes = {a["code"] for a in report["next_actions"]
                   if a["priority"] == 1}
    assert {"license_incomplete", "final_files_missing",
            "delivery_url_missing"} <= first_codes
    for action in report["next_actions"]:
        assert action["reason"]
        assert action["tool"] or action["gui"]


def test_health_missing_optional_tables_and_columns():
    bare = sqlite3.connect(":memory:")
    bare.executescript("""
        CREATE TABLE products (id INTEGER PRIMARY KEY, sku TEXT,
                               name TEXT, product_type TEXT);
        CREATE TABLE listings (id INTEGER PRIMARY KEY,
                               product_id INTEGER,
                               etsy_listing_id INTEGER, title TEXT,
                               price REAL, currency TEXT, state TEXT);
        INSERT INTO products VALUES (1, 'SP-1-S', 'Obraz', 'single');
        INSERT INTO listings VALUES (1, 1, 111, 'Obraz', 7.9,
                                     'EUR', 'active');
    """)

    report = listing_health.listing_health(bare, today=TODAY)

    product = report["products"][0]
    assert product["checks"]["license"]["status"] == "unknown"
    assert product["checks"]["files"]["status"] == "unknown"
    assert product["checks"]["delivery"]["status"] == "unknown"
    listing = product["listings"][0]
    assert listing["checks"]["link"]["status"] == "unknown"
    assert listing["checks"]["files_uploaded"]["status"] == "unknown"
    assert listing["checks"]["traffic"]["status"] == "unknown"
    assert listing["checks"]["snapshots"]["status"] == "unknown"
    assert report["fee_rates"]["details"]["table_exists"] is False
    assert report["unknown"]
    bare.close()


def test_health_product_filter_and_backup_error(conn, tmp_path):
    _complete_product(conn, tmp_path)
    report = listing_health.product_health(
        conn, 1, backup_status={"last_error": "rclone selhal"},
        today=TODAY)
    assert report["summary"]["products"] == 1
    assert report["backup"]["status"] == "attention"
    assert report["status"] == "attention"
    assert report["next_actions"][0]["code"] == "backup_error"

    missing = listing_health.listing_health(
        conn, sku="NEEXISTUJE", backup_status=BACKUP_OK, today=TODAY)
    assert missing["products"] == []
    assert missing["status"] == "unknown"
