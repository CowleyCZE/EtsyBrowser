"""Bod 120: převzetí existujícího Etsy listingu do evidence."""

import sqlite3

from manager import db, listing_links

LISTING = {"listing_id": 4644057214, "title": "Two Storks at Sunset",
           "state": "active",
           "price": {"amount": 590, "divisor": 100, "currency_code": "EUR"}}


def test_adopt_vytvori_externi_produkt_a_overenou_vazbu(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = sqlite3.connect(path)
    try:
        result = listing_links.adopt_listing(conn, dict(LISTING))
        conn.commit()
        assert result == {"sku": "EXT-4644057214",
                          "etsy_listing_id": 4644057214,
                          "state": "active", "created": True,
                          "verified": True}
        # Idempotence: druhé převzetí nevytvoří duplicitu.
        again = listing_links.adopt_listing(conn, dict(LISTING))
        conn.commit()
        assert again["created"] is False
        assert conn.execute(
            "SELECT COUNT(*) FROM products").fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM listings").fetchone()[0] == 1
    finally:
        conn.close()
    links = listing_links.all_db_links(db_path=path)
    link = links["by_sku"]["EXT-4644057214"]
    assert link["verified"] is True
    assert link["link_source"] == "etsy_sync"
    assert link["state"] == "active"
