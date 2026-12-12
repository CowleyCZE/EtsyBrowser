"""Offline testy zálohování a obnovy databáze řídicí vrstvy (bod 28)."""

import pytest

from manager import backup, db


def _db_with_product(tmp_path, sku="SP-261212-01-S"):
    path = tmp_path / "manager.db"
    db.migrate(path)
    conn = db.connect(path)
    conn.execute("INSERT INTO products (sku, name) VALUES (?, 'Botanical')", (sku,))
    conn.commit()
    conn.close()
    return path


def test_zaloha_a_obnova_na_kopii(tmp_path):
    path = _db_with_product(tmp_path)
    backup_path = backup.backup_database(path, tmp_path / "backups")
    assert backup_path.is_file()
    check = backup.verify_database(backup_path)
    assert check["integrity"] == "ok" and check["counts"]["products"] == 1

    # Po záloze databázi změníme; obnova musí vrátit původní stav.
    conn = db.connect(path)
    conn.execute("INSERT INTO products (sku) VALUES ('SP-261212-02-B')")
    conn.commit()
    conn.close()

    result = backup.restore_database(backup_path, path)
    assert result["restored"]["integrity"] == "ok"
    assert result["restored"]["counts"]["products"] == 1
    # Bezpečnostní záloha zachovala stav před obnovou (2 produkty).
    assert result["safety_backup"] is not None
    assert backup.verify_database(result["safety_backup"])["counts"]["products"] == 2


def test_obnova_do_noveho_umisteni_a_chyby(tmp_path):
    path = _db_with_product(tmp_path)
    backup_path = backup.backup_database(path)
    target = tmp_path / "nova" / "manager.db"
    result = backup.restore_database(backup_path, target)
    assert result["safety_backup"] is None
    assert backup.verify_database(target)["counts"]["products"] == 1

    with pytest.raises(FileNotFoundError):
        backup.backup_database(tmp_path / "neexistuje.db")
    with pytest.raises(FileNotFoundError):
        backup.restore_database(tmp_path / "neexistuje.db", target)
