"""Export zálohy pro cloud (bod 76) — offline, bez účtu majitele.

Vytvoří balíček (ZIP) s konzistentní zálohou databáze, volitelně dalšími
soubory/složkami (produktový sklad) a manifestem se SHA-256 otisky.
Balíček se ukládá do exportní složky, kterou majitel synchronizuje přes
desktopového klienta Google Drive / OneDrive — kód sám nikam nic
nenahrává a nepotřebuje žádné přihlašovací údaje. Tajemství se do
balíčku nikdy nepřidávají: denylist vzorů (``*token*``,
``credentials*``, ``*.p12``, ``*.pem``, ``*.key``, ``id_rsa*``,
``.env*``, ``config.json``) platí pro každý soubor bez ohledu na
složku, takže např. ``etsy_tokens.json`` ani ``credentials.json``
se do exportu nedostanou. Screenshoty chyb (``error_*.png``,
mohou zachytit osobní údaje, bod 99) se také neexportují.
Postup pro majitele: docs/cloudove-zalohy.md.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import tempfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from manager import backup as backup_mod

MANIFEST_NAME = "manifest.json"
DB_ARCNAME = "manager.db"
FORBIDDEN_PATTERNS = (
    "*token*",
    "credentials*",
    "*.p12",
    "*.pem",
    "*.key",
    "id_rsa*",
    ".env*",
    "config.json",
    "error_*.png",
)


def _is_forbidden(path: Path) -> bool:
    name = path.name.lower()
    if any(part.lower() in ("logs", "screenshots") for part in path.parts):
        return True
    return any(fnmatch.fnmatchcase(name, pattern)
               for pattern in FORBIDDEN_PATTERNS)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def create_export_bundle(db_path: str | Path | None = None,
                         export_dir: str | Path = "data/cloud-export",
                         extra_paths: list[str | Path] | None = None,
                         now: datetime | None = None) -> Path:
    """Vytvoří ZIP balíček zálohy v exportní složce a vrátí jeho cestu.

    Bez ``db_path`` exportuje databázi z
    ``manager.backup.manager_db_path()`` (tedy i cestu
    z ``MANAGER_DB_PATH``), stejně jako GUI přehledy a monitoring.
    """
    db_path = Path(db_path) if db_path else backup_mod.manager_db_path()
    now = now or datetime.now()
    export_dir = Path(export_dir)
    export_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    bundle = export_dir / f"etsybrowser-zaloha-{stamp}.zip"
    counter = 1
    while bundle.exists():
        counter += 1
        bundle = export_dir / f"etsybrowser-zaloha-{stamp}-{counter}.zip"

    entries: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        db_backup = backup_mod.backup_database(db_path, Path(tmp))
        files: list[tuple[Path, str]] = [(db_backup, DB_ARCNAME)]
        for raw in extra_paths or []:
            path = Path(raw)
            if not path.exists():
                raise FileNotFoundError(f"Cesta k záloze neexistuje: {path}")
            candidates = [path] if path.is_file() else sorted(
                p for p in path.rglob("*") if p.is_file())
            for candidate in candidates:
                if _is_forbidden(candidate):
                    continue
                arc = candidate.name if path.is_file() else \
                    f"{path.name}/{candidate.relative_to(path).as_posix()}"
                files.append((candidate, arc))
        tmp_bundle = bundle.with_suffix(".zip.tmp")
        with zipfile.ZipFile(tmp_bundle, "w", zipfile.ZIP_DEFLATED) as zf:
            for source, arcname in files:
                data = source.read_bytes()
                zf.writestr(arcname, data)
                entries.append({"path": arcname, "size": len(data),
                                "sha256": _sha256(data)})
            manifest = {"created_at": now.isoformat(timespec="seconds"),
                        "kind": "etsybrowser-cloud-backup",
                        "files": entries}
            zf.writestr(MANIFEST_NAME,
                        json.dumps(manifest, ensure_ascii=False, indent=2))
        tmp_bundle.replace(bundle)
    return bundle


def verify_export_bundle(bundle_path: str | Path) -> dict:
    """Ověří otisky všech souborů a integritu databáze v balíčku."""
    bundle = Path(bundle_path)
    if not bundle.is_file():
        raise FileNotFoundError(f"Balíček neexistuje: {bundle}")
    with zipfile.ZipFile(bundle) as zf:
        names = zf.namelist()
        if MANIFEST_NAME not in names:
            raise ValueError("Balíček neobsahuje manifest.json.")
        manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
        mismatches = []
        for entry in manifest.get("files", []):
            if entry["path"] not in names:
                mismatches.append(f"chybí {entry['path']}")
                continue
            data = zf.read(entry["path"])
            if len(data) != entry["size"] or _sha256(data) != entry["sha256"]:
                mismatches.append(f"otisk nesedí: {entry['path']}")
        db_info = None
        if DB_ARCNAME in names:
            with tempfile.TemporaryDirectory() as tmp:
                extracted = Path(tmp) / DB_ARCNAME
                extracted.write_bytes(zf.read(DB_ARCNAME))
                db_info = backup_mod.verify_database(extracted)
    ok = not mismatches and db_info is not None and db_info["integrity"] == "ok"
    return {"ok": ok, "created_at": manifest.get("created_at"),
            "files": len(manifest.get("files", [])),
            "mismatches": mismatches, "database": db_info}


def prune_export_bundles(export_dir: str | Path, keep: int = 8) -> list[Path]:
    """Smaže nejstarší balíčky nad počet `keep`; vrací smazané cesty."""
    if keep < 1:
        raise ValueError("keep musí být aspoň 1.")
    bundles = sorted(Path(export_dir).glob("etsybrowser-zaloha-*.zip"),
                     key=lambda p: p.stat().st_mtime)
    removed = bundles[:-keep] if len(bundles) > keep else []
    for path in removed:
        path.unlink()
    return removed


def backup_due(last_backup_at: datetime | None, interval_days: int = 7,
               now: datetime | None = None) -> bool:
    """True, pokud od poslední zálohy uplynul interval (nebo žádná není)."""
    if last_backup_at is None:
        return True
    now = now or datetime.now()
    return now - last_backup_at >= timedelta(days=interval_days)
