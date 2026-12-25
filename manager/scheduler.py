"""Plánované úlohy a watchdog řídicí vrstvy (bod 138).

Tento modul je pouze lokální evidence a rozhodovací logika nad
existujícím ``sqlite3.Connection``. Sám nezakládá žádné časovače,
nevolá síť ani Etsy, nečte tajemství a žádnou úlohu nespouští na
pozadí. Koordinátor (migrace v15, MCP/GUI a případný systémový
timer) dodá tabulky podle :data:`SCHEMA_V15_SCHEDULER_SQL`, handlery
jednotlivých akcí a rozhodne, kdo smí úlohy zapínat nebo spouštět
ručně. Bez zapnutí majitelem jsou všechny výchozí úlohy vypnuté.

Časy se ukládají v UTC jako ISO 8601 (``2026-12-25T06:30:00+00:00``).
Plán (``run_at_time``, ``weekday``, ``day_of_month``) se ale vykládá
v lokálním čase, výchozím ``Europe/Prague`` přes :mod:`zoneinfo`,
takže denní úloha zůstává na stejném místním čase i přes přechod
letního času. ``weekday`` je pondělí=0 až neděle=6 (jako
``date.weekday()``). Měsíční úloha na 31. den běží v kratším měsíci
poslední den měsíce a další měsíc se vrací na 31.

Riziko úlohy (``risk``) určuje politiku spuštění:

- ``read_only`` / ``local``: handler smí běžet bez evaluátoru
  (čtení z Etsy API, lokální vyhodnocení, lokální report bez
  odeslání ven),
- ``external`` / ``owner_only``: bez výslovného ``allow`` od
  evaluátoru se handler vůbec nevolá a běh skončí ``needs_owner``
  (fail-closed). Týká se například nahrání zálohy ven nebo revize
  podmínek a poplatků, ze které nesmí automaticky vzniknout změna.

Kontrakty dodávaných callable:

- ``handlers``: mapping ``task_key`` (případně ``action``) ->
  ``handler(task)``; ``task`` je dict úlohy doplněný o
  ``scheduled_for``, ``idempotency_key``, ``attempt`` a ``manual``.
  Návratová hodnota se ukládá do ``result_json``; dict se
  ``status`` ``needs_owner``/``skipped`` znamená právě ten výsledek,
  stejně jako vyhození :class:`NeedsOwnerError`.
- ``evaluator(task)``: vrací ``True``/``"allow"``/dict
  ``{"allow": True, "reason": ...}`` pro povolení externí akce;
  cokoli jiného, ``None`` i výjimka znamená ``needs_owner``.
- ``notifier(payload: dict) -> bool``: volá se jen pro finálně
  ``failed`` a ``needs_owner`` běhy a pro nové/zhoršené watchdog
  události ``warn``/``critical``. Chyba notifikace se eviduje a běh
  ani watchdog nikdy neshodí; explicitní ``False`` je neúspěch.

Opakování po selhání handleru: nejvýše 3 pokusy na jeden plánovaný
výskyt. Mezi pokusy se ``next_run_at`` úlohy posune o backoff
(5 a 30 minut) a stejný řádek běhu se při dalším ticku obnoví
(``attempts`` roste, ``scheduled_for`` i idempotentní klíč zůstávají
původní). Notifikace chodí až po vyčerpání pokusů. Ruční
:func:`run_task_now` plán nemění, neběží opakovaně a respektuje
evaluátor; vypnutou úlohu ručně spustit lze (explicitní akce přes
MCP/GUI hlídá koordinátor), plánovaně ale vypnutá úloha nikdy
neběží.
"""

from __future__ import annotations

import calendar
import json
import sqlite3
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "Europe/Prague"
CADENCES = ("daily", "weekly", "monthly")
RISKS = ("read_only", "local", "external", "owner_only")
EXTERNAL_RISKS = frozenset({"external", "owner_only"})
RUN_STATUSES = ("running", "completed", "failed", "skipped", "needs_owner")
SEVERITIES = ("ok", "warn", "critical")
MAX_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = (300, 1800)

# Migrace v15 (koordinátor). Časy jsou UTC ISO 8601 texty, plán se
# vykládá v Europe/Prague (viz compute_next_run). Žádné pole pro
# klíče, tokeny ani hesla schéma neobsahuje.
SCHEMA_V15_SCHEDULER_SQL = """
CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id INTEGER PRIMARY KEY,
    task_key TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    cadence TEXT NOT NULL
        CHECK (cadence IN ('daily', 'weekly', 'monthly')),
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    run_at_time TEXT NOT NULL DEFAULT '07:30'
        CHECK (length(run_at_time) BETWEEN 5 AND 8),
    weekday INTEGER CHECK (weekday IS NULL OR weekday BETWEEN 0 AND 6),
    day_of_month INTEGER
        CHECK (day_of_month IS NULL OR day_of_month BETWEEN 1 AND 31),
    action TEXT NOT NULL,
    risk TEXT NOT NULL DEFAULT 'read_only'
        CHECK (risk IN ('read_only', 'local', 'external', 'owner_only')),
    last_run_at TEXT,
    last_status TEXT CHECK (last_status IS NULL OR last_status IN
        ('running', 'completed', 'failed', 'skipped', 'needs_owner')),
    last_error TEXT,
    next_run_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (cadence <> 'weekly' OR weekday IS NOT NULL),
    CHECK (cadence <> 'monthly' OR day_of_month IS NOT NULL)
);
CREATE TABLE IF NOT EXISTS scheduled_task_runs (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES scheduled_tasks(id),
    task_key TEXT NOT NULL,
    scheduled_for TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'completed', 'failed',
                          'skipped', 'needs_owner')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    started_at TEXT,
    finished_at TEXT,
    error_message TEXT,
    result_json TEXT NOT NULL DEFAULT '{}',
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS watchdog_events (
    id INTEGER PRIMARY KEY,
    check_key TEXT NOT NULL,
    severity TEXT NOT NULL
        CHECK (severity IN ('ok', 'warn', 'critical')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'resolved')),
    detail TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    resolved_at TEXT,
    notification_status TEXT NOT NULL DEFAULT 'not_required',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_due
    ON scheduled_tasks(enabled, next_run_at);
CREATE INDEX IF NOT EXISTS idx_scheduled_task_runs_task
    ON scheduled_task_runs(task_key, scheduled_for);
CREATE INDEX IF NOT EXISTS idx_scheduled_task_runs_status
    ON scheduled_task_runs(status, started_at);
CREATE INDEX IF NOT EXISTS idx_watchdog_events_check_status
    ON watchdog_events(check_key, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_watchdog_events_open_unique
    ON watchdog_events(check_key) WHERE status = 'open';
"""

# Výchozí úlohy: všechny enabled=0, dokud je majitel nezapne.
# Snapshot/sync/health jsou read-only, report je jen lokální,
# cloud záloha nahrává ven (external) a revize podmínek/poplatků
# smí připravit podklady, ale rozhodnutí je majitele (owner_only).
DEFAULT_TASKS = (
    {
        "task_key": "daily_api_snapshot",
        "title": "Denní snapshot views/favorites z Etsy API (read-only)",
        "cadence": "daily", "run_at_time": "07:35",
        "weekday": None, "day_of_month": None,
        "action": "etsy_api_snapshot", "risk": "read_only",
        "description": "Jen čte čítače aktivních listingů a ukládá "
                       "denní snapshot; na Etsy nic nemění.",
    },
    {
        "task_key": "daily_etsy_sync",
        "title": "Denní synchronizace listingů z Etsy (read-only)",
        "cadence": "daily", "run_at_time": "07:45",
        "weekday": None, "day_of_month": None,
        "action": "etsy_sync", "risk": "read_only",
        "description": "Jen čte stav listingů z Etsy API a sladí "
                       "lokální evidenci; nic nepublikuje ani nemaže.",
    },
    {
        "task_key": "daily_listing_health",
        "title": "Denní kontrola zdraví listingů (lokální vyhodnocení)",
        "cadence": "daily", "run_at_time": "08:00",
        "weekday": None, "day_of_month": None,
        "action": "listing_health", "risk": "read_only",
        "description": "Vyhodnotí lokálně uložená data listingů; "
                       "problémy jen hlásí, sám je neopravuje.",
    },
    {
        "task_key": "weekly_cloud_backup",
        "title": "Týdenní šifrovaná cloud záloha (nahrání ven)",
        "cadence": "weekly", "run_at_time": "03:30",
        "weekday": 6, "day_of_month": None,
        "action": "cloud_backup", "risk": "external",
        "description": "Vytvoří zálohu a nahrává ji mimo notebook; "
                       "bez allow evaluátoru se nespustí.",
    },
    {
        "task_key": "weekly_report",
        "title": "Týdenní lokální report",
        "cadence": "weekly", "run_at_time": "08:15",
        "weekday": 0, "day_of_month": None,
        "action": "weekly_report", "risk": "local",
        "description": "Sestaví report jen lokálně; odeslání ven "
                       "není součástí úlohy a vyžadovalo by "
                       "samostatné schválení.",
    },
    {
        "task_key": "monthly_terms_fees_review",
        "title": "Měsíční revize podmínek a poplatků (rozhoduje majitel)",
        "cadence": "monthly", "run_at_time": "09:00",
        "weekday": None, "day_of_month": 1,
        "action": "terms_fees_review", "risk": "owner_only",
        "description": "Připraví podklady k podmínkám a poplatkům; "
                       "sazby ani podmínky sám nemění, změnu musí "
                       "potvrdit majitel.",
    },
)


class SchedulerTableMissingError(RuntimeError):
    """Tabulky scheduleru (migrace v15) v databázi chybí."""


class NeedsOwnerError(RuntimeError):
    """Handler signalizuje, že běh potřebuje rozhodnutí majitele."""


# ---------------------------------------------------------------------------
# Časy a řádky
# ---------------------------------------------------------------------------

def _parse_moment(value, label: str = "now") -> datetime:
    """Datetime/str/date na aware UTC; bez pásma se bere jako UTC."""
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment = datetime(value.year, value.month, value.day, tzinfo=UTC)
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00").replace(" ", "T", 1)
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise ValueError(
                f"{label} není platný ISO čas: {value!r}.") from None
    else:
        raise ValueError(f"{label} není platný ISO čas: {value!r}.")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _rows(conn: sqlite3.Connection, sql: str, params=()) -> list[dict]:
    cursor = conn.execute(sql, params)
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row, strict=True))
            for row in cursor.fetchall()]


def _require_tables(conn: sqlite3.Connection) -> None:
    present = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN "
        "('scheduled_tasks', 'scheduled_task_runs', 'watchdog_events')")}
    missing = sorted(
        {"scheduled_tasks", "scheduled_task_runs", "watchdog_events"}
        - present)
    if missing:
        raise SchedulerTableMissingError(
            f"Tabulky scheduleru chybí ({', '.join(missing)}); "
            "migrace v15 zatím neproběhla.")


def ensure_scheduler_tables(conn: sqlite3.Connection) -> None:
    """Vytvoří tabulky podle SCHEMA_V15_SCHEDULER_SQL (testy/lokálně).

    V produkci tabulky zakládá migrace v15 koordinátora; tahle
    funkce se sama od sebe nikde nevolá.
    """
    conn.executescript(SCHEMA_V15_SCHEDULER_SQL)
    conn.commit()


def _task_dict(row: Mapping) -> dict:
    task = dict(row)
    task["enabled"] = bool(task.get("enabled"))
    return task


def _fetch_task(conn, task_key: str) -> dict | None:
    rows = _rows(conn, "SELECT * FROM scheduled_tasks WHERE task_key = ?",
                 (task_key,))
    return _task_dict(rows[0]) if rows else None


def list_tasks(conn: sqlite3.Connection) -> list[dict]:
    """Všechny plánované úlohy v pořadí založení (enabled je bool)."""
    _require_tables(conn)
    return [_task_dict(row) for row in _rows(
        conn, "SELECT * FROM scheduled_tasks ORDER BY id")]


# ---------------------------------------------------------------------------
# Výpočet příštího běhu
# ---------------------------------------------------------------------------

def _parse_run_at_time(value) -> time:
    if isinstance(value, time):
        return value.replace(tzinfo=None)
    text = str(value or "").strip()
    parts = text.split(":")
    try:
        if len(parts) == 2:
            hour, minute, second = int(parts[0]), int(parts[1]), 0
        elif len(parts) == 3:
            hour, minute, second = (int(part) for part in parts)
        else:
            raise ValueError
        return time(hour, minute, second)
    except ValueError:
        raise ValueError(
            f"run_at_time musí být HH:MM[:SS], ne {value!r}.") from None


def _validate_plan(task: Mapping) -> tuple[str, time, int | None, int | None]:
    cadence = str(task.get("cadence") or "").strip().lower()
    if cadence not in CADENCES:
        raise ValueError(f"cadence musí být jedna z {CADENCES}, "
                         f"ne {task.get('cadence')!r}.")
    run_at = _parse_run_at_time(task.get("run_at_time") or "07:30")
    weekday = task.get("weekday")
    day_of_month = task.get("day_of_month")
    if cadence == "weekly" and (isinstance(weekday, bool)
                                 or not isinstance(weekday, int)
                                 or not 0 <= weekday <= 6):
        raise ValueError("Týdenní úloha potřebuje weekday 0-6 "
                         "(pondělí=0), ne "
                         f"{weekday!r}.")
    if cadence == "monthly" and (isinstance(day_of_month, bool)
                                  or not isinstance(day_of_month, int)
                                  or not 1 <= day_of_month <= 31):
        raise ValueError("Měsíční úloha potřebuje day_of_month "
                         f"1-31, ne {day_of_month!r}.")
    return cadence, run_at, weekday, day_of_month


def compute_next_run(task: Mapping, now=None, *,
                     timezone_name: str = DEFAULT_TIMEZONE) -> datetime:
    """Příští běh úlohy striktně po ``now`` jako aware UTC datetime.

    Plán se vykládá v ``timezone_name`` (výchozí Europe/Prague):
    denní úloha drží místní čas přes DST, týdenní drží ``weekday``
    a měsíční v kratším měsíci běží poslední den (31. -> 28./29.
    v únoru, v březnu zase 31.). Neexistující místní čas při jarním
    posunu (např. 02:30) se posune za mezeru, nejednoznačný podzimní
    čas bere první výskyt.
    """
    cadence, run_at, weekday, day_of_month = _validate_plan(task)
    moment = _parse_moment(now)
    zone = ZoneInfo(timezone_name)
    local_now = moment.astimezone(zone)

    def candidate(day: date) -> datetime:
        local = datetime(day.year, day.month, day.day,
                         run_at.hour, run_at.minute, run_at.second,
                         tzinfo=zone)
        return local.astimezone(UTC)

    if cadence == "daily":
        days = (local_now.date() + timedelta(days=offset)
                for offset in range(3))
    elif cadence == "weekly":
        days = (local_now.date() + timedelta(days=offset)
                for offset in range(8)
                if (local_now.date() + timedelta(days=offset)).weekday()
                == weekday)
    else:
        def month_days():
            year, month = local_now.year, local_now.month
            for _ in range(14):
                last = calendar.monthrange(year, month)[1]
                yield date(year, month, min(day_of_month, last))
                month += 1
                if month > 12:
                    year, month = year + 1, 1
        days = month_days()
    for day in days:
        result = candidate(day)
        if result > moment:
            return result
    raise ValueError("Příští běh se nepodařilo spočítat.")  # pragma: no cover


# ---------------------------------------------------------------------------
# Seed a zapínání úloh
# ---------------------------------------------------------------------------

def ensure_default_tasks(conn: sqlite3.Connection, now=None, *,
                         timezone_name: str = DEFAULT_TIMEZONE) -> dict:
    """Založí chybějící výchozí úlohy (všechny vypnuté), existující
    nechá beze změny, aby se nepřepsalo nastavení majitele.

    Vrací ``{"created": [task_key...], "existing": [...],
    "tasks": [všechny úlohy]}``.
    """
    _require_tables(conn)
    moment = _parse_moment(now)
    existing = {task["task_key"] for task in list_tasks(conn)}
    created = []
    with conn:
        for spec in DEFAULT_TASKS:
            if spec["task_key"] in existing:
                continue
            conn.execute(
                "INSERT INTO scheduled_tasks (task_key, title, cadence, "
                "enabled, run_at_time, weekday, day_of_month, action, "
                "risk, next_run_at, created_at, updated_at) "
                "VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)",
                (spec["task_key"], spec["title"], spec["cadence"],
                 spec["run_at_time"], spec["weekday"],
                 spec["day_of_month"], spec["action"], spec["risk"],
                 _iso(compute_next_run(spec, moment,
                                       timezone_name=timezone_name)),
                 _iso(moment), _iso(moment)))
            created.append(spec["task_key"])
    return {"created": created,
            "existing": sorted(existing
                               & {spec["task_key"]
                                  for spec in DEFAULT_TASKS}),
            "tasks": list_tasks(conn)}


def set_task_enabled(conn: sqlite3.Connection, task_key: str, enabled,
                     actor: str, now=None, *,
                     timezone_name: str = DEFAULT_TIMEZONE) -> dict:
    """Zapne/vypne úlohu; kdo smí volat, omezí koordinátor v MCP/GUI.

    ``actor`` je povinný jen jako evidence volajícího, není to
    autorizace. Zapnutí přepočítá ``next_run_at`` striktně po
    ``now``, aby se po zapnutí nespustila dávka zmeškaných běhů;
    vypnutí plán ponechá, ale úloha se plánovaně nespustí.
    """
    _require_tables(conn)
    actor_text = str(actor or "").strip()
    if not actor_text:
        raise ValueError("actor je povinný (evidence, kdo úlohu mění).")
    if enabled not in (True, False, 0, 1):
        raise ValueError(f"enabled musí být bool, ne {enabled!r}.")
    task = _fetch_task(conn, str(task_key or "").strip())
    if task is None:
        raise ValueError(f"Neznámá úloha {task_key!r}.")
    moment = _parse_moment(now)
    next_run_at = task["next_run_at"]
    if enabled:
        next_run_at = _iso(compute_next_run(
            task, moment, timezone_name=timezone_name))
    with conn:
        conn.execute(
            "UPDATE scheduled_tasks SET enabled = ?, next_run_at = ?, "
            "updated_at = ? WHERE task_key = ?",
            (1 if enabled else 0, next_run_at, _iso(moment),
             task["task_key"]))
    updated = _fetch_task(conn, task["task_key"])
    updated["actor"] = actor_text
    return updated


def due_tasks(conn: sqlite3.Connection, now=None) -> list[dict]:
    """Zapnuté úlohy splatné k ``now`` (vypnuté nikdy).

    Úloha bez ``next_run_at`` se bere jako splatná hned, aby zapnutá
    úloha tiše nestála; ``scheduled_for`` vrací plánovaný čas výskytu.
    """
    _require_tables(conn)
    moment = _parse_moment(now)
    due = []
    for task in list_tasks(conn):
        if not task["enabled"]:
            continue
        scheduled = (_parse_moment(task["next_run_at"], "next_run_at")
                     if task["next_run_at"] else moment)
        if scheduled <= moment:
            task["scheduled_for"] = _iso(scheduled)
            due.append((scheduled, task["id"], task))
    return [task for _, _, task in sorted(due, key=lambda x: (x[0], x[1]))]


# ---------------------------------------------------------------------------
# Spouštění úloh
# ---------------------------------------------------------------------------

def _run_dict(row: Mapping) -> dict:
    run = dict(row)
    try:
        run["result"] = json.loads(run.get("result_json") or "{}")
    except (TypeError, ValueError):
        run["result"] = {}
    return run


def _fetch_run(conn, *, run_id=None, idempotency_key=None) -> dict | None:
    if run_id is not None:
        rows = _rows(conn, "SELECT * FROM scheduled_task_runs WHERE id = ?",
                     (run_id,))
    else:
        rows = _rows(conn, "SELECT * FROM scheduled_task_runs "
                           "WHERE idempotency_key = ?",
                     (idempotency_key,))
    return _run_dict(rows[0]) if rows else None


def list_runs(conn: sqlite3.Connection, task_key: str | None = None, *,
              limit: int = 50) -> list[dict]:
    """Historie běhů od nejnovějšího (result je rozparsované JSON)."""
    _require_tables(conn)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError(f"limit musí být kladné celé číslo, ne {limit!r}.")
    sql = "SELECT * FROM scheduled_task_runs"
    params: list = []
    if task_key:
        sql += " WHERE task_key = ?"
        params.append(task_key)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    return [_run_dict(row) for row in _rows(conn, sql, params)]


def _notify(notifier, payload: dict) -> dict:
    """Zavolá notifier; chybu eviduje, nikdy nevyhodí."""
    if notifier is None:
        return {"status": "not_configured"}
    try:
        outcome = notifier(payload)
    except Exception as exc:  # noqa: BLE001 - notifikace nesmí shodit běh
        return {"status": "failed",
                "error": f"{type(exc).__name__}: {exc}"[:500]}
    if outcome is False:
        return {"status": "failed", "error": "notifier vrátil False"}
    return {"status": "sent"}


def _evaluate(task: Mapping, evaluator) -> tuple[bool, str]:
    """(allow, důvod). Externí/owner akce jsou fail-closed."""
    if task.get("risk") not in EXTERNAL_RISKS:
        return True, "read_only/local úloha evaluátor nepotřebuje"
    if evaluator is None:
        return False, ("externí/owner úloha bez evaluátoru; "
                       "potřeba rozhodnutí majitele")
    try:
        outcome = evaluator(dict(task))
    except Exception as exc:  # noqa: BLE001 - fail-closed
        return False, f"evaluátor selhal ({type(exc).__name__}: {exc})"
    if outcome is True or (isinstance(outcome, str)
                           and outcome.strip().lower()
                           in ("allow", "allowed", "approved")):
        return True, "evaluátor povolil"
    if isinstance(outcome, Mapping):
        reason = str(outcome.get("reason") or outcome.get("detail")
                     or "").strip()
        decision = str(outcome.get("decision")
                       or outcome.get("status") or "").strip().lower()
        if outcome.get("allow") is True \
                or outcome.get("allowed") is True \
                or decision in ("allow", "allowed", "approved"):
            return True, reason or "evaluátor povolil"
        return False, reason or "evaluátor nepovolil; potřeba majitel"
    return False, "evaluátor nepovolil; potřeba majitel"


def _handler_result(value) -> dict:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        result = dict(value)
    else:
        result = {"result": value}
    try:
        json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError):
        result = {"result_repr": repr(value)[:1000]}
    return result


def _retry_pending_run(conn, task: Mapping, max_attempts: int) -> dict | None:
    """Poslední selhaný běh čekající na retry právě na next_run_at."""
    rows = _rows(
        conn,
        "SELECT * FROM scheduled_task_runs WHERE task_key = ? "
        "AND status = 'failed' ORDER BY id DESC LIMIT 1",
        (task["task_key"],))
    if not rows:
        return None
    run = _run_dict(rows[0])
    result = run["result"]
    if not result.get("retry_pending") \
            or run["attempts"] >= max_attempts:
        return None
    next_retry = result.get("next_retry_at")
    # Retry se obnoví jen tehdy, když next_run_at pořád míří na něj;
    # přepočet plánu při zapnutí úlohy starý výskyt nahrazuje novým.
    if task.get("next_run_at") and next_retry and _iso(
            _parse_moment(task["next_run_at"], "next_run_at")) != _iso(
            _parse_moment(next_retry, "next_retry_at")):
        return None
    return run


def _execute(conn, task: dict, *, scheduled_for: datetime,
             idempotency_key: str, handlers, evaluator, now: datetime,
             notifier, timezone_name: str, max_attempts: int,
             manual: bool) -> dict:
    existing = _fetch_run(conn, idempotency_key=idempotency_key)
    if existing is not None and existing["task_key"] != task["task_key"]:
        raise ValueError(
            f"idempotency_key {idempotency_key!r} patří úloze "
            f"{existing['task_key']!r}, ne {task['task_key']!r}.")
    resume = None
    if existing is not None:
        result = existing["result"]
        if existing["status"] == "failed" and result.get("retry_pending") \
                and existing["attempts"] < max_attempts and not manual:
            resume = existing
        else:
            # Idempotence: stejný výskyt už doběhl (nebo běží), handler
            # se znovu nevolá. Plán se posune dál, pokud na něj pořád
            # míří, aby se tick neopakoval donekonečna.
            if not manual and existing["status"] != "running":
                _advance_schedule(conn, task, now, timezone_name)
            existing["executed"] = False
            existing["idempotent"] = True
            return existing

    if resume is not None:
        run_id = resume["id"]
        attempts_before = resume["attempts"]
        scheduled_for = _parse_moment(resume["scheduled_for"],
                                      "scheduled_for")
    else:
        attempts_before = 0
        with conn:
            cursor = conn.execute(
                "INSERT INTO scheduled_task_runs (task_id, task_key, "
                "scheduled_for, status, attempts, started_at, "
                "idempotency_key, created_at) "
                "VALUES (?, ?, ?, 'running', 0, ?, ?, ?)",
                (task["id"], task["task_key"], _iso(scheduled_for),
                 _iso(now), idempotency_key, _iso(now)))
            run_id = cursor.lastrowid

    context = dict(task)
    context.update({"scheduled_for": _iso(scheduled_for),
                    "idempotency_key": idempotency_key,
                    "attempt": attempts_before + 1,
                    "manual": manual})

    allow, reason = _evaluate(context, evaluator)
    handler = None
    if allow:
        handlers = handlers or {}
        handler = handlers.get(task["task_key"]) \
            or handlers.get(task["action"])

    status: str
    error: str | None = None
    handler_result: dict = {}
    attempts = attempts_before
    if not allow:
        status, error = "needs_owner", reason
    elif handler is None:
        status = "failed"
        error = (f"chybí handler pro úlohu {task['task_key']!r} "
                 f"(action {task['action']!r})")
    else:
        attempts = attempts_before + 1
        with conn:
            conn.execute(
                "UPDATE scheduled_task_runs SET status = 'running', "
                "attempts = ?, started_at = ?, finished_at = NULL, "
                "error_message = NULL WHERE id = ?",
                (attempts, _iso(now), run_id))
        context["attempt"] = attempts
        try:
            value = handler(context)
        except NeedsOwnerError as exc:
            status = "needs_owner"
            error = str(exc) or "handler potřebuje rozhodnutí majitele"
        except Exception as exc:  # noqa: BLE001 - evidovat, ne shodit tick
            status = "failed"
            error = f"{type(exc).__name__}: {exc}"[:1000]
        else:
            handler_result = _handler_result(value)
            declared = str(handler_result.get("status") or "").lower()
            if declared in ("needs_owner", "skipped"):
                status = declared
                error = str(handler_result.get("reason")
                            or handler_result.get("detail")
                            or declared)
            else:
                status = "completed"

    retry_pending = bool(status == "failed" and not manual
                         and attempts > 0 and attempts < max_attempts)
    backoff = RETRY_BACKOFF_SECONDS[min(attempts, len(
        RETRY_BACKOFF_SECONDS)) - 1] if retry_pending else None
    next_retry_at = now + timedelta(seconds=backoff) if retry_pending \
        else None
    result = {"handler_result": handler_result,
              "evaluator": {"allow": allow, "reason": reason},
              "manual": manual,
              "retry_pending": retry_pending,
              "backoff_seconds": backoff,
              "next_retry_at": _iso(next_retry_at) if next_retry_at
              else None,
              "notification": {"status": "not_required"}}
    if manual:
        next_run_at = task["next_run_at"]
    elif retry_pending:
        next_run_at = _iso(next_retry_at)
    else:
        next_run_at = _iso(compute_next_run(
            task, max(now, scheduled_for), timezone_name=timezone_name))
    with conn:
        conn.execute(
            "UPDATE scheduled_task_runs SET status = ?, attempts = ?, "
            "finished_at = ?, error_message = ?, result_json = ? "
            "WHERE id = ?",
            (status, attempts, _iso(now), error,
             json.dumps(result, ensure_ascii=False), run_id))
        conn.execute(
            "UPDATE scheduled_tasks SET last_run_at = ?, "
            "last_status = ?, last_error = ?, next_run_at = ?, "
            "updated_at = ? WHERE id = ?",
            (_iso(now), status,
             error if status in ("failed", "needs_owner") else None,
             next_run_at, _iso(now), task["id"]))

    # Notifikace jen finální selhání a needs_owner; mezilehlý pokus
    # s naplánovaným retry, completed ani skipped neruší.
    if status == "needs_owner" or (status == "failed"
                                   and not retry_pending):
        notification = _notify(notifier, {
            "type": "scheduled_task",
            "severity": "critical" if status == "failed" else "warn",
            "task_key": task["task_key"], "title": task["title"],
            "status": status, "scheduled_for": _iso(scheduled_for),
            "attempts": attempts, "error": error, "run_id": run_id,
            "manual": manual})
        result["notification"] = notification
        with conn:
            conn.execute(
                "UPDATE scheduled_task_runs SET result_json = ? "
                "WHERE id = ?",
                (json.dumps(result, ensure_ascii=False), run_id))

    run = _fetch_run(conn, run_id=run_id)
    run["executed"] = True
    run["idempotent"] = False
    run["next_run_at"] = next_run_at
    return run


def _advance_schedule(conn, task: Mapping, now: datetime,
                      timezone_name: str) -> None:
    """Posune next_run_at za už evidovaný výskyt (idempotentní tick)."""
    current = task.get("next_run_at")
    if current and _parse_moment(current, "next_run_at") > now:
        return
    with conn:
        conn.execute(
            "UPDATE scheduled_tasks SET next_run_at = ?, updated_at = ? "
            "WHERE id = ?",
            (_iso(compute_next_run(task, now,
                                   timezone_name=timezone_name)),
             _iso(now), task["id"]))


def _validate_max_attempts(max_attempts) -> int:
    if isinstance(max_attempts, bool) \
            or not isinstance(max_attempts, int) \
            or not 1 <= max_attempts <= MAX_ATTEMPTS:
        raise ValueError(f"max_attempts musí být 1-{MAX_ATTEMPTS}, "
                         f"ne {max_attempts!r}.")
    return max_attempts


def run_due_tasks(conn: sqlite3.Connection, handlers, evaluator=None,
                  now=None, notifier=None, *,
                  timezone_name: str = DEFAULT_TIMEZONE,
                  max_attempts: int = MAX_ATTEMPTS) -> dict:
    """Jeden tick: spustí splatné zapnuté úlohy přes dodané handlery.

    Idempotence je podle ``task_key + scheduled_for``; vypnuté úlohy
    se přeskočí bez záznamu běhu, externí bez allow evaluátoru
    skončí ``needs_owner`` bez volání handleru. Vrací souhrn
    ``{"now", "due", "skipped_disabled", "counts", "results"}``.
    """
    _require_tables(conn)
    max_attempts = _validate_max_attempts(max_attempts)
    moment = _parse_moment(now)
    due = due_tasks(conn, moment)
    skipped_disabled = sum(
        1 for task in list_tasks(conn)
        if not task["enabled"] and task["next_run_at"]
        and _parse_moment(task["next_run_at"], "next_run_at") <= moment)
    results = []
    for task in due:
        retry = _retry_pending_run(conn, task, max_attempts)
        if retry is not None:
            scheduled_for = _parse_moment(retry["scheduled_for"],
                                          "scheduled_for")
            idempotency_key = retry["idempotency_key"]
        else:
            scheduled_for = _parse_moment(task["scheduled_for"],
                                          "scheduled_for")
            idempotency_key = f"{task['task_key']}:{_iso(scheduled_for)}"
        results.append(_execute(
            conn, task, scheduled_for=scheduled_for,
            idempotency_key=idempotency_key, handlers=handlers,
            evaluator=evaluator, now=moment, notifier=notifier,
            timezone_name=timezone_name, max_attempts=max_attempts,
            manual=False))
    counts: dict[str, int] = {}
    for run in results:
        counts[run["status"]] = counts.get(run["status"], 0) + 1
    return {"now": _iso(moment), "due": len(due),
            "skipped_disabled": skipped_disabled,
            "counts": counts, "results": results}


def run_task_now(conn: sqlite3.Connection, task_key: str, handlers,
                 evaluator=None, now=None, idempotency_key: str = "",
                 notifier=None, *,
                 timezone_name: str = DEFAULT_TIMEZONE) -> dict:
    """Ruční spuštění jedné úlohy (pro MCP run-now / GUI).

    Respektuje evaluátor pro externí/owner úlohy, ale ne ``enabled``
    (explicitní ruční akce; kdo ji smí vyvolat, hlídá koordinátor).
    Plán ``next_run_at`` se nemění a běh se automaticky neopakuje.
    Stejný ``idempotency_key`` vrátí původní běh bez nového volání
    handleru; bez klíče se odvodí z času spuštění.
    """
    _require_tables(conn)
    task = _fetch_task(conn, str(task_key or "").strip())
    if task is None:
        raise ValueError(f"Neznámá úloha {task_key!r}.")
    moment = _parse_moment(now)
    key = str(idempotency_key or "").strip() \
        or f"{task['task_key']}:manual:{_iso(moment)}"
    return _execute(
        conn, task, scheduled_for=moment, idempotency_key=key,
        handlers=handlers, evaluator=evaluator, now=moment,
        notifier=notifier, timezone_name=timezone_name,
        max_attempts=MAX_ATTEMPTS, manual=True)


# ---------------------------------------------------------------------------
# Watchdog
# ---------------------------------------------------------------------------

_GIB = 1024 ** 3
_SEVERITY_RANK = {"ok": 0, "warn": 1, "critical": 2}


def _check(check_key: str, severity: str, detail: str, **metrics) -> dict:
    result = {"check_key": check_key, "severity": severity,
              "detail": detail}
    result.update(metrics)
    return result


def _pending_approvals(conn, supplied) -> list[dict] | None:
    """Čekající schválení z parametru, jinak z tabulky approvals.

    ``None`` znamená „nevíme“ (tabulka/sloupec chybí) a kontrola se
    vůbec nevydá, aby record_watchdog omylem neuzavřel otevřenou
    událost jen proto, že vstup chyběl.
    """
    if supplied is not None:
        return [dict(item) if isinstance(item, Mapping)
                else {"created_at": item} for item in supplied]
    if conn is None:
        return None
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name = 'approvals'")}
    if not tables:
        return None
    columns = {row[1] for row in conn.execute("PRAGMA table_info(approvals)")}
    if not {"decision", "created_at"} <= columns:
        return None
    return _rows(conn, "SELECT * FROM approvals WHERE decision = 'pending'")


def watchdog_checks(conn=None, now=None, *, disk_free_bytes=None,
                    jobs=None, token_expires_at=None, services=None,
                    last_backup_at=None, pending_approvals=None,
                    thresholds: Mapping | None = None,
                    disk_warn_bytes: int = 5 * _GIB,
                    disk_critical_bytes: int = 1 * _GIB,
                    stuck_job_warn_seconds: int = 2 * 3600,
                    stuck_job_critical_seconds: int = 24 * 3600,
                    token_warn_days: float = 7,
                    token_critical_days: float = 1,
                    pending_approval_warn_hours: float = 48,
                    pending_approval_critical_hours: float = 7 * 24,
                    backup_warn_days: float = 7,
                    backup_critical_days: float = 30) -> list[dict]:
    """Čisté vyhodnocení watchdog kontrol z dodaných vstupů.

    Vydá kontrolu jen pro dodaný vstup (``disk_free_bytes``,
    ``jobs``, ``token_expires_at``, ``services`` po jedné službě,
    ``last_backup_at``); čekající schválení vezme z parametru
    ``pending_approvals``, jinak z tabulky ``approvals``, pokud
    existuje. ``last_backup_at=False``/``""`` znamená „žádná záloha
    není“ (critical), ``None`` znamená „nevíme“ a kontrola se
    nevydá. Prahy jdou přepsat parametry nebo dict ``thresholds``
    se stejnými jmény. Nic nezapisuje a nic nevolá ven.
    """
    limits = {
        "disk_warn_bytes": disk_warn_bytes,
        "disk_critical_bytes": disk_critical_bytes,
        "stuck_job_warn_seconds": stuck_job_warn_seconds,
        "stuck_job_critical_seconds": stuck_job_critical_seconds,
        "token_warn_days": token_warn_days,
        "token_critical_days": token_critical_days,
        "pending_approval_warn_hours": pending_approval_warn_hours,
        "pending_approval_critical_hours":
            pending_approval_critical_hours,
        "backup_warn_days": backup_warn_days,
        "backup_critical_days": backup_critical_days,
    }
    for name, value in dict(thresholds or {}).items():
        if name not in limits:
            raise ValueError(f"Neznámý práh watchdogu {name!r}.")
        limits[name] = value
    moment = _parse_moment(now)
    checks: list[dict] = []

    if disk_free_bytes is not None:
        if isinstance(disk_free_bytes, bool) \
                or not isinstance(disk_free_bytes, (int, float)) \
                or disk_free_bytes < 0:
            raise ValueError("disk_free_bytes musí být nezáporné číslo, "
                             f"ne {disk_free_bytes!r}.")
        free_gib = disk_free_bytes / _GIB
        if disk_free_bytes < limits["disk_critical_bytes"]:
            severity = "critical"
        elif disk_free_bytes < limits["disk_warn_bytes"]:
            severity = "warn"
        else:
            severity = "ok"
        checks.append(_check(
            "disk_free", severity,
            f"volné místo na disku {free_gib:.2f} GiB",
            disk_free_bytes=int(disk_free_bytes)))

    if jobs is not None:
        stuck = []
        worst_age = 0.0
        for job in jobs:
            if not isinstance(job, Mapping):
                continue
            status = str(job.get("status") or "").strip().lower()
            if status not in ("running", "in_progress", "pending",
                              "queued"):
                continue
            started = job.get("started_at") or job.get("updated_at") \
                or job.get("created_at")
            if not started:
                continue
            age = (moment - _parse_moment(started, "job started_at")
                   ).total_seconds()
            if age > limits["stuck_job_warn_seconds"]:
                stuck.append(job.get("id", job.get("job_id",
                                                   job.get("key", "?"))))
                worst_age = max(worst_age, age)
        if stuck and worst_age > limits["stuck_job_critical_seconds"]:
            severity = "critical"
        elif stuck:
            severity = "warn"
        else:
            severity = "ok"
        checks.append(_check(
            "stuck_jobs", severity,
            (f"zaseklé úlohy {stuck[:10]}; nejstarší běží "
             f"{worst_age / 3600:.1f} h" if stuck
             else "žádná zaseklá úloha"),
            stuck_job_ids=stuck, oldest_age_seconds=int(worst_age)))

    if token_expires_at is not None:
        expires = _parse_moment(token_expires_at, "token_expires_at")
        remaining_days = (expires - moment).total_seconds() / 86400
        if remaining_days <= limits["token_critical_days"]:
            severity = "critical"
        elif remaining_days <= limits["token_warn_days"]:
            severity = "warn"
        else:
            severity = "ok"
        detail = (f"token vypršel před {-remaining_days:.1f} dny"
                  if remaining_days < 0 else
                  f"token vyprší za {remaining_days:.1f} dne "
                  f"({_iso(expires)})")
        checks.append(_check("token_expiry", severity, detail,
                             expires_at=_iso(expires),
                             remaining_days=round(remaining_days, 3)))

    if services is not None:
        items = services.items() if isinstance(services, Mapping) \
            else ((item.get("name"), item) for item in services
                  if isinstance(item, Mapping))
        for name, value in items:
            if not name:
                continue
            raw = value.get("status", value.get("ok")) \
                if isinstance(value, Mapping) else value
            if raw is True or (isinstance(raw, str) and raw.strip().lower()
                               in ("ok", "up", "healthy", "running",
                                   "active")):
                severity, detail = "ok", f"služba {name} běží"
            elif raw is False or (isinstance(raw, str)
                                  and raw.strip().lower()
                                  in ("down", "failed", "error",
                                      "stopped", "inactive")):
                severity, detail = "critical", f"služba {name} neběží"
            else:
                severity = "warn"
                detail = f"stav služby {name} je neznámý ({raw!r})"
            checks.append(_check(f"service:{name}", severity, detail,
                                 service=str(name)))

    approvals = _pending_approvals(conn, pending_approvals)
    if approvals is not None:
        ages_hours = []
        for item in approvals:
            created = item.get("created_at")
            if created:
                ages_hours.append(
                    (moment - _parse_moment(created, "approval created_at")
                     ).total_seconds() / 3600)
        oldest = max(ages_hours, default=0.0)
        if oldest > limits["pending_approval_critical_hours"]:
            severity = "critical"
        elif oldest > limits["pending_approval_warn_hours"]:
            severity = "warn"
        else:
            severity = "ok"
        checks.append(_check(
            "pending_approvals", severity,
            (f"{len(approvals)} čekajících schválení, nejstarší "
             f"{oldest:.1f} h" if approvals
             else "žádné čekající schválení"),
            pending_count=len(approvals),
            oldest_age_hours=round(oldest, 3)))

    if last_backup_at is not None:
        if last_backup_at is False or last_backup_at == "":
            checks.append(_check("backup_age", "critical",
                                 "žádná záloha není evidovaná",
                                 last_backup_at=None))
        else:
            backup_at = _parse_moment(last_backup_at, "last_backup_at")
            age_days = (moment - backup_at).total_seconds() / 86400
            if age_days < 0:
                severity = "warn"
                detail = (f"poslední záloha je v budoucnosti "
                          f"({_iso(backup_at)}); zkontrolovat hodiny")
            elif age_days > limits["backup_critical_days"]:
                severity, detail = "critical", \
                    f"poslední záloha před {age_days:.1f} dny"
            elif age_days > limits["backup_warn_days"]:
                severity, detail = "warn", \
                    f"poslední záloha před {age_days:.1f} dny"
            else:
                severity, detail = "ok", \
                    f"poslední záloha před {age_days:.1f} dny"
            checks.append(_check("backup_age", severity, detail,
                                 last_backup_at=_iso(backup_at),
                                 age_days=round(age_days, 3)))
    return checks


def _event_dict(row: Mapping) -> dict:
    return dict(row)


def list_watchdog_events(conn: sqlite3.Connection,
                         status: str | None = None, *,
                         limit: int = 100) -> list[dict]:
    """Watchdog události od nejnovější; status open/resolved/None."""
    _require_tables(conn)
    if status is not None and status not in ("open", "resolved"):
        raise ValueError(f"status musí být open/resolved, ne {status!r}.")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError(f"limit musí být kladné celé číslo, ne {limit!r}.")
    sql = "SELECT * FROM watchdog_events"
    params: list = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    return [_event_dict(row) for row in _rows(conn, sql, params)]


def record_watchdog(conn: sqlite3.Connection, checks: Iterable[Mapping],
                    notifier=None, now=None) -> dict:
    """Zapíše výsledky kontrol do watchdog_events s deduplikací.

    Otevřená událost je nejvýše jedna na ``check_key``. ``ok``
    otevřenou událost uzavře (resolved) a bez otevřené nic
    nezakládá; kontrola, která ve vstupu chybí, se neuzavírá.
    Notifikace chodí jen pro novou ``warn``/``critical`` událost
    nebo zhoršení severity, ne opakovaně při stejném stavu (výjimka:
    předchozí notifikace prokazatelně selhala/chyběla a teď je
    notifier k dispozici). Chyba notifikace se eviduje v
    ``notification_status`` a zápis neshodí.
    """
    _require_tables(conn)
    moment = _parse_moment(now)
    # Duplicitní check_key ve vstupu: vyhrává horší severity.
    deduped: dict[str, dict] = {}
    for raw in checks:
        if not isinstance(raw, Mapping):
            # ValueError záměrně, stejně jako ostatní validace vstupu.
            raise ValueError(  # noqa: TRY004
                f"Kontrola musí být mapping, ne {raw!r}.")
        check_key = str(raw.get("check_key") or "").strip()
        severity = str(raw.get("severity") or "").strip().lower()
        if not check_key or severity not in SEVERITIES:
            raise ValueError("Kontrola potřebuje check_key a severity "
                             f"ok/warn/critical, ne {dict(raw)!r}.")
        item = {"check_key": check_key, "severity": severity,
                "detail": str(raw.get("detail") or "")}
        previous = deduped.get(check_key)
        if previous is None or _SEVERITY_RANK[severity] \
                >= _SEVERITY_RANK[previous["severity"]]:
            deduped[check_key] = item

    events = []
    counts = {"created": 0, "updated": 0, "resolved": 0, "ok": 0,
              "notified": 0}
    for item in deduped.values():
        rows = _rows(conn, "SELECT * FROM watchdog_events "
                           "WHERE check_key = ? AND status = 'open'",
                     (item["check_key"],))
        open_event = rows[0] if rows else None
        if item["severity"] == "ok":
            if open_event is None:
                counts["ok"] += 1
                events.append({**item, "action": "ok", "event_id": None,
                               "notified": False})
                continue
            with conn:
                conn.execute(
                    "UPDATE watchdog_events SET severity = 'ok', "
                    "status = 'resolved', detail = ?, last_seen_at = ?, "
                    "resolved_at = ?, updated_at = ? WHERE id = ?",
                    (item["detail"], _iso(moment), _iso(moment),
                     _iso(moment), open_event["id"]))
            counts["resolved"] += 1
            events.append({**item, "action": "resolved",
                           "event_id": open_event["id"],
                           "notified": False})
            continue

        worsened = open_event is not None and _SEVERITY_RANK[
            item["severity"]] > _SEVERITY_RANK[open_event["severity"]]
        previous_notification = str(
            open_event["notification_status"]) if open_event else ""
        retry_notification = open_event is not None and notifier is not None \
            and (previous_notification.startswith("failed")
                 or previous_notification == "not_configured")
        should_notify = open_event is None or worsened \
            or retry_notification
        if open_event is None:
            with conn:
                cursor = conn.execute(
                    "INSERT INTO watchdog_events (check_key, severity, "
                    "status, detail, first_seen_at, last_seen_at, "
                    "notification_status, created_at, updated_at) "
                    "VALUES (?, ?, 'open', ?, ?, ?, 'not_required', ?, ?)",
                    (item["check_key"], item["severity"], item["detail"],
                     _iso(moment), _iso(moment), _iso(moment),
                     _iso(moment)))
                event_id = cursor.lastrowid
            action = "created"
            counts["created"] += 1
            first_seen_at = _iso(moment)
        else:
            event_id = open_event["id"]
            first_seen_at = open_event["first_seen_at"]
            with conn:
                conn.execute(
                    "UPDATE watchdog_events SET severity = ?, detail = ?, "
                    "last_seen_at = ?, updated_at = ? WHERE id = ?",
                    (item["severity"], item["detail"], _iso(moment),
                     _iso(moment), event_id))
            action = "updated"
            counts["updated"] += 1

        notification = {"status": "not_required"}
        if should_notify:
            notification = _notify(notifier, {
                "type": "watchdog", "check_key": item["check_key"],
                "severity": item["severity"], "detail": item["detail"],
                "event_id": event_id, "first_seen_at": first_seen_at,
                "last_seen_at": _iso(moment)})
            if notification["status"] == "sent":
                counts["notified"] += 1
            status_text = notification["status"]
            if notification.get("error"):
                status_text = f"failed: {notification['error']}"[:500]
            with conn:
                conn.execute(
                    "UPDATE watchdog_events SET notification_status = ?, "
                    "updated_at = ? WHERE id = ?",
                    (status_text, _iso(moment), event_id))
        events.append({**item, "action": action, "event_id": event_id,
                       "notified": notification["status"] == "sent",
                       "notification": notification})
    return {"recorded_at": _iso(moment), "counts": counts,
            "events": events}
