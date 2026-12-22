"""Pending-sync záznamy reconciliace vícekrokových operací (bod 107).

Operace typu „Etsy API akce → lokální evidence (DB/metadata/registr)“
nejsou atomické napříč úložišti. Když vnější akce uspěje a evidence
selže, nesmí zůstat tichý nesoulad (a schválení nesmí jít tiše použít
znovu): vznikne pending-sync záznam v ``pending_sync.json`` vedle
databáze řídicí vrstvy (přepis ``MANAGER_PENDING_SYNC_PATH``).
Souborová evidence přežije i selhání samotné DB (zámek/poškození),
proto není tabulka v DB. Zápis je atomický
(:mod:`manager.atomic_json`) pod mezprocesovým zámkem.

Záznamy se při importu hlásí v reportu (manager.importer) a majitel/
reconciliace je po dodatečné synchronizaci uzavře přes
:func:`resolve_pending_sync`. Detail záznamu se sanitizuje: klíče
připomínající tajemství se vynechají a hodnoty se zkrátí, aby se do
evidence nikdy nedostaly tokeny/hesla.
"""

from __future__ import annotations

import contextlib
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from manager.atomic_json import atomic_write_json

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows nemá fcntl
    fcntl = None

_SECRET_KEY_PARTS = ("token", "secret", "password", "passwd", "api_key",
                     "apikey", "credential", "authorization")
_MAX_TEXT = 500


def pending_sync_path(db_path: str | Path | None = None) -> Path:
    """Cesta k pending-sync souboru (env přepis, jinak vedle DB)."""
    override = os.environ.get("MANAGER_PENDING_SYNC_PATH", "").strip()
    if override:
        return Path(override)
    if db_path:
        return Path(db_path).parent / "pending_sync.json"
    env_db = os.environ.get("MANAGER_DB_PATH", "").strip()
    if env_db:
        return Path(env_db).parent / "pending_sync.json"
    from manager import db as manager_db

    return manager_db.DEFAULT_DB_PATH.parent / "pending_sync.json"


def _sanitize(value):
    if isinstance(value, dict):
        return {str(k): _sanitize(v) for k, v in value.items()
                if not any(part in str(k).lower()
                           for part in _SECRET_KEY_PARTS)}
    if isinstance(value, (list, tuple)):
        return [_sanitize(v) for v in value[:50]]
    if isinstance(value, str):
        return value[:_MAX_TEXT]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:_MAX_TEXT]


@contextlib.contextmanager
def _locked(path: Path):
    """Mezprocesový zámek nad pending-sync souborem (best-effort)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        yield
        return
    fd = os.open(path.with_name(path.name + ".lock"),
                 os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _load(path: Path) -> dict:
    """Načte evidenci; poškozený soubor zachová bokem a začne znovu."""
    if not path.is_file():
        return {"version": 1, "entries": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("entries"), list):
            return data
        raise ValueError("neočekávaný formát")
    except (OSError, ValueError):
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        preserved = path.with_name(f"{path.name}.corrupt-{stamp}")
        counter = 1
        while preserved.exists():
            counter += 1
            preserved = path.with_name(
                f"{path.name}.corrupt-{stamp}-{counter}")
        try:
            path.replace(preserved)
        except OSError:
            pass
        return {"version": 1, "entries": [],
                "preserved_corrupt": str(preserved)}


def record_pending_sync(action: str, detail: dict | None = None,
                        error: str | BaseException | None = None,
                        db_path: str | Path | None = None,
                        path: str | Path | None = None) -> dict:
    """Zapíše reconciliační záznam a vrátí ho (vč. ``id`` a cesty).

    Volající po úspěšné vnější akci a selhané evidenci; záznam říká,
    co se na Etsy/lokálně stalo a co je potřeba dodatečně srovnat.
    """
    target = Path(path) if path else pending_sync_path(db_path)
    entry = {
        "id": uuid.uuid4().hex[:12],
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "action": str(action)[:_MAX_TEXT],
        "detail": _sanitize(detail or {}),
        "error": (str(error)[:_MAX_TEXT] if error is not None else None),
        "status": "pending",
    }
    with _locked(target):
        data = _load(target)
        data["entries"].append(entry)
        atomic_write_json(target, data, mode=0o600)
    return {**entry, "path": str(target)}


def list_pending_sync(db_path: str | Path | None = None,
                      path: str | Path | None = None,
                      include_resolved: bool = False) -> list[dict]:
    """Čekající (nebo všechny) reconciliační záznamy; bez zápisu.

    Poškozený soubor vrací jako jeden syntetický záznam
    ``pending_sync_corrupt``, aby se nesoulad neztratil tiše –
    samotný soubor se při čtení nemění (zachová ho až další zápis).
    """
    target = Path(path) if path else pending_sync_path(db_path)
    if not target.is_file():
        return []
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise ValueError("neočekávaný formát")
    except (OSError, ValueError) as exc:
        return [{"id": None, "action": "pending_sync_corrupt",
                 "status": "pending", "detail": {"path": str(target)},
                 "error": str(exc)[:_MAX_TEXT]}]
    return [e for e in entries if isinstance(e, dict)
            and (include_resolved or e.get("status") == "pending")]


def resolve_pending_sync(entry_id: str,
                         db_path: str | Path | None = None,
                         path: str | Path | None = None,
                         resolution: str = "") -> bool:
    """Uzavře záznam po reconciliaci; True, když se našel a uzavřel."""
    target = Path(path) if path else pending_sync_path(db_path)
    if not target.is_file():
        return False
    with _locked(target):
        data = _load(target)
        found = False
        for entry in data["entries"]:
            if isinstance(entry, dict) and entry.get("id") == entry_id \
                    and entry.get("status") == "pending":
                entry["status"] = "resolved"
                entry["resolved_at"] = datetime.now(
                    timezone.utc).isoformat(timespec="seconds")
                if resolution:
                    entry["resolution"] = str(resolution)[:_MAX_TEXT]
                found = True
        if found:
            atomic_write_json(target, data, mode=0o600)
        return found
