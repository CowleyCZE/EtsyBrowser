"""Provozní monitoring řídicí vrstvy (body 75 a 77).

Offline kontroly bez síťových volání: databáze (existence, integrita,
verze schématu), volné místo na disku, stav úloh a čekajících schválení,
stáří poslední zálohy, ověřené cloud zálohy na Google Drive a testu
obnovy (body 19/76) a přítomnost klíčů/tokenu (jen ano/ne, hodnoty se nikdy
nečtou do výstupu). Živé ověření klíčů dělá gui.diagnostics.

Monitoring nikdy nevyhodí výjimku kvůli stavu prostředí: selhání
jednotlivé kontroly (poškozená databáze, nečitelná složka záloh,
chyba disk_usage apod.) se hlásí jako kritická/varovná kontrola.
Klíče se hledají v prostředí i v souborech ``.env`` a ``oauth/.env``
(tam je ukládá GUI Nastavení), nejen v ``os.environ``.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from manager import backup as backup_mod
from manager import db

logger = logging.getLogger(__name__)

OK, WARN, CRITICAL = "ok", "warn", "critical"
MIN_FREE_GB = 1.0
WARN_FREE_GB = 5.0
BACKUP_WARN_DAYS = 7
BACKUP_CRITICAL_DAYS = 30
KEY_ENV_NAMES = ("GROQ_API_KEY", "OPENROUTER_API_KEY", "POLLINATIONS_API_KEY",
                 "ETSY_API_KEY", "ETSY_SHARED_SECRET", "ETSY_SHOP_ID")
KEY_TIPS = {
    "OPENROUTER_API_KEY": "Doplň v Nastavení, jinak záloha textů při "
                          "výpadku Groqu neběží.",
    "ETSY_SHARED_SECRET": "Doplň v Nastavení (oauth/.env); bez něj Etsy "
                          "API odmítne požadavky.",
    "ETSY_SHOP_ID": "Doplň v Nastavení; zjistí ho připojení k Etsy.",
}
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILES = (PROJECT_ROOT / "oauth" / ".env", PROJECT_ROOT / ".env")
# Stejná výchozí složka jako manager.cloud_backup / MCP manager_cloud_backup.
DEFAULT_CLOUD_EXPORT_DIR = PROJECT_ROOT / "data" / "cloud-export"
CLOUD_EXPORT_WARN_DAYS = BACKUP_WARN_DAYS
CLOUD_BACKUP_CRITICAL_DAYS = BACKUP_CRITICAL_DAYS
RESTORE_TEST_WARN_DAYS = 90
DEFAULT_CLOUD_BACKUP_STATE = PROJECT_ROOT / "data" / "cloud-backup-state.json"


def _check(name: str, severity: str, detail: str, tip: str = "") -> dict:
    return {"name": name, "severity": severity, "ok": severity == OK,
            "detail": detail, "tip": tip}


def _read_env_file(path: Path) -> dict:
    """Přečte KEY=VALUE z .env souboru; nečitelný soubor = prázdný dict."""
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _collect_env(env: dict | None,
                 env_files: list[str | Path] | tuple | None) -> dict:
    """Sloučí prostředí a .env soubory; neprázdná hodnota vždy vyhrává.

    Bez explicitního ``env`` se čte ``os.environ`` a výchozí soubory
    ``oauth/.env`` + ``.env``. S explicitním ``env`` (testy) se soubory
    čtou jen tehdy, když jsou výslovně předané přes ``env_files``.
    """
    merged: dict[str, str] = {}
    if env_files is None and env is None:
        env_files = DEFAULT_ENV_FILES
    for raw in env_files or ():
        for key, value in _read_env_file(Path(raw)).items():
            if str(value).strip():
                merged[key] = value
    base = os.environ if env is None else env
    for key, value in base.items():
        if str(value).strip():
            merged[key] = value
    return merged


def _database_checks(db_path: Path) -> list[dict]:
    try:
        exists = db_path.is_file()
    except OSError:
        exists = False
    if not exists:
        return [_check("Databáze řídicí vrstvy", WARN,
                       f"Zatím neexistuje ({db_path.name}); vznikne při prvním importu.",
                       "Spusť import produktů, nebo zkontroluj cestu k databázi.")]
    try:
        info = backup_mod.verify_database(db_path)
    except Exception:  # noqa: BLE001 - monitoring nesmí spadnout
        logger.exception("Monitoring: databázi nelze ověřit (%s)", db_path)
        return [_check("Databáze řídicí vrstvy", CRITICAL,
                       "Nelze přečíst – soubor může být poškozený.",
                       "Obnov databázi ze zálohy podle docs/zalohovani-databaze.md.")]
    checks = []
    if info["integrity"] != "ok":
        checks.append(_check("Integrita databáze", CRITICAL,
                             f"integrity_check: {info['integrity']}",
                             "Obnov ze zálohy; s poškozenou databází nepracuj."))
    else:
        checks.append(_check("Databáze řídicí vrstvy", OK,
                             f"Integrita OK, verze schématu {info['version']}, "
                             f"produktů {info['counts'].get('products')}."))
    try:
        conn = db.connect(db_path)
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "jobs" in tables:
                failed = conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE status IN ('failed','error')"
                ).fetchone()[0]
                running = conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE status IN ('running','in_progress')"
                ).fetchone()[0]
                last_failed = conn.execute(
                    "SELECT MAX(COALESCE(finished_at, updated_at, created_at)) "
                    "FROM jobs WHERE status IN ('failed','error')"
                ).fetchone()[0] if failed else None
                severity = CRITICAL if failed else OK
                detail = f"Běžící: {running}, selhané: {failed}."
                if last_failed:
                    detail += f" Poslední selhání: {last_failed}."
                checks.append(_check(
                    "Úlohy řídicí vrstvy", severity, detail,
                    "Prohlédni selhané úlohy a jejich result." if failed else ""))
            if "approvals" in tables:
                pending = conn.execute(
                    "SELECT COUNT(*) FROM approvals WHERE decision = 'pending'"
                ).fetchone()[0]
                checks.append(_check(
                    "Čekající schválení", WARN if pending else OK,
                    f"Čeká na rozhodnutí majitele: {pending}.",
                    "Rozhodni na stránce Schválení (/manager/approvals)." if pending else ""))
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - monitoring nesmí spadnout
        logger.exception("Monitoring: dotazy na databázi selhaly (%s)", db_path)
        checks.append(_check(
            "Úlohy a schválení", CRITICAL,
            "Stav úloh a schválení nelze přečíst – databáze může být poškozená.",
            "Obnov databázi ze zálohy podle docs/zalohovani-databaze.md."))
    return checks


def _backup_check(backup_dir: Path, now: datetime, db_exists: bool = True) -> dict:
    if not db_exists:
        return _check("Záloha databáze", WARN,
                      "Databáze zatím neexistuje, není co zálohovat.",
                      "Po prvním importu vytvoř zálohu podle docs/zalohovani-databaze.md.")
    try:
        files = sorted(backup_dir.glob("*.db"), key=lambda p: p.stat().st_mtime) \
            if backup_dir.is_dir() else []
        if not files:
            return _check("Záloha databáze", CRITICAL,
                          "Žádná lokální záloha nenalezena.",
                          "Vytvoř zálohu (manager.backup) a export do cloudu "
                          "podle docs/cloudove-zalohy.md.")
        age_days = (now.timestamp() - files[-1].stat().st_mtime) / 86400
    except Exception:  # noqa: BLE001 - monitoring nesmí spadnout
        logger.exception("Monitoring: složku záloh nelze přečíst (%s)", backup_dir)
        return _check("Záloha databáze", CRITICAL,
                      "Složku záloh nelze přečíst.",
                      "Zkontroluj přístup ke složce záloh a vytvoř novou zálohu.")
    severity = OK
    if age_days > BACKUP_CRITICAL_DAYS:
        severity = CRITICAL
    elif age_days > BACKUP_WARN_DAYS:
        severity = WARN
    return _check("Záloha databáze", severity,
                  f"Poslední záloha {files[-1].name} před {age_days:.1f} dny.",
                  "" if severity == OK else "Vytvoř novou zálohu a export do cloudu.")



def _parse_datetime(value) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _age_days(moment: datetime, now: datetime) -> float:
    if moment.tzinfo is not None and now.tzinfo is None:
        now = now.astimezone()
    elif moment.tzinfo is None and now.tzinfo is not None:
        moment = moment.astimezone()
    return (now - moment).total_seconds() / 86400


def _cloud_backup_state_check(state_path: Path, now: datetime) -> dict | None:
    """Kontrola podle stavu rclone zálohy; None = zatím žádný záznam."""
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    success_at = _parse_datetime(state.get("last_success_at"))
    failure_at = _parse_datetime(state.get("last_failure_at"))
    restore_at = _parse_datetime(state.get("last_restore_test_at"))
    if success_at is None and failure_at is None and restore_at is None:
        return None
    tip = ("Zkontroluj manager_cloud_backup_status a postup "
           "v docs/cloudove-zalohy.md.")
    if success_at is None:
        detail = "Zatím není zaznamenaná žádná ověřená záloha na Google Drive."
        if failure_at is not None:
            detail += (f" Poslední pokus selhal před "
                       f"{_age_days(failure_at, now):.1f} dny.")
        return _check("Cloud export zálohy", WARN, detail, tip)

    success_age = _age_days(success_at, now)
    bundle = str(state.get("last_bundle") or "neznámý balíček")
    remote_path = str(state.get("last_remote_path") or "")
    detail = (f"Poslední ověřená záloha {bundle} před "
              f"{success_age:.1f} dny")
    if remote_path:
        detail += f" (Google Drive: {remote_path})"
    detail += "."
    severity = OK
    if success_age > CLOUD_BACKUP_CRITICAL_DAYS:
        severity = CRITICAL
    elif success_age > CLOUD_EXPORT_WARN_DAYS:
        severity = WARN
    if failure_at is not None and failure_at > success_at:
        severity = CRITICAL if severity == CRITICAL else WARN
        detail += (f" Novější pokus před {_age_days(failure_at, now):.1f} "
                   "dny selhal.")
    if state.get("last_retention_error"):
        severity = CRITICAL if severity == CRITICAL else WARN
        detail += " Retence starších záloh naposledy selhala."
    if restore_at is None:
        severity = CRITICAL if severity == CRITICAL else WARN
        detail += " Test obnovy zatím není zaznamenaný."
    else:
        restore_age = _age_days(restore_at, now)
        detail += f" Test obnovy před {restore_age:.1f} dny."
        if restore_age > RESTORE_TEST_WARN_DAYS:
            severity = CRITICAL if severity == CRITICAL else WARN
            detail += " Test obnovy je starší než 90 dní."
    return _check("Cloud export zálohy", severity, detail,
                  "" if severity == OK else tip)


def _cloud_export_check(export_dir: Path, now: datetime,
                        state_path: Path | None = None) -> dict:
    """Stáří a verify posledního cloud export balíčku (bod 104).

    Chybějící, starý (nad CLOUD_EXPORT_WARN_DAYS) nebo neověřitelný
    export je WARN, ne CRITICAL: cloud kopie je druhá vrstva vedle
    lokální zálohy databáze, jejíž chybění/stáří hlásí vlastní
    kontrola. Stáří se počítá z manifestu balíčku (created_at),
    ne z mtime souboru, který kopírování/synchronizace přepíše.
    """
    from manager import cloud_backup

    if state_path is not None:
        state_check = _cloud_backup_state_check(state_path, now)
        if state_check is not None:
            return state_check
    tip = ("Nastav šifrovanou zálohu přes rclone podle "
           "docs/cloudove-zalohy.md; lokální export sám o sobě "
           "není ověřená cloud kopie.")
    try:
        bundles = sorted(
            list(export_dir.glob("etsybrowser-zaloha-*.zip"))
            + list(export_dir.glob("etsybrowser-zaloha-*.zip.enc")),
            key=lambda p: p.stat().st_mtime) \
            if export_dir.is_dir() else []
    except Exception:  # noqa: BLE001 - monitoring nesmí spadnout
        logger.exception("Monitoring: složku cloud exportu nelze přečíst (%s)",
                         export_dir)
        return _check("Cloud export zálohy", WARN,
                      "Složku cloud exportu nelze přečíst.", tip)
    if not bundles:
        return _check("Cloud export zálohy", WARN,
                      "Žádný cloud export nenalezen — mimo notebook "
                      "nemusí být žádná kopie zálohy.", tip)
    latest = bundles[-1]
    if latest.name.endswith(".zip.enc"):
        # Bez stavu rclone zálohy monitoring neví, zda lokální
        # šifrovaný balíček vůbec dorazil na Google Drive.
        age_days = (now.timestamp() - latest.stat().st_mtime) / 86400
        return _check("Cloud export zálohy", WARN,
                      f"Lokální šifrovaný export {latest.name} před "
                      f"{age_days:.1f} dny existuje, ale ověřené nahrání "
                      "na Google Drive není zaznamenané.", tip)
    try:
        verified = cloud_backup.verify_export_bundle(latest)
    except Exception:  # noqa: BLE001 - poškozený balíček = WARN, ne pád
        logger.exception("Monitoring: cloud export nelze ověřit (%s)", latest)
        return _check("Cloud export zálohy", WARN,
                      f"Poslední export {latest.name} nelze ověřit "
                      "(poškozený balíček nebo chybí manifest).", tip)
    created = None
    raw_created = verified.get("created_at")
    if isinstance(raw_created, str) and raw_created:
        try:
            created = datetime.fromisoformat(raw_created)
        except ValueError:
            created = None
    if created is None:
        created = datetime.fromtimestamp(latest.stat().st_mtime)
    now_cmp = now
    if created.tzinfo is not None and now_cmp.tzinfo is None:
        now_cmp = now_cmp.astimezone()
    elif created.tzinfo is None and now_cmp.tzinfo is not None:
        created = created.astimezone()
    age_days = (now_cmp - created).total_seconds() / 86400
    if not verified.get("ok"):
        mismatches = verified.get("mismatches") or []
        detail = (f"Poslední export {latest.name} před {age_days:.1f} dny, "
                  "verify ale nesedí"
                  + (f" ({'; '.join(mismatches[:3])})" if mismatches else "")
                  + ".")
        return _check("Cloud export zálohy", WARN, detail, tip)
    if age_days > CLOUD_EXPORT_WARN_DAYS:
        return _check("Cloud export zálohy", WARN,
                      f"Poslední export {latest.name} je starý "
                      f"{age_days:.1f} dny (verify OK, "
                      f"souborů {verified.get('files')}).", tip)
    return _check("Cloud export zálohy", OK,
                  f"Poslední export {latest.name} před {age_days:.1f} dny, "
                  f"verify OK (souborů {verified.get('files')}).")


def _disk_check(db_path: Path) -> dict:
    try:
        anchor = db_path.parent if db_path.parent.exists() else Path.cwd()
        free_gb = shutil.disk_usage(anchor).free / 1024 ** 3
    except Exception:  # noqa: BLE001 - monitoring nesmí spadnout
        logger.exception("Monitoring: volné místo na disku nelze zjistit")
        return _check("Volné místo na disku", WARN,
                      "Volné místo na disku se nepodařilo zjistit.",
                      "Zkontroluj disk ručně.")
    severity = OK if free_gb >= WARN_FREE_GB else (
        WARN if free_gb >= MIN_FREE_GB else CRITICAL)
    return _check("Volné místo na disku", severity,
                  f"{free_gb:.1f} GB volných.",
                  "" if severity == OK else "Uvolni místo na disku.")


def _token_check(token_file: Path, now: datetime) -> dict:
    """Platnost Etsy tokenu jen z metadat souboru (hodnoty se nečtou ven).

    Čte se pouze expires_at_unix a přítomnost refresh tokenu (ano/ne);
    samotné tokeny se nikdy nedostanou do detailu kontroly.
    """
    try:
        raw = token_file.read_text(encoding="utf-8")
    except OSError:
        return _check("Etsy token", WARN, "Soubor tokenu chybí.",
                      "Připoj se na stránce Etsy připojení.")
    try:
        data = json.loads(raw)
    except ValueError:
        return _check("Etsy token", WARN,
                      "Soubor tokenu není platný JSON; platnost neznámá.",
                      "Připoj se znovu na stránce Etsy připojení.")
    if not isinstance(data, dict) or not data.get("access_token"):
        return _check("Etsy token", WARN,
                      "V souboru tokenu chybí access token.",
                      "Připoj se znovu na stránce Etsy připojení.")
    has_refresh = bool(data.get("refresh_token"))
    expires_at = data.get("expires_at_unix")
    if not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool):
        return _check(
            "Etsy token", WARN,
            "Token existuje, ale expirace není v metadatech uvedena "
            f"(refresh token: {'ano' if has_refresh else 'ne'}).",
            "Platnost ověří živá diagnostika; při potížích se připoj znovu.")
    expiry = datetime.fromtimestamp(expires_at, tz=timezone.utc).astimezone()
    now_aware = now if now.tzinfo else now.astimezone()
    remaining = (expiry - now_aware).total_seconds()
    stamp = expiry.strftime("%d.%m.%Y %H:%M")
    if remaining <= 0:
        return _check(
            "Etsy token", WARN,
            f"Access token expiroval {stamp} "
            f"(refresh token: {'ano' if has_refresh else 'ne'}).",
            "Klient ho při dalším volání obnoví refresh tokenem."
            if has_refresh else
            "Připoj se znovu na stránce Etsy připojení.")
    if remaining < 600:
        return _check(
            "Etsy token", WARN,
            f"Access token expiruje brzy ({stamp}, za "
            f"{remaining / 60:.0f} min; refresh token: "
            f"{'ano' if has_refresh else 'ne'}).",
            "Klient ho před expirací obnoví." if has_refresh else
            "Připrav se na nové připojení na stránce Etsy připojení.")
    return _check(
        "Etsy token", OK,
        f"Access token platí do {stamp} "
        f"(refresh token: {'ano' if has_refresh else 'ne'}).")

def run_monitoring(db_path: str | Path | None = None,
                   backup_dir: str | Path | None = None,
                   env: dict | None = None,
                   token_file: str | Path | None = None,
                   now: datetime | None = None,
                   env_files: list[str | Path] | tuple | None = None,
                   cloud_export_dir: str | Path | None = None,
                   cloud_backup_state_path: str | Path | None = None) -> dict:
    """Vrátí seznam kontrol a souhrn; nikdy nevyhodí výjimku kvůli stavu.

    Bez ``db_path`` použije ``manager.backup.manager_db_path()``
    (tedy i cestu z ``MANAGER_DB_PATH``), stejně jako GUI přehledy,
    zálohy a cloud export. Bez ``cloud_export_dir`` kontroluje
    výchozí ``data/cloud-export`` v kořeni projektu.
    """
    try:
        resolved_db = Path(db_path) if db_path else backup_mod.manager_db_path()
    except Exception:  # noqa: BLE001 - monitoring nesmí spadnout
        logger.exception("Monitoring: cestu k databázi nelze určit")
        resolved_db = db.DEFAULT_DB_PATH
    backup_path = Path(backup_dir) if backup_dir else resolved_db.parent / "backups"
    now = now or datetime.now()
    try:
        values = _collect_env(env, env_files)
    except Exception:  # noqa: BLE001 - monitoring nesmí spadnout
        logger.exception("Monitoring: prostředí/.env nelze přečíst")
        values = {}

    def _env_path(name: str, default: Path) -> Path:
        raw = str(values.get(name, "") or "").strip()
        if not raw:
            return default
        path = Path(raw).expanduser()
        return path if path.is_absolute() else PROJECT_ROOT / path

    resolved_cloud_export = (
        Path(cloud_export_dir) if cloud_export_dir else _env_path(
            "ETSYBROWSER_BACKUP_EXPORT_DIR", DEFAULT_CLOUD_EXPORT_DIR))
    if cloud_backup_state_path:
        resolved_cloud_state = Path(cloud_backup_state_path)
    elif str(values.get("ETSYBROWSER_BACKUP_STATE_PATH", "")).strip():
        resolved_cloud_state = _env_path(
            "ETSYBROWSER_BACKUP_STATE_PATH", DEFAULT_CLOUD_BACKUP_STATE)
    elif cloud_export_dir:
        resolved_cloud_state = resolved_cloud_export.parent / "cloud-backup-state.json"
    else:
        resolved_cloud_state = DEFAULT_CLOUD_BACKUP_STATE
    checks: list[dict] = []

    for name, fn in (
        ("Databáze řídicí vrstvy", lambda: _database_checks(resolved_db)),
        ("Volné místo na disku", lambda: [_disk_check(resolved_db)]),
        ("Záloha databáze", lambda: [_backup_check(backup_path, now, resolved_db.is_file())]),
        ("Cloud export zálohy", lambda: [_cloud_export_check(
            resolved_cloud_export, now, resolved_cloud_state)]),
    ):
        try:
            checks.extend(fn())
        except Exception:  # noqa: BLE001 - poslední pojistka
            logger.exception("Monitoring: kontrola %s selhala", name)
            checks.append(_check(name, CRITICAL,
                                 "Kontrolu se nepodařilo provést.",
                                 "Podrobnosti jsou v logu GUI."))

    for name in KEY_ENV_NAMES:
        present = bool(str(values.get(name, "")).strip())
        checks.append(_check(
            f"Klíč {name}", OK if present else WARN,
            "Nastaven (hodnota se nezobrazuje)." if present else "Není nastaven.",
            "" if present else KEY_TIPS.get(
                name, "Doplň v Nastavení, pokud ho používáš.")))
    if token_file is not None:
        try:
            checks.append(_token_check(Path(token_file), now))
        except Exception:  # noqa: BLE001 - monitoring nesmí spadnout
            logger.exception("Monitoring: token nelze zkontrolovat")
            checks.append(_check(
                "Etsy token", WARN,
                "Platnost tokenu se nepodařilo zjistit.",
                "Zkontroluj stránku Etsy připojení."))

    summary = {s: sum(1 for c in checks if c["severity"] == s)
               for s in (OK, WARN, CRITICAL)}
    return {"checks": checks, "summary": summary,
            "healthy": summary[CRITICAL] == 0,
            "checked_at": now.isoformat(timespec="seconds")}
