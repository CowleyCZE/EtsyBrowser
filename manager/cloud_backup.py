"""Export zálohy pro cloud (body 19, 76 a 107).

Vytvoří balíček (ZIP) s konzistentní zálohou databáze, volitelně dalšími
soubory/složkami (produktový sklad) a manifestem se SHA-256 otisky.
Samotný tento modul nikam nic nenahrává; nahrání přes rclone, retenci a
stav poslední zálohy řeší ``manager.cloud_backup_sync``.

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
- pro automatickou zálohu je přednostní asymetrické šifrování
  X25519 + HKDF-SHA256 + AES-256-GCM: na notebooku je jen veřejný
  klíč, soukromý klíč pro obnovu má majitel mimo notebook,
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
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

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
MAX_BUNDLE_ENTRIES = 50_000
MAX_BUNDLE_UNCOMPRESSED = 20 * 1024 ** 3
MAX_ENTRY_UNCOMPRESSED = 5 * 1024 ** 3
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


def _safe_arc_prefix(prefix: str) -> str:
    """Ověří relativní cestu uvnitř ZIPu (bez absolutních cest a ..)."""
    raw = str(prefix).strip().strip("/")
    pure = PurePosixPath(raw)
    if (not raw or pure.is_absolute() or ".." in pure.parts
            or "\\" in raw or ":" in raw):
        raise ValueError(f"Neplatná cesta uvnitř zálohy: {prefix!r}")
    return pure.as_posix()


def collect_backup_files(path: Path, skipped: list[dict],
                         arc_prefix: str | None = None
                         ) -> list[tuple[Path, str]]:
    """Soubory z cesty bez symlinků a tajemství; zbytek do skipped.

    ``arc_prefix`` určuje složku uvnitř balíčku. Bez něj se použije
    název zdrojové složky/souboru (zpětná kompatibilita). Cesty ve
    ``skipped`` jsou relativní vůči balíčku, ne absolutní cesty
    notebooku.
    """
    prefix = _safe_arc_prefix(arc_prefix) if arc_prefix else path.name
    if path.is_symlink():
        skipped.append({"path": prefix, "reason": "symlink"})
        return []
    if not path.exists():
        raise FileNotFoundError(f"Cesta k záloze neexistuje: {path}")
    if path.is_file():
        arcname = prefix if arc_prefix else path.name
        if _is_forbidden(PurePosixPath(arcname)):
            skipped.append({"path": arcname,
                            "reason": "denylist tajemství"})
            return []
        return [(path, arcname)]
    files: list[tuple[Path, str]] = []
    for root, dirnames, filenames in os.walk(path, followlinks=False):
        root_path = Path(root)
        kept_dirs = []
        for dirname in sorted(dirnames):
            candidate = root_path / dirname
            relative = candidate.relative_to(path)
            arcname = f"{prefix}/{relative.as_posix()}"
            if candidate.is_symlink():
                skipped.append({"path": arcname, "reason": "symlink"})
            elif _is_forbidden(relative):
                skipped.append({"path": arcname,
                                "reason": "denylist tajemství"})
            else:
                kept_dirs.append(dirname)
        dirnames[:] = kept_dirs
        for filename in sorted(filenames):
            candidate = root_path / filename
            relative = candidate.relative_to(path)
            arcname = f"{prefix}/{relative.as_posix()}"
            if candidate.is_symlink():
                skipped.append({"path": arcname, "reason": "symlink"})
            elif _is_forbidden(relative):
                skipped.append({"path": arcname,
                                "reason": "denylist tajemství"})
            elif not candidate.is_file():
                skipped.append({"path": arcname,
                                "reason": "není běžný soubor"})
            else:
                files.append((candidate, arcname))
    return files


def _collect_extra(path: Path, skipped: list[dict]) -> list[tuple[Path, str]]:
    """Zpětně kompatibilní alias pro collect_backup_files."""
    return collect_backup_files(path, skipped)


_STORED_SUFFIXES = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".zip", ".pdf",
    ".mp3", ".mp4", ".mov", ".woff", ".woff2",
}


def _zip_info(arcname: str) -> zipfile.ZipInfo:
    """ZIP položka; už komprimované formáty se znovu nekomprimují."""
    info = zipfile.ZipInfo(arcname)
    suffix = PurePosixPath(arcname).suffix.lower()
    info.compress_type = (zipfile.ZIP_STORED if suffix in _STORED_SUFFIXES
                          else zipfile.ZIP_DEFLATED)
    info.external_attr = 0o600 << 16
    return info


def _stream_into_zip(zf: zipfile.ZipFile, source: Path,
                     arcname: str) -> dict:
    """Streamuje soubor do ZIPu a za běhu počítá velikost + SHA-256."""
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as src, zf.open(_zip_info(arcname), "w") as dst:
        while True:
            chunk = src.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            dst.write(chunk)
    return {"path": arcname, "size": size, "sha256": digest.hexdigest()}


def _bytes_into_zip(zf: zipfile.ZipFile, data: bytes,
                    arcname: str) -> dict:
    """Zapíše vygenerovaný soubor (např. sanitizovanou konfiguraci)."""
    with zf.open(_zip_info(arcname), "w") as dst:
        dst.write(data)
    return {"path": arcname, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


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


def _crypto_imports():
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric.x25519 import (
            X25519PrivateKey, X25519PublicKey)
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    except ImportError as exc:
        raise RuntimeError(
            "Šifrování zálohy vyžaduje balíček cryptography, který "
            "není nainstalovaný; nešifrovaný balíček se tiše "
            "nevytváří.") from exc
    return hashes, serialization, X25519PrivateKey, X25519PublicKey, AESGCM, HKDF


def _public_key_bytes(public_key) -> bytes:
    _hashes, serialization, *_rest = _crypto_imports()
    return public_key.public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def public_key_fingerprint(public_key) -> str:
    """SHA-256 otisk surového veřejného klíče (bezpečné zobrazit)."""
    return hashlib.sha256(_public_key_bytes(public_key)).hexdigest()


def load_public_key(path: str | Path):
    """Načte X25519 veřejný klíč z PEM souboru."""
    _hashes, serialization, _priv, public_cls, _aes, _hkdf = _crypto_imports()
    key_path = Path(path)
    try:
        key = serialization.load_pem_public_key(key_path.read_bytes())
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"Veřejný klíč zálohy nelze načíst: {key_path}") from exc
    if not isinstance(key, public_cls):
        raise ValueError("Veřejný klíč zálohy není X25519 klíč.")
    return key


def load_private_key(path: str | Path):
    """Načte nešifrovaný X25519 soukromý klíč z PEM souboru."""
    _hashes, serialization, private_cls, _pub, _aes, _hkdf = _crypto_imports()
    key_path = Path(path)
    try:
        key = serialization.load_pem_private_key(
            key_path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError(
            f"Soukromý klíč zálohy nelze načíst: {key_path}") from exc
    if not isinstance(key, private_cls):
        raise ValueError("Soukromý klíč zálohy není X25519 klíč.")
    return key


def generate_backup_keypair(public_key_path: str | Path,
                            private_key_path: str | Path) -> dict:
    """Vygeneruje X25519 pár; existující soubory nikdy nepřepíše.

    Veřejný klíč zůstává na notebooku. Soukromý klíč se zapíše jen
    do zadaného souboru s právy 0600 a majitel ho musí přesunout
    mimo notebook (správce hesel / externí disk).
    """
    _hashes, serialization, private_cls, *_rest = _crypto_imports()
    public_path = Path(public_key_path)
    private_path = Path(private_key_path)
    for path in (public_path, private_path):
        if path.exists() or path.is_symlink():
            raise FileExistsError(
                f"Soubor klíče už existuje, nepřepisuji ho: {path}")
    private_key = private_cls.generate()
    public_key = private_key.public_key()
    public_pem = public_key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())
    written: list[Path] = []
    try:
        for path, data, mode in (
                (private_path, private_pem, 0o600),
                (public_path, public_pem, 0o644)):
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            written.append(path)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(path, mode)
    except BaseException:
        for path in written:
            path.unlink(missing_ok=True)
        raise
    return {
        "public_key_path": str(public_path),
        "private_key_path": str(private_path),
        "fingerprint": public_key_fingerprint(public_key),
        "algorithm": "X25519",
    }


def _derive_backup_key(shared_secret: bytes, salt: bytes,
                       recipient_fingerprint: str,
                       ephemeral_public: bytes) -> bytes:
    hashes, _ser, _priv, _pub, _aes, hkdf_cls = _crypto_imports()
    info = (b"etsybrowser-cloud-backup-v2\0"
            + bytes.fromhex(recipient_fingerprint)
            + ephemeral_public)
    return hkdf_cls(
        algorithm=hashes.SHA256(), length=32, salt=salt,
        info=info).derive(shared_secret)


def _encrypt_file_public_key(source: Path, target: Path, public_key) -> dict:
    """Zašifruje ZIP pro příjemce; soukromý klíč na notebooku není."""
    _hashes, _ser, private_cls, _pub, aesgcm_cls, _hkdf = _crypto_imports()
    ephemeral = private_cls.generate()
    ephemeral_public = _public_key_bytes(ephemeral.public_key())
    fingerprint = public_key_fingerprint(public_key)
    salt = os.urandom(32)
    key = _derive_backup_key(
        ephemeral.exchange(public_key), salt, fingerprint,
        ephemeral_public)
    aesgcm = aesgcm_cls(key)
    header = {
        "magic": _ENCRYPTED_MAGIC,
        "version": 2,
        "algorithm": "x25519-hkdf-sha256-aes-256-gcm",
        "ephemeral_public_key": base64.b64encode(
            ephemeral_public).decode("ascii"),
        "salt": base64.b64encode(salt).decode("ascii"),
        "recipient_fingerprint": fingerprint,
        "chunk_size": _CHUNK,
    }
    header_bytes = json.dumps(
        header, sort_keys=True, separators=(",", ":")).encode("utf-8")
    index = 0
    with source.open("rb") as src, target.open("wb") as dst:
        dst.write(header_bytes + b"\n")
        while True:
            chunk = src.read(_CHUNK)
            last = len(chunk) < _CHUNK
            plain = index.to_bytes(8, "big") + bytes([1 if last else 0]) + chunk
            nonce = os.urandom(12)
            aad = header_bytes + b"\0" + index.to_bytes(8, "big")
            ciphertext = aesgcm.encrypt(nonce, plain, aad)
            record = nonce + ciphertext
            dst.write(len(record).to_bytes(4, "big"))
            dst.write(record)
            index += 1
            if last:
                break
    return {"algorithm": header["algorithm"],
            "recipient_fingerprint": fingerprint}


def _decrypt_file_private_key(source: Path, target: Path,
                              private_key) -> dict:
    """Dešifruje v2 balíček soukromým klíčem majitele."""
    _hashes, _ser, _priv, public_cls, aesgcm_cls, _hkdf = _crypto_imports()
    from cryptography.exceptions import InvalidTag

    with source.open("rb") as src, target.open("wb") as dst:
        header_line = src.readline(64 * 1024)
        try:
            header = json.loads(header_line.decode("utf-8"))
            if header.get("magic") != _ENCRYPTED_MAGIC \
                    or header.get("version") != 2:
                raise ValueError("neplatná hlavička")
            ephemeral_public = base64.b64decode(
                header["ephemeral_public_key"], validate=True)
            salt = base64.b64decode(header["salt"], validate=True)
            fingerprint = str(header["recipient_fingerprint"])
            if len(ephemeral_public) != 32 or len(salt) != 32:
                raise ValueError("neplatná délka klíčového materiálu")
        except (ValueError, KeyError, UnicodeDecodeError) as exc:
            raise ValueError(
                "Soubor není asymetricky šifrovaný balíček "
                "EtsyBrowseru.") from exc
        actual_fingerprint = public_key_fingerprint(
            private_key.public_key())
        if fingerprint != actual_fingerprint:
            raise ValueError(
                "Soukromý klíč nepatří k tomuto balíčku zálohy "
                f"(balíček: {fingerprint[:16]}…, klíč: "
                f"{actual_fingerprint[:16]}…).")
        header_bytes = header_line.rstrip(b"\r\n")
        # Hlavička se při šifrování zapisuje kanonicky; AAD proto
        # přepočítáme ze stejných polí místo důvěry v pořadí klíčů.
        canonical_header = json.dumps(
            header, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if canonical_header != header_bytes:
            raise ValueError("Hlavička šifrovaného balíčku byla změněna.")
        ephemeral_key = public_cls.from_public_bytes(ephemeral_public)
        key = _derive_backup_key(
            private_key.exchange(ephemeral_key), salt, fingerprint,
            ephemeral_public)
        aesgcm = aesgcm_cls(key)
        expected = 0
        saw_last = False
        while True:
            raw_len = src.read(4)
            if not raw_len:
                break
            if saw_last:
                raise ValueError(
                    "Šifrovaný balíček má data navíc za posledním blokem.")
            if len(raw_len) != 4:
                raise ValueError("Šifrovaný balíček je zkrácený.")
            record_len = int.from_bytes(raw_len, "big")
            if record_len < 12 + 9 + 16 or record_len > _CHUNK + 1024:
                raise ValueError("Šifrovaný balíček má neplatný blok.")
            record = src.read(record_len)
            if len(record) != record_len:
                raise ValueError("Šifrovaný balíček je zkrácený.")
            nonce, ciphertext = record[:12], record[12:]
            aad = header_bytes + b"\0" + expected.to_bytes(8, "big")
            try:
                plain = aesgcm.decrypt(nonce, ciphertext, aad)
            except InvalidTag as exc:
                raise ValueError(
                    "Dešifrování selhalo: špatný soukromý klíč, "
                    "nebo je balíček poškozený.") from exc
            index = int.from_bytes(plain[:8], "big")
            if index != expected:
                raise ValueError(
                    "Šifrovaný balíček má přeuspořádané bloky.")
            saw_last = plain[8] == 1
            dst.write(plain[9:])
            expected += 1
        if not saw_last:
            raise ValueError("Šifrovaný balíček je zkrácený (chybí konec).")
    return {"algorithm": header.get("algorithm"),
            "recipient_fingerprint": fingerprint}


def create_export_bundle_with_report(
        db_path: str | Path | None = None,
        export_dir: str | Path = "data/cloud-export",
        extra_paths: list[str | Path] | None = None,
        now: datetime | None = None,
        password: str | None = None,
        *,
        extra_items: list[tuple[str | Path, str]] | None = None,
        generated_files: dict[str, bytes | str] | None = None,
        public_key_path: str | Path | None = None,
        manifest_metadata: dict | None = None) -> dict:
    """Vytvoří balíček a vrátí cestu i ověřený report manifestu.

    Bez ``db_path`` exportuje databázi z
    ``manager.backup.manager_db_path()``. ``extra_items`` jsou dvojice
    (zdroj, cesta uvnitř balíčku), ``generated_files`` malé soubory
    vytvořené kódem (např. sanitizovaná konfigurace). Šifrování je
    buď heslem (starší v1), nebo veřejným klíčem majitele (v2);
    obojí najednou se odmítne. Před šifrováním se ZIP vždy ověří
    proti manifestu a integritě databáze.
    """
    if password is not None and not str(password):
        raise ValueError("Heslo pro šifrování balíčku nesmí být prázdné.")
    if password and public_key_path:
        raise ValueError(
            "Zvol jen jeden způsob šifrování: heslo, nebo veřejný klíč.")
    public_key = load_public_key(public_key_path) if public_key_path else None
    db_path = Path(db_path) if db_path else backup_mod.manager_db_path()
    now = now or datetime.now(timezone.utc)
    export_dir = Path(export_dir)
    export_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    suffix = ".zip.enc" if password or public_key else ".zip"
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
            files.extend(collect_backup_files(Path(raw), skipped))
        for raw, arc_prefix in extra_items or []:
            files.extend(collect_backup_files(
                Path(raw), skipped, arc_prefix))
        generated: list[tuple[str, bytes]] = []
        for arcname, content in sorted((generated_files or {}).items()):
            safe_name = _safe_arc_prefix(arcname)
            if _is_forbidden(PurePosixPath(safe_name)):
                raise ValueError(
                    f"Generovaný soubor zálohy je na denylistu: {safe_name}")
            data = content.encode("utf-8") if isinstance(content, str) \
                else bytes(content)
            generated.append((safe_name, data))
        arcnames = [arc for _src, arc in files] + [arc for arc, _ in generated]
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
            for arcname, data in generated:
                entries.append(_bytes_into_zip(zf, data, arcname))
            manifest = {
                "format_version": 2,
                "created_at": now.isoformat(timespec="seconds"),
                "kind": "etsybrowser-cloud-backup",
                "files": entries,
                "skipped": skipped,
            }
            if manifest_metadata:
                manifest["metadata"] = manifest_metadata
            zf.writestr(
                _zip_info(MANIFEST_NAME),
                json.dumps(manifest, ensure_ascii=False, indent=2))
        verified = _verify_zip(
            tmp_bundle, MAX_BUNDLE_ENTRIES, MAX_BUNDLE_UNCOMPRESSED,
            MAX_ENTRY_UNCOMPRESSED)
        if not verified.get("ok"):
            raise RuntimeError(
                "Vytvořený balíček zálohy neprošel ověřením: "
                + "; ".join(verified.get("mismatches") or ["neznámá chyba"]))
        staged = export_dir / f".{bundle.name}.{os.getpid()}.tmp"
        encryption = None
        try:
            if public_key is not None:
                encryption = _encrypt_file_public_key(
                    tmp_bundle, staged, public_key)
            elif password:
                _encrypt_file(tmp_bundle, staged, str(password))
                encryption = {"algorithm": "fernet-pbkdf2-sha256"}
            else:
                with tmp_bundle.open("rb") as src, staged.open("wb") as dst:
                    while True:
                        chunk = src.read(_CHUNK)
                        if not chunk:
                            break
                        dst.write(chunk)
            os.chmod(staged, 0o600)
            staged.replace(bundle)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
    digest = hashlib.sha256()
    with bundle.open("rb") as fh:
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return {
        "bundle_path": str(bundle),
        "bundle_name": bundle.name,
        "size_bytes": bundle.stat().st_size,
        "sha256": digest.hexdigest(),
        "created_at": manifest["created_at"],
        "files": verified["files"],
        "skipped": skipped,
        "database": verified["database"],
        "encrypted": bool(password or public_key),
        "encryption": encryption,
    }


def create_export_bundle(db_path: str | Path | None = None,
                         export_dir: str | Path = "data/cloud-export",
                         extra_paths: list[str | Path] | None = None,
                         now: datetime | None = None,
                         password: str | None = None,
                         **kwargs) -> Path:
    """Vytvoří balíček zálohy a vrátí jeho cestu (kompatibilní API)."""
    report = create_export_bundle_with_report(
        db_path, export_dir, extra_paths, now, password, **kwargs)
    return Path(report["bundle_path"])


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


def _read_encrypted_header(bundle: Path) -> dict | None:
    with bundle.open("rb") as fh:
        first_line = fh.readline(64 * 1024)
    if _ENCRYPTED_MAGIC.encode() not in first_line:
        return None
    try:
        header = json.loads(first_line.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(
            "Šifrovaný balíček má poškozenou hlavičku.") from exc
    if not isinstance(header, dict) \
            or header.get("magic") != _ENCRYPTED_MAGIC:
        raise ValueError("Šifrovaný balíček má poškozenou hlavičku.")
    return header


def verify_export_bundle(bundle_path: str | Path,
                         password: str | None = None,
                         max_entries: int = MAX_BUNDLE_ENTRIES,
                         max_total_uncompressed: int = MAX_BUNDLE_UNCOMPRESSED,
                         max_entry_uncompressed: int = MAX_ENTRY_UNCOMPRESSED,
                         *,
                         private_key_path: str | Path | None = None
                         ) -> dict:
    """Ověří otisky, soubory navíc, limity dekomprese a integritu DB.

    Balíček v1 vyžaduje ``password``, balíček v2 ``private_key_path``.
    Bez správného tajemství se obsah neověřuje ani nehádá.
    """
    bundle = Path(bundle_path)
    if not bundle.is_file():
        raise FileNotFoundError(f"Balíček neexistuje: {bundle}")
    header = _read_encrypted_header(bundle)
    if header is not None:
        version = header.get("version")
        with tempfile.TemporaryDirectory() as tmp:
            decrypted = Path(tmp) / "bundle.zip"
            if version == 2:
                if password:
                    raise ValueError(
                        "Balíček je šifrovaný veřejným klíčem; heslo "
                        "k němu nepatří, použij soukromý klíč.")
                if not private_key_path:
                    raise ValueError(
                        "Balíček je šifrovaný veřejným klíčem; "
                        "verify vyžaduje soukromý klíč majitele.")
                encryption = _decrypt_file_private_key(
                    bundle, decrypted, load_private_key(private_key_path))
            elif version == 1:
                if private_key_path:
                    raise ValueError(
                        "Balíček je šifrovaný heslem; soukromý klíč "
                        "k němu nepatří.")
                if not password:
                    raise ValueError(
                        "Balíček je šifrovaný heslem; verify vyžaduje heslo.")
                _decrypt_file(bundle, decrypted, str(password))
                encryption = {"algorithm": "fernet-pbkdf2-sha256"}
            else:
                raise ValueError(
                    f"Nepodporovaná verze šifrovaného balíčku: {version!r}")
            result = _verify_zip(decrypted, max_entries,
                                 max_total_uncompressed,
                                 max_entry_uncompressed)
        result["encrypted"] = True
        result["encryption"] = encryption
        return result
    if password or private_key_path:
        raise ValueError(
            "Balíček není šifrovaný, ale bylo zadáno tajemství; "
            "zkontroluj, zda ověřuješ správný soubor.")
    result = _verify_zip(bundle, max_entries, max_total_uncompressed,
                         max_entry_uncompressed)
    result["encrypted"] = False
    result["encryption"] = None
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
