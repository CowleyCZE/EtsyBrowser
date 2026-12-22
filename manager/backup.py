"""Zálohování a obnova databáze řídicí vrstvy (body 28 a 107).

Záloha vzniká přes SQLite backup API (konzistentní i za běhu) a zapisuje
se atomicky přes unikátní dočasný soubor. Obnova před přepsáním aktuální
databáze vytvoří její bezpečnostní zálohu a ověří integritu obnovené
databáze. Obnova smí běžet jen při zastavené aplikaci: zamčená DB
(otevřené spojení GUI/MCP) obnovu odmítne a vedlejší soubory staré DB
(-wal/-shm/-journal) se před nahrazením smažou, aby zastaralý WAL
nepoškodil obnovenou databázi ani otevřená spojení nepsala do starého
inode. Postup včetně záloh do cloudu: docs/zalohovani-databaze.md.
"""

from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

from manager import db

_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def manager_db_path() -> Path:
    """Jediné místo pro cestu k databázi řídicí vrstvy.

    Výchozí je ``db.DEFAULT_DB_PATH``; proměnná prostředí
    ``MANAGER_DB_PATH`` ji přepíše. Používají ji dotazy pro GUI
    (manager.queries), monitoring, zálohy i cloud export, aby všechny
    části pracovaly se stejnou databází.
    """
    override = os.environ.get("MANAGER_DB_PATH", "").strip()
    return Path(override) if override else db.DEFAULT_DB_PATH


def _unique_tmp(target: Path) -> Path:
    return target.with_name(
        f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp")


def _remove_sidecars(path: Path) -> None:
    """Smaže -wal/-shm/-journal vedle DB (po zavření spojení)."""
    for suffix in _SIDECAR_SUFFIXES:
        Path(str(path) + suffix).unlink(missing_ok=True)


def _copy_via_backup_api(source: Path, tmp: Path) -> None:
    """Konzistentní kopie DB přes backup API do ``tmp`` (bez přejmenování)."""
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=5)
    try:
        src.execute("PRAGMA busy_timeout = 5000")
        dst = sqlite3.connect(tmp, timeout=5)
        try:
            dst.execute("PRAGMA busy_timeout = 5000")
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    _remove_sidecars(tmp)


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
    tmp = _unique_tmp(target)
    try:
        _copy_via_backup_api(source, tmp)
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        _remove_sidecars(tmp)
        raise
    return target


def verify_database(db_path: str | Path) -> dict:
    """Ověří integritu databáze a vrátí verzi schématu a počty záznamů.

    Čte jen pro čtení (mode=ro) – ověření zálohy ji nesmí měnit ani
    přepínat do WAL.
    """
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"Databáze neexistuje: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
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


def _assert_database_stopped(target: Path) -> None:
    """Odmítne obnovu, když DB drží jiné spojení (běžící aplikace).

    Zkouší exkluzivní zámek bez čekání; u WAL navíc checkpoint
    TRUNCATE, který hlásí busy, dokud existují čtenáři/zapisovatelé.
    Spojení se vždy zavře před nahrazením souboru.
    """
    conn = sqlite3.connect(target, timeout=0)
    try:
        conn.execute("PRAGMA busy_timeout = 0")
        try:
            conn.execute("BEGIN EXCLUSIVE")
            conn.execute("ROLLBACK")
        except sqlite3.OperationalError as exc:
            raise RuntimeError(
                f"Databáze {target} je zamčená jiným spojením "
                f"({exc}); obnovu lze provést jen při zastavené "
                "aplikaci (zavři GUI i MCP server) a zopakovat."
            ) from exc
        try:
            busy = conn.execute(
                "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        except sqlite3.Error:
            busy = 0
        if busy:
            raise RuntimeError(
                f"Databázi {target} stále používá jiné spojení "
                "(WAL checkpoint je busy); obnovu lze provést jen "
                "při zastavené aplikaci (zavři GUI i MCP server) "
                "a zopakovat.")
    finally:
        conn.close()


def restore_database(backup_path: str | Path,
                     db_path: str | Path | None = None) -> dict:
    """Obnoví databázi ze zálohy; aktuální databázi předem zálohuje.

    Bez ``db_path`` obnovuje do databáze z ``manager_db_path()``
    (tedy i do cesty z ``MANAGER_DB_PATH``). Vrací cestu
    k bezpečnostní záloze původní databáze (nebo None) a výsledek
    ověření obnovené databáze.

    Jen při zastavené aplikaci (bod 107): zamčená cílová DB obnovu
    odmítne RuntimeError bez jakékoli změny. Vedlejší -wal/-shm/
    -journal soubory staré DB se před nahrazením smažou.
    """
    backup = Path(backup_path)
    check = verify_database(backup)
    if check["integrity"] != "ok":
        raise ValueError(f"Záloha {backup} neprošla kontrolou integrity: {check['integrity']}")
    target = Path(db_path) if db_path else manager_db_path()
    if target.exists() and backup.resolve() == target.resolve():
        raise ValueError("Záloha a cílová databáze jsou tentýž soubor; "
                         "obnova se neprovádí.")
    safety_backup = None
    if target.is_file():
        _assert_database_stopped(target)
        safety_backup = backup_database(target)
        # Po bezpečnostní záloze zámek ověřit znovu: mezitím mohla
        # aplikace nastartovat a psát do starého inode.
        _assert_database_stopped(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = _unique_tmp(target)
    try:
        _copy_via_backup_api(backup, tmp)
        _remove_sidecars(target)
        tmp.replace(target)
        _remove_sidecars(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        _remove_sidecars(tmp)
        raise
    restored = verify_database(target)
    # Ověření WAL databáze mohlo znovu založit prázdné -wal/-shm;
    # po checkpointu je uklidit, ať obnovená DB začíná čistě.
    conn = sqlite3.connect(target, timeout=5)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    _remove_sidecars(target)
    return {"safety_backup": str(safety_backup) if safety_backup else None,
            "restored": restored}
