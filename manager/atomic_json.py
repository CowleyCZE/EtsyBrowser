"""Atomický zápis JSON registrů a metadat (bod 107).

Jediný společný helper pro všechny JSON evidence (SKU registr,
šablony mockupů, sidecary, listing_data.json, stav migrace,
pending-sync): zápis jde do unikátního dočasného souboru ve stejné
složce, po ``flush`` + ``fsync`` se atomicky přejmenuje přes cíl
(``os.replace``) a složka se best-effort fsyncne. Pád uprostřed
zápisu tak nikdy nenechá poškozený/půlený JSON – buď platí stará,
nebo nová verze celá. Unikátní tmp jméno (pid + uuid) brání kolizi
souběžných zápisů z GUI/MCP.

Přímý ``open(cíl, "w")`` + ``json.dump`` pro registry/metadata je
zakázaný; nové zápisy musí používat tento helper.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path


def _fsync_dir(directory: Path) -> None:
    """Best-effort fsync složky (trvanlivost rename); chyby ignoruje."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_text(path: str | Path, text: str, *,
                      mode: int | None = None) -> Path:
    """Atomicky zapíše text; zachová práva existujícího souboru.

    ``mode`` (např. 0o600 pro citlivé evidence) má přednost před
    právy existujícího cíle. Při chybě dočasný soubor uklidí a
    původní cíl nechá nedotčený.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if mode is None and target.is_file() and not target.is_symlink():
        mode = target.stat().st_mode & 0o777
    tmp = target.with_name(
        f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                     mode if mode is not None else 0o644)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(target.parent)
    return target


def atomic_write_json(path: str | Path, data, *, indent: int = 2,
                      ensure_ascii: bool = False, sort_keys: bool = False,
                      mode: int | None = None) -> Path:
    """Atomicky zapíše ``data`` jako JSON (viz modulový docstring)."""
    text = json.dumps(data, indent=indent, ensure_ascii=ensure_ascii,
                      sort_keys=sort_keys) + "\n"
    return atomic_write_text(path, text, mode=mode)
