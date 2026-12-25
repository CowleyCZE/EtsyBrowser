"""Delivery ZIPy na Google Drive přes rclone (bod 137).

Oddělená cesta od cloud záloh (``manager.cloud_backup_sync``): stejný
rclone remote ``etsybrowser-drive`` (scope ``drive.file``, config
0600), ale vlastní složka ``Projekty/EtsyBrowser/Delivery`` a vlastní
evidence ``delivery_uploads``. Záložní složka se nikdy nepoužije jako
cíl, nikdy se nesdílí a nikdy se nemaže – base_path obsahující
``Zálohy``/``Backups``/``backup`` je zakázaná a stejná kontrola běží
znovu nad evidovanou ``remote_path`` před sdílením i odvoláním.

Tok uploadu (fail-closed):
1. preview bez sítě (produkt, ZIP ve skladu, velikost, SHA-256,
   deterministická vzdálená cesta, rclone/remote, konflikty evidence),
2. zápis řádku ``pending`` do evidence,
3. ``rclone copyto`` do Delivery složky,
4. ``rclone lsjson --hash --stat`` – velikost musí sedět, SHA-256
   se porovná, pokud ho Drive vrátí (jinak se hash netvrdí),
5. ``rclone link`` – u Google Drive vytvoří odkaz anyone-with-link
   (reader); bez platného https odkazu se upload nepovažuje za hotový,
6. evidence ``active`` + volitelný callback, který koordinátor
   napojí na ``product_delivery_url_set`` (URL žije v
   ``03_Metadata/listing_data.json`` pod ``delivery.download_url``,
   ne v DB – proto modul URL do metadat sám nezapisuje).

Odvolání sdílení je adaptér ``rclone link --unlink``; živé ověření
proti skutečnému Drive/rclone verzi na notebooku zatím neproběhlo.
Selhání odvolání nikdy nemaže soubor, jen eviduje ``revoke_failed``.

Žádné tajemství se sem nečte: rclone config se jen statuje (práva
0600), jeho obsah nikdy. Výstupy rclone procházejí sanitizací.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import unicodedata
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

DEFAULT_REMOTE = "etsybrowser-drive"
DEFAULT_BASE_PATH = "Projekty/EtsyBrowser/Delivery"
DEFAULT_UPLOAD_TIMEOUT = 3600
DEFAULT_COMMAND_TIMEOUT = 300

# Migrace v15 (koordinátor přidá do manager.db.MIGRATIONS jako (15, ...)).
# idempotency_key je UNIQUE a zároveň nullable: SQLite povolí více NULL,
# ale stejný neprázdný klíč jen jednou.
SCHEMA_V15_DELIVERY_SQL = """
CREATE TABLE delivery_uploads (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    listing_id INTEGER REFERENCES listings(id),
    zip_path TEXT NOT NULL,
    zip_name TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes > 0),
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    remote_path TEXT NOT NULL,
    drive_file_id TEXT,
    delivery_url TEXT,
    sharing_status TEXT NOT NULL DEFAULT 'private'
        CHECK (sharing_status IN ('private', 'anyone_reader',
                                  'revoked', 'unknown')),
    verification_status TEXT NOT NULL DEFAULT 'unverified'
        CHECK (verification_status IN ('unverified', 'size_and_link',
                                       'size_hash_and_link', 'failed')),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'active', 'failed',
                           'revoked', 'revoke_failed')),
    idempotency_key TEXT UNIQUE,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    revoked_at TEXT
);
CREATE INDEX idx_delivery_uploads_product
    ON delivery_uploads(product_id, status);
CREATE INDEX idx_delivery_uploads_remote_path
    ON delivery_uploads(remote_path);
CREATE INDEX idx_delivery_uploads_sha256
    ON delivery_uploads(sha256);
"""

_REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
# Po odstranění diakritiky a lower(): záloha/zálohy/backup(s).
_BACKUP_TOKENS = ("zaloha", "zalohy", "backup")
_ALLOWED_LINK_HOSTS = {"drive.google.com", "docs.google.com"}

Runner = Callable[..., subprocess.CompletedProcess]
# Callback dostane jeden dict payload (viz _callback_payload) a má
# URL zapsat přes product_delivery_url_set(kind, folder, url);
# prázdná delivery_url znamená odkaz smazat (revoke).
DeliveryUrlCallback = Callable[[dict], None]


class DeliveryError(RuntimeError):
    """Delivery operace selhala; evidence drží sanitizovaný důvod."""


class DeliveryConflictError(DeliveryError):
    """Idempotence/evidence konflikt (jiný hash, aktivní jiný upload)."""


class DeliveryBlockedError(DeliveryError):
    """Preview našla blokery; žádný upload se nespustil."""

    def __init__(self, blockers: list[str]):
        self.blockers = list(blockers)
        super().__init__(
            "Delivery není připravená: " + "; ".join(self.blockers))


def _normalized(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    ascii_only = "".join(
        char for char in decomposed if not unicodedata.combining(char))
    return ascii_only.lower()


def _contains_backup_token(text: str) -> bool:
    normalized = _normalized(text)
    return any(token in normalized for token in _BACKUP_TOKENS)


def validate_delivery_base_path(raw: str) -> str:
    """Ověří Delivery cestu uvnitř remote; záložní cesty jsou zakázané."""
    path = str(raw or "").strip().strip("/")
    parts = path.split("/") if path else []
    if (not path or any(part in ("", ".", "..") for part in parts)
            or ":" in path or "\\" in path
            or any(ord(char) < 32 for char in path)):
        raise ValueError(
            "Delivery cesta na Google Drive není platná; použij např. "
            f"{DEFAULT_BASE_PATH}.")
    if _contains_backup_token(path):
        raise ValueError(
            "Delivery cesta nesmí obsahovat Zálohy/Backups/backup; "
            "zálohy se nikdy nesdílejí a delivery musí být oddělená "
            f"cesta (např. {DEFAULT_BASE_PATH}).")
    return path


@dataclass(frozen=True)
class DeliverySettings:
    """Nastavení delivery; tajemství se sem nikdy nečtou.

    ``rclone_config_path`` je jen cesta ke configu (obsah s tokenem
    se nečte, kontrolují se jen práva 0600, pokud je cesta zadaná).
    """

    remote: str = DEFAULT_REMOTE
    base_path: str = DEFAULT_BASE_PATH
    rclone_path: str = "rclone"
    rclone_config_path: Path | None = None
    upload_timeout: int = DEFAULT_UPLOAD_TIMEOUT
    command_timeout: int = DEFAULT_COMMAND_TIMEOUT

    def __post_init__(self):
        if not _REMOTE_RE.fullmatch(str(self.remote or "")):
            raise ValueError(
                "Delivery remote smí obsahovat jen písmena, číslice, "
                "tečku, pomlčku a podtržítko.")
        object.__setattr__(
            self, "base_path", validate_delivery_base_path(self.base_path))
        rclone_path = str(self.rclone_path or "").strip()
        if not rclone_path or any(ord(c) < 32 for c in rclone_path):
            raise ValueError("Cesta k rclone není platná.")
        object.__setattr__(self, "rclone_path", rclone_path)
        if self.rclone_config_path is not None:
            object.__setattr__(
                self, "rclone_config_path",
                Path(self.rclone_config_path).expanduser())
        for name, value in (("upload_timeout", self.upload_timeout),
                            ("command_timeout", self.command_timeout)):
            if (isinstance(value, bool) or not isinstance(value, int)
                    or not 10 <= value <= 6 * 60 * 60):
                raise ValueError(
                    f"{name} musí být celé číslo 10–21600 sekund.")

    @property
    def remote_dir(self) -> str:
        return f"{self.remote}:{self.base_path}"

    @classmethod
    def from_env(cls, env: dict | None = None) -> "DeliverySettings":
        values = dict(os.environ if env is None else env)

        def env_value(name: str, default: str = "") -> str:
            return str(values.get(name, default) or "").strip()

        def env_timeout(name: str, default: int) -> int:
            raw = env_value(name)
            if not raw:
                return default
            try:
                return int(raw)
            except ValueError as exc:
                raise ValueError(f"{name} musí být celé číslo.") from exc

        config_raw = env_value("RCLONE_CONFIG")
        return cls(
            remote=env_value("ETSYBROWSER_DELIVERY_REMOTE", DEFAULT_REMOTE),
            base_path=env_value(
                "ETSYBROWSER_DELIVERY_BASE_PATH", DEFAULT_BASE_PATH),
            rclone_path=env_value("ETSYBROWSER_DELIVERY_RCLONE", "rclone"),
            rclone_config_path=(
                Path(config_raw).expanduser() if config_raw else None),
            upload_timeout=env_timeout(
                "ETSYBROWSER_DELIVERY_UPLOAD_TIMEOUT",
                DEFAULT_UPLOAD_TIMEOUT),
            command_timeout=env_timeout(
                "ETSYBROWSER_DELIVERY_COMMAND_TIMEOUT",
                DEFAULT_COMMAND_TIMEOUT),
        )


def delivery_settings(env: dict | None = None) -> DeliverySettings:
    """Nastavení delivery z prostředí (jako backup_settings)."""
    return DeliverySettings.from_env(env)


def redact_rclone_output(detail: str) -> str:
    """Odstraní tokeny/sekrety z výstupu rclone před evidencí/chybou."""
    text = str(detail or "")
    text = re.sub(
        r"(?i)(access_token|refresh_token|client_secret|api_key|"
        r"password|authorization|token)(\s*[:=]\s*)[^\s,}\]]+",
        r"\1\2***", text)
    text = re.sub(
        r'(?i)("(?:access_token|refresh_token|client_secret|token)"'
        r'\s*:\s*")[^"]*(")', r"\1***\2", text)
    text = re.sub(r"(?i)bearer\s+[^\s]+", "Bearer ***", text)
    text = re.sub(r"ya29\.[A-Za-z0-9._-]+", "***", text)
    text = re.sub(r"GOCSPX-[A-Za-z0-9._-]+", "***", text)
    text = re.sub(r"1//[A-Za-z0-9_-]{10,}", "***", text)
    text = re.sub(
        r"(?i)([?&](?:access_token|token|key)=)[^&\s]+", r"\1***", text)
    return re.sub(r"\s+", " ", text).strip()[:800]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _safe_remote_component(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(raw or ""))
    cleaned = cleaned.strip("-._") or fallback
    return cleaned[:120]


def _remote_relative_path(settings: DeliverySettings, sku: str,
                          zip_name: str, sha256: str) -> str:
    """Deterministická cesta: base/SKU/<hash16>-<zip_name>."""
    safe_sku = _safe_remote_component(sku, "product")
    safe_zip = _safe_remote_component(zip_name, "delivery.zip")
    if not safe_zip.lower().endswith(".zip"):
        safe_zip += ".zip"
    return f"{settings.base_path}/{safe_sku}/{sha256[:16]}-{safe_zip}"


def _validate_remote_target(settings: DeliverySettings,
                            remote_path: str) -> str:
    """Ověří evidovanou remote_path před share/revoke (obrana do hloubky).

    Musí patřit nastavenému remote, ležet uvnitř Delivery base_path
    a nesmí obsahovat záložní token. Jinak se příkaz vůbec nespustí.
    """
    target = str(remote_path or "").strip()
    prefix = f"{settings.remote}:"
    if not target.startswith(prefix):
        raise DeliveryError(
            "Evidovaná remote_path nepatří nastavenému delivery "
            f"remote {settings.remote!r}; příkaz se nespouští.")
    relative = target[len(prefix):].strip("/")
    parts = relative.split("/") if relative else []
    if (any(part in ("", ".", "..") for part in parts)
            or ":" in relative or "\\" in relative
            or any(ord(char) < 32 for char in relative)):
        raise DeliveryError(
            "Evidovaná remote_path není platná; příkaz se nespouští.")
    if _contains_backup_token(relative):
        raise DeliveryError(
            "Evidovaná remote_path míří do záložní cesty; zálohy se "
            "nikdy nesdílejí ani neodvolávají přes delivery.")
    base = settings.base_path
    if relative != base and not relative.startswith(base + "/"):
        raise DeliveryError(
            "Evidovaná remote_path je mimo Delivery složku "
            f"{base!r}; příkaz se nespouští.")
    return target


# --- DB pomocníci (row_factory může i nemusí být nastavený) ---

def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,)).fetchone()
    return row is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in
            conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _fetch_dicts(conn: sqlite3.Connection, sql: str,
                 params: tuple = ()) -> list[dict]:
    cursor = conn.execute(sql, params)
    names = [column[0] for column in cursor.description or []]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _fetch_one_dict(conn: sqlite3.Connection, sql: str,
                    params: tuple = ()) -> dict | None:
    rows = _fetch_dicts(conn, sql, params)
    return rows[0] if rows else None


def _product(conn: sqlite3.Connection, product_id: int) -> dict | None:
    if not _table_exists(conn, "products"):
        return None
    columns = _columns(conn, "products")
    wanted = [name for name in ("id", "sku", "product_folder_path")
              if name in columns]
    if "id" not in wanted:
        return None
    return _fetch_one_dict(
        conn, f"SELECT {', '.join(wanted)} FROM products WHERE id = ?",
        (product_id,))


def _upload_row(conn: sqlite3.Connection, upload_id: int) -> dict | None:
    return _fetch_one_dict(
        conn, "SELECT * FROM delivery_uploads WHERE id = ?", (upload_id,))


def _active_uploads(conn: sqlite3.Connection,
                    product_id: int) -> list[dict]:
    return _fetch_dicts(
        conn,
        "SELECT * FROM delivery_uploads "
        "WHERE product_id = ? AND status = 'active' ORDER BY id",
        (product_id,))


def _check_product_id(product_id) -> int:
    if isinstance(product_id, bool) or not isinstance(product_id, int) \
            or product_id <= 0:
        raise ValueError("product_id musí být kladné celé číslo.")
    return product_id


# --- rclone runner ---

def _effective_runner(runner: Runner | None) -> Runner:
    return subprocess.run if runner is None else runner


def _rclone_executable(settings: DeliverySettings,
                       runner: Runner) -> str | None:
    """Cesta k rclone; s mock runnerem se existence neověřuje.

    Reálný runner (subprocess.run) vyžaduje nainstalovaný spustitelný
    soubor, mock runner v testech si příkazy odbaví sám.
    """
    candidate = settings.rclone_path
    if runner is not subprocess.run:
        return candidate
    if "/" in candidate:
        path = Path(candidate).expanduser()
        return str(path) if path.is_file() and os.access(path, os.X_OK) \
            else None
    return shutil.which(candidate)


def _rclone_command(settings: DeliverySettings, executable: str,
                    args: list[str]) -> list[str]:
    command = [executable]
    if settings.rclone_config_path is not None:
        command += ["--config", str(settings.rclone_config_path)]
    return command + args


def _run(runner: Runner, command: list[str], *, timeout: int,
         action: str) -> subprocess.CompletedProcess:
    """Spustí rclone bez shellu, s timeoutem a sanitizovanou chybou."""
    try:
        return runner(command, capture_output=True, text=True,
                      timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        detail = redact_rclone_output(
            (exc.stderr or exc.stdout or "") if isinstance(
                exc.stderr or exc.stdout, str) else "")
        raise DeliveryError(
            f"{action} překročilo časový limit {timeout} s"
            + (f": {detail}" if detail else ".")) from exc
    except OSError as exc:
        raise DeliveryError(
            f"{action} se nepodařilo spustit: "
            f"{redact_rclone_output(str(exc))}") from exc


def _command_error(result: subprocess.CompletedProcess,
                   action: str) -> DeliveryError:
    detail = redact_rclone_output(result.stderr or result.stdout or "")
    return DeliveryError(
        f"{action} selhalo (rclone kód {result.returncode})"
        + (f": {detail}" if detail else "."))


def _remote_configured(settings: DeliverySettings, runner: Runner,
                       executable: str) -> bool:
    """listremotes čte jen lokální config, žádná síť."""
    try:
        result = _run(
            runner, _rclone_command(settings, executable, ["listremotes"]),
            timeout=settings.command_timeout,
            action="Seznam rclone remote")
    except DeliveryError:
        return False
    if result.returncode != 0:
        return False
    remotes = {line.strip().rstrip(":")
               for line in (result.stdout or "").splitlines() if line.strip()}
    return settings.remote in remotes


def _config_blockers(settings: DeliverySettings) -> list[str]:
    """Explicitně zadaný config musí existovat a mít práva 0600."""
    config = settings.rclone_config_path
    if config is None:
        return []
    if not config.is_file():
        return [f"rclone config neexistuje: {config}"]
    mode = config.stat().st_mode & 0o777
    if mode != 0o600:
        return [
            f"rclone config má práva {oct(mode)}, očekává se 0o600 "
            "(obsahuje OAuth token)."]
    return []


# --- preview ---

def preview_delivery(conn: sqlite3.Connection, product_id: int,
                     zip_path: str | Path,
                     settings: DeliverySettings | None = None,
                     runner: Runner | None = None,
                     warehouse_root: str | Path | None = None,
                     listing_id: int | None = None,
                     supersede_upload_id: int | None = None) -> dict:
    """Náhled delivery bez sítě a bez zápisu do DB.

    Jediný případný příkaz je lokální ``rclone listremotes``
    (runner=None znamená subprocess.run; mock runner ho nahradí).
    ``supersede_upload_id`` (rotate) vyjme jeden aktivní upload
    z konfliktu jiného hashe.
    """
    product_id = _check_product_id(product_id)
    settings = settings or delivery_settings()
    runner = _effective_runner(runner)
    blockers: list[str] = []
    warnings: list[str] = []

    product = _product(conn, product_id)
    if product is None:
        blockers.append(f"Produkt {product_id} v databázi neexistuje.")
        product = {}
    sku = str(product.get("sku") or "").strip() or f"product-{product_id}"

    if listing_id is not None:
        if isinstance(listing_id, bool) \
                or not isinstance(listing_id, int) or listing_id <= 0:
            blockers.append("listing_id musí být kladné celé číslo.")
        elif not _table_exists(conn, "listings"):
            blockers.append("Tabulka listings v databázi chybí.")
        else:
            listing = _fetch_one_dict(
                conn, "SELECT id, product_id FROM listings WHERE id = ?",
                (listing_id,))
            if listing is None:
                blockers.append(f"Listing {listing_id} neexistuje.")
            elif listing.get("product_id") != product_id:
                blockers.append(
                    f"Listing {listing_id} nepatří produktu {product_id}.")

    zip_file = Path(zip_path).expanduser()
    resolved_zip = zip_file.resolve()
    size_bytes: int | None = None
    sha256: str | None = None
    if _contains_backup_token(zip_file.name):
        blockers.append(
            "Jméno ZIPu obsahuje záložní token (záloha/backup); "
            "zálohy se přes delivery nikdy nesdílejí.")
    if zip_file.suffix.lower() != ".zip":
        blockers.append("Delivery soubor musí mít příponu .zip.")
    elif not zip_file.is_file():
        blockers.append(f"ZIP neexistuje: {zip_file}")
    else:
        size_bytes = resolved_zip.stat().st_size
        if size_bytes <= 0:
            blockers.append("ZIP je prázdný (0 B).")
        elif not zipfile.is_zipfile(resolved_zip):
            blockers.append("Soubor není platný ZIP archiv.")
        else:
            try:
                with zipfile.ZipFile(resolved_zip) as archive:
                    if not archive.namelist():
                        blockers.append("ZIP archiv neobsahuje žádný soubor.")
            except (OSError, zipfile.BadZipFile) as exc:
                blockers.append(
                    f"ZIP archiv nelze přečíst: {redact_rclone_output(str(exc))}")
        if size_bytes:
            sha256 = _sha256_file(resolved_zip)

    # Povolený kořen: explicitní sklad, jinak složka produktu z DB.
    allowed_root: Path | None = None
    if warehouse_root is not None:
        allowed_root = Path(warehouse_root).expanduser().resolve()
    elif product.get("product_folder_path"):
        allowed_root = Path(
            str(product["product_folder_path"])).expanduser().resolve()
    if allowed_root is None:
        warnings.append(
            "Nelze zjistit sklad ani složku produktu; umístění ZIPu "
            "se neověřilo. Předej warehouse_root.")
    elif not resolved_zip.is_relative_to(allowed_root):
        blockers.append(
            f"ZIP je mimo povolený sklad/složku produktu: {allowed_root}")

    remote_relative = None
    remote_path = None
    if sha256:
        remote_relative = _remote_relative_path(
            settings, sku, zip_file.name, sha256)
        remote_path = f"{settings.remote}:{remote_relative}"

    existing_upload = None
    conflicting_uploads: list[dict] = []
    if not _table_exists(conn, "delivery_uploads"):
        blockers.append(
            "Tabulka delivery_uploads chybí; migrace v15 není "
            "aplikovaná.")
    elif sha256:
        for row in _active_uploads(conn, product_id):
            if row.get("sha256") == sha256:
                existing_upload = row
            elif row.get("id") != supersede_upload_id:
                conflicting_uploads.append(row)
        if conflicting_uploads:
            ids = ", ".join(str(row["id"]) for row in conflicting_uploads)
            blockers.append(
                "Produkt už má aktivní delivery upload s jiným "
                f"SHA-256 (id {ids}); použij rotate nebo nejdřív "
                "odvolej sdílení.")

    blockers.extend(_config_blockers(settings))
    executable = _rclone_executable(settings, runner)
    remote_configured: bool | None = None
    if not executable:
        blockers.append("rclone není nainstalovaný nebo není v PATH.")
    else:
        remote_configured = _remote_configured(settings, runner, executable)
        if not remote_configured:
            blockers.append(
                f"rclone remote {settings.remote!r} není nastavený.")

    return {
        "ready": not blockers,
        "blockers": blockers,
        "warnings": warnings,
        "product_id": product_id,
        "sku": sku,
        "listing_id": listing_id,
        "zip_path": str(resolved_zip),
        "zip_name": zip_file.name,
        "size_bytes": size_bytes,
        "sha256": sha256,
        "remote": settings.remote,
        "base_path": settings.base_path,
        "remote_relative_path": remote_relative,
        "remote_path": remote_path,
        "sharing_status": "anyone_reader",
        "rclone_installed": bool(executable),
        "rclone_remote_configured": remote_configured,
        "existing_upload": existing_upload,
        "conflicting_uploads": conflicting_uploads,
    }


# --- upload ---

def _callback_payload(row: dict, *, delivery_url: str) -> dict:
    """Payload pro set_delivery_url_callback (koordinátor napojí).

    Koordinátor z product_id/sku najde kind+folder produktu a zavolá
    product_delivery_url_set(kind, folder, delivery_url); prázdná URL
    odkaz z listing_data.json smaže.
    """
    return {
        "upload_id": row.get("id"),
        "product_id": row.get("product_id"),
        "listing_id": row.get("listing_id"),
        "sku": row.get("sku"),
        "delivery_url": delivery_url,
        "remote_path": row.get("remote_path"),
        "sha256": row.get("sha256"),
    }


def _apply_callback(callback: DeliveryUrlCallback | None, row: dict,
                    *, delivery_url: str) -> bool:
    if callback is None:
        return False
    try:
        callback(_callback_payload(row, delivery_url=delivery_url))
    except Exception as exc:
        raise DeliveryError(
            f"Delivery upload {row.get('id')} je na Drive, ale "
            "zapsání delivery URL přes callback selhalo: "
            f"{redact_rclone_output(str(exc))}. Opakované volání se "
            "stejným idempotency_key callback zkusí znovu bez "
            "nového uploadu.") from exc
    return True


def _update_upload(conn: sqlite3.Connection, upload_id: int,
                   **fields) -> dict:
    fields["updated_at"] = _now_iso()
    assignments = ", ".join(f"{name} = ?" for name in fields)
    conn.execute(
        f"UPDATE delivery_uploads SET {assignments} WHERE id = ?",
        (*fields.values(), upload_id))
    conn.commit()
    return _upload_row(conn, upload_id) or {}


def _fail_upload(conn: sqlite3.Connection, upload_id: int, error: str,
                 *, sharing_status: str = "private") -> dict:
    return _update_upload(
        conn, upload_id, status="failed",
        verification_status="failed", sharing_status=sharing_status,
        error_message=redact_rclone_output(error))


def _parse_lsjson_item(stdout: str) -> dict:
    try:
        data = json.loads(stdout or "null")
    except ValueError as exc:
        raise DeliveryError(
            "rclone lsjson vrátil neplatný JSON; velikost vzdáleného "
            "souboru nelze ověřit.") from exc
    if isinstance(data, dict):
        return data
    if isinstance(data, list) and len(data) == 1 \
            and isinstance(data[0], dict):
        return data[0]
    raise DeliveryError(
        "Vzdálený delivery soubor se po nahrání nenašel přesně jednou.")


def _remote_sha256(item: dict) -> str | None:
    hashes = item.get("Hashes") or {}
    if not isinstance(hashes, dict):
        return None
    for key, value in hashes.items():
        normalized = re.sub(r"[-_ ]", "", str(key)).lower()
        if normalized == "sha256" and value:
            return str(value).lower()
    return None


def _parse_link_url(stdout: str) -> str:
    for line in (stdout or "").splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        parsed = urlparse(candidate)
        if (parsed.scheme == "https"
                and parsed.hostname in _ALLOWED_LINK_HOSTS
                and not parsed.username and not parsed.password
                and not any(char.isspace() for char in candidate)):
            return candidate
    raise DeliveryError(
        "rclone link nevrátil platný https odkaz na Google Drive; "
        "sdílení se nepovažuje za ověřené.")


def _drive_file_id(item: dict, delivery_url: str) -> str | None:
    file_id = str(item.get("ID") or "").strip()
    if file_id:
        return file_id
    match = re.search(r"/file/d/([A-Za-z0-9_-]+)", delivery_url)
    return match.group(1) if match else None


def upload_delivery(conn: sqlite3.Connection, product_id: int,
                    zip_path: str | Path,
                    settings: DeliverySettings | None = None,
                    runner: Runner = subprocess.run,
                    idempotency_key: str = "",
                    warehouse_root: str | Path | None = None,
                    listing_id: int | None = None,
                    set_delivery_url_callback:
                    DeliveryUrlCallback | None = None,
                    supersede_upload_id: int | None = None) -> dict:
    """Nahraje ZIP do Delivery, ověří velikost/odkaz a nasdílí reader.

    Fail-closed: bez ověřené velikosti a platného odkazu nevznikne
    aktivní evidence ani se nezavolá callback. Stejný idempotency_key
    + stejný hash vrátí existující upload bez síťových příkazů;
    stejný klíč s jiným hashem je konflikt. Selhaný pokus se stejným
    klíčem a hashem lze opakovat (aktualizuje tentýž řádek).
    Modul commití vlastní řádky evidence.
    """
    product_id = _check_product_id(product_id)
    settings = settings or delivery_settings()
    key = str(idempotency_key or "").strip() or None
    if key is not None and len(key) > 200:
        raise ValueError("idempotency_key smí mít max. 200 znaků.")

    preview = preview_delivery(
        conn, product_id, zip_path, settings=settings, runner=runner,
        warehouse_root=warehouse_root, listing_id=listing_id,
        supersede_upload_id=supersede_upload_id)

    keyed_row = None
    if key is not None and _table_exists(conn, "delivery_uploads"):
        keyed_row = _fetch_one_dict(
            conn,
            "SELECT * FROM delivery_uploads WHERE idempotency_key = ?",
            (key,))
    if keyed_row is not None and preview["sha256"] is None:
        raise DeliveryBlockedError(preview["blockers"])
    if keyed_row is not None:
        same = (keyed_row.get("product_id") == product_id
                and keyed_row.get("sha256") == preview["sha256"])
        if not same:
            raise DeliveryConflictError(
                "idempotency_key už patří jinému produktu nebo jinému "
                f"SHA-256 (upload {keyed_row.get('id')}); použij nový "
                "klíč.")
        if keyed_row.get("status") == "active":
            row = {**keyed_row, "sku": preview["sku"]}
            applied = _apply_callback(
                set_delivery_url_callback, row,
                delivery_url=str(keyed_row.get("delivery_url") or ""))
            return {**keyed_row, "idempotent": True,
                    "delivery_url_set": applied}
        if keyed_row.get("status") == "revoked":
            raise DeliveryConflictError(
                "idempotency_key patří odvolanému uploadu "
                f"{keyed_row.get('id')}; pro nový upload použij nový "
                "klíč.")

    if not preview["ready"]:
        raise DeliveryBlockedError(preview["blockers"])

    existing = preview["existing_upload"]
    if existing is not None:
        # Stejný produkt + stejný hash už je aktivní: bez uploadu.
        row = {**existing, "sku": preview["sku"]}
        applied = _apply_callback(
            set_delivery_url_callback, row,
            delivery_url=str(existing.get("delivery_url") or ""))
        return {**existing, "idempotent": True,
                "delivery_url_set": applied}

    executable = _rclone_executable(settings, runner)
    if not executable:  # preview to hlásí jako blocker, pojistka
        raise DeliveryBlockedError(
            ["rclone není nainstalovaný nebo není v PATH."])
    remote_path = _validate_remote_target(settings, preview["remote_path"])
    now = _now_iso()
    if keyed_row is not None:
        # Opakování selhaného pokusu se stejným klíčem a hashem.
        row = _update_upload(
            conn, int(keyed_row["id"]), status="pending",
            sharing_status="private", verification_status="unverified",
            delivery_url=None, drive_file_id=None, error_message=None,
            revoked_at=None, listing_id=listing_id,
            zip_path=preview["zip_path"], zip_name=preview["zip_name"],
            size_bytes=preview["size_bytes"], remote_path=remote_path)
    else:
        cursor = conn.execute(
            "INSERT INTO delivery_uploads (product_id, listing_id, "
            "zip_path, zip_name, size_bytes, sha256, remote_path, "
            "sharing_status, verification_status, status, "
            "idempotency_key, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'private', 'unverified', "
            "'pending', ?, ?, ?)",
            (product_id, listing_id, preview["zip_path"],
             preview["zip_name"], preview["size_bytes"],
             preview["sha256"], remote_path, key, now, now))
        conn.commit()
        row = _upload_row(conn, int(cursor.lastrowid)) or {}
    upload_id = int(row["id"])

    try:
        upload = _run(runner, _rclone_command(settings, executable, [
            "copyto", "--checksum", "--transfers=1", "--checkers=1",
            "--retries=3", "--low-level-retries=10",
            preview["zip_path"], remote_path,
        ]), timeout=settings.upload_timeout,
            action="Nahrání delivery ZIPu na Google Drive")
        if upload.returncode != 0:
            raise _command_error(
                upload, "Nahrání delivery ZIPu na Google Drive")

        stat = _run(runner, _rclone_command(settings, executable, [
            "lsjson", "--hash", "--stat", remote_path,
        ]), timeout=settings.command_timeout,
            action="Ověření vzdáleného delivery ZIPu")
        if stat.returncode != 0:
            raise _command_error(
                stat, "Ověření vzdáleného delivery ZIPu")
        item = _parse_lsjson_item(stat.stdout)
        remote_size = item.get("Size")
        if remote_size != preview["size_bytes"]:
            raise DeliveryError(
                "Velikost vzdáleného delivery ZIPu nesedí "
                f"(lokálně {preview['size_bytes']} B, vzdáleně "
                f"{remote_size!r} B); soubor se nesdílí.")
        remote_hash = _remote_sha256(item)
        if remote_hash is not None and remote_hash != preview["sha256"]:
            raise DeliveryError(
                "SHA-256 vzdáleného delivery ZIPu nesedí s lokálním "
                "souborem; soubor se nesdílí.")
        verification = ("size_hash_and_link" if remote_hash
                        else "size_and_link")
    except DeliveryError as exc:
        _fail_upload(conn, upload_id, str(exc))
        raise

    # Od tohoto bodu může být soubor nasdílený, i když link selže
    # nebo vrátí nepoužitelný výstup – evidence proto 'unknown'.
    try:
        link = _run(runner, _rclone_command(settings, executable, [
            "link", remote_path,
        ]), timeout=settings.command_timeout,
            action="Vytvoření sdílecího odkazu delivery ZIPu")
        if link.returncode != 0:
            raise _command_error(
                link, "Vytvoření sdílecího odkazu delivery ZIPu")
        delivery_url = _parse_link_url(link.stdout)
    except DeliveryError as exc:
        _fail_upload(conn, upload_id, str(exc), sharing_status="unknown")
        raise

    row = _update_upload(
        conn, upload_id, status="active",
        sharing_status="anyone_reader", verification_status=verification,
        delivery_url=delivery_url,
        drive_file_id=_drive_file_id(item, delivery_url),
        error_message=None)
    applied = _apply_callback(
        set_delivery_url_callback, {**row, "sku": preview["sku"]},
        delivery_url=delivery_url)
    return {**row, "idempotent": False, "delivery_url_set": applied}


# --- revoke / rotate ---

def revoke_delivery(conn: sqlite3.Connection, upload_id: int,
                    runner: Runner = subprocess.run,
                    settings: DeliverySettings | None = None,
                    set_delivery_url_callback:
                    DeliveryUrlCallback | None = None) -> dict:
    """Odvolá anyone-with-link sdílení přes ``rclone link --unlink``.

    Nikdy nemaže soubor ani zálohy. Cesta mimo Delivery složku nebo
    do záloh se odmítne ještě před spuštěním příkazu. Selhání příkazu
    eviduje ``revoke_failed`` + sharing ``unknown`` a vyhodí chybu;
    opakování je povolené. Už odvolaný upload se vrací idempotentně.
    """
    if isinstance(upload_id, bool) or not isinstance(upload_id, int) \
            or upload_id <= 0:
        raise ValueError("upload_id musí být kladné celé číslo.")
    settings = settings or delivery_settings()
    if not _table_exists(conn, "delivery_uploads"):
        raise DeliveryError(
            "Tabulka delivery_uploads chybí; migrace v15 není "
            "aplikovaná.")
    row = _upload_row(conn, upload_id)
    if row is None:
        raise ValueError(f"Delivery upload {upload_id} neexistuje.")
    if row.get("status") == "revoked":
        return {**row, "idempotent": True, "delivery_url_set": False}

    try:
        remote_path = _validate_remote_target(
            settings, str(row.get("remote_path") or ""))
    except DeliveryError as exc:
        _update_upload(conn, upload_id,
                       error_message=redact_rclone_output(str(exc)))
        raise

    executable = _rclone_executable(settings, runner)
    if not executable:
        raise DeliveryBlockedError(
            ["rclone není nainstalovaný nebo není v PATH."])
    config_blockers = _config_blockers(settings)
    if config_blockers:
        raise DeliveryBlockedError(config_blockers)

    try:
        result = _run(runner, _rclone_command(settings, executable, [
            "link", "--unlink", remote_path,
        ]), timeout=settings.command_timeout,
            action="Odvolání sdílení delivery ZIPu")
        if result.returncode != 0:
            raise _command_error(
                result, "Odvolání sdílení delivery ZIPu")
    except DeliveryError as exc:
        _update_upload(
            conn, upload_id, status="revoke_failed",
            sharing_status="unknown",
            error_message=redact_rclone_output(str(exc)))
        raise

    row = _update_upload(
        conn, upload_id, status="revoked", sharing_status="revoked",
        revoked_at=_now_iso(), error_message=None)
    product = _product(conn, int(row["product_id"])) or {}
    applied = _apply_callback(
        set_delivery_url_callback,
        {**row, "sku": product.get("sku")}, delivery_url="")
    return {**row, "idempotent": False, "delivery_url_set": applied}


def rotate_delivery(conn: sqlite3.Connection, upload_id: int,
                    zip_path: str | Path,
                    settings: DeliverySettings | None = None,
                    runner: Runner = subprocess.run,
                    idempotency_key: str = "",
                    warehouse_root: str | Path | None = None,
                    set_delivery_url_callback:
                    DeliveryUrlCallback | None = None) -> dict:
    """Nahraje nový ZIP, přepne URL a až potom odvolá starý upload.

    Zákazník tak nikdy nezůstane bez platného odkazu. Selhání nového
    uploadu starý nechá beze změny (výjimka). Selhání odvolání starého
    se vrací v ``ok=False``/``revoke_error``, nový upload zůstává
    aktivní a starý evidovaný jako ``revoke_failed``.
    """
    settings = settings or delivery_settings()
    if not _table_exists(conn, "delivery_uploads"):
        raise DeliveryError(
            "Tabulka delivery_uploads chybí; migrace v15 není "
            "aplikovaná.")
    old = _upload_row(conn, upload_id)
    if old is None:
        raise ValueError(f"Delivery upload {upload_id} neexistuje.")
    new = upload_delivery(
        conn, int(old["product_id"]), zip_path, settings=settings,
        runner=runner, idempotency_key=idempotency_key,
        warehouse_root=warehouse_root,
        listing_id=old.get("listing_id"),
        set_delivery_url_callback=set_delivery_url_callback,
        supersede_upload_id=upload_id)
    if int(new["id"]) == upload_id:
        return {"ok": True, "rotated": False, "new_upload": new,
                "old_upload": new, "revoked": False, "revoke_error": ""}
    try:
        revoked = revoke_delivery(
            conn, upload_id, runner=runner, settings=settings)
    except DeliveryError as exc:
        return {"ok": False, "rotated": True, "new_upload": new,
                "old_upload": _upload_row(conn, upload_id),
                "revoked": False,
                "revoke_error": redact_rclone_output(str(exc))}
    return {"ok": True, "rotated": True, "new_upload": new,
            "old_upload": revoked, "revoked": True, "revoke_error": ""}
