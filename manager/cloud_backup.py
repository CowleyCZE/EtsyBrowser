"""Export zálohy pro cloud (body 76 a 107) — offline, bez účtu majitele.

Vytvoří balíček (ZIP) s konzistentní zálohou databáze, volitelně dalšími
soubory/složkami (produktový sklad) a manifestem se SHA-256 otisky.
Balíček se ukládá do exportní složky, kterou majitel synchronizuje přes
desktopového klienta Google Drive / OneDrive — kód sám nikam nic
nenahrává a nepotřebuje žádné přihlašovací údaje.

Bezpečnost exportu (bod 107):
- symlinky se nikdy nenásledují ani neexportují (ani symlink
  s nevinným názvem mířící na .env mimo sklad); vynechané položky
  se hlásí do logu i do manifestu (``skipped``),
- rozšířený denylist tajemství platí pro každý díl cesty
  (``*secret*``, ``*.env*`` kdekoli, ``*token*``, ``*credential*``,
  ``*password*``, klíče/certifikáty, ``*.db-wal``/``*.db-shm``,
  ``config.json``, screenshoty chyb),
- soubory se do ZIPu streamují po blocích (žádné ``read_bytes``
  celého souboru do paměti), otisk se počítá za běhu,
- volitelné šifrování heslem: celý ZIP se zašifruje po blocích
  (Fernet/AES z balíčku ``cryptography``, klíč PBKDF2-HMAC-SHA256);
  bez nainstalované knihovny se šifrovaný export odmítne místo
  tichého nešifrovaného balíčku. Výsledek má příponu ``.zip.enc``,
- verify hlásí i soubory navíc mimo manifest a limituje dekompresi
  (počet položek, celková i jednotlivá rozbalená velikost, poměr
  komprese) proti zip bombám; čte streamovaně.

Postup pro majitele: docs/cloudove-zalohy.md.
"""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import logging
import os
import tempfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from manager import backup as backup_mod

logger = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"
DB_ARCNAME = "manager.db"
FORBIDDEN_PATTERNS = (
    "*secret*",
    "*.env*",
    ".env*",
    "*token*",
    "*credential*",
    "*password*",
    "*passwd*",
    "*api_key*",
    "*apikey*",
    "*.p12",
    "*.pfx",
    "*.pem",
    "*.key",
    "*.kdbx",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    ".netrc",
    "config.json",
    "error_*.png",
    "*.db-wal",
    "*.db-shm",
    "*.db-journal",
    "*.sqlite-wal",
    "*.sqlite-shm",
    "*.sqlite3-wal",
    "*.sqlite3-shm",
    "pending_sync.json",
    "uploader_processed.json",
    "pending_sync.json.lock",
)

_CHUNK = 1024 * 1024
# Limity dekomprese při verify (zip bomba): konzervativní pro sklad
# digitálních produktů, přepsatelné parametry verify_export_bundle.
MAX_BUNDLE_ENTRIES = 10_000
MAX_BUNDLE_UNCOMPRESSED = 4 * 1024 ** 3
MAX_ENTRY_UNCOMPRESSED = 2 * 1024 ** 3
MAX_COMPRESSION_RATIO = 200
MAX_MANIFEST_BYTES = 10 * 1024 ** 2

_ENCRYPTED_MAGIC = "etsybrowser-cloud-backup-encrypted"
_PBKDF2_ITERATIONS = 600_000


def _is_forbidden(path: Path) -> bool:
    parts = [part.lower() for part in path.parts]
    if any(part in ("logs", "screenshots") for part in parts):
        return True
    return any(fnmatch.fnmatchcase(part, pattern)
               for part in parts for pattern in FORBIDDEN_PATTERNS)


def _collect_extra(path: Path, skipped: list[dict]) -> list[tuple[Path, str]]:
    """Soubory z extra cesty bez symlinků a tajemství; zbytek do skipped."""
    if path.is_symlink():
        skipped.append({"path": str(path), "reason": "symlink"})
        return []
    if not path.exists():
        raise FileNotFoundError(f"Cesta k záloze neexistuje: {path}")
    if path.is_file():
        if _is_forbidden(Path(path.name)):
            skipped.append({"path": str(path), "reason": "denylist tajemství"})
            return []
        return [(path, path.name)]
    files: list[tuple[Path, str]] = []
    for root, dirnames, filenames in os.walk(path, followlinks=False):
        root_path = Path(root)
        kept_dirs = []
        for dirname in sorted(dirnames):
            candidate = root_path / dirname
            if candidate.is_symlink():
                skipped.append({"path": str(candidate),
                                "reason": "symlink"})
            elif _is_forbidden(candidate.relative_to(path)):
                skipped.append({"path": str(candidate),
                                "reason": "denylist tajemství"})
            else:
                kept_dirs.append(dirname)
        dirnames[:] = kept_dirs
        for filename in sorted(filenames):
            candidate = root_path / filename
            relative = candidate.relative_to(path)
            if candidate.is_symlink():
                skipped.append({"path": str(candidate),
                                "reason": "symlink"})
            elif _is_forbidden(relative):
                skipped.append({"path": str(candidate),
                                "reason": "denylist tajemství"})
            elif not candidate.is_file():
                skipped.append({"path": str(candidate),
                                "reason": "není běžný soubor"})
            else:
                files.append((candidate,
                              f"{path.name}/{relative.as_posix()}"))
    return files


def _stream_into_zip(zf: zipfile.ZipFile, source: Path,
                     arcname: str) -> dict:
    """Streamuje soubor do ZIPu a za běhu počítá velikost + SHA-256."""
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as src, zf.open(arcname, "w") as dst:
        while True:
            chunk = src.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            dst.write(chunk)
    return {"path": arcname, "size": size, "sha256": digest.hexdigest()}


def _fernet(password: str, salt: bytes,
            iterations: int = _PBKDF2_ITERATIONS):
    """Fernet z hesla přes PBKDF2; bez knihovny cryptography odmítne."""
    try:
        from cryptography.fernet import Fernet
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    except ImportError as exc:
        raise RuntimeError(
            "Šifrování balíčku vyžaduje balíček cryptography, který "
            "není nainstalovaný; export se neprovedl (nešifrovaný "
            "balíček se tiše nevytváří). Nainstaluj cryptography, "
            "nebo exportuj bez hesla vědomě.") from exc
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=iterations)
    key = base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8")))
    return Fernet(key)


def _encrypt_file(source: Path, target: Path, password: str) -> None:
    """Zašifruje soubor po blocích; každý blok nese pořadí a příznak konce.

    Formát: řádek JSON hlavičky (magic, verze, salt, velikost bloku),
    pak záznamy [4B délka][Fernet token]. Plaintext bloku je
    [8B index][1B poslední?][data], takže přeuspořádání/zkrácení
    dešifrování odhalí.
    """
    salt = os.urandom(16)
    fernet = _fernet(password, salt)
    header = {"magic": _ENCRYPTED_MAGIC, "version": 1,
              "kdf": "pbkdf2-sha256", "iterations": _PBKDF2_ITERATIONS,
              "salt": base64.b64encode(salt).decode("ascii"),
              "chunk_size": _CHUNK}
    index = 0
    with source.open("rb") as src, target.open("wb") as dst:
        dst.write(json.dumps(header).encode("utf-8") + b"\n")
        while True:
            chunk = src.read(_CHUNK)
            last = len(chunk) < _CHUNK
            plain = index.to_bytes(8, "big") + bytes([1 if last else 0]) + chunk
            token = fernet.encrypt(plain)
            dst.write(len(token).to_bytes(4, "big"))
            dst.write(token)
            index += 1
            if last:
                break


def _decrypt_file(source: Path, target: Path, password: str) -> None:
    """Dešifruje balíček z _encrypt_file; špatné heslo = ValueError."""
    from cryptography.fernet import InvalidToken

    with source.open("rb") as src, target.open("wb") as dst:
        header_line = src.readline(64 * 1024)
        try:
            header = json.loads(header_line.decode("utf-8"))
            if header.get("magic") != _ENCRYPTED_MAGIC:
                raise ValueError("chybí magic")
            salt = base64.b64decode(header["salt"])
            iterations = int(header.get("iterations",
                                        _PBKDF2_ITERATIONS))
            if not 100_000 <= iterations <= 10_000_000:
                raise ValueError("neplatný počet iterací KDF")
        except (ValueError, KeyError, UnicodeDecodeError) as exc:
            raise ValueError(
                "Soubor není šifrovaný balíček EtsyBrowseru.") from exc
        fernet = _fernet(password, salt, iterations)
        expected = 0
        saw_last = False
        while True:
            raw_len = src.read(4)
            if not raw_len:
                break
            if len(raw_len) != 4:
                raise ValueError("Šifrovaný balíček je zkrácený.")
            token = src.read(int.from_bytes(raw_len, "big"))
            try:
                plain = fernet.decrypt(token)
            except InvalidToken as exc:
                raise ValueError(
                    "Dešifrování selhalo: špatné heslo, nebo je "
                    "balíček poškozený.") from exc
            index = int.from_bytes(plain[:8], "big")
            if index != expected:
                raise ValueError("Šifrovaný balíček má přeuspořádané bloky.")
            saw_last = plain[8] == 1
            dst.write(plain[9:])
            expected += 1
            if saw_last:
                break
        if not saw_last:
            raise ValueError("Šifrovaný balíček je zkrácený (chybí konec).")


def create_export_bundle(db_path: str | Path | None = None,
                         export_dir: str | Path = "data/cloud-export",
                         extra_paths: list[str | Path] | None = None,
                         now: datetime | None = None,
                         password: str | None = None) -> Path:
    """Vytvoří ZIP balíček zálohy v exportní složce a vrátí jeho cestu.

    Bez ``db_path`` exportuje databázi z
    ``manager.backup.manager_db_path()`` (tedy i cestu
    z ``MANAGER_DB_PATH``), stejně jako GUI přehledy a monitoring.
    S ``password`` vznikne šifrovaný ``.zip.enc`` balíček (viz modul).
    Symlinky a soubory z denylistu se vynechají a ohlásí v logu
    i v manifestu (``skipped``).
    """
    if password is not None and not str(password):
        raise ValueError("Heslo pro šifrování balíčku nesmí být prázdné.")
    db_path = Path(db_path) if db_path else backup_mod.manager_db_path()
    now = now or datetime.now()
    export_dir = Path(export_dir)
    export_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    suffix = ".zip.enc" if password else ".zip"
    bundle = export_dir / f"etsybrowser-zaloha-{stamp}{suffix}"
    counter = 1
    while bundle.exists():
        counter += 1
        bundle = export_dir / f"etsybrowser-zaloha-{stamp}-{counter}{suffix}"

    skipped: list[dict] = []
    entries: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        db_backup = backup_mod.backup_database(db_path, Path(tmp))
        files: list[tuple[Path, str]] = [(db_backup, DB_ARCNAME)]
        for raw in extra_paths or []:
            files.extend(_collect_extra(Path(raw), skipped))
        arcnames = [arc for _src, arc in files]
        duplicates = sorted({arc for arc in arcnames
                             if arcnames.count(arc) > 1})
        if duplicates:
            raise ValueError(
                "Export by obsahoval duplicitní cesty v balíčku: "
                + ", ".join(duplicates))
        for item in skipped:
            logger.warning("Cloud export vynechal %s (%s).",
                           item["path"], item["reason"])
        tmp_bundle = Path(tmp) / "bundle.zip"
        with zipfile.ZipFile(tmp_bundle, "w", zipfile.ZIP_DEFLATED) as zf:
            for source, arcname in files:
                entries.append(_stream_into_zip(zf, source, arcname))
            manifest = {"created_at": now.isoformat(timespec="seconds"),
                        "kind": "etsybrowser-cloud-backup",
                        "files": entries, "skipped": skipped}
            zf.writestr(MANIFEST_NAME,
                        json.dumps(manifest, ensure_ascii=False, indent=2))
        staged = export_dir / f".{bundle.name}.{os.getpid()}.tmp"
        try:
            if password:
                _encrypt_file(tmp_bundle, staged, str(password))
            else:
                with tmp_bundle.open("rb") as src, staged.open("wb") as dst:
                    while True:
                        chunk = src.read(_CHUNK)
                        if not chunk:
                            break
                        dst.write(chunk)
            staged.replace(bundle)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
    return bundle


def _verify_zip(bundle: Path, max_entries: int,
                max_total_uncompressed: int,
                max_entry_uncompressed: int) -> dict:
    with zipfile.ZipFile(bundle) as zf:
        infos = zf.infolist()
        names = [info.filename for info in infos]
        mismatches: list[str] = []
        if len(infos) > max_entries:
            mismatches.append(
                f"příliš mnoho položek v balíčku: {len(infos)} "
                f"(limit {max_entries})")
        total_uncompressed = sum(info.file_size for info in infos)
        if total_uncompressed > max_total_uncompressed:
            mismatches.append(
                f"rozbalená velikost {total_uncompressed} B překračuje "
                f"limit {max_total_uncompressed} B (možná zip bomba)")
        for info in infos:
            if info.file_size > max_entry_uncompressed:
                mismatches.append(
                    f"položka {info.filename} má rozbaleně "
                    f"{info.file_size} B (limit {max_entry_uncompressed} B)")
            if info.file_size > 10 * 1024 ** 2 and info.compress_size \
                    and info.file_size / info.compress_size \
                    > MAX_COMPRESSION_RATIO:
                mismatches.append(
                    f"položka {info.filename} má podezřelý kompresní "
                    f"poměr {info.file_size // info.compress_size}:1 "
                    "(možná zip bomba)")
        duplicates = sorted({n for n in names if names.count(n) > 1})
        for name in duplicates:
            mismatches.append(f"duplicitní položka v balíčku: {name}")
        if MANIFEST_NAME not in names:
            raise ValueError("Balíček neobsahuje manifest.json.")
        manifest_info = zf.getinfo(MANIFEST_NAME)
        if manifest_info.file_size > MAX_MANIFEST_BYTES:
            raise ValueError("Manifest balíčku je příliš velký.")
        with zf.open(MANIFEST_NAME) as fh:
            manifest_raw = fh.read(MAX_MANIFEST_BYTES + 1)
        if len(manifest_raw) > MAX_MANIFEST_BYTES:
            raise ValueError("Manifest balíčku je příliš velký.")
        manifest = json.loads(manifest_raw.decode("utf-8"))
        manifest_files = manifest.get("files", [])
        manifest_paths = [entry.get("path") for entry in manifest_files]
        for extra in sorted(set(names) - set(manifest_paths)
                            - {MANIFEST_NAME}):
            mismatches.append(f"soubor navíc mimo manifest: {extra}")
        read_total = 0
        for entry in manifest_files:
            name = entry["path"]
            if name not in names:
                mismatches.append(f"chybí {name}")
                continue
            digest = hashlib.sha256()
            size = 0
            with zf.open(name) as fh:
                while True:
                    chunk = fh.read(_CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    read_total += len(chunk)
                    if size > max_entry_uncompressed \
                            or read_total > max_total_uncompressed:
                        mismatches.append(
                            f"dekomprese položky {name} překročila "
                            "limit, čtení zastaveno (možná zip bomba)")
                        break
                    digest.update(chunk)
            if size != entry["size"] or digest.hexdigest() != entry["sha256"]:
                mismatches.append(f"otisk nesedí: {name}")
        db_info = None
        if DB_ARCNAME in names \
                and zf.getinfo(DB_ARCNAME).file_size <= max_entry_uncompressed:
            with tempfile.TemporaryDirectory() as tmp:
                extracted = Path(tmp) / DB_ARCNAME
                extracted_size = 0
                with zf.open(DB_ARCNAME) as src, extracted.open("wb") as dst:
                    while True:
                        chunk = src.read(_CHUNK)
                        if not chunk:
                            break
                        extracted_size += len(chunk)
                        if extracted_size > max_entry_uncompressed:
                            break
                        dst.write(chunk)
                if extracted_size <= max_entry_uncompressed:
                    db_info = backup_mod.verify_database(extracted)
    ok = not mismatches and db_info is not None and db_info["integrity"] == "ok"
    return {"ok": ok, "created_at": manifest.get("created_at"),
            "files": len(manifest_files),
            "skipped": manifest.get("skipped", []),
            "mismatches": mismatches, "database": db_info}


def verify_export_bundle(bundle_path: str | Path,
                         password: str | None = None,
                         max_entries: int = MAX_BUNDLE_ENTRIES,
                         max_total_uncompressed: int = MAX_BUNDLE_UNCOMPRESSED,
                         max_entry_uncompressed: int = MAX_ENTRY_UNCOMPRESSED
                         ) -> dict:
    """Ověří otisky, soubory navíc, limity dekomprese a integritu DB.

    Šifrovaný balíček (``.zip.enc``) vyžaduje ``password``; bez něj
    (nebo se špatným) vyhodí ValueError.
    """
    bundle = Path(bundle_path)
    if not bundle.is_file():
        raise FileNotFoundError(f"Balíček neexistuje: {bundle}")
    with bundle.open("rb") as fh:
        first_line = fh.readline(64 * 1024)
    encrypted = _ENCRYPTED_MAGIC.encode() in first_line
    if encrypted:
        if not password:
            raise ValueError(
                "Balíček je šifrovaný heslem; verify vyžaduje heslo.")
        with tempfile.TemporaryDirectory() as tmp:
            decrypted = Path(tmp) / "bundle.zip"
            _decrypt_file(bundle, decrypted, str(password))
            result = _verify_zip(decrypted, max_entries,
                                 max_total_uncompressed,
                                 max_entry_uncompressed)
        result["encrypted"] = True
        return result
    if password:
        raise ValueError(
            "Balíček není šifrovaný, ale bylo zadáno heslo; "
            "zkontroluj, zda ověřuješ správný soubor.")
    result = _verify_zip(bundle, max_entries, max_total_uncompressed,
                         max_entry_uncompressed)
    result["encrypted"] = False
    return result


def prune_export_bundles(export_dir: str | Path, keep: int = 8) -> list[Path]:
    """Smaže nejstarší balíčky nad počet `keep`; vrací smazané cesty."""
    if keep < 1:
        raise ValueError("keep musí být aspoň 1.")
    bundles = sorted(
        list(Path(export_dir).glob("etsybrowser-zaloha-*.zip"))
        + list(Path(export_dir).glob("etsybrowser-zaloha-*.zip.enc")),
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
