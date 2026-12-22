"""Kvóta, diagnostika a hlídané generování Cloudflare (bod 128).

Bezpečnostní pravidla:

- Account ID a API token se čtou jen z lokálního ``.env`` /
  prostředí procesu a nikdy se nevrací v diagnostice, ledgeru ani
  chybách. Diagnostika je čistě lokální: nevolá síť a negeneruje.
- Před každým síťovým generováním se do SQLite ledgeru zapíše
  rezervace odhadu neuronů. Rezervace + už započítaná spotřeba
  nesmí překročit interní denní strop (výchozí 8 000 z 10 000
  neuronů Workers Free). Nad strop se generování vůbec nespustí.
- Den kvóty je UTC den, protože Cloudflare Free alokace se obnovuje
  o půlnoci UTC. Skutečná spotřeba z API není známá, proto se
  konzervativně účtuje odhad podle registru modelu; případná
  skutečná hodnota se může zapsat zvlášť.
- Nejednoznačná síťová chyba po odeslání požadavku se účtuje jako
  ``failed_unknown`` (kvóta mohla být spotřebovaná). Chyba před
  odesláním / autentizace / vyčerpaná kvóta se neúčtuje.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import secrets
import sqlite3
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from automation.cloudflare_ai import (
    CloudflareAIError,
    CloudflareConfigError,
    CloudflareWorkersAIClient,
)
from automation.model_registry import (
    CLOUDFLARE_PROVIDER,
    MAX_SEED,
    estimate_neurons,
    require_allowed_model,
    validate_generation_params,
)
from manager import generation_evidence

WORKERS_FREE_DAILY_NEURONS = 10_000
DEFAULT_INTERNAL_DAILY_CAP = 8_000
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 1920
DEFAULT_TIMEOUT_SECONDS = 180
DEFAULT_MAX_ATTEMPTS = 3
RESERVATION_TTL_MINUTES = 60
ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
CHARGED_STATUSES = ("reserved", "committed", "partial", "failed_unknown")


class QuotaExceededError(ValueError):
    """Odhad generování se nevejde do interního denního stropu."""

    def __init__(self, message: str, details: dict):
        super().__init__(message)
        self.details = details


def _clean(value) -> str:
    return str(value or "").strip()


def _now(now: datetime | None = None) -> datetime:
    value = now or datetime.now(UTC)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _iso(value: datetime) -> str:
    return _now(value).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_time(value) -> datetime | None:
    text = _clean(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _now(parsed)


def _validate_int(value, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) \
            or not minimum <= value <= maximum:
        raise ValueError(
            f"{label} musí být celé číslo {minimum}–{maximum}.")
    return int(value)


def cloudflare_config(config: Mapping | None = None) -> dict:
    """Normalizovaná netajná konfigurace Cloudflare z config.json."""
    root = config if isinstance(config, Mapping) else {}
    section = root.get("cloudflare")
    section = section if isinstance(section, dict) else {}

    cap_raw = section.get(
        "daily_internal_cap_neurons", DEFAULT_INTERNAL_DAILY_CAP)
    try:
        cap = float(str(cap_raw).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError(
            "cloudflare.daily_internal_cap_neurons musí být číslo "
            f"0–{WORKERS_FREE_DAILY_NEURONS}.") from None
    if not math.isfinite(cap) or not 0 <= cap <= WORKERS_FREE_DAILY_NEURONS:
        raise ValueError(
            "Interní denní strop Cloudflare musí být 0–"
            f"{WORKERS_FREE_DAILY_NEURONS} neuronů; vyšší hodnota by "
            "překročila Workers Free alokaci.")
    timeout_raw = section.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        timeout = float(str(timeout_raw).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError(
            "cloudflare.timeout_seconds musí být číslo 10–600.") from None
    if not math.isfinite(timeout) or not 10 <= timeout <= 600:
        raise ValueError("cloudflare.timeout_seconds musí být 10–600.")
    attempts_raw = section.get("max_attempts", DEFAULT_MAX_ATTEMPTS)
    if isinstance(attempts_raw, float) and attempts_raw.is_integer():
        attempts_raw = int(attempts_raw)
    attempts = _validate_int(attempts_raw, "cloudflare.max_attempts", 1, 5)
    spec = require_allowed_model()
    return {
        "provider_id": CLOUDFLARE_PROVIDER,
        "model_id": spec.model_id,
        "model_display_name": spec.display_name,
        "license": spec.license_name,
        "license_url": spec.license_url,
        "workers_free_daily_neurons": WORKERS_FREE_DAILY_NEURONS,
        "daily_internal_cap_neurons": round(cap, 2),
        "timeout_seconds": timeout,
        "max_attempts": attempts,
        "quota_reset": "00:00 UTC",
    }


def estimate_generation(count: int = 8, width: int = DEFAULT_WIDTH,
                        height: int = DEFAULT_HEIGHT,
                        model_id: str | None = None) -> dict:
    """Odhad neuronů bez sítě; zakázaný model se odmítne."""
    clean_count = _validate_int(count, "count", 1, 100)
    spec = require_allowed_model(model_id)
    params = validate_generation_params(
        spec, "estimate", width=width, height=height)
    per_image = estimate_neurons(spec, params["width"], params["height"])
    return {
        "provider_id": spec.provider,
        "model_id": spec.model_id,
        "count": clean_count,
        "width": params["width"],
        "height": params["height"],
        "estimated_neurons_per_image": per_image,
        "estimated_neurons": round(per_image * clean_count, 2),
        "estimate_basis": (
            f"{spec.output_neurons_per_tile:g} neuronu za výstupní "
            f"dlaždici {spec.tile_size}x{spec.tile_size}, poměrná plocha"),
        "actual_billing_may_differ": True,
    }


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,)).fetchone() is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def has_quota_schema(conn: sqlite3.Connection) -> bool:
    return _table_exists(conn, "generation_quota_ledger") \
        and "quota_ledger_id" in _columns(conn, "generation_runs")


def _require_quota_schema(conn: sqlite3.Connection) -> None:
    if not has_quota_schema(conn):
        raise ValueError(
            "Databáze nemá schéma bodu 128 (generation_quota_ledger); "
            "nejdřív aplikuj migrace.")


def _expire_reservations(conn: sqlite3.Connection, now: datetime) -> None:
    """Expiruje staré rezervace; rozjeté generování účtuje konzervativně."""
    rows = conn.execute(
        "SELECT id, generation_started_at, estimated_neurons "
        "FROM generation_quota_ledger WHERE status = 'reserved' "
        "AND expires_at <= ?", (_iso(now),)).fetchall()
    for ledger_id, started_at, estimated in rows:
        if started_at:
            conn.execute(
                "UPDATE generation_quota_ledger SET "
                "status = 'failed_unknown', charged_neurons = ?, "
                "error_code = 'reservation_expired_after_start', "
                "error_message = ?, completed_at = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (float(estimated),
                 "Rezervace expirovala po zahájení generování; "
                 "spotřeba se konzervativně účtuje.",
                 _iso(now), int(ledger_id)))
        else:
            conn.execute(
                "UPDATE generation_quota_ledger SET status = 'expired', "
                "charged_neurons = 0, completed_at = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (_iso(now), int(ledger_id)))


def _unledgered_runs_neurons(conn: sqlite3.Connection,
                             quota_date: str) -> float:
    """Spotřeba běhů zapsaných mimo ledger (bez dvojího počítání)."""
    if not _table_exists(conn, "generation_runs"):
        return 0.0
    ledger_filter = ""
    if "quota_ledger_id" in _columns(conn, "generation_runs"):
        ledger_filter = "AND quota_ledger_id IS NULL "
    row = conn.execute(
        "SELECT COALESCE(SUM(COALESCE(actual_neurons, "
        "estimated_neurons)), 0) FROM generation_runs "
        "WHERE provider_id = ? AND status IN "
        "('planned', 'running', 'succeeded') "
        "AND substr(COALESCE(generated_at, created_at), 1, 10) = ? "
        + ledger_filter,
        (CLOUDFLARE_PROVIDER, quota_date)).fetchone()
    return round(float(row[0] or 0), 2)


def quota_status(conn: sqlite3.Connection | None = None, *,
                 config: Mapping | None = None,
                 now: datetime | None = None,
                 history_days: int = 7) -> dict:
    """Denní ledger a zbývající interní rozpočet (jen čtení)."""
    cfg = cloudflare_config(config)
    current = _now(now)
    quota_date = current.date().isoformat()
    reset = datetime.combine(
        current.date() + timedelta(days=1), datetime.min.time(), UTC)
    clean_history = _validate_int(history_days, "history_days", 1, 31)
    result = {
        **cfg,
        "quota_date": quota_date,
        "quota_timezone": "UTC",
        "resets_at": _iso(reset),
        "schema_ready": False,
        "used_neurons": 0.0,
        "reserved_neurons": 0.0,
        "committed_neurons": 0.0,
        "partial_neurons": 0.0,
        "failed_unknown_neurons": 0.0,
        "unledgered_run_neurons": 0.0,
        "remaining_neurons": cfg["daily_internal_cap_neurons"],
        "over_internal_cap": False,
        "today_entries": [],
        "history": [],
    }
    if conn is None:
        result["blockers"] = [
            "Databáze řídicí vrstvy chybí; ledger nelze přečíst."]
        return result
    result["unledgered_run_neurons"] = _unledgered_runs_neurons(
        conn, quota_date)
    if not has_quota_schema(conn):
        used = result["unledgered_run_neurons"]
        result["used_neurons"] = used
        result["remaining_neurons"] = round(
            max(0.0, cfg["daily_internal_cap_neurons"] - used), 2)
        result["over_internal_cap"] = used > cfg[
            "daily_internal_cap_neurons"]
        result["blockers"] = [
            "Databáze čeká na migraci schématu bodu 128; "
            "generování se před migrací nespustí."]
        return result

    result["schema_ready"] = True
    # Expirace je zápis; čisté čtení ji jen promítne do součtů.
    rows = conn.execute(
        "SELECT * FROM generation_quota_ledger WHERE quota_date = ? "
        "ORDER BY id DESC LIMIT 100", (quota_date,)).fetchall()
    entries = []
    totals = {status: 0.0 for status in CHARGED_STATUSES}
    for row in rows:
        entry = dict(row)
        expires = _parse_time(entry.get("expires_at"))
        if entry["status"] == "reserved" and expires \
                and expires <= current:
            entry["status"] = (
                "failed_unknown" if entry.get("generation_started_at")
                else "expired")
            entry["charged_neurons"] = (
                float(entry["estimated_neurons"])
                if entry["status"] == "failed_unknown" else 0.0)
        if entry["status"] in totals:
            totals[entry["status"]] += float(entry["charged_neurons"] or 0)
        entries.append(entry)
    ledger_used = round(sum(totals.values()), 2)
    used = round(ledger_used + result["unledgered_run_neurons"], 2)
    cap = cfg["daily_internal_cap_neurons"]
    result.update({
        "used_neurons": used,
        "ledger_used_neurons": ledger_used,
        "reserved_neurons": round(totals["reserved"], 2),
        "committed_neurons": round(totals["committed"], 2),
        "partial_neurons": round(totals["partial"], 2),
        "failed_unknown_neurons": round(totals["failed_unknown"], 2),
        "remaining_neurons": round(max(0.0, cap - used), 2),
        "over_internal_cap": used > cap,
        "today_entries": entries,
        "blockers": [],
    })
    history = []
    for offset in range(clean_history):
        day = (current.date() - timedelta(days=offset)).isoformat()
        row = conn.execute(
            "SELECT COALESCE(SUM(charged_neurons), 0), COUNT(*) "
            "FROM generation_quota_ledger WHERE quota_date = ? "
            "AND status IN ('reserved', 'committed', 'partial', "
            "'failed_unknown')", (day,)).fetchone()
        unledgered = _unledgered_runs_neurons(conn, day)
        history.append({
            "quota_date": day,
            "used_neurons": round(float(row[0] or 0) + unledgered, 2),
            "ledger_entries": int(row[1] or 0),
            "unledgered_run_neurons": unledgered,
        })
    result["history"] = history
    return result


def estimate_with_quota(conn: sqlite3.Connection | None, *,
                        count: int = 8, width: int = DEFAULT_WIDTH,
                        height: int = DEFAULT_HEIGHT,
                        model_id: str | None = None,
                        config: Mapping | None = None,
                        now: datetime | None = None) -> dict:
    """Odhad + zda se vejde do dnešního interního stropu."""
    estimate = estimate_generation(count, width, height, model_id)
    status = quota_status(conn, config=config, now=now, history_days=1)
    remaining = float(status["remaining_neurons"])
    needed = float(estimate["estimated_neurons"])
    return {
        **estimate,
        "quota_date": status["quota_date"],
        "daily_internal_cap_neurons": status[
            "daily_internal_cap_neurons"],
        "used_neurons": status["used_neurons"],
        "remaining_neurons": remaining,
        "remaining_after_neurons": round(remaining - needed, 2),
        "fits_internal_cap": bool(status["schema_ready"]
                                  and needed <= remaining),
        "schema_ready": status["schema_ready"],
        "resets_at": status["resets_at"],
        "blockers": status.get("blockers", []),
    }


def diagnostics(env_values: Mapping | None = None, *,
                env_sources: Mapping | None = None,
                config: Mapping | None = None,
                conn: sqlite3.Connection | None = None,
                env_file_mode: int | None = None,
                now: datetime | None = None) -> dict:
    """Lokální diagnostika bez sítě a bez zobrazení tajemství."""
    env = env_values if isinstance(env_values, Mapping) else {}
    sources = env_sources if isinstance(env_sources, Mapping) else {}
    account_id = _clean(env.get("CLOUDFLARE_ACCOUNT_ID"))
    token = _clean(env.get("CLOUDFLARE_API_TOKEN"))
    cfg = cloudflare_config(config)
    status = quota_status(conn, config=config, now=now)
    blockers = list(status.get("blockers") or [])
    warnings = []
    if not account_id:
        blockers.append(
            "CLOUDFLARE_ACCOUNT_ID není nastavené v lokálním .env.")
    elif not ACCOUNT_ID_RE.fullmatch(account_id):
        blockers.append(
            "CLOUDFLARE_ACCOUNT_ID má neplatný formát.")
    if not token:
        blockers.append(
            "CLOUDFLARE_API_TOKEN není nastavený v lokálním .env.")
    elif any(char.isspace() for char in token):
        blockers.append("CLOUDFLARE_API_TOKEN obsahuje mezery.")
    if cfg["daily_internal_cap_neurons"] <= 0:
        blockers.append(
            "Interní denní strop Cloudflare je 0; generování je "
            "pozastavené.")
    if env_file_mode is not None and env_file_mode & 0o077:
        warnings.append(
            "Soubor .env má práva širší než 600; tajemství by měla "
            "číst jen majitelova účetní relace.")
    return {
        "provider": "Cloudflare Workers AI",
        **cfg,
        "account_id_configured": bool(account_id),
        "account_id_format_valid": bool(
            account_id and ACCOUNT_ID_RE.fullmatch(account_id)),
        "api_token_configured": bool(token),
        "api_token_format_valid": bool(
            token and not any(char.isspace() for char in token)),
        "account_id_source": sources.get(
            "CLOUDFLARE_ACCOUNT_ID", "missing" if not account_id else "local"),
        "api_token_source": sources.get(
            "CLOUDFLARE_API_TOKEN", "missing" if not token else "local"),
        "secrets_displayed": False,
        "network_called": False,
        "generation_started": False,
        "endpoint_host": "api.cloudflare.com",
        "endpoint_path_template": (
            "/client/v4/accounts/{account_id}/ai/run/"
            "@cf/black-forest-labs/flux-2-klein-4b"),
        "required_token_permissions": [
            "Workers AI - Read", "Workers AI - Edit"],
        "plan_requirement": "Workers Free (neaktivovat Workers Paid)",
        "quota": status,
        "ready": not blockers,
        "blockers": blockers,
        "warnings": warnings,
    }


def _ledger_entry(conn: sqlite3.Connection, ledger_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM generation_quota_ledger WHERE id = ?",
        (int(ledger_id),)).fetchone()
    if row is None:
        raise ValueError(f"Kvótový záznam {ledger_id} neexistuje.")
    return dict(row)


def reserve_quota(conn: sqlite3.Connection, *, count: int,
                  width: int = DEFAULT_WIDTH,
                  height: int = DEFAULT_HEIGHT,
                  batch_id: int | None = None,
                  product_id: int | None = None,
                  actor: str = "muse",
                  idempotency_key: str | None = None,
                  config: Mapping | None = None,
                  now: datetime | None = None) -> dict:
    """Atomicky rezervuje odhad; nad strop rezervaci nevytvoří."""
    _require_quota_schema(conn)
    estimate = estimate_generation(count, width, height)
    cfg = cloudflare_config(config)
    current = _now(now)
    quota_date = current.date().isoformat()
    clean_actor = _clean(actor).lower() or "muse"
    if clean_actor not in {"owner", "muse", "system"}:
        raise ValueError("actor musí být owner, muse nebo system.")
    key = _clean(idempotency_key) or None
    # BEGIN IMMEDIATE serializuje souběžné rezervace GUI/MCP/jobů.
    conn.execute("BEGIN IMMEDIATE")
    try:
        _expire_reservations(conn, current)
        if key:
            row = conn.execute(
                "SELECT * FROM generation_quota_ledger "
                "WHERE idempotency_key = ?", (key,)).fetchone()
            if row is not None:
                existing = dict(row)
                expected = {
                    "batch_id": batch_id,
                    "product_id": product_id,
                    "image_count": estimate["count"],
                    "width": estimate["width"],
                    "height": estimate["height"],
                }
                if any(existing.get(field) != value
                       for field, value in expected.items()):
                    raise ValueError(
                        "idempotency_key už patří jiné kvótové rezervaci.")
                conn.commit()
                return {**existing, "idempotent_replay": True}
        status = quota_status(
            conn, config=config, now=current, history_days=1)
        needed = float(estimate["estimated_neurons"])
        remaining = float(status["remaining_neurons"])
        if needed > remaining:
            details = {
                **estimate,
                "quota_date": quota_date,
                "daily_internal_cap_neurons": cfg[
                    "daily_internal_cap_neurons"],
                "used_neurons": status["used_neurons"],
                "remaining_neurons": remaining,
                "resets_at": status["resets_at"],
            }
            raise QuotaExceededError(
                "Generování se nespustí: odhad "
                f"{needed:g} neuronů překračuje zbývající interní "
                f"rozpočet {remaining:g} z "
                f"{cfg['daily_internal_cap_neurons']:g} neuronů pro "
                f"{quota_date} UTC. Nový rozpočet bude po "
                f"{status['resets_at']}.",
                details)
        expires = current + timedelta(minutes=RESERVATION_TTL_MINUTES)
        cursor = conn.execute(
            "INSERT INTO generation_quota_ledger (provider_id, "
            "model_id, quota_date, status, batch_id, product_id, "
            "image_count, width, height, estimated_neurons, "
            "charged_neurons, actor, idempotency_key, reserved_at, "
            "expires_at) VALUES (?, ?, ?, 'reserved', ?, ?, ?, ?, ?, "
            "?, ?, ?, ?, ?, ?)",
            (estimate["provider_id"], estimate["model_id"], quota_date,
             batch_id, product_id, estimate["count"], estimate["width"],
             estimate["height"], needed, needed, clean_actor, key,
             _iso(current), _iso(expires)))
        ledger_id = int(cursor.lastrowid)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {**_ledger_entry(conn, ledger_id),
            "idempotent_replay": False}


def _finish_ledger(conn: sqlite3.Connection, ledger_id: int, *,
                   status: str, charged: float,
                   actual: float | None = None,
                   error_code: str | None = None,
                   error_message: str | None = None,
                   now: datetime | None = None) -> dict:
    current = _now(now)
    conn.execute(
        "UPDATE generation_quota_ledger SET status = ?, "
        "charged_neurons = ?, actual_neurons = ?, error_code = ?, "
        "error_message = ?, completed_at = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (status, round(max(0.0, float(charged)), 2),
         round(float(actual), 2) if actual is not None else None,
         _clean(error_code)[:80] or None,
         _clean(error_message)[:500] or None,
         _iso(current), int(ledger_id)))
    conn.commit()
    return _ledger_entry(conn, ledger_id)


def release_quota(conn: sqlite3.Connection, ledger_id: int, *,
                  reason: str = "Generování nebylo spuštěno.",
                  now: datetime | None = None) -> dict:
    """Uvolní rezervaci, která prokazatelně nespotřebovala kvótu."""
    _require_quota_schema(conn)
    entry = _ledger_entry(conn, ledger_id)
    if entry["status"] != "reserved":
        return entry
    return _finish_ledger(
        conn, ledger_id, status="released", charged=0,
        error_message=reason, now=now)


def _sanitize_error(exc: BaseException, env_values: Mapping) -> str:
    text = str(exc)
    for key in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"):
        secret = _clean(env_values.get(key))
        if secret:
            text = text.replace(secret, "[redacted]")
    text = re.sub(r"Bearer\s+[A-Za-z0-9._~+/=-]+",
                  "Bearer [redacted]", text, flags=re.IGNORECASE)
    return " ".join(text.split())[:500]


def _definite_no_charge(exc: BaseException) -> bool:
    if isinstance(exc, CloudflareConfigError):
        return True
    if isinstance(exc, CloudflareAIError):
        if exc.quota_exceeded:
            return True
        if exc.status in {400, 401, 403, 404, 422}:
            return True
        if "Nepodařilo se připojit" in str(exc):
            return True
    return False


def _product_folder(conn: sqlite3.Connection, product_id: int,
                    allowed_roots) -> Path:
    row = conn.execute(
        "SELECT product_folder_path FROM products WHERE id = ?",
        (int(product_id),)).fetchone()
    if row is None:
        raise ValueError(f"Produkt {product_id} neexistuje.")
    raw = _clean(row[0])
    if not raw:
        raise ValueError("Produkt nemá složku ve skladu.")
    folder = Path(raw).expanduser()
    if not folder.is_absolute():
        folder = Path.cwd() / folder
    folder = folder.resolve()
    if not folder.is_dir():
        raise ValueError(f"Složka produktu neexistuje: {folder}")
    roots = [Path(root).expanduser().resolve()
             for root in (allowed_roots or [])]
    if roots and not any(folder == root or root in folder.parents
                         for root in roots):
        raise ValueError(
            "Složka produktu je mimo povolené kořeny; kandidáti se "
            "nebudou generovat.")
    return folder


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def generate_batch_candidates(
        conn: sqlite3.Connection, *, batch_id: int,
        count: int | None = None, width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT, seeds: list[int] | None = None,
        guidance: float | None = None,
        env_values: Mapping | None = None,
        config: Mapping | None = None,
        allowed_roots=None, actor: str = "muse",
        idempotency_key: str | None = None,
        client_factory: Callable[..., object] | None = None,
        progress: Callable[[int, str], None] | None = None,
        check_cancel: Callable[[], None] | None = None,
        now: datetime | None = None) -> dict:
    """Vygeneruje kandidáty dávky jen po úspěšné kvótové rezervaci.

    Funkce je synchronní jádro pro MCP job. Před prvním síťovým
    voláním rezervuje celý odhad; při překročení stropu klient vůbec
    nevznikne. Každý úspěšný obrázek se hned uloží a zapíše do
    evidence, aby částečný běh neztratil už zaplacené kandidáty.
    """
    _require_quota_schema(conn)
    generation_evidence._require_batch_schema(conn)
    batch = generation_evidence._batch(conn, int(batch_id))
    if batch["status"] == "closed":
        raise ValueError("Do uzavřené dávky nelze generovat kandidáty.")
    replay_key = _clean(idempotency_key)
    if replay_key:
        row = conn.execute(
            "SELECT * FROM generation_quota_ledger "
            "WHERE idempotency_key = ?", (replay_key,)).fetchone()
        if row is not None and dict(row)["status"] in {
                "committed", "partial"}:
            ledger = dict(row)
            if int(ledger["batch_id"] or 0) != int(batch_id):
                raise ValueError(
                    "idempotency_key už patří jiné dávce kandidátů.")
            candidates = generation_evidence.list_generation_candidates(
                conn, batch_id=int(batch_id), limit=100,
                allowed_roots=allowed_roots)
            return {
                "batch_id": int(batch_id), "ledger": ledger,
                "estimate": estimate_generation(
                    int(ledger["image_count"]), int(ledger["width"]),
                    int(ledger["height"])),
                "recorded": candidates["candidates"],
                "recorded_count": candidates["count"], "errors": [],
                "idempotent_replay": True,
            }
    existing = generation_evidence._batch_counts(conn, int(batch_id))
    remaining_positions = int(batch["requested_count"]) - int(
        existing["total"])
    if remaining_positions <= 0:
        raise ValueError("Dávka už má všechny požadované kandidáty.")
    clean_count = remaining_positions if count is None else _validate_int(
        count, "count", 1, generation_evidence.MAX_BATCH_CANDIDATES)
    if clean_count > remaining_positions:
        raise ValueError(
            f"Dávka potřebuje už jen {remaining_positions} kandidátů; "
            f"požadováno {clean_count}.")
    estimate = estimate_generation(clean_count, width, height)
    cfg = cloudflare_config(config)
    env = dict(env_values or {})
    # Validace nastavení a složky před rezervací i sítí.
    diag = diagnostics(env, config=config, conn=conn, now=now)
    blockers = [item for item in diag["blockers"]
                if "migraci schématu" not in item]
    if blockers:
        raise CloudflareConfigError(" ".join(blockers))
    folder = _product_folder(
        conn, int(batch["product_id"]), allowed_roots)
    if seeds is not None:
        if not isinstance(seeds, list) or len(seeds) != clean_count:
            raise ValueError(
                "seeds musí být seznam se stejným počtem jako count.")
        clean_seeds = []
        for seed in seeds:
            if isinstance(seed, bool) or not isinstance(seed, int) \
                    or not 0 <= seed <= MAX_SEED:
                raise ValueError(f"Seed musí být celé číslo 0–{MAX_SEED}.")
            clean_seeds.append(int(seed))
        if len(set(clean_seeds)) != len(clean_seeds):
            raise ValueError("Seedy kandidátů musí být různé.")
    else:
        clean_seeds = []
        while len(clean_seeds) < clean_count:
            seed = secrets.randbelow(MAX_SEED + 1)
            if seed not in clean_seeds:
                clean_seeds.append(seed)
    validate_generation_params(
        require_allowed_model(), batch["submitted_prompt"],
        width=width, height=height, guidance=guidance)

    key = _clean(idempotency_key) or (
        f"cloudflare-batch-{int(batch_id)}-"
        + hashlib.sha256(
            f"{batch['submitted_prompt']}|{clean_count}|{width}x{height}|"
            f"{','.join(map(str, clean_seeds))}".encode()).hexdigest()[:24])
    ledger = reserve_quota(
        conn, count=clean_count, width=width, height=height,
        batch_id=int(batch_id), product_id=int(batch["product_id"]),
        actor=actor, idempotency_key=key, config=config, now=now)
    if ledger.get("idempotent_replay"):
        if ledger["status"] in {"committed", "partial"}:
            candidates = generation_evidence.list_generation_candidates(
                conn, batch_id=int(batch_id), limit=100,
                allowed_roots=allowed_roots)
            return {
                "batch_id": int(batch_id), "ledger": ledger,
                "estimate": estimate, "recorded": candidates["candidates"],
                "recorded_count": candidates["count"], "errors": [],
                "idempotent_replay": True,
            }
        if ledger["status"] == "reserved":
            raise ValueError(
                "Stejná kvótová rezervace už běží nebo čeká; "
                "generování se nespustí podruhé.")
        raise ValueError(
            f"Kvótová rezervace už skončila stavem {ledger['status']}; "
            "pro nový pokus zvol nový idempotency_key.")

    factory = client_factory or (
        lambda: CloudflareWorkersAIClient(
            env.get("CLOUDFLARE_ACCOUNT_ID", ""),
            env.get("CLOUDFLARE_API_TOKEN", ""),
            timeout=(10, cfg["timeout_seconds"]),
            max_attempts=cfg["max_attempts"]))
    try:
        client = factory()
    except Exception as exc:
        release_quota(
            conn, int(ledger["id"]),
            reason="Klient Cloudflare se před generováním nevytvořil.",
            now=now)
        raise CloudflareConfigError(
            _sanitize_error(exc, env)) from exc

    conn.execute(
        "UPDATE generation_quota_ledger SET generation_started_at = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (_iso(_now(now)), int(ledger["id"])))
    conn.commit()

    recorded = []
    errors = []
    charged = 0.0
    per_image = float(estimate["estimated_neurons_per_image"])
    start_position = int(existing["total"]) + 1
    output_dir = folder / "00_Candidates" / f"batch-{int(batch_id)}"
    for offset, seed in enumerate(clean_seeds):
        position = start_position + offset
        if check_cancel is not None:
            try:
                check_cancel()
            except Exception as exc:
                errors.append({
                    "position": position, "seed": seed,
                    "error": _sanitize_error(exc, env),
                    "cancelled": True})
                break
        if progress is not None:
            progress(
                int(offset * 100 / clean_count),
                f"Cloudflare kandidát {offset + 1}/{clean_count}")
        try:
            result = client.generate_image(
                batch["submitted_prompt"], width=width, height=height,
                seed=seed, guidance=guidance)
        except Exception as exc:
            definite = _definite_no_charge(exc)
            if not definite:
                charged = round(charged + per_image, 2)
            errors.append({
                "position": position, "seed": seed,
                "error": _sanitize_error(exc, env),
                "quota_charged_neurons": 0 if definite else per_image,
                "quota_uncertain": not definite,
            })
            break
        # Síťové generování proběhlo; odhad se účtuje i kdyby
        # následný zápis souboru/evidence selhal.
        charged = round(charged + per_image, 2)
        metadata = dict(result.metadata)
        image_format = _clean(metadata.get("image_format")).upper()
        extension = {"PNG": ".png", "JPEG": ".jpg",
                     "WEBP": ".webp"}.get(image_format, ".png")
        target = output_dir / (
            f"candidate-{position:02d}-seed-{seed}{extension}")
        try:
            if target.exists():
                existing_sha = hashlib.sha256(
                    target.read_bytes()).hexdigest()
                if existing_sha != metadata.get("image_sha256"):
                    raise ValueError(
                        f"Cílový soubor kandidáta už existuje s jiným "
                        f"SHA-256: {target}")
            else:
                _atomic_write_bytes(target, result.image_bytes)
            record = generation_evidence.record_generation_candidate(
                conn, metadata=metadata, candidate_path=str(target),
                product_id=int(batch["product_id"]),
                idempotency_key=f"{key}-candidate-{position}",
                batch_id=int(batch_id), batch_position=position)
            conn.execute(
                "UPDATE generation_runs SET quota_ledger_id = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (int(ledger["id"]), int(record["run_id"])))
            conn.commit()
            recorded.append({
                **record, "position": position, "seed": seed,
                "path": str(target),
                "estimated_neurons": per_image,
            })
        except Exception as exc:
            conn.rollback()
            errors.append({
                "position": position, "seed": seed,
                "error": _sanitize_error(exc, env),
                "quota_charged_neurons": per_image,
                "generated_file": str(target) if target.exists() else None,
            })
            break

    if recorded and not errors:
        final_status = "committed"
    elif recorded or charged:
        final_status = "partial" if recorded else "failed_unknown"
    else:
        final_status = "failed"
    error_message = errors[0]["error"] if errors else None
    final_ledger = _finish_ledger(
        conn, int(ledger["id"]), status=final_status, charged=charged,
        error_message=error_message, now=now)
    if progress is not None:
        progress(100, "Cloudflare generování dokončeno")
    return {
        "batch_id": int(batch_id),
        "product_id": int(batch["product_id"]),
        "ledger": final_ledger,
        "estimate": estimate,
        "recorded": recorded,
        "recorded_count": len(recorded),
        "errors": errors,
        "error_count": len(errors),
        "charged_neurons": charged,
        "quota_after": quota_status(
            conn, config=config, now=now, history_days=1),
        "idempotent_replay": False,
    }


def run_generation_job(db_path: str, **kwargs) -> dict:
    """Job wrapper: otevře DB, migruje a spustí hlídané generování."""
    from manager import db as manager_db
    from src import progress as job_progress

    path = Path(db_path)
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(
            "Databáze řídicí vrstvy chybí; generování se nespustí.")
    manager_db.migrate(path)
    conn = manager_db.connect(path)
    try:
        return generate_batch_candidates(
            conn,
            progress=lambda percent, message: job_progress.report(
                percent, message),
            check_cancel=job_progress.check_cancel,
            **kwargs)
    finally:
        conn.close()
