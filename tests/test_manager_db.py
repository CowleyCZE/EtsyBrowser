"""Offline testy databáze řídicí vrstvy (bod 22): migrace, záloha, idempotence."""

import sqlite3

import pytest

from manager import db

EXPECTED_TABLES = {
    "niches", "keywords", "competitors", "competitor_listings", "product_ideas",
    "products", "product_files", "licenses_assets", "listings", "prices_costs",
    "orders", "order_items", "traffic_analytics", "campaigns", "content_items",
    "experiments", "tasks", "sources_observations", "ai_recommendations",
    "change_log", "research_runs", "jobs", "approvals", "fee_rates",
}


def _tables(path):
    conn = db.connect(path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        return {r[0] for r in rows}
    finally:
        conn.close()


def test_migrace_vytvori_vsech_24_tabulek(tmp_path):
    path = tmp_path / "manager.db"
    result = db.migrate(path)
    assert result["version_before"] == 0
    assert result["version_after"] == 4
    assert result["applied"] == [1, 2, 3, 4]
    assert result["backup_path"] is None  # nová databáze se nezálohuje
    assert EXPECTED_TABLES <= _tables(path)


def test_migrace_je_idempotentni(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    result = db.migrate(path)
    assert result["applied"] == []
    assert result["version_before"] == result["version_after"] == 4
    assert result["backup_path"] is None


def test_zaloha_pred_dalsi_migraci(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = db.connect(path)
    conn.execute("INSERT INTO niches (name) VALUES ('botanical wall art')")
    conn.commit()
    conn.close()

    v2 = db.MIGRATIONS + [(99, "CREATE TABLE testovaci (id INTEGER PRIMARY KEY);")]
    result = db.migrate(path, migrations=v2)
    assert result["applied"] == [99]
    assert result["backup_path"] is not None

    # Záloha obsahuje data před migrací a nemá novou tabulku.
    backup_tables = _tables(result["backup_path"])
    assert "testovaci" not in backup_tables
    conn = db.connect(result["backup_path"])
    try:
        assert conn.execute("SELECT name FROM niches").fetchone()[0] == "botanical wall art"
        assert db.current_version(conn) == 4
    finally:
        conn.close()


def test_sku_je_unikatni_a_vazby_funguji(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = db.connect(path)
    try:
        conn.execute(
            "INSERT INTO products (sku, product_folder_path) VALUES (?, ?)",
            ("SP-261212-01-S", "automation/02_Warehouse/Singles/SP-261212-01-S_test"),
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO products (sku) VALUES ('SP-261212-01-S')")
        # Cizí klíč: soubor bez produktu nelze vložit.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO product_files (product_id, file_name, path) VALUES (999, 'a.jpg', 'a.jpg')"
            )
    finally:
        conn.close()


def test_schema_neobsahuje_pole_pro_tajemstvi(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = db.connect(path)
    try:
        columns = set()
        for table in EXPECTED_TABLES:
            for row in conn.execute(f"PRAGMA table_info({table})"):
                columns.add(row[1].lower())
    finally:
        conn.close()
    zakazana = {"password", "api_key", "access_token", "refresh_token", "secret", "token"}
    assert not (columns & zakazana)


def test_approvals_typy_a_rozhodnuti(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = db.connect(path)
    try:
        conn.execute(
            "INSERT INTO approvals (approval_type, entity_type, entity_id, requested_by) "
            "VALUES ('production', 'product_ideas', 1, 'ai')"
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO approvals (approval_type, entity_type, entity_id) "
                "VALUES ('neznamy_typ', 'products', 1)"
            )
    finally:
        conn.close()
