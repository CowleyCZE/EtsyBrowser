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
    "generation_runs", "generation_candidates", "generation_batches",
    "generation_quota_ledger",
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
    assert result["version_after"] == 15
    assert result["applied"] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
    assert result["backup_path"] is None  # nová databáze se nezálohuje
    assert EXPECTED_TABLES <= _tables(path)


def test_migrace_je_idempotentni(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    result = db.migrate(path)
    assert result["applied"] == []
    assert result["version_before"] == result["version_after"] == 15
    assert result["backup_path"] is None


def test_zaloha_pred_dalsi_migraci(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = db.connect(path)
    conn.execute("INSERT INTO niches (name) VALUES ('botanical wall art')")
    conn.commit()
    conn.close()

    next_version = max(version for version, _ in db.MIGRATIONS) + 1
    v2 = db.MIGRATIONS + [(next_version,
                           "CREATE TABLE testovaci (id INTEGER PRIMARY KEY);")]
    result = db.migrate(path, migrations=v2)
    assert result["applied"] == [next_version]
    assert result["backup_path"] is not None

    # Záloha obsahuje data před migrací a nemá novou tabulku.
    backup_tables = _tables(result["backup_path"])
    assert "testovaci" not in backup_tables
    conn = db.connect(result["backup_path"])
    try:
        assert conn.execute("SELECT name FROM niches").fetchone()[0] == "botanical wall art"
        assert db.current_version(conn) == 15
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


# --- Opravy: atomické migrace, záloha vždy, souvislá řada verzí ---

def test_migrace_je_atomicka_vcetne_zapisu_verze(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path, migrations=[(1, "CREATE TABLE a (id INTEGER PRIMARY KEY);")])
    conn = db.connect(path)
    conn.execute("INSERT INTO a (id) VALUES (1)")
    conn.commit()
    conn.close()
    # Druhá migrace selže uprostřed: nesmí po ní zůstat tabulka b
    # ani zapsaná verze 2, data z verze 1 zůstávají.
    failing = [(1, "CREATE TABLE a (id INTEGER PRIMARY KEY);"),
               (2, "CREATE TABLE b (id INTEGER PRIMARY KEY);\n"
                   "INSERT INTO neexistuje VALUES (1);")]
    with pytest.raises(sqlite3.Error):
        db.migrate(path, migrations=failing)
    assert "b" not in _tables(path)
    conn = db.connect(path)
    try:
        assert db.current_version(conn) == 1
        assert conn.execute("SELECT id FROM a").fetchone()[0] == 1
    finally:
        conn.close()


def test_zaloha_i_pro_neprazdnou_db_bez_verze(tmp_path):
    path = tmp_path / "manager.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE cizi (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO cizi (id) VALUES (42)")
    conn.commit()
    conn.close()
    assert path.stat().st_size > 0
    result = db.migrate(
        path, migrations=[(1, "CREATE TABLE nova (id INTEGER PRIMARY KEY);")])
    # Soubor existoval a byl neprázdný, i když verze byla 0.
    assert result["version_before"] == 0
    assert result["backup_path"] is not None
    backup_tables = _tables(result["backup_path"])
    assert "cizi" in backup_tables and "nova" not in backup_tables


def test_zalohy_maji_unikatni_nazvy(tmp_path):
    path = tmp_path / "manager.db"
    db.migrate(path)
    next_version = max(version for version, _ in db.MIGRATIONS) + 1
    first = db.migrate(
        path, migrations=db.MIGRATIONS
        + [(next_version, "CREATE TABLE t_next (id INTEGER PRIMARY KEY);")])
    second = db.migrate(
        path, migrations=db.MIGRATIONS
        + [(next_version, "CREATE TABLE t_next (id INTEGER PRIMARY KEY);"),
           (next_version + 1,
            "CREATE TABLE t_next2 (id INTEGER PRIMARY KEY);")])
    assert first["backup_path"] and second["backup_path"]
    assert first["backup_path"] != second["backup_path"]


def test_nesouvisla_rada_a_vyssi_verze_se_odmitnou(tmp_path):
    path = tmp_path / "manager.db"
    # Díra v řadě migrací (chybí verze 2).
    with pytest.raises(ValueError, match="souvislá"):
        db.migrate(path, migrations=[
            (1, "CREATE TABLE a (id INTEGER PRIMARY KEY);"),
            (3, "CREATE TABLE c (id INTEGER PRIMARY KEY);")])
    # Řada nezačínající aktuální verzí + 1.
    with pytest.raises(ValueError, match="souvislá"):
        db.migrate(path, migrations=[
            (2, "CREATE TABLE b (id INTEGER PRIMARY KEY);")])
    # Databáze s vyšší verzí, než kód zná.
    db.migrate(path)
    with pytest.raises(ValueError, match="vyšší než nejvyšší známá"):
        db.migrate(path, migrations=db.MIGRATIONS[:-1])
    # Díra v aplikovaných verzích (poškozená DB).
    conn = db.connect(path)
    conn.execute("DELETE FROM schema_migrations WHERE version = 3")
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match="souvislá"):
        db.migrate(path)
