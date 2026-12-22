"""MCP nástroje přenosu souborů (bod 117): list/download/preview/upload.

Modul se importuje na konci ``mcp_server.service_layer`` (centrální
integrace), proto z něj importuje dekorátor :func:`mcp_tool` a helper
``_validate_allowed_path`` — v době importu už jsou definované.
Dekorátor řeší scope podle risk třídy, audit a idempotenci podle
``mcp_server.access``; registrace do ``TOOLS``/``TOOL_RISK`` je
centrální, tady jsou jen mapy ``TOOLS_117`` a ``RISK_117``.

Čtení (risk R) je omezené na pevné kořeny — fronta (``queue``),
sklad (``warehouse``), archiv (``archive``), výzkumy (``research``)
a importy (``imports``); cesta se vždy ověří přes
``src.path_safety.resolve_inside_root`` (odmítne ``../``, absolutní
cestu i symlink ven) a ``_validate_allowed_path`` (povolené kořeny
bod 102). Download vrací soubor po částech (offset/limit), preview
malou JPEG miniaturu; celé velké soubory se nikdy nevracejí najednou.

Upload (risk W) běží po částech přes karanténu
``data/mcp-uploads/<session_id>/``: ``file_upload_begin`` založí
session (cíl, jméno, velikost, SHA-256 celku), ``file_upload_chunk``
přijímá 1MiB chunky v base64 s vlastním hashem,
``file_upload_commit`` po ověření velikosti, hashe celku a typu
obsahu soubor atomicky přesune do cíle (fronta / složka existujícího
produktu / importy), případně bezpečně rozbalí ZIP. Každý zápis má
``dry_run`` (nic nezapíše, vrátí plán) a ``idempotency_key``
(dekorátor); duplicitní chunk se stejným hashem je idempotentní
i bez klíče. Session expiruje po hodině.

Bezpečnost fail-closed: denylist tajemství (``.env*``, klíče,
tokeny, cookies, databáze…) platí pro čtení, upload i položky ZIPu;
přípony uploadu mají whitelist podle cíle a spustitelné přípony
neprojdou nikdy; ZIP se kontroluje proti zip-slip, symlinkům,
šifrování a zip-bombě (počet položek, rozbalená velikost, poměr
komprese) ještě před rozbalením.
"""

from __future__ import annotations

import base64
import binascii
import fnmatch
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mcp_server.service_layer import _validate_allowed_path, mcp_tool
from src.logger import setup_logger
from src.path_safety import resolve_inside_root

logger = setup_logger("mcp_server.tools_files")

# Limity přenosu (fail-closed).
CHUNK_SIZE = 1024 * 1024            # pevná velikost chunku uploadu
MAX_TOTAL_SIZE = 100 * 1024 * 1024  # max velikost nahrávaného souboru
MAX_CHUNKS = 128
SESSION_TTL_SECONDS = 3600
MAX_DOWNLOAD_LIMIT = 1024 * 1024    # max bajtů v jednom downloadu
DEFAULT_DOWNLOAD_LIMIT = 262144
MAX_LIST_LIMIT = 500
MAX_LIST_DEPTH = 4
MAX_PREVIEW_SIDE = 1024
MAX_PREVIEW_BYTES = 512 * 1024      # max velikost JPEG miniatury
MAX_IMAGE_PIXELS = 80_000_000
MAX_ZIP_ENTRIES = 2000
MAX_ZIP_UNPACKED = 500 * 1024 * 1024
MAX_ZIP_RATIO = 200                 # rozbaleno / zabaleno (zip-bomba)
MAX_EXTRACTED_LISTED = 200
MAX_FILENAME_CHARS = 200

READ_ROOTS = ("queue", "warehouse", "archive", "research", "imports")
UPLOAD_TARGETS = ("queue", "product", "imports")
PRODUCT_KINDS = ("single", "bundle")

# Whitelist přípon uploadu podle cíle; cokoli jiného (vč. spustitelných
# přípon) se odmítne už v begin.
UPLOAD_EXTS = {
    "queue": frozenset({".png", ".jpg", ".jpeg"}),
    "product": frozenset({".png", ".jpg", ".jpeg", ".pdf", ".zip",
                          ".txt", ".json", ".csv"}),
    "imports": frozenset({".png", ".jpg", ".jpeg", ".pdf", ".zip",
                          ".txt", ".json", ".csv", ".md"}),
}
IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg"})
TEXT_EXTS = frozenset({".txt", ".json", ".csv", ".md"})

# Denylist tajemství: vzory proti každé složce cesty i jménu souboru,
# case-insensitive. Platí pro list/download/preview, upload i ZIP.
DENY_NAME_PATTERNS = (
    ".env*", "*.pem", "*.key", "*.p12", "*.pfx", "*.ppk",
    "*.keystore", "*.jks", "id_rsa*", "id_ed25519*", "id_ecdsa*",
    "id_dsa*", "*token*", "*secret*", "*credential*", "*password*",
    "*passwd*", "*apikey*", "*api_key*", "*api-key*", "cookies*",
    "*.cookies", ".netrc", ".htpasswd", "*.gpg", "*.asc",
    "*.db", "*.db-journal", "*.db-wal", "*.db-shm",
    "*.sqlite", "*.sqlite3", "*.sqlite-journal", ".git",
)

# Spustitelné / skriptové přípony: nikdy, ani uvnitř ZIPu.
EXECUTABLE_EXTS = frozenset({
    ".py", ".pyc", ".pyo", ".sh", ".bash", ".zsh", ".fish", ".exe",
    ".bat", ".cmd", ".com", ".scr", ".msi", ".dll", ".so", ".dylib",
    ".js", ".mjs", ".cjs", ".ts", ".php", ".rb", ".pl", ".ps1",
    ".vbs", ".jar", ".war", ".app", ".deb", ".rpm", ".html", ".htm",
    ".xhtml", ".svg", ".hta", ".reg", ".lnk", ".elf", ".bin", ".run",
})

_SESSION_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


# ---------------------------------------------------------------------------
# Pomocné validace
# ---------------------------------------------------------------------------

def _require_int(value: Any, name: str, minimum: int,
                 maximum: int) -> int:
    """Celé číslo v rozsahu; bool a jiné typy odmítne (fail-closed)."""
    if isinstance(value, bool) or not isinstance(value, int) \
            or not minimum <= value <= maximum:
        raise ValueError(
            f"{name} musí být celé číslo {minimum}–{maximum}.")
    return value


def _require_sha256(value: Any, name: str) -> str:
    """SHA-256 jako 64 hex znaků; vrací normalizované malé písmo."""
    text = str(value or "").strip()
    if not _SHA256_RE.match(text):
        raise ValueError(f"{name} musí být SHA-256 (64 hex znaků).")
    return text.lower()


def _is_denied_component(component: str) -> bool:
    """Složka cesty / jméno souboru na denylistu tajemství?"""
    low = component.lower()
    return any(fnmatch.fnmatchcase(low, pattern)
               for pattern in DENY_NAME_PATTERNS)


def _check_not_denied(relative_posix: str) -> None:
    """Žádná složka relativní cesty nesmí být na denylistu tajemství."""
    for component in relative_posix.split("/"):
        if component and _is_denied_component(component):
            raise ValueError(
                f"Cesta {relative_posix!r} obsahuje zakázané jméno "
                f"{component!r} (tajemství se přes MCP nepřenášejí).")


def _normalize_relative(value: Any, name: str) -> str:
    """Relativní cesta s lomítky; zpětná lomítka se berou jako oddělovač."""
    text = str(value or "").strip().replace("\\", "/")
    if "\x00" in text:
        raise ValueError(f"{name} obsahuje neplatný znak.")
    return text.strip("/")


def _validate_filename(filename: Any) -> tuple[str, str]:
    """Prosté jméno souboru bez cesty; vrací (jméno, přípona malým)."""
    name = str(filename or "").strip()
    if not name or "/" in name or "\\" in name or "\x00" in name \
            or Path(name).name != name or name in (".", ".."):
        raise ValueError(
            "filename musí být prosté jméno souboru bez cesty.")
    if len(name) > MAX_FILENAME_CHARS:
        raise ValueError(
            f"filename je příliš dlouhé (max {MAX_FILENAME_CHARS} "
            "znaků).")
    if name.startswith(".") or name.endswith((".", " ")):
        raise ValueError(
            "filename nesmí začínat tečkou ani končit tečkou/mezerou.")
    if any(ord(char) < 32 for char in name):
        raise ValueError("filename obsahuje řídicí znaky.")
    _check_not_denied(name)
    ext = Path(name).suffix.lower()
    if not ext or not Path(name).stem.strip(". "):
        raise ValueError("filename musí mít jméno i příponu.")
    if ext in EXECUTABLE_EXTS:
        raise ValueError(f"Přípona {ext} je spustitelná, nepřenáší se.")
    return name, ext


def _sha256_file(path: Path) -> str:
    """SHA-256 souboru streamingově (i pro velké ZIPy skladu)."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Kořeny čtení a cíle uploadu
# ---------------------------------------------------------------------------

def _read_root_path(root: str) -> Path:
    """Cesta kořene čtení podle aktuálního nastavení GUI (bod 102)."""
    from gui import core, tasks

    roots = {
        "queue": core.TO_EDIT_DIR,
        "warehouse": core.WAREHOUSE_DIR,
        "archive": core.ARCHIVE_DIR,
        "research": tasks.RESEARCH_DIR,
        "imports": core.PROJECT_ROOT / "data" / "imports",
    }
    if root not in roots:
        raise ValueError(
            f"Neznámý root {root!r}; povolené: "
            + ", ".join(READ_ROOTS) + ".")
    return Path(roots[root])


def _resolve_read_path(root: str, relative_path: Any) -> tuple[Path, str]:
    """Ověřená cesta uvnitř kořene čtení + relativní cesta (posix).

    Odmítne neznámý kořen, denylist, ``../``, absolutní cestu
    i symlink mířící ven; cesta musí být i v povolených kořenech
    (bod 102).
    """
    root_path = _read_root_path(root).resolve()
    relative = _normalize_relative(relative_path, "relative_path")
    if not relative:
        raise ValueError("relative_path nesmí být prázdná.")
    _check_not_denied(relative)
    resolved = resolve_inside_root(root_path, relative)
    _validate_allowed_path(str(resolved), resolved,
                           f"Soubor v kořeni {root}")
    return resolved, resolved.relative_to(root_path).as_posix()


def _existing_file(root: str, relative_path: Any) -> tuple[Path, str, int]:
    """Existující pravidelný soubor v kořeni čtení (cesta, rel, velikost)."""
    path, relative = _resolve_read_path(root, relative_path)
    if path.is_dir():
        raise ValueError(
            f"{relative!r} je složka, ne soubor; použij file_list.")
    if not path.is_file():
        raise ValueError(
            f"Soubor {relative!r} v kořeni {root} neexistuje; "
            "cesty ber z file_list.")
    return path, relative, path.stat().st_size


def _target_dir(target: str, kind: str, folder: str,
                relative_dir: Any) -> tuple[Path, Path, str]:
    """Cíl uploadu: (kořen cíle, cílová složka, relativní složka).

    ``queue`` = vstupní fronta (bez podsložky), ``product`` = složka
    existujícího produktu (kind single/bundle + folder) s volitelnou
    podsložkou, ``imports`` = data/imports s volitelnou podsložkou.
    Cílová složka nemusí existovat (vytvoří ji commit), ale žádná
    existující složka na cestě nesmí být soubor a cesta nesmí
    uniknout z kořene cíle ani přes symlink.
    """
    from gui import core

    if target not in UPLOAD_TARGETS:
        raise ValueError(
            f"Neznámý target {target!r}; povolené: "
            + ", ".join(UPLOAD_TARGETS) + ".")
    relative = _normalize_relative(relative_dir, "relative_dir")
    if target == "queue":
        if kind or folder or relative:
            raise ValueError(
                "Pro target queue se kind, folder ani relative_dir "
                "nezadávají (fronta je plochá).")
        root_path = Path(core.TO_EDIT_DIR).resolve()
        dest_dir, rel_posix = root_path, ""
    elif target == "imports":
        if kind or folder:
            raise ValueError(
                "Pro target imports se kind ani folder nezadávají.")
        root_path = (core.PROJECT_ROOT / "data" / "imports").resolve()
        dest_dir, rel_posix = _dest_inside(root_path, relative)
    else:  # product
        if kind not in PRODUCT_KINDS:
            raise ValueError(
                "Pro target product musí být kind 'single' nebo "
                "'bundle'.")
        if not str(folder or "").strip():
            raise ValueError(
                "Pro target product je povinný folder existujícího "
                "produktu.")
        from gui import products

        try:
            root_path = products.product_dir(kind, str(folder).strip())
        except FileNotFoundError as exc:
            raise ValueError(
                f"Produkt {kind}/{folder} neexistuje; folder ber "
                "z products_list.") from exc
        dest_dir, rel_posix = _dest_inside(root_path, relative)
    _validate_allowed_path(str(dest_dir), dest_dir,
                           f"Cíl uploadu {target}")
    # Existující složky na cestě k cíli musí být složky, ne soubory.
    current = root_path
    for component in rel_posix.split("/") if rel_posix else []:
        current = current / component
        if current.exists() and not current.is_dir():
            raise ValueError(
                f"Cílová cesta {rel_posix!r} prochází souborem "
                f"{component!r}, nelze do ní nahrát.")
    return root_path, dest_dir, rel_posix


def _dest_inside(root_path: Path, relative: str) -> tuple[Path, str]:
    """Cílová složka uvnitř kořene; prázdné relative = kořen sám."""
    if not relative:
        return root_path, ""
    _check_not_denied(relative)
    dest_dir = resolve_inside_root(root_path, relative)
    return dest_dir, dest_dir.relative_to(root_path).as_posix()


def _check_upload_ext(target: str, filename: str, ext: str) -> None:
    """Přípona musí být na whitelistu cíle (fail-closed)."""
    allowed = UPLOAD_EXTS[target]
    if ext not in allowed:
        raise ValueError(
            f"Soubor {filename!r}: pro target {target} jsou povolené "
            "jen přípony " + ", ".join(sorted(allowed)) + ".")


# ---------------------------------------------------------------------------
# Čtení: list / download / preview (risk R)
# ---------------------------------------------------------------------------

@mcp_tool("file_list")
def file_list(root: str = "warehouse", relative_dir: str = "",
              limit: int = 200) -> dict:
    """Soubory v kořeni (queue/warehouse/archive/research/imports).

    Rekurzivně do hloubky 4, jen soubory (ne složky), denylist
    tajemství se vynechává. Vrací relativní cesty vůči kořeni
    (použitelné ve file_download/file_preview) a velikosti;
    neexistující kořen/složka = prázdný seznam s exists=False.
    """
    limit = _require_int(limit, "limit", 1, MAX_LIST_LIMIT)
    root_path = _read_root_path(root).resolve()
    relative = _normalize_relative(relative_dir, "relative_dir")
    if relative:
        _check_not_denied(relative)
        base = resolve_inside_root(root_path, relative)
    else:
        base = root_path
    _validate_allowed_path(str(base), base, f"Kořen {root}")
    if not base.is_dir():
        return {"root": root, "relative_dir": relative,
                "exists": False, "count": 0, "total": 0,
                "truncated": False, "items": []}
    found: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(base):
        current = Path(dirpath)
        depth = len(current.relative_to(base).parts) \
            if current != base else 0
        # Složky: ne do denylistu, ne přes symlink, ne nad hloubku.
        dirnames[:] = sorted(
            name for name in dirnames
            if depth + 1 < MAX_LIST_DEPTH
            and not _is_denied_component(name)
            and not (current / name).is_symlink())
        if depth + 1 > MAX_LIST_DEPTH:
            continue
        for name in sorted(filenames):
            if _is_denied_component(name):
                continue
            path = current / name
            try:
                if path.is_symlink():
                    resolved = path.resolve()
                    if root_path not in resolved.parents:
                        continue  # symlink ven se nevypisuje
                if not path.is_file():
                    continue
                size = path.stat().st_size
            except OSError:
                continue
            found.append({
                "path": path.relative_to(root_path).as_posix(),
                "size_bytes": size,
            })
    found.sort(key=lambda item: item["path"])
    return {"root": root, "relative_dir": relative, "exists": True,
            "count": min(len(found), limit), "total": len(found),
            "truncated": len(found) > limit, "items": found[:limit]}


@mcp_tool("file_download")
def file_download(root: str, relative_path: str, offset: int = 0,
                  limit: int = DEFAULT_DOWNLOAD_LIMIT) -> dict:
    """Část souboru z kořene jako base64 (offset/limit, max 1 MiB).

    Vrací data_base64, offset, bytes_returned, total_size, sha256
    celého souboru, eof a next_offset (None na konci); opakuj
    s next_offset, dokud eof není True. Denylist tajemství
    a únik z kořene se odmítají.
    """
    offset = _require_int(offset, "offset", 0, MAX_TOTAL_SIZE * 1024)
    limit = _require_int(limit, "limit", 1, MAX_DOWNLOAD_LIMIT)
    path, relative, total_size = _existing_file(root, relative_path)
    if offset > total_size:
        raise ValueError(
            f"offset {offset} je za koncem souboru "
            f"({total_size} B).")
    with open(path, "rb") as handle:
        handle.seek(offset)
        data = handle.read(limit)
    eof = offset + len(data) >= total_size
    return {
        "root": root,
        "relative_path": relative,
        "filename": path.name,
        "offset": offset,
        "bytes_returned": len(data),
        "total_size": total_size,
        "sha256": _sha256_file(path),
        "eof": eof,
        "next_offset": None if eof else offset + len(data),
        "data_base64": base64.b64encode(data).decode("ascii"),
    }


@mcp_tool("file_preview")
def file_preview(root: str, relative_path: str,
                 max_side: int = 512) -> dict:
    """JPEG miniatura obrázku (PNG/JPG) z kořene jako base64.

    max_side 32–1024 px, miniatura max ~512 KB (kvalita/rozlišení
    se sníží, když by přesáhla). Respektuje EXIF orientaci, vrací
    i původní rozměry. Neobrázek a denylist se odmítají.
    """
    max_side = _require_int(max_side, "max_side", 32, MAX_PREVIEW_SIDE)
    path, relative, _size = _existing_file(root, relative_path)
    ext = path.suffix.lower()
    if ext not in IMAGE_EXTS:
        raise ValueError(
            "file_preview umí jen obrázky PNG/JPG; jiný soubor "
            "stáhni přes file_download.")
    from PIL import Image, ImageOps

    try:
        with Image.open(path) as img:
            image_format = img.format
            if image_format != ("PNG" if ext == ".png" else "JPEG"):
                raise ValueError(
                    f"Formát obrázku ({image_format}) neodpovídá "
                    f"příponě {ext}.")
            if img.size[0] * img.size[1] > MAX_IMAGE_PIXELS:
                raise ValueError(
                    f"Obrázek má příliš mnoho pixelů "
                    f"({img.size[0]}×{img.size[1]}).")
            img.load()
            oriented = ImageOps.exif_transpose(img)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(
            f"Soubor {relative!r} není čtelný obrázek: {exc}") from exc
    original_width, original_height = oriented.size
    if oriented.mode in ("RGBA", "LA", "P"):
        rgba = oriented.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        oriented = background
    else:
        oriented = oriented.convert("RGB")
    oriented.thumbnail((max_side, max_side), Image.LANCZOS)
    data = b""
    for quality in (85, 75, 65, 55, 45, 35):
        buffer = io.BytesIO()
        oriented.save(buffer, format="JPEG", quality=quality)
        data = buffer.getvalue()
        if len(data) <= MAX_PREVIEW_BYTES:
            break
    while len(data) > MAX_PREVIEW_BYTES \
            and max(oriented.size) > 32:
        oriented = oriented.resize(
            (max(1, oriented.size[0] * 3 // 4),
             max(1, oriented.size[1] * 3 // 4)), Image.LANCZOS)
        buffer = io.BytesIO()
        oriented.save(buffer, format="JPEG", quality=35)
        data = buffer.getvalue()
    return {
        "root": root,
        "relative_path": relative,
        "media_type": "image/jpeg",
        "size_bytes": len(data),
        "original_width": original_width,
        "original_height": original_height,
        "width": oriented.size[0],
        "height": oriented.size[1],
        "max_side": max_side,
        "data_base64": base64.b64encode(data).decode("ascii"),
    }


# ---------------------------------------------------------------------------
# Upload: karanténa a session (risk W)
# ---------------------------------------------------------------------------

def _quarantine_root() -> Path:
    """Karanténa uploadů data/mcp-uploads (uvnitř povolených kořenů)."""
    from gui import core

    root = (core.PROJECT_ROOT / "data" / "mcp-uploads").resolve()
    _validate_allowed_path(str(root), root, "Karanténa uploadů")
    return root


def _session_dir(session_id: Any) -> Path:
    """Složka session; session_id musí být 32 hex znaků z begin."""
    text = str(session_id or "").strip()
    if not _SESSION_ID_RE.match(text):
        raise ValueError(
            "session_id má neplatný formát; použij hodnotu "
            "z file_upload_begin.")
    return _quarantine_root() / text


def _chunk_count(total_size: int) -> int:
    """Počet 1MiB chunků pro danou velikost."""
    return (total_size + CHUNK_SIZE - 1) // CHUNK_SIZE


def _expected_chunk_len(meta: dict, index: int) -> int:
    """Přesná délka chunku (poslední je zbytek)."""
    if index < meta["chunk_count"] - 1:
        return CHUNK_SIZE
    return meta["total_size"] - index * CHUNK_SIZE


def _write_meta(session_dir: Path, meta: dict) -> None:
    """Atomický zápis meta.json (tmp + os.replace)."""
    tmp = session_dir / f"meta.json.tmp-{secrets.token_hex(4)}"
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, session_dir / "meta.json")


def _read_meta(session_dir: Path) -> dict:
    """Načte a zvaliduje meta.json; poškozená session = chyba."""
    meta_path = session_dir / "meta.json"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(
            "Upload session neexistuje nebo je poškozená; začni "
            "znovu přes file_upload_begin.") from exc
    try:
        total_size = meta["total_size"]
        received = meta["received"]
        valid = (
            isinstance(meta, dict)
            and meta["session_id"] == session_dir.name
            and meta["target"] in UPLOAD_TARGETS
            and isinstance(meta["filename"], str)
            and isinstance(total_size, int)
            and not isinstance(total_size, bool)
            and 1 <= total_size <= MAX_TOTAL_SIZE
            and meta["chunk_size"] == CHUNK_SIZE
            and meta["chunk_count"] == _chunk_count(total_size)
            and isinstance(meta["extract"], bool)
            and isinstance(received, dict)
            and all(str(key).isdigit()
                    and 0 <= int(key) < meta["chunk_count"]
                    and _SHA256_RE.match(str(value))
                    for key, value in received.items())
            and isinstance(meta["created_at"], str)
            and isinstance(meta["expires_at"], str)
        )
        _require_sha256(meta["sha256"], "sha256")
        datetime.fromisoformat(meta["expires_at"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            "Upload session je poškozená (meta.json); zruš ji přes "
            "file_upload_abort a začni znovu.") from exc
    if not valid:
        raise ValueError(
            "Upload session je poškozená (meta.json); zruš ji přes "
            "file_upload_abort a začni znovu.")
    meta["sha256"] = meta["sha256"].lower()
    return meta


def _load_session(session_id: Any, *, cleanup_expired: bool = True
                  ) -> tuple[Path, dict]:
    """Existující neexpirovaná session; expirovaná se odmítne.

    Při ``cleanup_expired`` (živé volání) se expirovaná karanténa
    i uklidí; dry-run nic nemaže, jen odmítne.
    """
    session_dir = _session_dir(session_id)
    if not session_dir.is_dir():
        raise ValueError(
            "Upload session neexistuje (možná expirovala nebo už "
            "byla dokončena/zrušena); začni přes file_upload_begin.")
    meta = _read_meta(session_dir)
    expires_at = datetime.fromisoformat(meta["expires_at"])
    if datetime.now(UTC) >= expires_at:
        if cleanup_expired:
            shutil.rmtree(session_dir, ignore_errors=True)
        raise ValueError(
            "Upload session expirovala (platnost 1 hodina); začni "
            "znovu přes file_upload_begin.")
    return session_dir, meta


def _cleanup_expired_sessions() -> None:
    """Best-effort úklid expirovaných karantén při novém begin."""
    try:
        root = _quarantine_root()
        if not root.is_dir():
            return
        now = datetime.now(UTC)
        for entry in root.iterdir():
            if not entry.is_dir() \
                    or not _SESSION_ID_RE.match(entry.name):
                continue
            try:
                meta = _read_meta(entry)
                if now >= datetime.fromisoformat(meta["expires_at"]):
                    shutil.rmtree(entry, ignore_errors=True)
            except ValueError:
                continue  # poškozenou session nechá na abort
    except Exception:
        logger.exception("Úklid expirovaných upload session selhal")


def _session_plan(meta: dict) -> dict:
    """Souhrn session pro odpovědi chunk/commit/abort."""
    received_count = len(meta["received"])
    return {
        "session_id": meta["session_id"],
        "target": meta["target"],
        "filename": meta["filename"],
        "total_size": meta["total_size"],
        "chunk_size": CHUNK_SIZE,
        "chunk_count": meta["chunk_count"],
        "received_count": received_count,
        "missing_count": meta["chunk_count"] - received_count,
        "complete": received_count == meta["chunk_count"],
        "extract": meta["extract"],
        "expires_at": meta["expires_at"],
    }


# ---------------------------------------------------------------------------
# Ověření obsahu při commitu (typ podle přípony, ZIP bezpečně)
# ---------------------------------------------------------------------------

def _verify_image(path: Path, ext: str) -> None:
    """Obrázek: PIL verify, formát odpovídá příponě, max 80 Mpx."""
    from PIL import Image

    try:
        with Image.open(path) as img:
            image_format, (width, height) = img.format, img.size
            img.verify()
    except Exception as exc:
        raise ValueError(
            f"Nahraná data nejsou čtelný obrázek: {exc}") from exc
    if image_format != ("PNG" if ext == ".png" else "JPEG"):
        raise ValueError(
            f"Formát obrázku ({image_format}) neodpovídá příponě "
            f"{ext}.")
    if width * height > MAX_IMAGE_PIXELS:
        raise ValueError(
            f"Obrázek má příliš mnoho pixelů ({width}×{height}).")


def _validate_zip(path: Path) -> list[zipfile.ZipInfo]:
    """Bezpečnostní kontrola ZIPu; vrací položky, jinak ValueError.

    Max 2000 položek a 500 MB rozbaleně, žádný zip-slip (absolutní
    cesta / ``..``), žádný symlink ani jiný speciální soubor, žádná
    denylist/spustitelná přípona, žádné šifrování, duplicitní jména
    ani zip-bomba (poměr komprese); nakonec CRC všech položek.
    """
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Nahraná data nejsou platný ZIP: {exc}") \
            from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError(
                f"ZIP má příliš mnoho položek ({len(infos)}, max "
                f"{MAX_ZIP_ENTRIES}).")
        total_unpacked = sum(info.file_size for info in infos)
        if total_unpacked > MAX_ZIP_UNPACKED:
            raise ValueError(
                "ZIP je po rozbalení příliš velký "
                f"({total_unpacked} B, max {MAX_ZIP_UNPACKED} B).")
        if total_unpacked > 10 * 1024 * 1024 and total_unpacked \
                > MAX_ZIP_RATIO * max(1, path.stat().st_size):
            raise ValueError(
                "ZIP má podezřele vysoký poměr komprese "
                "(možná zip-bomba).")
        seen: set[str] = set()
        for info in infos:
            name = info.filename.replace("\\", "/")
            if not name or "\x00" in name:
                raise ValueError("ZIP obsahuje položku bez jména.")
            if name.startswith("/") or _DRIVE_RE.match(name):
                raise ValueError(
                    f"ZIP obsahuje absolutní cestu {info.filename!r}.")
            components = [part for part in name.split("/") if part]
            if ".." in components or "." in components:
                raise ValueError(
                    f"ZIP obsahuje únikovou cestu {info.filename!r} "
                    "(zip-slip).")
            normalized = "/".join(components)
            if normalized in seen:
                raise ValueError(
                    f"ZIP obsahuje duplicitní položku {normalized!r}.")
            seen.add(normalized)
            for component in components:
                if _is_denied_component(component):
                    raise ValueError(
                        f"ZIP obsahuje zakázané jméno {component!r} "
                        "(tajemství se přes MCP nepřenášejí).")
            if not info.is_dir():
                ext = Path(components[-1]).suffix.lower() \
                    if components else ""
                if ext in EXECUTABLE_EXTS:
                    raise ValueError(
                        f"ZIP obsahuje spustitelný soubor "
                        f"{normalized!r}.")
            mode = info.external_attr >> 16
            if mode and stat.S_IFMT(mode) not in (
                    0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError(
                    f"ZIP obsahuje symlink/speciální soubor "
                    f"{normalized!r}.")
            if info.flag_bits & 0x1:
                raise ValueError(
                    f"ZIP položka {normalized!r} je šifrovaná.")
            if info.file_size > 1024 * 1024 and info.file_size \
                    > MAX_ZIP_RATIO * max(1, info.compress_size):
                raise ValueError(
                    f"ZIP položka {normalized!r} má podezřele "
                    "vysoký poměr komprese (možná zip-bomba).")
        bad = archive.testzip()
        if bad is not None:
            raise ValueError(
                f"ZIP položka {bad!r} je poškozená (CRC).")
    return infos


def _verify_content(path: Path, ext: str) -> list[zipfile.ZipInfo] | None:
    """Ověří obsah podle přípony; pro ZIP vrací jeho položky."""
    if ext in IMAGE_EXTS:
        _verify_image(path, ext)
        return None
    if ext == ".pdf":
        with open(path, "rb") as handle:
            if handle.read(5) != b"%PDF-":
                raise ValueError(
                    "Nahraná data nejsou PDF (chybí hlavička %PDF-).")
        return None
    if ext in TEXT_EXTS:
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"Nahraná data nejsou platný UTF-8 text: {exc}") \
                from exc
        if ext == ".json":
            try:
                json.loads(text)
            except ValueError as exc:
                raise ValueError(
                    f"Nahraná data nejsou platný JSON: {exc}") from exc
        return None
    if ext == ".zip":
        return _validate_zip(path)
    raise ValueError(f"Příponu {ext} nelze ověřit, upload se odmítá.")


def _collision_name(dest_dir: Path, filename: str) -> str:
    """Volné jméno v cíli; kolize = číselná přípona jako GUI."""
    if not (dest_dir / filename).exists():
        return filename
    stem, ext = Path(filename).stem, Path(filename).suffix
    counter = 1
    while (dest_dir / f"{stem}_{counter}{ext}").exists():
        counter += 1
    return f"{stem}_{counter}{ext}"


def _place_file(part_path: Path, dest_dir: Path,
                filename: str) -> str:
    """Atomicky uloží soubor do cíle bez přepsání; vrací finální jméno.

    Kopie do dočasného souboru v cílové složce + ``os.link`` na
    volné jméno (selže při kolizi, takže se nic nepřepíše ani při
    souběhu); kolize jména dostane číselnou příponu jako GUI.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp = dest_dir / f".mcp-upload-{secrets.token_hex(8)}.tmp"
    try:
        with open(part_path, "rb") as source, \
                open(tmp, "xb") as target:
            shutil.copyfileobj(source, target, 1024 * 1024)
            target.flush()
            os.fsync(target.fileno())
        stem, ext = Path(filename).stem, Path(filename).suffix
        counter = 0
        while True:
            candidate = filename if counter == 0 \
                else f"{stem}_{counter}{ext}"
            try:
                os.link(tmp, dest_dir / candidate)
                return candidate
            except FileExistsError:
                counter += 1
            except OSError:
                # Systém souborů bez hardlinků: kontrola + replace.
                if (dest_dir / candidate).exists():
                    counter += 1
                    continue
                os.replace(tmp, dest_dir / candidate)
                return candidate
    finally:
        tmp.unlink(missing_ok=True)


def _extract_zip(part_path: Path, infos: list[zipfile.ZipInfo],
                 dest_dir: Path, stem: str,
                 root_path: Path) -> tuple[str, list[str], int]:
    """Bezpečně rozbalí ověřený ZIP do dest_dir/<stem>/ (kolize = _1).

    Vrací (relativní složka vůči kořeni cíle, seznam rozbalených
    souborů max 200, celkový počet). Při chybě se vytvořená složka
    uklidí a výjimka se propadne.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    counter = 0
    while True:
        folder_name = stem if counter == 0 else f"{stem}_{counter}"
        extract_dir = dest_dir / folder_name
        try:
            extract_dir.mkdir()
            break
        except FileExistsError:
            counter += 1
    extract_root = extract_dir.resolve()
    extracted: list[str] = []
    total_written = 0
    try:
        with zipfile.ZipFile(part_path) as archive:
            for info in infos:
                if info.is_dir():
                    continue
                normalized = "/".join(
                    part for part in
                    info.filename.replace("\\", "/").split("/")
                    if part)
                target = resolve_inside_root(extract_root, normalized)
                target.parent.mkdir(parents=True, exist_ok=True)
                # Rodič musí zůstat uvnitř (žádný symlink na cestě).
                if extract_root not in target.parent.resolve().parents \
                        and target.parent.resolve() != extract_root:
                    raise ValueError(
                        f"ZIP položka {normalized!r} míří mimo "
                        "cílovou složku.")
                written = 0
                with archive.open(info) as source, \
                        open(target, "xb") as out:
                    while True:
                        block = source.read(1024 * 1024)
                        if not block:
                            break
                        written += len(block)
                        total_written += len(block)
                        if written > info.file_size \
                                or total_written > MAX_ZIP_UNPACKED:
                            raise ValueError(
                                "ZIP se rozbaluje na víc, než "
                                "deklaruje (možná zip-bomba).")
                        out.write(block)
                if written != info.file_size:
                    raise ValueError(
                        f"ZIP položka {normalized!r} se rozbalila "
                        "neúplně.")
                extracted.append(
                    target.relative_to(root_path).as_posix())
    except Exception:
        shutil.rmtree(extract_dir, ignore_errors=True)
        raise
    return (extract_dir.relative_to(root_path).as_posix(),
            extracted[:MAX_EXTRACTED_LISTED], len(extracted))


# ---------------------------------------------------------------------------
# Upload: begin / chunk / commit / abort (risk W)
# ---------------------------------------------------------------------------

def _destination_preview(target: str, dest_dir: Path, rel_dir: str,
                         filename: str, extract: bool) -> dict:
    """Plánovaný cíl uploadu (relativně vůči kořeni cíle)."""
    if extract:
        stem = Path(filename).stem
        name = _collision_name(dest_dir, stem) \
            if dest_dir.is_dir() else stem
        relative = f"{rel_dir}/{name}" if rel_dir else name
        return {"destination": relative, "destination_is_dir": True,
                "name_exists": name != stem}
    name = _collision_name(dest_dir, filename) \
        if dest_dir.is_dir() else filename
    relative = f"{rel_dir}/{name}" if rel_dir else name
    return {"destination": relative, "destination_is_dir": False,
            "name_exists": name != filename}


@mcp_tool("file_upload_begin")
def file_upload_begin(target: str, filename: str, total_size: int,
                      sha256: str, kind: str = "", folder: str = "",
                      relative_dir: str = "", extract: bool = False,
                      dry_run: bool = False,
                      idempotency_key: str = "") -> dict:
    """Založí upload session do karantény; vrací session_id a chunky.

    target: queue (jen PNG/JPG), product (kind single/bundle +
    folder existujícího produktu, volitelný relative_dir uvnitř),
    imports (volitelný relative_dir). total_size 1 B–100 MB,
    sha256 celého souboru povinný, chunk_size pevně 1 MiB.
    extract=True jen pro .zip do imports/product (rozbalí se při
    commitu, ZIP se neuloží). dry_run=True vrátí plán vč. cíle
    a limitů bez session a nic nezapíše. Session platí 1 hodinu.
    """
    name, ext = _validate_filename(filename)
    total_size = _require_int(total_size, "total_size", 1,
                              MAX_TOTAL_SIZE)
    digest = _require_sha256(sha256, "sha256")
    if not isinstance(extract, bool):
        raise ValueError(  # noqa: TRY004 - neplatný vstup klienta
            "extract musí být true/false.")
    _root_path, dest_dir, rel_dir = _target_dir(
        target, kind, folder, relative_dir)
    _check_upload_ext(target, name, ext)
    if extract and (ext != ".zip" or target == "queue"):
        raise ValueError(
            "extract=True je jen pro .zip a target imports/product.")
    chunk_count = _chunk_count(total_size)
    if chunk_count > MAX_CHUNKS:
        raise ValueError(
            f"Soubor by měl {chunk_count} chunků (max {MAX_CHUNKS}).")
    plan = {
        "action": "file_upload_begin",
        "ready": True,
        "blockers": [],
        "warnings": [],
        "target": target,
        "kind": kind or None,
        "folder": folder or None,
        "relative_dir": rel_dir,
        "filename": name,
        "total_size": total_size,
        "sha256": digest,
        "extract": extract,
        "chunk_size": CHUNK_SIZE,
        "chunk_count": chunk_count,
        "limits": {
            "max_total_size": MAX_TOTAL_SIZE,
            "chunk_size": CHUNK_SIZE,
            "max_chunks": MAX_CHUNKS,
            "session_ttl_seconds": SESSION_TTL_SECONDS,
            "allowed_extensions": sorted(UPLOAD_EXTS[target]),
        },
        **_destination_preview(target, dest_dir, rel_dir, name,
                               extract),
    }
    if dry_run:
        return {**plan, "dry_run": True, "session_id": None}
    _cleanup_expired_sessions()
    session_id = secrets.token_hex(16)
    session_dir = _quarantine_root() / session_id
    now = datetime.now(UTC)
    meta = {
        "version": 1,
        "session_id": session_id,
        "target": target,
        "kind": kind,
        "folder": folder,
        "relative_dir": rel_dir,
        "filename": name,
        "total_size": total_size,
        "sha256": digest,
        "extract": extract,
        "chunk_size": CHUNK_SIZE,
        "chunk_count": chunk_count,
        "received": {},
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(
            seconds=SESSION_TTL_SECONDS)).isoformat(),
    }
    try:
        session_dir.mkdir(parents=True)
        with open(session_dir / "data.part", "wb") as part:
            part.truncate(total_size)
        _write_meta(session_dir, meta)
    except Exception:
        shutil.rmtree(session_dir, ignore_errors=True)
        raise
    return {**plan, "dry_run": False, "session_id": session_id,
            "expires_at": meta["expires_at"]}


@mcp_tool("file_upload_chunk")
def file_upload_chunk(session_id: str, index: int, data_base64: str,
                      chunk_sha256: str, dry_run: bool = False,
                      idempotency_key: str = "") -> dict:
    """Přijme jeden 1MiB chunk uploadu (base64 + jeho SHA-256).

    Délka dat musí přesně sedět (poslední chunk je zbytek) a hash
    se ověřuje. Duplicitní index se stejným hashem je idempotentní
    (duplicate=True), jiný obsah pro stejný index se odmítne.
    Vrací received_count/chunk_count/complete. dry_run=True data
    jen zvaliduje, nic nezapíše.
    """
    index = _require_int(index, "index", 0, MAX_CHUNKS - 1)
    digest = _require_sha256(chunk_sha256, "chunk_sha256")
    session_dir, meta = _load_session(
        session_id, cleanup_expired=not dry_run)
    if index >= meta["chunk_count"]:
        raise ValueError(
            f"index {index} je mimo rozsah 0–"
            f"{meta['chunk_count'] - 1}.")
    expected = _expected_chunk_len(meta, index)
    raw_text = str(data_base64 or "").strip()
    if not raw_text:
        raise ValueError("data_base64 nesmí být prázdné.")
    # Limit délky base64 před dekódováním (4/3 očekávané délky).
    if len(raw_text) > ((expected + 2) // 3) * 4:
        raise ValueError(
            f"Chunk {index} je příliš velký (očekává se "
            f"{expected} B).")
    try:
        data = base64.b64decode(raw_text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("data_base64 není platné base64.") from exc
    if len(data) != expected:
        raise ValueError(
            f"Chunk {index} má {len(data)} B, očekává se přesně "
            f"{expected} B.")
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(
            f"chunk_sha256 nesedí s daty chunku {index}.")
    previous = meta["received"].get(str(index))
    if previous is not None:
        if previous != digest:
            raise ValueError(
                f"Chunk {index} už byl přijat s jiným obsahem; "
                "session zruš a začni znovu.")
        return {**_session_plan(meta), "dry_run": dry_run,
                "index": index, "duplicate": True}
    if dry_run:
        received_count = len(meta["received"]) + 1
        return {**_session_plan(meta), "dry_run": True,
                "index": index, "duplicate": False,
                "received_count_after": received_count,
                "complete_after": received_count == meta["chunk_count"]}
    part_path = session_dir / "data.part"
    if not part_path.is_file() \
            or part_path.stat().st_size != meta["total_size"]:
        raise ValueError(
            "Upload session je poškozená (data.part); zruš ji přes "
            "file_upload_abort a začni znovu.")
    with open(part_path, "r+b") as part:
        part.seek(index * CHUNK_SIZE)
        part.write(data)
        part.flush()
        os.fsync(part.fileno())
    meta["received"][str(index)] = digest
    _write_meta(session_dir, meta)
    return {**_session_plan(meta), "dry_run": False,
            "index": index, "duplicate": False}


@mcp_tool("file_upload_commit")
def file_upload_commit(session_id: str, dry_run: bool = False,
                       idempotency_key: str = "") -> dict:
    """Dokončí upload: ověří celek a atomicky uloží do cíle.

    Všechny chunky musí být přijaté a velikost i SHA-256 celku
    sedět, jinak se odmítne a session zůstane. Obsah se ověří
    podle přípony (obrázek/PDF/text/JSON/ZIP vč. zip-slip
    a zip-bomby). Kolize jména = číselná přípona jako GUI;
    extract rozbalí ZIP do složky podle jeho jména a ZIP neuloží.
    Vrací uloženou relativní cestu vůči kořeni cíle, velikost
    a sha256. dry_run=True vrátí plán (ready/blockers), nic
    nezapíše ani nesmaže.
    """
    session_dir, meta = _load_session(
        session_id, cleanup_expired=not dry_run)
    # Cíl a jméno se znovu ověří (meta mohla mezitím zastarat).
    name, ext = _validate_filename(meta["filename"])
    root_path, dest_dir, rel_dir = _target_dir(
        meta["target"], meta.get("kind") or "",
        meta.get("folder") or "", meta.get("relative_dir") or "")
    _check_upload_ext(meta["target"], name, ext)
    if meta["extract"] and (ext != ".zip"
                             or meta["target"] == "queue"):
        raise ValueError(
            "Session má neplatnou kombinaci extract/přípona/cíl.")
    part_path = session_dir / "data.part"
    missing = [index for index in range(meta["chunk_count"])
               if str(index) not in meta["received"]]
    blockers: list[str] = []
    if missing:
        blockers.append(
            f"chybí {len(missing)} chunků (indexy "
            + ", ".join(str(i) for i in missing[:20])
            + (", …" if len(missing) > 20 else "") + ")")
    part_size = part_path.stat().st_size if part_path.is_file() \
        else None
    if part_size != meta["total_size"]:
        blockers.append(
            "data.part chybí nebo má jinou velikost než deklarovanou")
    hash_ok = None
    if not missing and part_size == meta["total_size"]:
        hash_ok = _sha256_file(part_path) == meta["sha256"]
        if not hash_ok:
            blockers.append(
                "SHA-256 celého souboru nesedí s deklarovaným "
                "v begin")
    plan = {
        "action": "file_upload_commit",
        "ready": not blockers,
        "blockers": blockers,
        "warnings": [],
        **_session_plan(meta),
        "sha256": meta["sha256"],
        "hash_ok": hash_ok,
        "missing_indexes": missing[:20],
        **_destination_preview(meta["target"], dest_dir, rel_dir,
                               name, meta["extract"]),
    }
    if dry_run:
        return {**plan, "dry_run": True}
    if blockers:
        raise ValueError(
            "Upload nelze dokončit: " + "; ".join(blockers)
            + ". Session zůstává, doplň/oprav chunky, nebo ji "
            "zruš přes file_upload_abort.")
    infos = _verify_content(part_path, ext)
    # Cílová složka se vytvoří až po ověření obsahu a znovu se
    # zkontroluje, že po vytvoření pořád míří dovnitř kořene.
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    if dest_resolved != root_path \
            and root_path not in dest_resolved.parents:
        raise ValueError("Cílová složka míří mimo kořen cíle.")
    _validate_allowed_path(str(dest_resolved), dest_resolved,
                           f"Cíl uploadu {meta['target']}")
    result = {**plan, "dry_run": False, "ready": True,
              "size_bytes": meta["total_size"]}
    if meta["extract"]:
        saved_dir, extracted, extracted_count = _extract_zip(
            part_path, infos or [], dest_resolved,
            Path(name).stem, root_path)
        result.update({
            "saved_path": saved_dir,
            "saved_is_dir": True,
            "extracted_files": extracted,
            "extracted_count": extracted_count,
            "extracted_truncated":
                extracted_count > MAX_EXTRACTED_LISTED,
        })
    else:
        saved_name = _place_file(part_path, dest_resolved, name)
        saved_path = dest_resolved / saved_name
        result.update({
            "saved_path": saved_path.relative_to(root_path).as_posix(),
            "saved_is_dir": False,
            "saved_name": saved_name,
        })
    shutil.rmtree(session_dir, ignore_errors=True)
    return result


@mcp_tool("file_upload_abort")
def file_upload_abort(session_id: str, dry_run: bool = False,
                      idempotency_key: str = "") -> dict:
    """Zruší upload session a smaže její karanténu.

    Neexistující session se odmítne. dry_run=True vrátí plán
    a nic nesmaže. Expirovaná/poškozená session se živým abortem
    uklidí také.
    """
    session_dir = _session_dir(session_id)
    if not session_dir.is_dir():
        raise ValueError(
            "Upload session neexistuje (možná expirovala nebo už "
            "byla dokončena/zrušena).")
    try:
        meta = _read_meta(session_dir)
        summary = _session_plan(meta)
        expired = datetime.now(UTC) >= datetime.fromisoformat(
            meta["expires_at"])
    except ValueError:
        summary = {"session_id": session_dir.name}
        expired = None
    plan = {"action": "file_upload_abort", "ready": True,
            "blockers": [], "warnings": [], **summary,
            "expired": expired}
    if dry_run:
        return {**plan, "dry_run": True, "aborted": False}
    shutil.rmtree(session_dir)
    return {**plan, "dry_run": False, "aborted": True}


# ---------------------------------------------------------------------------
# Registr bodu 117 pro centrální integraci
# ---------------------------------------------------------------------------

TOOLS_117: dict[str, Any] = {
    "file_list": file_list,
    "file_download": file_download,
    "file_preview": file_preview,
    "file_upload_begin": file_upload_begin,
    "file_upload_chunk": file_upload_chunk,
    "file_upload_commit": file_upload_commit,
    "file_upload_abort": file_upload_abort,
}

RISK_117: dict[str, str] = {
    # R — čtení
    "file_list": "R",
    "file_download": "R",
    "file_preview": "R",
    # W — lokální zápis (karanténa + cíl uploadu)
    "file_upload_begin": "W",
    "file_upload_chunk": "W",
    "file_upload_commit": "W",
    "file_upload_abort": "W",
}
