"""Zálohování a obnova databáze řídicí vrstvy (bod 28).

Záloha vzniká přes SQLite backup API (konzistentní i za běhu) a zapisuje
se atomicky přes dočasný soubor. Obnova před přepsáním aktuální databáze
vytvoří její bezpečnostní zálohu a ověří integritu obnovené databáze.
Postup včetně záloh do cloudu: docs/zalohovani-databaze.md.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path

from manager import db


def manager_db_path() -> Path:
    """Jediné místo pro cestu k databázi řídicí vrstvy.

    Výchozí je ``db.DEFAULT_DB_PATH``; proměnná prostředí
    ``MANAGER_DB_PATH`` ji přepíše. Používají ji dotazy pro GUI
    (manager.queries), monitoring, zálohy i cloud export, aby všechny
    části pracovaly se stejnou databází.
    """
    override = os.environ.get("MANAGER_DB_PATH", "").strip()
    return Path(override) if override else db.DEFAULT_DB_PATH


def backup_database(db_path: str | Path | None = None,
                    backup_dir: str | Path | None = None) -> Path:
    """Vytvoří zálohu databáze a vrátí cestu k ní.

    Bez ``db_path`` zálohuje databázi z ``manager_db_path()``
    (tedy i cestu z ``MANAGER_DB_PATH``).
    """
    source = Path(db_path) if db_path else manager_db_path()
    if not source.is_file():
        raise FileNotFoundError(f"Databáze neexistuje: {source}")
    target_dir = Path(backup_dir) if backup_dir else source.parent / "backups"
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = target_dir / f"{source.stem}-{stamp}{source.suffix}"
    counter = 1
    while target.exists():
        counter += 1
        target = target_dir / f"{source.stem}-{stamp}-{counter}{source.suffix}"
    tmp = target.with_suffix(target.suffix + ".tmp")
    src = sqlite3.connect(source)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    tmp.replace(target)
    return target


def verify_database(db_path: str | Path) -> dict:
    """Ověří integritu databáze a vrátí verzi schématu a počty záznamů."""
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"Databáze neexistuje: {path}")
    conn = db.connect(path)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {}
        for table in ("products", "listings", "research_runs", "approvals", "change_log"):
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
                (table,)).fetchone()
            counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] \
                if exists else None
        return {"integrity": integrity, "version": db.current_version(conn), "counts": counts}
    finally:
        conn.close()


def restore_database(backup_path: str | Path,
                     db_path: str | Path | None = None) -> dict:
    """Obnoví databázi ze zálohy; aktuální databázi předem zálohuje.

    Bez ``db_path`` obnovuje do databáze z ``manager_db_path()``
    (tedy i do cesty z ``MANAGER_DB_PATH``). Vrací cestu
    k bezpečnostní záloze původní databáze (nebo None) a výsledek
    ověření obnovené databáze.
    """
    backup = Path(backup_path)
    check = verify_database(backup)
    if check["integrity"] != "ok":
        raise ValueError(f"Záloha {backup} neprošla kontrolou integrity: {check['integrity']}")
    target = Path(db_path) if db_path else manager_db_path()
    safety_backup = None
    if target.is_file():
        safety_backup = backup_database(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    src = sqlite3.connect(backup)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    tmp.replace(target)
    return {"safety_backup": str(safety_backup) if safety_backup else None,
            "restored": verify_database(target)}
