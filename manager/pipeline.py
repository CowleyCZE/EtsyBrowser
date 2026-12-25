"""Odolná pipeline výroby produktu od výzkumu po analytiku (bod 136).

Modul je pouze stavový automat nad tabulkami ``pipeline_runs`` a
``pipeline_steps`` (návrh migrace v15 je v :data:`SCHEMA_V15_PIPELINE_SQL`;
samotnou migraci do ``manager.db`` přidává koordinátor). Modul
**neduplikuje žádnou Etsy ani výrobní logiku** a sám nevolá síť, Etsy,
generování ani nahrávání souborů: skutečnou práci dělají handlery, které
koordinátor napojí na existující backend funkce.

Kroky běží vždy v pořadí :data:`STEP_KEYS`::

    research → idea → prompt → generation → qc_selection → composition
    → mockups → archive_delivery → listing_copy → license → draft
    → publish → sync → snapshot_analytics

Napojení handlerů::

    registry = HandlerRegistry()
    registry.register("research", research_handler)   # existující backend

    @registry.register("idea")
    def idea_handler(payload): ...

    run = create_run(conn, {"theme": "Japandi"}, sku="SP-…",
                     idempotency_key="japandi-2026-12-25")
    run = advance_run(conn, run["id"], registry, evaluator=evaluator)

Handler dostane jeden dict ``{"run": …, "step": …, "context": …}``
(run/step jsou snapshoty řádků včetně parsovaného ``context`` /
``input`` / ``output``) a vrátí:

- dict s výstupem (uloží se sanitizovaný do ``output_json`` včetně
  SHA-256 hashe kanonického JSONu), volitelně
  ``{"context": {...}}`` pro checkpoint merge do kontextu běhu
  (mělký merge; platné ``product_id``/``idea_id`` v kontextu se
  promítnou i do sloupců běhu, ``sku``/``title`` jen pokud jsou prázdné),
- ``{"status": "needs_owner", "reasons": [...]}``, případně vyhodí
  :class:`PipelineNeedsOwner` – běh se zastaví ve stavu ``needs_owner``,
- ``{"status": "skipped", ...}`` – krok se přeskočí a pokračuje se dál,
- nebo vyhodí :class:`PipelineRetryableError` (opakování s exponenciálním
  backoffem a stropem, po ``max_attempts`` pokusech ``dead_letter``),
  resp. :class:`PipelineFatalError` (krok ``dead_letter``, běh
  ``failed``). Jiná výjimka handleru se bere jako retryable a její
  zpráva se před uložením sanitizuje.

Externí kroky :data:`EXTERNAL_STEP_KEYS` (``generation``,
``archive_delivery``, ``draft``, ``publish``) jsou fail-closed: bez
evaluatoru se nikdy nespustí a skončí ``needs_owner``. Evaluator se volá
před spuštěním handleru jako ``evaluator(action, context, run, step)``,
kde ``action`` je ``step_key``. Povolení musí být výslovné: ``True``,
``"allow"``/``"approved"``/``"ok"``, ``{"allowed": True}`` nebo
``{"status": "allow"}``. ``False``/``"deny"``/``{"allowed": False}``
znamená zamítnutí, ``"needs_owner"``/``{"status": "needs_owner",
"reasons": [...]}`` čekání na majitele; výjimka evaluatoru i
nerozpoznaná návratová hodnota (včetně ``None``) znamenají
``needs_owner`` a handler se nespustí. Lokální/read-only kroky evaluator
nepotřebují. Chybějící handler je také ``needs_owner``
(``handler_missing``), ne tiché přeskočení.

Resume a zrušení:

- dokončené/přeskočené kroky se nikdy neopakují,
- krok ponechaný ve stavu ``running`` (restart uprostřed handleru) se
  při dalším :func:`advance_run` vrátí do ``pending`` a v témže volání
  se znovu spustí; spotřebovaný pokus se počítá (``attempts`` je počet
  spuštění handleru), při vyčerpání pokusů skončí ``dead_letter``,
- ``needs_owner``/``dead_letter``/``failed`` běh se sám nerozběhne –
  pokračování je výslovné :func:`retry_run` a teprve pak
  :func:`advance_run` (s evaluatorem, pokud jde o externí krok),
- :func:`cancel_run` je terminální; advance zrušeného běhu nic
  nespustí a zrušení během handleru se respektuje při zápisu výsledku.

Sémantika je at-least-once: pád po externím vedlejším účinku handleru,
ale před checkpointem, krok zopakuje. Handlery proto musí být
idempotentní (např. klíč odvozený z ``run["id"]`` + ``step_key`` nebo
z kontextu). Předpokládá se jeden worker na běh; souběžné
``advance_run`` téhož běhu koordinátor nesmí spouštět.

Každý přechod stavu (vytvoření, start kroku, výsledek, brána, zrušení,
retry) běží v samostatné transakci přes SAVEPOINT a aktualizuje
``updated_at``; handler i evaluator se volají mimo transakci, aby
nedržely zámek DB. Pokud volající už má otevřenou transakci, savepoint
se do ní vnoří a modul ji sám necommituje.

Do DB se nikdy neukládají tajemství: kontext, vstupy, výstupy, důvody i
chybové zprávy se sanitizují (secret-like klíče se redigují, tokeny
v textu také) a omezují (řetězce, hloubka, počet položek i celková
velikost). Kontext je checkpoint metadata, ne úložiště souborů – velké
artefakty patří do skladu/DB a do kontextu jen jejich reference.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

__all__ = [
    "EXTERNAL_STEP_KEYS",
    "LOCAL_STEP_KEYS",
    "RUN_STATUSES",
    "SCHEMA_V15_PIPELINE_SQL",
    "STEP_KEYS",
    "STEP_STATUSES",
    "HandlerRegistry",
    "PipelineError",
    "PipelineFatalError",
    "PipelineNeedsOwner",
    "PipelineNotFoundError",
    "PipelineRetryableError",
    "PipelineStateError",
    "advance_run",
    "cancel_run",
    "create_handler_registry",
    "create_run",
    "default_handlers",
    "get_run",
    "list_runs",
    "register_handler",
    "retry_run",
    "sanitize_context",
]

STEP_KEYS: tuple[str, ...] = (
    "research",
    "idea",
    "prompt",
    "generation",
    "qc_selection",
    "composition",
    "mockups",
    "archive_delivery",
    "listing_copy",
    "license",
    "draft",
    "publish",
    "sync",
    "snapshot_analytics",
)

# Kroky s externím/nevratným vedlejším účinkem: bez výslovného povolení
# evaluatoru se nikdy nespustí (fail-closed, needs_owner).
EXTERNAL_STEP_KEYS = frozenset(
    {"generation", "archive_delivery", "draft", "publish"})
LOCAL_STEP_KEYS: tuple[str, ...] = tuple(
    key for key in STEP_KEYS if key not in EXTERNAL_STEP_KEYS)

RUN_STATUSES = frozenset({
    "pending", "running", "needs_owner", "dead_letter",
    "completed", "cancelled", "failed",
})
STEP_STATUSES = frozenset({
    "pending", "running", "completed", "needs_owner",
    "dead_letter", "cancelled", "skipped",
})

_STEP_KEYS_SQL = ", ".join(f"'{key}'" for key in STEP_KEYS)

# Návrh migrace v15 pro koordinátora (manager.db). product_id/idea_id
# záměrně bez REFERENCES: běh může vzniknout dřív než produkt a schéma
# má jít použít i samostatně; vazbu hlídá aplikace. Jediný FK je
# pipeline_steps.run_id → pipeline_runs.id.
SCHEMA_V15_PIPELINE_SQL = f"""
CREATE TABLE IF NOT EXISTS pipeline_runs (
    id INTEGER PRIMARY KEY,
    product_id INTEGER CHECK (product_id IS NULL OR product_id > 0),
    idea_id INTEGER CHECK (idea_id IS NULL OR idea_id > 0),
    sku TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
        'pending', 'running', 'needs_owner', 'dead_letter',
        'completed', 'cancelled', 'failed')),
    current_step TEXT CHECK (current_step IS NULL OR current_step IN (
        {_STEP_KEYS_SQL})),
    context_json TEXT NOT NULL DEFAULT '{{}}',
    idempotency_key TEXT UNIQUE,
    created_by TEXT NOT NULL DEFAULT 'muse',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    completed_at TEXT,
    cancelled_at TEXT,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_pipeline_runs_status_updated
    ON pipeline_runs(status, updated_at);
CREATE INDEX IF NOT EXISTS idx_pipeline_runs_product
    ON pipeline_runs(product_id);
CREATE INDEX IF NOT EXISTS idx_pipeline_runs_idea
    ON pipeline_runs(idea_id);
CREATE INDEX IF NOT EXISTS idx_pipeline_runs_sku
    ON pipeline_runs(sku);
CREATE TABLE IF NOT EXISTS pipeline_steps (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES pipeline_runs(id)
        ON DELETE CASCADE,
    step_key TEXT NOT NULL CHECK (step_key IN ({_STEP_KEYS_SQL})),
    position INTEGER NOT NULL CHECK (position >= 1),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
        'pending', 'running', 'completed', 'needs_owner',
        'dead_letter', 'cancelled', 'skipped')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
    next_retry_at TEXT,
    input_json TEXT,
    input_hash TEXT,
    output_json TEXT,
    output_hash TEXT,
    error_code TEXT,
    error_message TEXT,
    started_at TEXT,
    completed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (run_id, step_key),
    UNIQUE (run_id, position)
);
CREATE INDEX IF NOT EXISTS idx_pipeline_steps_run_position
    ON pipeline_steps(run_id, position);
CREATE INDEX IF NOT EXISTS idx_pipeline_steps_status_retry
    ON pipeline_steps(status, next_retry_at);
"""

# Limity sanitizace: kontext/výstup je checkpoint, ne úložiště.
_MAX_STRING = 2000
_MAX_KEY = 200
_MAX_ITEMS = 100
_MAX_DEPTH = 8
_MAX_NODES = 2000
_MAX_TOTAL_CHARS = 32768
_MAX_ERROR = 1000
_MAX_REASON = 500
_MAX_REASONS = 20
_REDACTED = "[redacted]"
_TRUNCATED = "[truncated]"


class PipelineError(Exception):
    """Základní chyba pipeline."""


class PipelineNotFoundError(PipelineError, LookupError):
    """Běh s daným id neexistuje."""


class PipelineStateError(PipelineError, ValueError):
    """Požadovaný přechod není z aktuálního stavu povolený."""


def _clean_reasons(reasons) -> list[str]:
    if reasons is None:
        return []
    if isinstance(reasons, str):
        reasons = [reasons]
    cleaned = []
    for reason in list(reasons)[:_MAX_REASONS]:
        text = _sanitize_text(reason, _MAX_REASON)
        if text:
            cleaned.append(text)
    return cleaned


class PipelineNeedsOwner(PipelineError):
    """Handler/evaluator vyžaduje rozhodnutí majitele; běh se zastaví."""

    def __init__(self, reasons=None, message: str = ""):
        self.reasons = _clean_reasons(reasons)
        if message and message not in self.reasons:
            self.reasons = _clean_reasons([message, *self.reasons])
        super().__init__(
            "; ".join(self.reasons) or "Vyžaduje rozhodnutí majitele.")


class PipelineRetryableError(PipelineError):
    """Přechodná chyba handleru; krok se zopakuje s backoffem."""

    def __init__(self, message: str = "", *, code: str = "retryable_error",
                 retry_after_seconds: float | None = None):
        self.code = _sanitize_text(code, 100) or "retryable_error"
        self.retry_after_seconds = retry_after_seconds
        super().__init__(
            _sanitize_text(message, _MAX_ERROR) or "Přechodná chyba kroku.")


class PipelineFatalError(PipelineError):
    """Neopakovatelná chyba handleru; krok dead_letter, běh failed."""

    def __init__(self, message: str = "", *, code: str = "fatal_error"):
        self.code = _sanitize_text(code, 100) or "fatal_error"
        super().__init__(
            _sanitize_text(message, _MAX_ERROR) or "Fatální chyba kroku.")


# ---------------------------------------------------------------------------
# Sanitizace a hashování
# ---------------------------------------------------------------------------

_SECRET_PARTS = frozenset({
    "token", "secret", "password", "passwd", "credential", "credentials",
    "authorization", "cookie", "session", "bearer", "auth",
    "apikey", "accesstoken", "refreshtoken", "privatekey", "secretkey",
    "accesskey", "clientsecret",
})
_SECRET_COMBOS = (
    ("api", "key"), ("access", "key"), ("private", "key"),
    ("secret", "key"),
)

_BEARER_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._\-+/=]+")
_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|token|"
    r"secret|password|passwd|credential|private[_-]?key|authorization)"
    r"(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|\S+)")
_URL_CREDENTIALS_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/@\s]+@")
_KNOWN_TOKEN_RE = re.compile(
    r"\b(?:sk|ghp|gho|ghu|ghs|ghr|github_pat|xox[baprs])"
    r"[-_][A-Za-z0-9_\-]{8,}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _is_secret_key(key: str) -> bool:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(key))
    parts = [part for part in re.split(r"[^a-z0-9]+", spaced.lower())
             if part]
    if _SECRET_PARTS.intersection(parts):
        return True
    if "".join(parts) in _SECRET_PARTS:
        return True
    return any(
        any(parts[i:i + 2] == list(combo)
            for i in range(len(parts) - 1))
        for combo in _SECRET_COMBOS)


def _sanitize_text(value, limit: int = _MAX_STRING) -> str:
    if value is None:
        return ""
    try:
        text = str(value)
    except Exception:  # noqa: BLE001 - repr cizího objektu nesmí shodit běh
        return "[unprintable]"
    text = _CONTROL_RE.sub("", text)
    text = _URL_CREDENTIALS_RE.sub(r"\1[redacted]@", text)
    text = _BEARER_RE.sub(r"\1 [redacted]", text)
    text = _ASSIGNMENT_RE.sub(
        lambda match: f"{match.group(1)}{match.group(2)}[redacted]", text)
    text = _KNOWN_TOKEN_RE.sub(_REDACTED, text)
    if len(text) > limit:
        keep = max(0, limit - len(_TRUNCATED))
        text = text[:keep] + _TRUNCATED
    return text


def _sanitize_value(value, depth: int, budget: list[int]):
    """JSON-safe kopie hodnoty: redakce tajemství + limity velikosti.

    ``budget`` je [zbývající uzly, zbývající znaky řetězců].
    """
    if budget[0] <= 0:
        return _TRUNCATED
    budget[0] -= 1
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value.bit_length() > 63:
            return _sanitize_text(value, 64)
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        allowed = max(0, min(_MAX_STRING, budget[1]))
        text = _sanitize_text(value, allowed) if allowed else _TRUNCATED
        budget[1] -= len(text)
        return text
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return "[bytes omitted]"
    if depth >= _MAX_DEPTH:
        return _TRUNCATED
    if isinstance(value, Mapping):
        result = {}
        for raw_key, item in list(value.items())[:_MAX_ITEMS]:
            key = _sanitize_text(raw_key, _MAX_KEY)
            budget[1] -= len(key)
            if _is_secret_key(str(raw_key)):
                result[key] = _REDACTED
            else:
                result[key] = _sanitize_value(item, depth + 1, budget)
        return result
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, depth + 1, budget)
                for item in list(value)[:_MAX_ITEMS]]
    if isinstance(value, (set, frozenset)):
        items = sorted(value, key=repr)[:_MAX_ITEMS]
        return [_sanitize_value(item, depth + 1, budget) for item in items]
    return _sanitize_text(value, 500)


def sanitize_context(context) -> dict:
    """Sanitizovaná, omezená kopie kontextu (secret-like klíče redigované)."""
    if context is None:
        return {}
    if not isinstance(context, Mapping):
        raise ValueError("context musí být dict (nebo None).")  # noqa: TRY004
    budget = [_MAX_NODES, _MAX_TOTAL_CHARS]
    result = _sanitize_value(dict(context), 0, budget)
    return result if isinstance(result, dict) else {}


def _sanitize_output(output: Mapping) -> dict:
    budget = [_MAX_NODES, _MAX_TOTAL_CHARS]
    result = _sanitize_value(dict(output), 0, budget)
    return result if isinstance(result, dict) else {}


def _canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)


def _hash_obj(obj) -> str:
    return hashlib.sha256(_canonical_json(obj).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Čas, validace, DB pomocníci
# ---------------------------------------------------------------------------

def _now_dt(now=None) -> datetime:
    if now is None:
        return datetime.now(UTC).replace(microsecond=0)
    if isinstance(now, datetime):
        parsed = now
    elif isinstance(now, str):
        text = now.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"Neplatný čas now: {now!r}.") from exc
    else:
        raise ValueError(f"Neplatný čas now: {now!r}.")  # noqa: TRY004
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).replace(microsecond=0)


def _fmt(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        return _now_dt(str(value))
    except ValueError:
        return None


def _validate_id(value, label: str, *, required: bool = False):
    if value is None or value == "":
        if required:
            raise ValueError(f"{label} je povinné.")
        return None
    if isinstance(value, bool):
        raise ValueError(f"{label} musí být kladné celé číslo.")  # noqa: TRY004
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} musí být kladné celé číslo, ne {value!r}.")
    return value


def _validate_max_attempts(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("max_attempts musí být celé číslo 1–20.")  # noqa: TRY004
    if not 1 <= value <= 20:
        raise ValueError("max_attempts musí být celé číslo 1–20.")
    return value


def _clean_short_text(value, limit: int) -> str:
    return _sanitize_text("" if value is None else value, limit).strip()


_savepoint_counter = itertools.count(1)


@contextmanager
def _transaction(conn: sqlite3.Connection):
    """Jeden přechod stavu atomicky přes SAVEPOINT.

    Vnoří se do případné transakce volajícího a sám ji necommituje;
    bez otevřené transakce RELEASE savepointu přechod commitne.
    """
    name = f"pipeline_sp_{next(_savepoint_counter)}"
    conn.execute(f"SAVEPOINT {name}")
    try:
        yield
    except BaseException:
        conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
        conn.execute(f"RELEASE SAVEPOINT {name}")
        raise
    conn.execute(f"RELEASE SAVEPOINT {name}")


def _require_tables(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name IN ('pipeline_runs', 'pipeline_steps')").fetchall()
    found = {row[0] for row in rows}
    missing = {"pipeline_runs", "pipeline_steps"} - found
    if missing:
        raise PipelineError(
            "Tabulky pipeline v databázi chybí ("
            + ", ".join(sorted(missing))
            + "); migraci v15 (SCHEMA_V15_PIPELINE_SQL) musí nejdřív "
              "aplikovat koordinátor.")


def _dicts(cursor: sqlite3.Cursor) -> list[dict]:
    columns = [column[0] for column in cursor.description or ()]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def _parse_json_obj(raw) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _step_dict(row: dict) -> dict:
    step = dict(row)
    step["input"] = _parse_json_obj(row.get("input_json")) \
        if row.get("input_json") else None
    step["output"] = _parse_json_obj(row.get("output_json")) \
        if row.get("output_json") else None
    return step


def _fetch_steps(conn: sqlite3.Connection, run_id: int) -> list[dict]:
    cursor = conn.execute(
        "SELECT * FROM pipeline_steps WHERE run_id = ? "
        "ORDER BY position", (run_id,))
    return [_step_dict(row) for row in _dicts(cursor)]


def _fetch_run_row(conn: sqlite3.Connection, run_id: int) -> dict:
    cursor = conn.execute(
        "SELECT * FROM pipeline_runs WHERE id = ?", (run_id,))
    rows = _dicts(cursor)
    if not rows:
        raise PipelineNotFoundError(f"Pipeline běh {run_id} neexistuje.")
    return rows[0]


def _run_dict(conn: sqlite3.Connection, row: dict) -> dict:
    run = dict(row)
    run["context"] = _parse_json_obj(row.get("context_json"))
    run["steps"] = _fetch_steps(conn, int(row["id"]))
    return run


def _linkage(context: Mapping, product_id, idea_id, sku: str, title: str):
    """Promítne platné odkazy z kontextu do sloupců běhu (jen doplnění)."""
    if product_id is None:
        candidate = context.get("product_id")
        if isinstance(candidate, int) and not isinstance(candidate, bool) \
                and candidate > 0:
            product_id = candidate
    if idea_id is None:
        candidate = context.get("idea_id")
        if isinstance(candidate, int) and not isinstance(candidate, bool) \
                and candidate > 0:
            idea_id = candidate
    if not sku and isinstance(context.get("sku"), str):
        sku = _clean_short_text(context["sku"], 200)
    if not title and isinstance(context.get("title"), str):
        title = _clean_short_text(context["title"], 500)
    return product_id, idea_id, sku, title


# ---------------------------------------------------------------------------
# Registr handlerů
# ---------------------------------------------------------------------------

def _validate_handler(step_key, handler) -> None:
    if step_key not in STEP_KEYS:
        raise ValueError(
            f"Neznámý krok pipeline: {step_key!r}. "
            f"Povolené kroky: {', '.join(STEP_KEYS)}.")
    if not callable(handler):
        raise ValueError(f"Handler kroku {step_key} musí být callable.")  # noqa: TRY004


class HandlerRegistry:
    """Registr handlerů kroků; koordinátor sem napojí existující backend.

    Použití jako dekorátor i přímá registrace::

        registry = HandlerRegistry()
        registry.register("research", research_handler)

        @registry.register("idea")
        def idea_handler(payload): ...
    """

    def __init__(self, handlers: Mapping | None = None):
        self._handlers: dict[str, Callable] = {}
        if handlers:
            self.update(handlers)

    def register(self, step_key: str, handler: Callable | None = None):
        """Zaregistruje handler; bez handleru funguje jako dekorátor."""
        if handler is None:
            def decorator(func: Callable) -> Callable:
                _validate_handler(step_key, func)
                self._handlers[step_key] = func
                return func
            return decorator
        _validate_handler(step_key, handler)
        self._handlers[step_key] = handler
        return handler

    def update(self, handlers) -> None:
        """Hromadná registrace z dictu nebo jiného registru (atomicky)."""
        items = list(_normalize_handlers(handlers).items())
        for step_key, handler in items:
            _validate_handler(step_key, handler)
        self._handlers.update(items)

    def get(self, step_key: str, default=None):
        return self._handlers.get(step_key, default)

    def missing(self) -> list[str]:
        """Kroky bez handleru, v pořadí pipeline."""
        return [key for key in STEP_KEYS if key not in self._handlers]

    def to_dict(self) -> dict[str, Callable]:
        return dict(self._handlers)

    def keys(self):
        return self._handlers.keys()

    def items(self):
        return self._handlers.items()

    def __contains__(self, step_key) -> bool:
        return step_key in self._handlers

    def __getitem__(self, step_key: str) -> Callable:
        return self._handlers[step_key]

    def __len__(self) -> int:
        return len(self._handlers)


def create_handler_registry(handlers: Mapping | None = None) -> HandlerRegistry:
    return HandlerRegistry(handlers)


def register_handler(registry, step_key: str, handler: Callable) -> Callable:
    """Zaregistruje handler do HandlerRegistry i do obyčejného dictu."""
    _validate_handler(step_key, handler)
    if isinstance(registry, HandlerRegistry):
        return registry.register(step_key, handler)
    if isinstance(registry, dict):
        registry[step_key] = handler
        return handler
    raise TypeError("registry musí být HandlerRegistry nebo dict.")


def default_handlers() -> dict[str, Callable]:
    """Bezpečné výchozí handlery: žádné.

    Modul záměrně neduplikuje Etsy/výrobní logiku, takže bez napojení
    existujících backend funkcí koordinátorem se běh zastaví na prvním
    kroku jako ``needs_owner`` (``handler_missing``), místo aby něco
    předstíral nebo volal externí služby.
    """
    return {}


def _normalize_handlers(handlers) -> dict[str, Callable]:
    if handlers is None:
        return {}
    if isinstance(handlers, HandlerRegistry):
        return handlers.to_dict()
    if isinstance(handlers, Mapping):
        normalized = dict(handlers)
        for step_key, handler in normalized.items():
            _validate_handler(step_key, handler)
        return normalized
    raise TypeError("handlers musí být dict nebo HandlerRegistry.")


# ---------------------------------------------------------------------------
# Vytvoření a čtení běhů
# ---------------------------------------------------------------------------

def create_run(conn: sqlite3.Connection, context, product_id=None,
               idea_id=None, sku: str = "", title: str = "",
               idempotency_key: str = "", created_by: str = "muse",
               max_attempts: int = 3, now=None) -> dict:
    """Vytvoří běh se všemi kroky ve stavu pending, idempotentně.

    Opakované volání se stejným neprázdným ``idempotency_key`` vrátí
    původní běh beze změny (kontext ani kroky se nepřepíší). Kontext se
    sanitizuje a omezuje; prázdný idempotency klíč se ukládá jako NULL,
    takže běhů bez klíče může být libovolně mnoho.
    """
    _require_tables(conn)
    clean_context = sanitize_context(context)
    product_id = _validate_id(product_id, "product_id")
    idea_id = _validate_id(idea_id, "idea_id")
    sku = _clean_short_text(sku, 200)
    title = _clean_short_text(title, 500)
    created_by = _clean_short_text(created_by, 100) or "muse"
    key = _clean_short_text(idempotency_key, 200) or None
    max_attempts = _validate_max_attempts(max_attempts)
    product_id, idea_id, sku, title = _linkage(
        clean_context, product_id, idea_id, sku, title)
    stamp = _fmt(_now_dt(now))
    context_json = _canonical_json(clean_context)
    try:
        with _transaction(conn):
            if key is not None:
                cursor = conn.execute(
                    "SELECT * FROM pipeline_runs WHERE idempotency_key = ?",
                    (key,))
                existing = _dicts(cursor)
                if existing:
                    return _run_dict(conn, existing[0])
            cursor = conn.execute(
                "INSERT INTO pipeline_runs (product_id, idea_id, sku, "
                "title, status, current_step, context_json, "
                "idempotency_key, created_by, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)",
                (product_id, idea_id, sku, title, STEP_KEYS[0],
                 context_json, key, created_by, stamp, stamp))
            run_id = int(cursor.lastrowid)
            conn.executemany(
                "INSERT INTO pipeline_steps (run_id, step_key, position, "
                "status, attempts, max_attempts, created_at, updated_at) "
                "VALUES (?, ?, ?, 'pending', 0, ?, ?, ?)",
                [(run_id, step_key, position, max_attempts, stamp, stamp)
                 for position, step_key in enumerate(STEP_KEYS, start=1)])
            return _run_dict(conn, _fetch_run_row(conn, run_id))
    except sqlite3.IntegrityError:
        # Souběžné vytvoření se stejným klíčem: vrátit vítězný běh.
        if key is not None:
            cursor = conn.execute(
                "SELECT * FROM pipeline_runs WHERE idempotency_key = ?",
                (key,))
            existing = _dicts(cursor)
            if existing:
                return _run_dict(conn, existing[0])
        raise


def get_run(conn: sqlite3.Connection, run_id) -> dict:
    """Běh včetně parsovaného kontextu a kroků v pořadí pipeline."""
    _require_tables(conn)
    run_id = _validate_id(run_id, "run_id", required=True)
    return _run_dict(conn, _fetch_run_row(conn, run_id))


def list_runs(conn: sqlite3.Connection, status: str | None = None,
              limit: int = 50, offset: int = 0) -> list[dict]:
    """Běhy od nejnovějšího, volitelně filtrované podle stavu."""
    _require_tables(conn)
    if status is not None and status not in RUN_STATUSES:
        raise ValueError(
            f"Neznámý stav běhu: {status!r}. "
            f"Povolené stavy: {', '.join(sorted(RUN_STATUSES))}.")
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("limit musí být celé číslo.")  # noqa: TRY004
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset musí být nezáporné celé číslo.")
    limit = max(1, min(limit, 200))
    if status is None:
        cursor = conn.execute(
            "SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset))
    else:
        cursor = conn.execute(
            "SELECT * FROM pipeline_runs WHERE status = ? "
            "ORDER BY id DESC LIMIT ? OFFSET ?", (status, limit, offset))
    return [_run_dict(conn, row) for row in _dicts(cursor)]


# ---------------------------------------------------------------------------
# Zrušení a retry
# ---------------------------------------------------------------------------

def cancel_run(conn: sqlite3.Connection, run_id, reason: str = "",
               now=None) -> dict:
    """Terminálně zruší běh; dokončené/dead-letter kroky zůstávají.

    Opakované zrušení je idempotentní. Dokončený běh zrušit nejde
    (:class:`PipelineStateError`). Zrušený běh už nelze obnovit přes
    :func:`retry_run` – případné pokračování je nový běh.
    """
    _require_tables(conn)
    run_id = _validate_id(run_id, "run_id", required=True)
    stamp = _fmt(_now_dt(now))
    message = _sanitize_text(reason, _MAX_ERROR) or "Zrušeno."
    with _transaction(conn):
        run = _fetch_run_row(conn, run_id)
        if run["status"] == "cancelled":
            return _run_dict(conn, run)
        if run["status"] == "completed":
            raise PipelineStateError(
                f"Dokončený běh {run_id} nelze zrušit.")
        conn.execute(
            "UPDATE pipeline_steps SET status = 'cancelled', "
            "next_retry_at = NULL, error_code = 'cancelled', "
            "error_message = ?, updated_at = ? "
            "WHERE run_id = ? AND status IN "
            "('pending', 'running', 'needs_owner')",
            (message, stamp, run_id))
        conn.execute(
            "UPDATE pipeline_runs SET status = 'cancelled', "
            "cancelled_at = ?, last_error = ?, updated_at = ? "
            "WHERE id = ?", (stamp, message, stamp, run_id))
        return _run_dict(conn, _fetch_run_row(conn, run_id))


def retry_run(conn: sqlite3.Connection, run_id, step_key: str | None = None,
              reset_attempts: bool = False, now=None) -> dict:
    """Vrátí zablokovaný krok (dead_letter/needs_owner/failed běh) do pending.

    Bez ``step_key`` se resetuje první nedokončený krok; s ``step_key``
    konkrétní krok, pokud před ním nic nedokončeného není. Pending krok
    s budoucím ``next_retry_at`` lze takto vynutit hned. ``attempts`` se
    zachová, pokud ``reset_attempts`` není True – ruční retry tedy
    povolí další pokus i nad původní rozpočet, dokud majitel nerozhodne
    jinak. Dokončený/zrušený běh a dokončený krok retry odmítne.
    """
    _require_tables(conn)
    run_id = _validate_id(run_id, "run_id", required=True)
    if step_key is not None and step_key not in STEP_KEYS:
        raise ValueError(f"Neznámý krok pipeline: {step_key!r}.")
    stamp = _fmt(_now_dt(now))
    with _transaction(conn):
        run = _fetch_run_row(conn, run_id)
        if run["status"] in ("completed", "cancelled"):
            raise PipelineStateError(
                f"Běh {run_id} ve stavu {run['status']} nelze retryovat.")
        steps = _fetch_steps(conn, run_id)
        incomplete = [step for step in steps
                      if step["status"] not in ("completed", "skipped")]
        if not incomplete:
            raise PipelineStateError(
                f"Běh {run_id} nemá nedokončený krok k retry.")
        if step_key is None:
            target = incomplete[0]
        else:
            target = next(step for step in steps
                          if step["step_key"] == step_key)
            if target["status"] in ("completed", "skipped"):
                raise PipelineStateError(
                    f"Krok {step_key} je už {target['status']}; "
                    "dokončené kroky se neopakují.")
            if incomplete[0]["step_key"] != step_key:
                raise PipelineStateError(
                    f"Krok {step_key} nelze retryovat před krokem "
                    f"{incomplete[0]['step_key']}.")
        if target["status"] not in ("dead_letter", "needs_owner", "pending"):
            raise PipelineStateError(
                f"Krok {target['step_key']} ve stavu {target['status']} "
                "nelze retryovat.")
        if reset_attempts:
            conn.execute(
                "UPDATE pipeline_steps SET status = 'pending', attempts = 0, "
                "next_retry_at = NULL, error_code = NULL, "
                "error_message = NULL, started_at = NULL, "
                "completed_at = NULL, updated_at = ? WHERE id = ?",
                (stamp, target["id"]))
        else:
            conn.execute(
                "UPDATE pipeline_steps SET status = 'pending', "
                "next_retry_at = NULL, error_code = NULL, "
                "error_message = NULL, started_at = NULL, "
                "completed_at = NULL, updated_at = ? WHERE id = ?",
                (stamp, target["id"]))
        conn.execute(
            "UPDATE pipeline_runs SET status = 'pending', current_step = ?, "
            "completed_at = NULL, cancelled_at = NULL, last_error = NULL, "
            "updated_at = ? WHERE id = ?",
            (target["step_key"], stamp, run_id))
        return _run_dict(conn, _fetch_run_row(conn, run_id))


# ---------------------------------------------------------------------------
# Stavový automat
# ---------------------------------------------------------------------------

def _evaluator_decision(result) -> tuple[bool, str, list[str]]:
    """(povoleno, error_code, důvody); cokoli nejasného = needs_owner."""
    if result is True:
        return True, "", []
    if result is False:
        return False, "evaluator_denied", [
            "Evaluator akci zamítl; vyžaduje rozhodnutí majitele."]
    if isinstance(result, str):
        word = result.strip().lower()
        if word in ("allow", "allowed", "approve", "approved", "ok", "yes"):
            return True, "", []
        if word in ("deny", "denied", "reject", "rejected"):
            return False, "evaluator_denied", [
                "Evaluator akci zamítl; vyžaduje rozhodnutí majitele."]
        if word in ("needs_owner", "owner", "manual"):
            return False, "evaluator_needs_owner", [
                "Evaluator vyžaduje rozhodnutí majitele."]
        return False, "evaluator_invalid_response", [
            ("Evaluator nevrátil rozpoznatelné povolení; "
             "vyžaduje rozhodnutí majitele.")]
    if isinstance(result, Mapping):
        reasons = _clean_reasons(
            result.get("reasons", result.get("reason",
                                            result.get("message"))))
        for field in ("allowed", "approved"):
            if result.get(field) is True:
                return True, "", []
            if result.get(field) is False:
                return False, "evaluator_denied", reasons or [
                    "Evaluator akci zamítl; vyžaduje rozhodnutí majitele."]
        for field in ("status", "decision"):
            word = str(result.get(field, "")).strip().lower()
            if word in ("allow", "allowed", "approve", "approved", "ok"):
                return True, "", []
            if word in ("deny", "denied", "reject", "rejected"):
                return False, "evaluator_denied", reasons or [
                    "Evaluator akci zamítl; vyžaduje rozhodnutí majitele."]
            if word in ("needs_owner", "owner", "manual"):
                return False, "evaluator_needs_owner", reasons or [
                    "Evaluator vyžaduje rozhodnutí majitele."]
        return False, "evaluator_invalid_response", reasons or [
            ("Evaluator nevrátil rozpoznatelné povolení; "
             "vyžaduje rozhodnutí majitele.")]
    return False, "evaluator_invalid_response", [
        ("Evaluator nevrátil rozpoznatelné povolení; "
         "vyžaduje rozhodnutí majitele.")]


def _prepare_next(conn, run_id: int, moment: datetime):
    """Resume + výběr dalšího kroku v jedné transakci.

    Vrací (run, step|None); step None znamená, že se teď nic nespouští
    (terminální/blokovaný běh, čekání na retry, nebo právě dokončeno).
    """
    stamp = _fmt(moment)
    with _transaction(conn):
        run = _fetch_run_row(conn, run_id)
        if run["status"] in ("completed", "cancelled", "needs_owner",
                             "dead_letter", "failed"):
            return _run_dict(conn, run), None
        # Resume po restartu: running krok nikdo nedokončil. Spotřebovaný
        # pokus se počítá; vyčerpaný rozpočet znamená dead_letter.
        for step in _fetch_steps(conn, run_id):
            if step["status"] != "running":
                continue
            if step["attempts"] >= step["max_attempts"] \
                    and step["attempts"] > 0:
                conn.execute(
                    "UPDATE pipeline_steps SET status = 'dead_letter', "
                    "next_retry_at = NULL, "
                    "error_code = 'stale_running_exhausted', "
                    "error_message = ?, updated_at = ? WHERE id = ?",
                    (("Krok zůstal running po restartu a vyčerpal pokusy; "
                      "vyžaduje rozhodnutí majitele."), stamp, step["id"]))
            else:
                conn.execute(
                    "UPDATE pipeline_steps SET status = 'pending', "
                    "next_retry_at = NULL, "
                    "error_code = 'stale_running_recovered', "
                    "error_message = ?, updated_at = ? WHERE id = ?",
                    ("Krok zůstal running po restartu; vrací se do pending.",
                     stamp, step["id"]))
        steps = _fetch_steps(conn, run_id)
        incomplete = [step for step in steps
                      if step["status"] not in ("completed", "skipped")]
        if not incomplete:
            conn.execute(
                "UPDATE pipeline_runs SET status = 'completed', "
                "current_step = NULL, completed_at = ?, last_error = NULL, "
                "updated_at = ? WHERE id = ?", (stamp, stamp, run_id))
            return _run_dict(conn, _fetch_run_row(conn, run_id)), None
        step = incomplete[0]
        if step["status"] in ("needs_owner", "dead_letter"):
            conn.execute(
                "UPDATE pipeline_runs SET status = ?, current_step = ?, "
                "last_error = ?, updated_at = ? WHERE id = ?",
                (step["status"], step["step_key"],
                 step["error_message"], stamp, run_id))
            return _run_dict(conn, _fetch_run_row(conn, run_id)), None
        if step["status"] == "cancelled":
            conn.execute(
                "UPDATE pipeline_runs SET status = 'cancelled', "
                "current_step = ?, cancelled_at = COALESCE(cancelled_at, ?), "
                "updated_at = ? WHERE id = ?",
                (step["step_key"], stamp, stamp, run_id))
            return _run_dict(conn, _fetch_run_row(conn, run_id)), None
        # Pending krok: čekání na retry se nepřeskakuje na další kroky.
        retry_at = _parse_dt(step["next_retry_at"])
        if run["status"] != "pending" \
                or run["current_step"] != step["step_key"]:
            conn.execute(
                "UPDATE pipeline_runs SET status = 'pending', "
                "current_step = ?, updated_at = ? WHERE id = ?",
                (step["step_key"], stamp, run_id))
            run = _fetch_run_row(conn, run_id)
        if retry_at is not None and retry_at > moment:
            return _run_dict(conn, run), None
        return _run_dict(conn, run), step


def _mark_needs_owner(conn, run_id: int, step_id: int, code: str,
                      reasons: list[str], moment: datetime) -> dict:
    """Brána/chybějící handler: needs_owner bez spotřebování pokusu."""
    stamp = _fmt(moment)
    message = _sanitize_text("; ".join(reasons), _MAX_ERROR) \
        or "Vyžaduje rozhodnutí majitele."
    with _transaction(conn):
        run = _fetch_run_row(conn, run_id)
        steps = _fetch_steps(conn, run_id)
        step = next((item for item in steps if item["id"] == step_id), None)
        if run["status"] in ("cancelled", "completed") or step is None \
                or step["status"] != "pending":
            return _run_dict(conn, run)
        conn.execute(
            "UPDATE pipeline_steps SET status = 'needs_owner', "
            "next_retry_at = NULL, error_code = ?, error_message = ?, "
            "updated_at = ? WHERE id = ?", (code, message, stamp, step_id))
        conn.execute(
            "UPDATE pipeline_runs SET status = 'needs_owner', "
            "current_step = ?, last_error = ?, updated_at = ? WHERE id = ?",
            (step["step_key"], message, stamp, run_id))
        return _run_dict(conn, _fetch_run_row(conn, run_id))


def _start_step(conn, run_id: int, step: dict, context: dict,
                moment: datetime):
    """Přechod pending → running včetně input snapshotu a hashe.

    Vrací payload pro handler, nebo None, když se mezitím stav změnil
    (např. zrušení během evaluatoru).
    """
    stamp = _fmt(moment)
    input_obj = {"step_key": step["step_key"],
                 "position": step["position"],
                 "context": deepcopy(context)}
    input_json = _canonical_json(input_obj)
    input_hash = _hash_obj(input_obj)
    with _transaction(conn):
        run = _fetch_run_row(conn, run_id)
        steps = _fetch_steps(conn, run_id)
        current = next((item for item in steps
                        if item["id"] == step["id"]), None)
        if run["status"] in ("cancelled", "completed", "needs_owner",
                             "dead_letter", "failed") \
                or current is None or current["status"] != "pending":
            return None
        retry_at = _parse_dt(current["next_retry_at"])
        if retry_at is not None and retry_at > moment:
            return None
        conn.execute(
            "UPDATE pipeline_steps SET status = 'running', "
            "attempts = attempts + 1, next_retry_at = NULL, "
            "input_json = ?, input_hash = ?, output_json = NULL, "
            "output_hash = NULL, error_code = NULL, error_message = NULL, "
            "started_at = ?, completed_at = NULL, updated_at = ? "
            "WHERE id = ?", (input_json, input_hash, stamp, stamp, step["id"]))
        conn.execute(
            "UPDATE pipeline_runs SET status = 'running', current_step = ?, "
            "updated_at = ? WHERE id = ?", (step["step_key"], stamp, run_id))
        run_dict = _run_dict(conn, _fetch_run_row(conn, run_id))
        step_dict = next(item for item in run_dict["steps"]
                         if item["id"] == step["id"])
        return {"run": run_dict, "step": step_dict,
                "context": deepcopy(context)}


def _finish_step(conn, run_id: int, step: dict, kind: str,
                 output: dict | None, code: str, message: str,
                 next_retry_at: str | None, moment: datetime) -> dict:
    """Zápis výsledku handleru; respektuje zrušení během běhu handleru."""
    stamp = _fmt(moment)
    output_json = _canonical_json(output) if output is not None else None
    output_hash = _hash_obj(output) if output is not None else None
    with _transaction(conn):
        run = _fetch_run_row(conn, run_id)
        steps = _fetch_steps(conn, run_id)
        current = next((item for item in steps
                        if item["id"] == step["id"]), None)
        if current is None:
            return _run_dict(conn, run)
        if run["status"] == "cancelled" or current["status"] == "cancelled":
            # Zrušení má přednost; výstup se uloží jen pro audit.
            if output is not None:
                conn.execute(
                    "UPDATE pipeline_steps SET status = 'cancelled', "
                    "output_json = ?, output_hash = ?, updated_at = ? "
                    "WHERE id = ?",
                    (output_json, output_hash, stamp, step["id"]))
            elif current["status"] == "running":
                conn.execute(
                    "UPDATE pipeline_steps SET status = 'cancelled', "
                    "updated_at = ? WHERE id = ?", (stamp, step["id"]))
            return _run_dict(conn, _fetch_run_row(conn, run_id))
        if current["status"] != "running":
            return _run_dict(conn, run)

        # Checkpoint merge kontextu (jen dict z output['context']).
        context = _parse_json_obj(run["context_json"])
        if output is not None and isinstance(output.get("context"), dict):
            context = sanitize_context({**context, **output["context"]})
        product_id, idea_id, sku, title = _linkage(
            context, run["product_id"], run["idea_id"],
            run["sku"], run["title"])
        context_json = _canonical_json(context)

        if kind in ("completed", "skipped"):
            conn.execute(
                "UPDATE pipeline_steps SET status = ?, next_retry_at = NULL, "
                "output_json = ?, output_hash = ?, error_code = NULL, "
                "error_message = NULL, completed_at = ?, updated_at = ? "
                "WHERE id = ?",
                (kind, output_json, output_hash, stamp, stamp, step["id"]))
            remaining = [item for item in _fetch_steps(conn, run_id)
                         if item["status"] not in ("completed", "skipped")]
            if not remaining:
                conn.execute(
                    "UPDATE pipeline_runs SET status = 'completed', "
                    "current_step = NULL, context_json = ?, product_id = ?, "
                    "idea_id = ?, sku = ?, title = ?, completed_at = ?, "
                    "last_error = NULL, updated_at = ? WHERE id = ?",
                    (context_json, product_id, idea_id, sku, title,
                     stamp, stamp, run_id))
            else:
                nxt = remaining[0]
                run_status = nxt["status"] if nxt["status"] in (
                    "needs_owner", "dead_letter", "cancelled") else "pending"
                conn.execute(
                    "UPDATE pipeline_runs SET status = ?, current_step = ?, "
                    "context_json = ?, product_id = ?, idea_id = ?, sku = ?, "
                    "title = ?, last_error = ?, updated_at = ? WHERE id = ?",
                    (run_status, nxt["step_key"], context_json, product_id,
                     idea_id, sku, title,
                     nxt["error_message"]
                     if run_status != "pending" else None,
                     stamp, run_id))
        elif kind == "needs_owner":
            conn.execute(
                "UPDATE pipeline_steps SET status = 'needs_owner', "
                "next_retry_at = NULL, output_json = ?, output_hash = ?, "
                "error_code = ?, error_message = ?, updated_at = ? "
                "WHERE id = ?",
                (output_json, output_hash, code, message, stamp, step["id"]))
            conn.execute(
                "UPDATE pipeline_runs SET status = 'needs_owner', "
                "current_step = ?, context_json = ?, product_id = ?, "
                "idea_id = ?, sku = ?, title = ?, last_error = ?, "
                "updated_at = ? WHERE id = ?",
                (step["step_key"], context_json, product_id, idea_id, sku,
                 title, message, stamp, run_id))
        elif kind == "retryable":
            conn.execute(
                "UPDATE pipeline_steps SET status = 'pending', "
                "next_retry_at = ?, error_code = ?, error_message = ?, "
                "updated_at = ? WHERE id = ?",
                (next_retry_at, code, message, stamp, step["id"]))
            conn.execute(
                "UPDATE pipeline_runs SET status = 'pending', "
                "current_step = ?, context_json = ?, product_id = ?, "
                "idea_id = ?, sku = ?, title = ?, last_error = ?, "
                "updated_at = ? WHERE id = ?",
                (step["step_key"], context_json, product_id, idea_id, sku,
                 title, message, stamp, run_id))
        elif kind in ("dead_letter", "failed"):
            conn.execute(
                "UPDATE pipeline_steps SET status = 'dead_letter', "
                "next_retry_at = NULL, error_code = ?, error_message = ?, "
                "updated_at = ? WHERE id = ?",
                (code, message, stamp, step["id"]))
            conn.execute(
                "UPDATE pipeline_runs SET status = ?, current_step = ?, "
                "context_json = ?, product_id = ?, idea_id = ?, sku = ?, "
                "title = ?, last_error = ?, updated_at = ? WHERE id = ?",
                (kind, step["step_key"], context_json, product_id, idea_id,
                 sku, title, message, stamp, run_id))
        else:  # pragma: no cover - vnitřní chyba, ne vstup od volajícího
            raise PipelineError(f"Neznámý výsledek kroku: {kind!r}.")
        return _run_dict(conn, _fetch_run_row(conn, run_id))


def _backoff_seconds(attempts: int, base: float, cap: float,
                     retry_after: float | None) -> float:
    delay = base * (2 ** max(0, attempts - 1))
    if retry_after is not None:
        try:
            delay = max(delay, float(retry_after))
        except (TypeError, ValueError):
            pass
    return min(cap, delay)


def advance_run(conn: sqlite3.Connection, run_id, handlers,
                evaluator: Callable | None = None, now=None,
                max_steps: int = len(STEP_KEYS),
                backoff_base_seconds: float = 60,
                backoff_cap_seconds: float = 3600) -> dict:
    """Posune běh o nejvýše ``max_steps`` spuštěných kroků.

    Zastaví se na bráně externího kroku (needs_owner), chybějícím
    handleru, čekání na retry, dead-letter/fatal chybě, zrušení i
    dokončení. Vrací běh jako :func:`get_run` plus ``executed_steps``
    (kroky, jejichž handler se v tomto volání skutečně spustil).
    ``now`` je injektovatelný čas pro testy a plánovač.
    """
    _require_tables(conn)
    run_id = _validate_id(run_id, "run_id", required=True)
    handler_map = _normalize_handlers(handlers)
    if evaluator is not None and not callable(evaluator):
        raise ValueError("evaluator musí být callable nebo None.")
    if isinstance(max_steps, bool) or not isinstance(max_steps, int) \
            or max_steps < 1:
        raise ValueError("max_steps musí být kladné celé číslo.")
    for label, value in (("backoff_base_seconds", backoff_base_seconds),
                         ("backoff_cap_seconds", backoff_cap_seconds)):
        if isinstance(value, bool) \
                or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"{label} musí být kladné číslo.")
    moment = _now_dt(now)
    executed: list[str] = []

    while len(executed) < max_steps:
        run, step = _prepare_next(conn, run_id, moment)
        if step is None:
            run["executed_steps"] = executed
            return run
        step_key = step["step_key"]
        context = deepcopy(run["context"])

        handler = handler_map.get(step_key)
        if handler is None:
            run = _mark_needs_owner(
                conn, run_id, step["id"], "handler_missing",
                [(f"Pro krok {step_key} není zaregistrovaný handler; "
                  "vyžaduje napojení koordinátorem.")], moment)
            run["executed_steps"] = executed
            return run

        if step_key in EXTERNAL_STEP_KEYS:
            if evaluator is None:
                run = _mark_needs_owner(
                    conn, run_id, step["id"], "owner_approval_required",
                    [(f"Externí krok {step_key} vyžaduje výslovné "
                      "schválení majitele (chybí evaluator).")], moment)
                run["executed_steps"] = executed
                return run
            try:
                decision = evaluator(
                    step_key, deepcopy(context),
                    deepcopy(run), deepcopy(step))
            except PipelineNeedsOwner as exc:
                run = _mark_needs_owner(
                    conn, run_id, step["id"], "evaluator_needs_owner",
                    exc.reasons, moment)
                run["executed_steps"] = executed
                return run
            except Exception as exc:  # noqa: BLE001 - fail-closed brána
                run = _mark_needs_owner(
                    conn, run_id, step["id"], "evaluator_error",
                    [(f"Evaluator selhal ({type(exc).__name__}: "
                      f"{_sanitize_text(exc, _MAX_REASON)}); "
                      "vyžaduje rozhodnutí majitele.")], moment)
                run["executed_steps"] = executed
                return run
            allowed, code, reasons = _evaluator_decision(decision)
            if not allowed:
                run = _mark_needs_owner(
                    conn, run_id, step["id"], code, reasons, moment)
                run["executed_steps"] = executed
                return run

        payload = _start_step(conn, run_id, step, context, moment)
        if payload is None:
            run = get_run(conn, run_id)
            run["executed_steps"] = executed
            return run
        executed.append(step_key)
        started_step = payload["step"]
        attempts = int(started_step["attempts"])
        max_attempts = int(started_step["max_attempts"])

        try:
            raw_output = handler(payload)
        except PipelineNeedsOwner as exc:
            output = {"status": "needs_owner", "reasons": exc.reasons}
            run = _finish_step(
                conn, run_id, started_step, "needs_owner",
                _sanitize_output(output), "needs_owner",
                _sanitize_text(str(exc), _MAX_ERROR), None, moment)
            run["executed_steps"] = executed
            return run
        except PipelineRetryableError as exc:
            if attempts >= max_attempts:
                run = _finish_step(
                    conn, run_id, started_step, "dead_letter", None,
                    exc.code, _sanitize_text(str(exc), _MAX_ERROR),
                    None, moment)
            else:
                delay = _backoff_seconds(
                    attempts, backoff_base_seconds, backoff_cap_seconds,
                    exc.retry_after_seconds)
                run = _finish_step(
                    conn, run_id, started_step, "retryable", None,
                    exc.code, _sanitize_text(str(exc), _MAX_ERROR),
                    _fmt(moment + timedelta(seconds=delay)), moment)
            run["executed_steps"] = executed
            return run
        except PipelineFatalError as exc:
            run = _finish_step(
                conn, run_id, started_step, "failed", None, exc.code,
                _sanitize_text(str(exc), _MAX_ERROR), None, moment)
            run["executed_steps"] = executed
            return run
        except Exception as exc:  # noqa: BLE001 - neznámá chyba = retryable
            message = _sanitize_text(
                f"{type(exc).__name__}: {exc}", _MAX_ERROR)
            if attempts >= max_attempts:
                run = _finish_step(
                    conn, run_id, started_step, "dead_letter", None,
                    "handler_error", message, None, moment)
            else:
                delay = _backoff_seconds(
                    attempts, backoff_base_seconds, backoff_cap_seconds,
                    None)
                run = _finish_step(
                    conn, run_id, started_step, "retryable", None,
                    "handler_error", message,
                    _fmt(moment + timedelta(seconds=delay)), moment)
            run["executed_steps"] = executed
            return run

        if raw_output is None:
            raw_output = {}
        if not isinstance(raw_output, Mapping):
            run = _finish_step(
                conn, run_id, started_step, "failed", None,
                "invalid_output",
                "Handler musí vrátit dict (nebo None), ne "
                f"{type(raw_output).__name__}.", None, moment)
            run["executed_steps"] = executed
            return run
        output = _sanitize_output(raw_output)
        status_value = str(raw_output.get("status", "")).strip().lower()
        if status_value == "needs_owner":
            reasons = _clean_reasons(
                raw_output.get("reasons",
                               raw_output.get("reason",
                                              raw_output.get("message"))))
            run = _finish_step(
                conn, run_id, started_step, "needs_owner", output,
                "needs_owner",
                _sanitize_text("; ".join(reasons), _MAX_ERROR)
                or "Vyžaduje rozhodnutí majitele.", None, moment)
            run["executed_steps"] = executed
            return run
        kind = "skipped" if status_value == "skipped" else "completed"
        run = _finish_step(conn, run_id, started_step, kind, output,
                           "", "", None, moment)
        if run["status"] != "pending":
            run["executed_steps"] = executed
            return run
        # Jinak pokračuje další krok v rámci max_steps.

    run = get_run(conn, run_id)
    run["executed_steps"] = executed
    return run
