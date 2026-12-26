"""Automatická šifrovaná záloha EtsyBrowseru na Google Drive.

Tok (body 19 a 76):
1. vytvoří ověřený ZIP s databází, skladem a dalšími provozními daty,
2. zašifruje ho veřejným X25519 klíčem majitele,
3. nahraje ho přes rclone do soukromé složky Google Drive,
4. porovná velikost a SHA-256 vzdáleného souboru,
5. až potom uplatní retenci a zapíše stav pro monitoring.

Soukromý klíč ani OAuth token se do balíčku nikdy nedostanou.
Soukromý klíč má majitel mimo notebook; rclone token zůstává jen
v lokální konfiguraci rclone s právy 0600.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from manager import backup as backup_mod
from manager import cloud_backup
from manager.atomic_json import atomic_write_json

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REMOTE = "etsybrowser-drive"
DEFAULT_REMOTE_PATH = "Projekty/EtsyBrowser/Zálohy"
DEFAULT_KEEP_WEEKLY = 8
DEFAULT_KEEP_MONTHLY = 6
STATE_NAME = "cloud-backup-state.json"
PUBLIC_KEY_NAME = "cloud-backup-public-key.pem"
BUNDLE_RE = re.compile(
    r"^etsybrowser-zaloha-(\d{8})-(\d{6})(?:-\d+)?\.zip\.enc$")
_REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SENSITIVE_KEY_PARTS = (
    "password", "passwd", "token", "secret", "credential",
    "api_key", "apikey", "private_key", "authorization", "email",
)
_SAFE_CONFIG_KEYS = {
    "headless", "delay_min", "delay_max", "max_products_per_hour",
    "groq", "openrouter", "prices", "paths", "image", "research",
    "mcp_health", "auto_queue", "print_sizes", "ai_generated",
    "etsy_category_search", "etsy_category_subtype",
    "etsy_category_inline_id", "csv_file",
}

Runner = Callable[..., subprocess.CompletedProcess]


@dataclass(frozen=True)
class BackupSettings:
    project_root: Path
    db_path: Path
    export_dir: Path
    state_path: Path
    public_key_path: Path
    remote: str
    remote_path: str
    rclone_path: str
    keep_weekly: int
    keep_monthly: int
    warehouse_dir: Path | None = None
    rclone_config_path: Path | None = None

    @property
    def remote_dir(self) -> str:
        return f"{self.remote}:{self.remote_path}"


def _env_value(env: dict, name: str, default: str = "") -> str:
    return str(env.get(name, default) or "").strip()


def _positive_int(env: dict, name: str, default: int) -> int:
    raw = _env_value(env, name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} musí být celé číslo.") from exc
    if value < 1 or value > 100:
        raise ValueError(f"{name} musí být v rozsahu 1–100.")
    return value


def _resolve_project_path(project_root: Path, raw: str,
                          default: Path) -> Path:
    if not raw:
        return default
    path = Path(raw).expanduser()
    return path if path.is_absolute() else project_root / path


def validate_remote_path(raw: str) -> str:
    """Ověří cestu uvnitř rclone remote (bez úniku přes ..)."""
    path = str(raw or "").strip().strip("/")
    parts = path.split("/") if path else []
    if (not path or any(part in ("", ".", "..") for part in parts)
            or ":" in path or "\\" in path
            or any(ord(char) < 32 for char in path)):
        raise ValueError(
            "Cesta zálohy na Google Drive není platná; použij např. "
            f"{DEFAULT_REMOTE_PATH}.")
    return path


def backup_settings(project_root: str | Path | None = None,
                    env: dict | None = None) -> BackupSettings:
    """Nastavení zálohy z prostředí; tajemství se sem nikdy nečtou."""
    values = dict(os.environ if env is None else env)
    root_raw = _env_value(values, "ETSYBROWSER_BACKUP_PROJECT_ROOT")
    root = Path(project_root) if project_root else (
        Path(root_raw).expanduser() if root_raw else PROJECT_ROOT)
    remote = _env_value(
        values, "ETSYBROWSER_BACKUP_REMOTE", DEFAULT_REMOTE)
    if not _REMOTE_RE.fullmatch(remote):
        raise ValueError(
            "ETSYBROWSER_BACKUP_REMOTE smí obsahovat jen písmena, "
            "číslice, tečku, pomlčku a podtržítko.")
    remote_path = validate_remote_path(_env_value(
        values, "ETSYBROWSER_BACKUP_REMOTE_PATH", DEFAULT_REMOTE_PATH))
    db_raw = _env_value(values, "MANAGER_DB_PATH")
    db_path = _resolve_project_path(
        root, db_raw, root / "data" / "manager.db") if db_raw \
        else backup_mod.manager_db_path()
    # V testech s explicitním project_root nesmí výchozí DB uniknout
    # do skutečného repozitáře jen kvůli chybějícímu MANAGER_DB_PATH.
    if project_root is not None and not db_raw:
        db_path = root / "data" / "manager.db"
    export_dir = _resolve_project_path(
        root, _env_value(values, "ETSYBROWSER_BACKUP_EXPORT_DIR"),
        root / "data" / "cloud-export")
    state_path = _resolve_project_path(
        root, _env_value(values, "ETSYBROWSER_BACKUP_STATE_PATH"),
        root / "data" / STATE_NAME)
    public_key_path = _resolve_project_path(
        root, _env_value(values, "ETSYBROWSER_BACKUP_PUBLIC_KEY"),
        root / "data" / PUBLIC_KEY_NAME)
    rclone_path = _env_value(values, "ETSYBROWSER_BACKUP_RCLONE", "rclone")
    return BackupSettings(
        project_root=root,
        db_path=db_path,
        export_dir=export_dir,
        state_path=state_path,
        public_key_path=public_key_path,
        remote=remote,
        remote_path=remote_path,
        rclone_path=rclone_path,
        keep_weekly=_positive_int(
            values, "ETSYBROWSER_BACKUP_KEEP_WEEKLY", DEFAULT_KEEP_WEEKLY),
        keep_monthly=_positive_int(
            values, "ETSYBROWSER_BACKUP_KEEP_MONTHLY", DEFAULT_KEEP_MONTHLY),
        warehouse_dir=(
            _resolve_project_path(
                root, _env_value(values, "MANAGER_WAREHOUSE_DIR"),
                root / "automation" / "02_Warehouse")
            if _env_value(values, "MANAGER_WAREHOUSE_DIR") else None),
        rclone_config_path=(
            Path(_env_value(values, "RCLONE_CONFIG")).expanduser()
            if _env_value(values, "RCLONE_CONFIG") else None),
    )


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_state(settings: BackupSettings) -> dict:
    return _read_json(settings.state_path)


def _write_state(settings: BackupSettings, updates: dict) -> dict:
    state = read_state(settings)
    state.update(updates)
    atomic_write_json(settings.state_path, state, mode=0o600)
    return state


def _configured_paths(settings: BackupSettings) -> dict[str, Path]:
    config = _read_json(settings.project_root / "config.json")
    raw_paths = config.get("paths") if isinstance(config, dict) else {}
    if not isinstance(raw_paths, dict):
        raw_paths = {}

    def resolve(key: str, default: Path) -> Path:
        raw = str(raw_paths.get(key, "") or "").strip()
        return _resolve_project_path(settings.project_root, raw, default)

    warehouse = settings.warehouse_dir or resolve(
        "warehouse", settings.project_root / "automation" / "02_Warehouse")
    return {
        "warehouse": warehouse,
        "archive": resolve(
            "archive", settings.project_root / "automation" / "03_Archive"),
        "input_queue": resolve(
            "input_queue",
            settings.project_root / "automation" / "00_Input_Queue"),
    }


def _sanitize_config(value, key: str = ""):
    low = key.lower()
    if any(part in low for part in _SENSITIVE_KEY_PARTS):
        return None
    if isinstance(value, dict):
        cleaned = {}
        for child_key, child in value.items():
            sanitized = _sanitize_config(child, str(child_key))
            if sanitized is not None:
                cleaned[str(child_key)] = sanitized
        return cleaned
    if isinstance(value, list):
        return [_sanitize_config(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def sanitized_config(settings: BackupSettings) -> dict:
    """Jen známá netajná nastavení; config.json celý do zálohy nepatří."""
    config = _read_json(settings.project_root / "config.json")
    result = {}
    for key in sorted(_SAFE_CONFIG_KEYS):
        if key in config:
            value = _sanitize_config(config[key], key)
            if value is not None:
                result[key] = value
    return result


def _git_commit(project_root: Path) -> str | None:
    head = project_root / ".git" / "HEAD"
    try:
        raw = head.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if raw.startswith("ref:"):
        ref = raw[4:].strip()
        try:
            return (project_root / ".git" / ref).read_text(
                encoding="utf-8").strip()[:40] or None
        except OSError:
            return None
    return raw[:40] or None


def backup_sources(settings: BackupSettings) -> dict:
    """Zdroje zálohy a jejich cesty uvnitř balíčku."""
    paths = _configured_paths(settings)
    root = settings.project_root
    candidates = [
        ("warehouse", paths["warehouse"], "automation/02_Warehouse", True),
        ("archive", paths["archive"], "automation/03_Archive", False),
        ("input_queue", paths["input_queue"],
         "automation/00_Input_Queue", False),
        ("mockup_templates", root / "automation" / "1_Mockup_Sablony",
         "automation/1_Mockup_Sablony", False),
        ("research", root / "data" / "research", "data/research", False),
        ("prompts", root / "data" / "prompts.json",
         "data/prompts.json", False),
        ("sku_registry", root / "data" / "sku_registry.json",
         "data/sku_registry.json", False),
        ("mockup_template_registry", root / "data" / "mockup_templates.json",
         "data/mockup_templates.json", False),
        ("mockup_template_licenses",
         root / "data" / "mockup_template_licenses.json",
         "data/mockup_template_licenses.json", False),
        ("products_csv", root / "products.csv", "products.csv", False),
        ("selectors", root / "src" / "selectors.json",
         "src/selectors.json", False),
    ]
    items = []
    missing_optional = []
    missing_required = []
    for label, source, arc_prefix, required in candidates:
        if source.exists() or source.is_symlink():
            items.append({
                "label": label,
                "source": source,
                "arc_prefix": arc_prefix,
                "required": required,
            })
        elif required:
            missing_required.append(label)
        else:
            missing_optional.append(label)
    generated = {
        "config.sanitized.json": json.dumps(
            sanitized_config(settings), ensure_ascii=False, indent=2) + "\n",
        "backup-info.json": json.dumps({
            "kind": "etsybrowser-cloud-backup-info",
            "git_commit": _git_commit(root),
            "sources": [item["label"] for item in items],
            "missing_optional_sources": missing_optional,
            "remote_path": settings.remote_path,
            "encryption": "x25519-hkdf-sha256-aes-256-gcm",
        }, ensure_ascii=False, indent=2) + "\n",
    }
    if settings.public_key_path.is_file() \
            and not settings.public_key_path.is_symlink():
        try:
            generated["cloud-backup-public-key.txt"] = \
                settings.public_key_path.read_bytes()
        except OSError:
            pass
    return {
        "items": items,
        "generated_files": generated,
        "missing_optional": missing_optional,
        "missing_required": missing_required,
    }


def _source_stats(settings: BackupSettings, sources: dict) -> dict:
    skipped: list[dict] = []
    files: list[tuple[Path, str]] = []
    for item in sources["items"]:
        files.extend(cloud_backup.collect_backup_files(
            item["source"], skipped, item["arc_prefix"]))
    total = sum(path.stat().st_size for path, _arc in files)
    if settings.db_path.is_file():
        total += settings.db_path.stat().st_size
    total += sum(len(data.encode("utf-8") if isinstance(data, str) else data)
                 for data in sources["generated_files"].values())
    return {
        "files": len(files) + 1 + len(sources["generated_files"]),
        "source_bytes": total,
        "skipped": skipped,
    }


def _run_command(runner: Runner, command: list[str], *,
                 timeout: int = 120) -> subprocess.CompletedProcess:
    return runner(
        command, capture_output=True, text=True, timeout=timeout,
        check=False)


def _redact_error(detail: str) -> str:
    """Odstraní případné tokeny/sekrety z chybového výstupu rclone."""
    detail = re.sub(
        r"(?i)(access_token|refresh_token|client_secret|authorization)"
        r"(\s*[:=]\s*)[^\s,}\]]+",
        r"\1\2***", detail)
    detail = re.sub(r"(?i)bearer\s+[^\s]+", "Bearer ***", detail)
    return detail


def _command_error(result: subprocess.CompletedProcess,
                   action: str) -> RuntimeError:
    detail = (result.stderr or result.stdout or "").strip()
    detail = _redact_error(re.sub(r"\s+", " ", detail))[:800]
    return RuntimeError(
        f"{action} selhalo (rclone kód {result.returncode})"
        + (f": {detail}" if detail else "."))


def _rclone_executable(settings: BackupSettings) -> str | None:
    candidate = settings.rclone_path
    if "/" in candidate:
        path = Path(candidate).expanduser()
        return str(path) if path.is_file() and os.access(path, os.X_OK) \
            else None
    return shutil.which(candidate)


def _remote_configured(settings: BackupSettings, runner: Runner) -> bool:
    executable = _rclone_executable(settings)
    if not executable:
        return False
    try:
        result = _run_command(
            runner, [executable, "listremotes"], timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    remotes = {line.strip().rstrip(":")
               for line in (result.stdout or "").splitlines() if line.strip()}
    return settings.remote in remotes


def _rclone_config_path(settings: BackupSettings | None = None) -> Path:
    if settings is not None and settings.rclone_config_path is not None:
        return settings.rclone_config_path
    raw = os.environ.get("RCLONE_CONFIG", "").strip()
    if raw:
        return Path(raw).expanduser()
    config_home = Path(os.environ.get(
        "XDG_CONFIG_HOME", Path.home() / ".config")).expanduser()
    return config_home / "rclone" / "rclone.conf"


def _public_key_status(settings: BackupSettings) -> dict:
    if not settings.public_key_path.is_file():
        return {"configured": False, "fingerprint": None,
                "error": "Veřejný klíč zálohy chybí."}
    try:
        key = cloud_backup.load_public_key(settings.public_key_path)
    except ValueError as exc:
        return {"configured": False, "fingerprint": None, "error": str(exc)}
    return {
        "configured": True,
        "fingerprint": cloud_backup.public_key_fingerprint(key),
        "error": "",
    }


def local_backup_preview(settings: BackupSettings | None = None) -> dict:
    """Náhled lokálního balíčku bez rclone a bez síťového volání."""
    settings = settings or backup_settings()
    sources = backup_sources(settings)
    stats = _source_stats(settings, sources)
    public_key = _public_key_status(settings)
    blockers = []
    if not settings.db_path.is_file():
        blockers.append(f"Databáze chybí: {settings.db_path}")
    for label in sources["missing_required"]:
        blockers.append(f"Povinný zdroj zálohy chybí: {label}")
    return {
        "complete": not blockers,
        "blockers": blockers,
        "sources": [item["label"] for item in sources["items"]],
        "missing_optional_sources": sources["missing_optional"],
        "missing_required_sources": sources["missing_required"],
        "files": stats["files"],
        "source_bytes": stats["source_bytes"],
        "skipped_count": len(stats["skipped"]),
        "encrypted": public_key["configured"],
        "public_key_configured": public_key["configured"],
        "public_key_fingerprint": public_key["fingerprint"],
        "public_key_error": public_key["error"],
    }


def preview_backup(settings: BackupSettings | None = None,
                   runner: Runner = subprocess.run) -> dict:
    """Náhled zálohy bez vytvoření balíčku a bez síťového volání."""
    settings = settings or backup_settings()
    sources = backup_sources(settings)
    stats = _source_stats(settings, sources)
    public_key = _public_key_status(settings)
    executable = _rclone_executable(settings)
    remote_configured = _remote_configured(settings, runner) \
        if executable else False
    blockers = []
    if not settings.db_path.is_file():
        blockers.append(f"Databáze chybí: {settings.db_path}")
    for label in sources["missing_required"]:
        blockers.append(f"Povinný zdroj zálohy chybí: {label}")
    if not public_key["configured"]:
        blockers.append(public_key["error"])
    if not executable:
        blockers.append("rclone není nainstalovaný nebo není v PATH.")
    elif not remote_configured:
        blockers.append(
            f"rclone remote {settings.remote!r} není nastavený.")
    try:
        free_bytes = shutil.disk_usage(settings.project_root).free
    except OSError:
        free_bytes = None
    needed_bytes = int(stats["source_bytes"] * 2.2) + 256 * 1024 ** 2
    if free_bytes is not None and free_bytes < needed_bytes:
        blockers.append(
            "Na disku není dost místa pro dočasný ZIP i šifrovaný "
            f"balíček (volných {free_bytes} B, potřeba asi "
            f"{needed_bytes} B).")
    return {
        "ready": not blockers,
        "blockers": blockers,
        "remote": settings.remote,
        "remote_path": settings.remote_path,
        "export_dir": str(settings.export_dir),
        "public_key_configured": public_key["configured"],
        "public_key_fingerprint": public_key["fingerprint"],
        "rclone_installed": bool(executable),
        "rclone_remote_configured": remote_configured,
        "sources": [item["label"] for item in sources["items"]],
        "missing_optional_sources": sources["missing_optional"],
        "files": stats["files"],
        "source_bytes": stats["source_bytes"],
        "skipped_count": len(stats["skipped"]),
        "free_bytes": free_bytes,
        "keep_weekly": settings.keep_weekly,
        "keep_monthly": settings.keep_monthly,
    }


def backup_status(settings: BackupSettings | None = None,
                  runner: Runner = subprocess.run) -> dict:
    """Lokální stav zálohy pro MCP/GUI monitoring (bez sítě)."""
    settings = settings or backup_settings()
    preview = preview_backup(settings, runner=runner)
    state = read_state(settings)
    config_path = _rclone_config_path(settings)
    config_mode = None
    if config_path.is_file():
        config_mode = oct(config_path.stat().st_mode & 0o777)
    return {
        **preview,
        "state_path": str(settings.state_path),
        "last_attempt_at": state.get("last_attempt_at"),
        "last_success_at": state.get("last_success_at"),
        "last_failure_at": state.get("last_failure_at"),
        "last_error": state.get("last_error", ""),
        "last_bundle": state.get("last_bundle"),
        "last_bundle_size_bytes": state.get("last_bundle_size_bytes"),
        "last_bundle_sha256": state.get("last_bundle_sha256"),
        "last_restore_test_at": state.get("last_restore_test_at"),
        "last_restore_test_bundle": state.get("last_restore_test_bundle"),
        "last_retention_error": state.get("last_retention_error", ""),
        "rclone_config_path": str(config_path),
        "rclone_config_mode": config_mode,
        "rclone_config_private": config_mode in (None, "0o600"),
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _parse_lsjson(stdout: str) -> list[dict]:
    try:
        data = json.loads(stdout or "[]")
    except ValueError as exc:
        raise RuntimeError("rclone vrátil neplatný JSON seznam souborů.") \
            from exc
    if isinstance(data, dict):
        return [data]
    if not isinstance(data, list):
        raise RuntimeError("rclone vrátil neočekávaný seznam souborů.")
    return [item for item in data if isinstance(item, dict)]


def _remote_file(settings: BackupSettings, runner: Runner,
                 bundle_name: str) -> dict:
    executable = _rclone_executable(settings)
    if not executable:
        raise RuntimeError("rclone není nainstalovaný nebo není v PATH.")
    result = _run_command(runner, [
        executable, "lsjson", "--hash", "--stat",
        f"{settings.remote_dir}/{bundle_name}",
    ], timeout=300)
    if result.returncode != 0:
        raise _command_error(result, "Ověření vzdálené zálohy")
    items = _parse_lsjson(result.stdout)
    if len(items) != 1:
        raise RuntimeError(
            "Vzdálená záloha se po nahrání nenašla přesně jednou.")
    return items[0]


def _remote_hash(item: dict) -> str | None:
    hashes = item.get("Hashes") or {}
    if not isinstance(hashes, dict):
        return None
    for key, value in hashes.items():
        normalized = re.sub(r"[-_ ]", "", str(key)).lower()
        if normalized == "sha256" and value:
            return str(value).lower()
    return None


def _list_remote_bundles(settings: BackupSettings,
                         runner: Runner) -> list[dict]:
    executable = _rclone_executable(settings)
    if not executable:
        raise RuntimeError("rclone není nainstalovaný nebo není v PATH.")
    result = _run_command(runner, [
        executable, "lsjson", "--files-only", settings.remote_dir,
    ], timeout=300)
    if result.returncode != 0:
        # První běh: složka ještě nemusí existovat. Upload ji vytvoří;
        # před uploadem je prázdný seznam správná odpověď, po uploadu
        # už chyba listování retenci zastaví.
        detail = (result.stderr or result.stdout or "").lower()
        if "not found" in detail or "doesn't exist" in detail \
                or "does not exist" in detail:
            return []
        raise _command_error(result, "Seznam vzdálených záloh")
    bundles = []
    for item in _parse_lsjson(result.stdout):
        name = str(item.get("Name") or item.get("Path") or "")
        match = BUNDLE_RE.fullmatch(name)
        if match:
            bundles.append({
                "name": name,
                "size_bytes": item.get("Size"),
                "modified_at": item.get("ModTime"),
                "sort_key": (match.group(1), match.group(2), name),
            })
    return sorted(bundles, key=lambda item: item["sort_key"], reverse=True)


def retention_keep_names(bundle_names: Iterable[str], keep_weekly: int,
                         keep_monthly: int) -> set[str]:
    """Jména, která retence ponechá: nejnovější + měsíční kotvy."""
    parsed = []
    for name in bundle_names:
        match = BUNDLE_RE.fullmatch(name)
        if match:
            parsed.append((match.group(1), match.group(2), name))
    parsed.sort(reverse=True)
    keep = {name for _date, _time, name in parsed[:keep_weekly]}
    months_seen = set()
    for date, _time, name in parsed:
        month = date[:6]
        if month in months_seen:
            continue
        months_seen.add(month)
        if len(months_seen) <= keep_monthly:
            keep.add(name)
    return keep


def _apply_retention(settings: BackupSettings, runner: Runner,
                     protected_name: str) -> list[str]:
    bundles = _list_remote_bundles(settings, runner)
    keep = retention_keep_names(
        [item["name"] for item in bundles],
        settings.keep_weekly, settings.keep_monthly)
    keep.add(protected_name)
    executable = _rclone_executable(settings)
    deleted = []
    for item in bundles:
        name = item["name"]
        if name in keep:
            continue
        result = _run_command(runner, [
            executable, "deletefile", "--drive-use-trash=false",
            f"{settings.remote_dir}/{name}",
        ], timeout=300)
        if result.returncode != 0:
            raise _command_error(
                result, f"Smazání staré zálohy {name} podle retence")
        deleted.append(name)
    return deleted


def _prune_local_bundles(settings: BackupSettings, keep: int = 2) -> list[str]:
    if not settings.export_dir.is_dir():
        return []
    bundles = sorted(
        settings.export_dir.glob("etsybrowser-zaloha-*.zip.enc"),
        key=lambda path: path.stat().st_mtime, reverse=True)
    removed = []
    for path in bundles[keep:]:
        path.unlink()
        removed.append(path.name)
    return removed


class _BackupLock:
    def __init__(self, settings: BackupSettings):
        self.path = settings.state_path.with_suffix(".lock")
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(self.handle.fileno(),
                        fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self.handle.close()
            self.handle = None
            raise RuntimeError(
                "Jiná záloha EtsyBrowseru už běží; druhá se nespouští.") \
                from exc
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.handle is not None:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            self.handle.close()
            self.handle = None
        return False


def run_backup(settings: BackupSettings | None = None,
               runner: Runner = subprocess.run,
               now: datetime | None = None) -> dict:
    """Vytvoří, nahraje a ověří jednu šifrovanou zálohu."""
    settings = settings or backup_settings()
    now = now or datetime.now(timezone.utc)
    started_at = now.isoformat(timespec="seconds")
    with _BackupLock(settings):
        _write_state(settings, {"last_attempt_at": started_at})
        try:
            preview = preview_backup(settings, runner=runner)
            if not preview["ready"]:
                raise RuntimeError(
                    "Záloha není připravená: "
                    + "; ".join(preview["blockers"]))
            sources = backup_sources(settings)
            report = cloud_backup.create_export_bundle_with_report(
                db_path=settings.db_path,
                export_dir=settings.export_dir,
                now=now,
                extra_items=[(item["source"], item["arc_prefix"])
                             for item in sources["items"]],
                generated_files=sources["generated_files"],
                public_key_path=settings.public_key_path,
                manifest_metadata={
                    "remote_path": settings.remote_path,
                    "sources": [item["label"] for item in sources["items"]],
                    "missing_optional_sources": sources["missing_optional"],
                    "git_commit": _git_commit(settings.project_root),
                })
            bundle = Path(report["bundle_path"])
            executable = _rclone_executable(settings)
            remote_target = f"{settings.remote_dir}/{bundle.name}"
            upload = _run_command(runner, [
                executable, "copyto", "--checksum",
                "--transfers=1", "--checkers=1",
                "--retries=3", "--low-level-retries=10",
                str(bundle), remote_target,
            ], timeout=6 * 60 * 60)
            if upload.returncode != 0:
                raise _command_error(upload, "Nahrání zálohy na Google Drive")
            remote_item = _remote_file(settings, runner, bundle.name)
            remote_size = remote_item.get("Size")
            if remote_size != report["size_bytes"]:
                raise RuntimeError(
                    "Velikost vzdálené zálohy nesedí "
                    f"(lokálně {report['size_bytes']} B, vzdáleně "
                    f"{remote_size!r} B).")
            remote_hash = _remote_hash(remote_item)
            if not remote_hash:
                raise RuntimeError(
                    "Google Drive nevrátil SHA-256 vzdálené zálohy; "
                    "upload se nepovažuje za ověřený.")
            if remote_hash != report["sha256"]:
                raise RuntimeError(
                    "SHA-256 vzdálené zálohy nesedí s lokálním balíčkem.")
            retention_error = ""
            try:
                deleted_remote = _apply_retention(
                    settings, runner, bundle.name)
            except Exception as exc:  # záloha už je ověřená na Drive
                deleted_remote = []
                retention_error = _redact_error(str(exc))[:1000]
                logger.exception("Retence cloud záloh selhala")
            try:
                deleted_local = _prune_local_bundles(settings, keep=2)
            except Exception as exc:
                deleted_local = []
                retention_error = _redact_error(
                    (retention_error + " " + str(exc)).strip())[:1000]
                logger.exception("Úklid lokálních cloud záloh selhal")
            finished_at = datetime.now(timezone.utc).isoformat(
                timespec="seconds")
            result = {
                "ok": True,
                "bundle": bundle.name,
                "bundle_path": str(bundle),
                "remote": settings.remote,
                "remote_path": settings.remote_path,
                "size_bytes": report["size_bytes"],
                "sha256": report["sha256"],
                "files": report["files"],
                "skipped_count": len(report["skipped"]),
                "database": report["database"],
                "deleted_remote": deleted_remote,
                "deleted_local": deleted_local,
                "retention_error": retention_error,
                "started_at": started_at,
                "finished_at": finished_at,
            }
            _write_state(settings, {
                "last_success_at": finished_at,
                "last_failure_at": None,
                "last_error": "",
                "last_bundle": bundle.name,
                "last_bundle_size_bytes": report["size_bytes"],
                "last_bundle_sha256": report["sha256"],
                "last_bundle_files": report["files"],
                "last_remote_path": settings.remote_path,
                "last_deleted_remote": deleted_remote,
                "last_retention_error": retention_error,
            })
            return result
        except Exception as exc:
            _write_state(settings, {
                "last_failure_at": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"),
                "last_error": _redact_error(str(exc))[:1000],
            })
            raise


def restore_test(settings: BackupSettings | None = None,
                 private_key_path: str | Path | None = None,
                 bundle_name: str | None = None,
                 runner: Runner = subprocess.run,
                 keep_download: bool = False) -> dict:
    """Stáhne zálohu z Drive a ověří obnovu jen na dočasné kopii."""
    settings = settings or backup_settings()
    if not private_key_path:
        raise ValueError(
            "Test obnovy vyžaduje cestu k soukromému klíči majitele.")
    private_key = Path(private_key_path).expanduser()
    # Načtení předem odhalí špatný soubor dřív, než se cokoli stáhne.
    cloud_backup.load_private_key(private_key)
    with _BackupLock(settings):
        if bundle_name:
            if not BUNDLE_RE.fullmatch(bundle_name):
                raise ValueError(f"Neplatné jméno balíčku: {bundle_name}")
            selected = bundle_name
        else:
            bundles = _list_remote_bundles(settings, runner)
            if not bundles:
                raise RuntimeError(
                    "Na Google Drive zatím není žádná záloha k obnově.")
            selected = bundles[0]["name"]
        executable = _rclone_executable(settings)
        if not executable:
            raise RuntimeError("rclone není nainstalovaný nebo není v PATH.")
        with tempfile.TemporaryDirectory(
                prefix="etsybrowser-restore-test-") as tmp:
            downloaded = Path(tmp) / selected
            download = _run_command(runner, [
                executable, "copyto", "--checksum",
                "--transfers=1", "--checkers=1",
                "--retries=3", "--low-level-retries=10",
                f"{settings.remote_dir}/{selected}", str(downloaded),
            ], timeout=6 * 60 * 60)
            if download.returncode != 0:
                raise _command_error(
                    download, "Stažení zálohy pro test obnovy")
            downloaded_hash = _sha256_file(downloaded)
            state = read_state(settings)
            if state.get("last_bundle") == selected \
                    and state.get("last_bundle_sha256") \
                    and state["last_bundle_sha256"] != downloaded_hash:
                raise RuntimeError(
                    "Stažená záloha má jiný SHA-256, než byl ověřen "
                    "při nahrání.")
            verified = cloud_backup.verify_export_bundle(
                downloaded, private_key_path=private_key)
            if not verified.get("ok"):
                raise RuntimeError(
                    "Test obnovy selhal: "
                    + "; ".join(verified.get("mismatches")
                                or ["neznámá chyba"]))
            kept_path = None
            if keep_download:
                settings.export_dir.mkdir(parents=True, exist_ok=True)
                kept = settings.export_dir / selected
                if kept.exists() and _sha256_file(kept) != downloaded_hash:
                    raise RuntimeError(
                        f"Lokální soubor {kept} už existuje s jiným "
                        "obsahem; nepřepisuji ho.")
                if not kept.exists():
                    shutil.copyfile(downloaded, kept)
                    os.chmod(kept, 0o600)
                kept_path = str(kept)
        tested_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        result = {
            "ok": True,
            "bundle": selected,
            "sha256": downloaded_hash,
            "files": verified["files"],
            "skipped_count": len(verified.get("skipped") or []),
            "database": verified["database"],
            "created_at": verified.get("created_at"),
            "tested_at": tested_at,
            "kept_download_path": kept_path,
        }
        _write_state(settings, {
            "last_restore_test_at": tested_at,
            "last_restore_test_bundle": selected,
            "last_restore_test_sha256": downloaded_hash,
            "last_restore_test_files": verified["files"],
            "last_restore_test_database": verified["database"],
        })
        return result


def _print_json(data: dict) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Šifrovaná záloha EtsyBrowseru na Google Drive")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("status", help="Lokální stav a připravenost")
    subparsers.add_parser("preview", help="Náhled bez vytvoření zálohy")
    subparsers.add_parser("run", help="Vytvořit, nahrát a ověřit zálohu")
    keygen = subparsers.add_parser(
        "keygen", help="Vygenerovat pár klíčů pro šifrování záloh")
    keygen.add_argument("--public-key", default="")
    keygen.add_argument(
        "--private-key",
        default=str(Path.home() / "Downloads"
                    / "etsybrowser-backup-private-key.pem"))
    restore = subparsers.add_parser(
        "restore-test", help="Stáhnout a ověřit obnovu na kopii")
    restore.add_argument("--private-key", required=True)
    restore.add_argument("--bundle", default="")
    restore.add_argument("--keep-download", action="store_true")
    args = parser.parse_args(argv)
    try:
        settings = backup_settings()
        if args.command == "status":
            _print_json(backup_status(settings))
        elif args.command == "preview":
            _print_json(preview_backup(settings))
        elif args.command == "run":
            _print_json(run_backup(settings))
        elif args.command == "keygen":
            public_path = Path(args.public_key).expanduser() \
                if args.public_key else settings.public_key_path
            result = cloud_backup.generate_backup_keypair(
                public_path, Path(args.private_key).expanduser())
            _print_json(result)
            print(
                "\nSoukromý klíč teď přesuň mimo notebook do správce "
                "hesel nebo na externí disk a lokální kopii smaž. "
                "Bez něj nepůjde zálohy obnovit.", file=sys.stderr)
        elif args.command == "restore-test":
            _print_json(restore_test(
                settings,
                private_key_path=args.private_key,
                bundle_name=args.bundle or None,
                keep_download=args.keep_download))
    except Exception as exc:  # CLI hlásí chybu bez tracebacku majiteli
        print(f"CHYBA: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
