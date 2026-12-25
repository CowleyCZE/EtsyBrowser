"""Autonomní politika Muse (bod 135): návrh, aktivace a brána akcí.

Bezpečnostní model (fail-closed):

- Muse smí politiku jen *navrhnout* (:func:`propose_policy`, vždy
  ``draft``). Aktivovat, zakázat ani uvolnit kill switch smí jen
  majitel přes ``manager.audit.OwnerAuthority`` (GUI vrstva).
- Kill switch je globální stav v ``autonomy_state`` (jeden řádek),
  nadřazený aktivní politice; zapnout ho smí i muse/system (nouzová
  brzda), uvolnit jen majitel. Funguje i bez aktivní politiky.
- :func:`evaluate` bez aktivní, neexpirované, zapnuté politiky
  (nebo při kill switchi) vrací ``needs_owner`` pro každou akci;
  read-only ``sync``/``snapshot`` projdou jen při výslovném
  povolení v ``allowed_actions`` aktivní politiky.
- Zakázaný výraz (``forbidden_terms``) znamená ``deny``; kategorie
  či téma mimo ``allowed_*`` znamená ``needs_owner`` (automaticky
  ne, majitel ručně může). Chybějící povinný údaj je
  ``needs_owner``, výslovně nepravdivá podmínka publikace
  (licence/delivery/AI disclosure/blokery) je ``deny``.
- Každé ``evaluate`` (``record=True``) se auditovně zapíše do
  ``autonomy_decisions`` se sanitizovanými vstupy a deterministickým
  hashem; stejný idempotency klíč + stejný hash vrací původní
  rozhodnutí, jiný hash je konflikt.
- Autonomní schválení se nikdy nezapisuje do ``approvals`` jako
  rozhodnutí majitele; evidencí je řádek v ``autonomy_decisions``
  (viz :func:`record_policy_approval` a
  :func:`verify_policy_decision` pro publikační bránu koordinátora).

Tabulky přidává migrace v15 koordinátora; doporučené DDL je
:data:`SCHEMA_V15_POLICY_SQL` (``IF NOT EXISTS``, lze použít i přes
:func:`ensure_schema`). Modul sám o sobě žádnou živou akci
neprovádí, nevolá síť ani Etsy a tajemství do politiky ani auditu
nepřipustí.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from manager.audit import OwnerAuthority

ACTIONS = (
    "research", "generation", "candidate_select", "composition",
    "delivery", "draft", "publish", "price_change", "sync",
    "snapshot", "backup", "scheduler",
)
DECISIONS = ("allow", "deny", "needs_owner")
ACTORS = ("owner", "muse", "system")

# Tvrdý strop denních neuronů (shodný s denním stropem generování,
# body 124-128); politika ho smí jen snížit, nikdy zvýšit.
MAX_DAILY_NEURONS = 8000
MAX_WEEKLY_NEURONS = 7 * MAX_DAILY_NEURONS

SCHEMA_V15_POLICY_SQL = """
CREATE TABLE IF NOT EXISTS autonomy_policies (
    id INTEGER PRIMARY KEY,
    version INTEGER NOT NULL UNIQUE CHECK (version > 0),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'active', 'superseded', 'disabled')),
    policy_json TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT 'muse'
        CHECK (created_by IN ('owner', 'muse', 'system')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    activated_by TEXT CHECK (activated_by IS NULL OR activated_by = 'owner'),
    activated_at TEXT,
    expires_at TEXT,
    kill_switch INTEGER NOT NULL DEFAULT 0 CHECK (kill_switch IN (0, 1)),
    kill_switch_reason TEXT,
    superseded_at TEXT,
    idempotency_key TEXT UNIQUE
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_autonomy_policies_one_active
    ON autonomy_policies(status) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_autonomy_policies_status_version
    ON autonomy_policies(status, version);
CREATE TABLE IF NOT EXISTS autonomy_decisions (
    id INTEGER PRIMARY KEY,
    policy_id INTEGER REFERENCES autonomy_policies(id),
    policy_version INTEGER,
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT '',
    entity_id INTEGER,
    decision TEXT NOT NULL CHECK (decision IN ('allow', 'deny', 'needs_owner')),
    reasons_json TEXT NOT NULL DEFAULT '[]',
    inputs_json TEXT NOT NULL DEFAULT '{}',
    inputs_hash TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'muse'
        CHECK (actor IN ('owner', 'muse', 'system')),
    idempotency_key TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_autonomy_decisions_created
    ON autonomy_decisions(created_at, id);
CREATE INDEX IF NOT EXISTS idx_autonomy_decisions_entity
    ON autonomy_decisions(entity_type, entity_id, action);
CREATE TABLE IF NOT EXISTS autonomy_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    kill_switch INTEGER NOT NULL DEFAULT 0 CHECK (kill_switch IN (0, 1)),
    kill_switch_reason TEXT,
    updated_by TEXT CHECK (updated_by IS NULL
        OR updated_by IN ('owner', 'muse', 'system')),
    updated_at TEXT
);
INSERT OR IGNORE INTO autonomy_state (id, kill_switch) VALUES (1, 0);
"""

# Bezpečný výchozí stav: nic automaticky. Prázdné allowed_* znamená
# žádnou kategorii/téma/akci; nulové stropy znamenají nulový rozpočet
# neuronů i eur; nulové cenové pásmo nepustí žádnou kladnou cenu.
# Minima skóre/marže/QC jsou konzervativní, majitel je v návrhu
# politiky výslovně upraví před aktivací.
DEFAULT_POLICY: dict = {
    "enabled": False,
    "auto_draft": False,
    "auto_publish": False,
    "auto_price_change": False,
    "allowed_actions": [],
    "allowed_categories": [],
    "allowed_themes": [],
    "forbidden_terms": [],
    "daily_neuron_cap": 0,
    "weekly_neuron_cap": 0,
    "financial_cap_eur": 0.0,
    "min_opportunity_score": 70.0,
    "min_margin_percent": 30.0,
    "min_qc_score": 80.0,
    "price_min_eur": 0.0,
    "price_max_eur": 0.0,
    "price_max_change_percent": 0.0,
    "require_license_complete": True,
    "require_delivery_verified": True,
    "require_ai_disclosure": True,
    "require_no_blockers": True,
    "valid_days": 30,
}

_BOOL_FIELDS = (
    "enabled", "auto_draft", "auto_publish", "auto_price_change",
    "require_license_complete", "require_delivery_verified",
    "require_ai_disclosure", "require_no_blockers",
)
_LIST_FIELDS = ("allowed_actions", "allowed_categories",
                "allowed_themes", "forbidden_terms")
# číselné pole -> (minimum, maximum)
_NUMBER_FIELDS = {
    "daily_neuron_cap": (0, MAX_DAILY_NEURONS),
    "weekly_neuron_cap": (0, MAX_WEEKLY_NEURONS),
    "financial_cap_eur": (0, 10000),
    "min_opportunity_score": (0, 100),
    "min_margin_percent": (0, 100),
    "min_qc_score": (0, 100),
    "price_min_eur": (0, 10000),
    "price_max_eur": (0, 10000),
    "price_max_change_percent": (0, 100),
}
_MAX_LIST_ITEMS = 50
_MAX_ITEM_CHARS = 80
_MAX_IDEMPOTENCY_CHARS = 128

_SECRET_MARKERS = ("token", "password", "passwd", "secret",
                   "api_key", "api-key", "apikey", "private_key",
                   "bearer ", "credential")
_SECRET_VALUE_RE = re.compile(
    r"(token|password|passwd|secret|api[_-]?key|private[_-]?key|"
    r"credential)\s*[:=]|bearer\s+\S+|sk-[A-Za-z0-9_-]{8,}",
    re.IGNORECASE)


def _is_secret_like(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _SECRET_MARKERS)


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Vytvoří tabulky v15, pokud chybí (migrace koordinátora je hlavní cesta)."""
    conn.executescript(SCHEMA_V15_POLICY_SQL)
    conn.commit()


# ---------------------------------------------------------------------------
# Validace politiky
# ---------------------------------------------------------------------------

def _validate_list(field: str, value) -> list[str]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"Politika: {field} musí být seznam řetězců.")
    if len(value) > _MAX_LIST_ITEMS:
        raise ValueError(
            f"Politika: {field} má víc než {_MAX_LIST_ITEMS} položek.")
    normalized: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"Politika: {field} smí obsahovat jen řetězce.")
        item = item.strip()
        if not item or len(item) > _MAX_ITEM_CHARS:
            raise ValueError(
                f"Politika: položka {field} musí mít 1-{_MAX_ITEM_CHARS} znaků.")
        if _is_secret_like(item):
            raise ValueError(f"Politika: {field} nesmí obsahovat tajemství.")
        if field == "allowed_actions" and item not in ACTIONS:
            raise ValueError(f"Politika: neznámá akce v allowed_actions: {item}")
        key = item.lower()
        if key not in seen:
            seen.add(key)
            normalized.append(item)
    return normalized


def validate_policy(policy) -> dict:
    """Ověří a normalizuje politiku; chybějící klíče doplní z DEFAULT_POLICY.

    Odmítne neznámé klíče, tajemství v klíčích i hodnotách, záporná
    či nečíselná/NaN čísla, denní strop nad 8000 neuronů, týdenní
    strop nižší než denní (jsou-li oba kladné), obrácené cenové
    pásmo, procenta/skóre mimo 0-100 a příliš dlouhé seznamy/řetězce.
    Vrací nový dict, vstup nemění.
    """
    if not isinstance(policy, dict):
        raise ValueError("Politika musí být dict.")
    for key in policy:
        if not isinstance(key, str):
            raise ValueError("Politika: klíče musí být řetězce.")
        if _is_secret_like(key):
            raise ValueError("Politika nesmí obsahovat tajemství v klíčích.")
        if key not in DEFAULT_POLICY:
            raise ValueError(f"Politika: neznámý klíč {key}.")
    normalized = copy.deepcopy(DEFAULT_POLICY)
    for field in _BOOL_FIELDS:
        if field in policy:
            if not isinstance(policy[field], bool):
                raise ValueError(f"Politika: {field} musí být bool.")
            normalized[field] = policy[field]
    for field in _LIST_FIELDS:
        if field in policy:
            normalized[field] = _validate_list(field, policy[field])
    for field, (low, high) in _NUMBER_FIELDS.items():
        if field in policy:
            value = policy[field]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"Politika: {field} musí být číslo.")
            if not math.isfinite(value) or value < low or value > high:
                raise ValueError(
                    f"Politika: {field} musí být v rozsahu {low}-{high}.")
            normalized[field] = value
    if "valid_days" in policy:
        value = policy["valid_days"]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("Politika: valid_days musí být celé číslo.")
        if value < 1 or value > 90:
            raise ValueError("Politika: valid_days musí být 1-90.")
        normalized["valid_days"] = value
    daily = normalized["daily_neuron_cap"]
    weekly = normalized["weekly_neuron_cap"]
    if daily > 0 and weekly > 0 and weekly < daily:
        raise ValueError(
            "Politika: weekly_neuron_cap nesmí být nižší než daily_neuron_cap.")
    if normalized["price_min_eur"] > normalized["price_max_eur"]:
        raise ValueError(
            "Politika: price_min_eur nesmí být vyšší než price_max_eur.")
    return normalized


# ---------------------------------------------------------------------------
# Pomocné funkce: čas, řádky, sanitizace, hash, audit
# ---------------------------------------------------------------------------

def _now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _fmt(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _parse_time(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip().replace("T", " ").removesuffix("Z").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _dict_rows(cursor: sqlite3.Cursor) -> list[dict]:
    columns = [col[0] for col in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _one(conn: sqlite3.Connection, sql: str, params=()) -> dict | None:
    rows = _dict_rows(conn.execute(sql, params))
    return rows[0] if rows else None


def _check_actor(actor: str) -> str:
    if actor not in ACTORS:
        raise ValueError(f"Neznámý actor: {actor!r} (povolené: {ACTORS}).")
    return actor


def _check_idempotency_key(key: str | None) -> str | None:
    if key is None or key == "":
        return None
    if not isinstance(key, str) or len(key) > _MAX_IDEMPOTENCY_CHARS:
        raise ValueError(
            f"idempotency_key musí být řetězec do {_MAX_IDEMPOTENCY_CHARS} znaků.")
    if _is_secret_like(key):
        raise ValueError("idempotency_key nesmí obsahovat tajemství.")
    return key


def _sanitize(value, depth: int = 0):
    """Sanitizuje vstupy pro audit: pryč s tajemstvími, omezená velikost."""
    if depth > 4:
        return "[truncated]"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        if _SECRET_VALUE_RE.search(value) or _is_secret_like(value):
            return "[redacted]"
        return value[:500]
    if isinstance(value, (list, tuple)):
        return [_sanitize(item, depth + 1) for item in list(value)[:50]]
    if isinstance(value, dict):
        result = {}
        for key, item in list(value.items())[:50]:
            if not isinstance(key, str) or _is_secret_like(key):
                continue
            result[key[:80]] = _sanitize(item, depth + 1)
        return result
    return str(value)[:200]


def _canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _inputs_hash(action: str, entity_type: str, entity_id, actor: str,
                 sanitized_context) -> str:
    payload = {"action": action, "entity_type": entity_type,
               "entity_id": entity_id, "actor": actor,
               "context": sanitized_context}
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _stored_inputs_json(sanitized) -> str:
    text = _canonical_json(sanitized)
    if len(text) <= 8000:
        return text
    return _canonical_json({"_truncated": True, "preview": text[:4000]})


def _record_decision(conn, *, policy_id, policy_version, action, entity_type,
                     entity_id, decision, reasons, sanitized_inputs,
                     inputs_hash, actor, idempotency_key, now) -> int:
    cursor = conn.execute(
        "INSERT INTO autonomy_decisions (policy_id, policy_version, action,"
        " entity_type, entity_id, decision, reasons_json, inputs_json,"
        " inputs_hash, actor, idempotency_key, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (policy_id, policy_version, action, entity_type, entity_id,
         decision, _canonical_json(list(reasons)),
         _stored_inputs_json(sanitized_inputs), inputs_hash, actor,
         idempotency_key, _fmt(now)))
    return cursor.lastrowid


def _decision_row_to_dict(row: dict) -> dict:
    result = dict(row)
    for field, target in (("reasons_json", "reasons"),
                          ("inputs_json", "inputs")):
        try:
            result[target] = json.loads(result.pop(field) or "null")
        except (ValueError, TypeError):
            result[target] = [] if target == "reasons" else {}
    return result


def _find_by_idempotency(conn, key: str | None) -> dict | None:
    if not key:
        return None
    row = _one(conn, "SELECT * FROM autonomy_decisions"
                     " WHERE idempotency_key = ?", (key,))
    return _decision_row_to_dict(row) if row else None


def _kill_state(conn) -> dict:
    row = _one(conn, "SELECT kill_switch, kill_switch_reason, updated_by,"
                     " updated_at FROM autonomy_state WHERE id = 1")
    if row is None:
        # Chybějící řádek stavu = neznámý stav; fail-closed jako zapnutý.
        return {"kill_switch": True, "kill_switch_reason": "state_missing",
                "updated_by": None, "updated_at": None}
    return {"kill_switch": bool(row["kill_switch"]),
            "kill_switch_reason": row["kill_switch_reason"],
            "updated_by": row["updated_by"],
            "updated_at": row["updated_at"]}


# ---------------------------------------------------------------------------
# Politika: čtení, návrh, aktivace, zákaz, kill switch
# ---------------------------------------------------------------------------

_POLICY_COLUMNS = ("id, version, status, policy_json, created_by, created_at,"
                   " activated_by, activated_at, expires_at, kill_switch,"
                   " kill_switch_reason, superseded_at")


def _policy_row_to_dict(row: dict, kill: dict, now: datetime) -> dict:
    reasons: list[str] = []
    try:
        policy = validate_policy(json.loads(row["policy_json"]))
    except (ValueError, TypeError):
        policy = copy.deepcopy(DEFAULT_POLICY)
        reasons.append("policy_invalid")
    status = row["status"]
    expires = _parse_time(row["expires_at"])
    expired = status == "active" and (expires is None or expires <= now)
    if status != "active":
        reasons.append(f"policy_not_active:{status}")
    elif expired:
        reasons.append("policy_expired")
    if not policy["enabled"]:
        reasons.append("policy_not_enabled")
    if kill["kill_switch"]:
        reasons.append("kill_switch_engaged")
    usable = status == "active" and not expired and policy["enabled"] \
        and not kill["kill_switch"] and "policy_invalid" not in reasons
    return {
        "policy_id": row["id"], "version": row["version"],
        "status": "expired" if expired else status,
        "db_status": status, "policy": policy,
        "created_by": row["created_by"], "created_at": row["created_at"],
        "activated_by": row["activated_by"],
        "activated_at": row["activated_at"],
        "expires_at": row["expires_at"],
        "superseded_at": row["superseded_at"],
        "kill_switch": kill["kill_switch"],
        "kill_switch_reason": kill["kill_switch_reason"],
        "usable": usable, "reasons": reasons,
    }


def get_policy(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    """Vrátí aktivní politiku a její použitelnost; bez aktivní bezpečný default.

    ``usable`` je True jen pro aktivní, neexpirovanou, zapnutou
    (``enabled``) politiku bez kill switche a s platným JSON.
    Expirovaná aktivní politika se hlásí ``status='expired'`` (DB se
    při čtení nemění). Poškozené JSON v DB = default + ``usable=False``.
    """
    moment = _now(now)
    kill = _kill_state(conn)
    row = _one(conn, f"SELECT {_POLICY_COLUMNS} FROM autonomy_policies"
                     " WHERE status = 'active' ORDER BY version DESC LIMIT 1")
    if row is None:
        reasons = ["no_active_policy"]
        if kill["kill_switch"]:
            reasons.append("kill_switch_engaged")
        return {"policy_id": None, "version": None, "status": "none",
                "db_status": None,
                "policy": copy.deepcopy(DEFAULT_POLICY),
                "created_by": None, "created_at": None,
                "activated_by": None, "activated_at": None,
                "expires_at": None, "superseded_at": None,
                "kill_switch": kill["kill_switch"],
                "kill_switch_reason": kill["kill_switch_reason"],
                "usable": False, "reasons": reasons}
    return _policy_row_to_dict(row, kill, moment)


def list_policies(conn: sqlite3.Connection, limit: int = 20,
                  now: datetime | None = None) -> list[dict]:
    """Nejnovější verze politik (včetně draftů), nejvýš ``limit``."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit musí být kladné celé číslo.")
    moment = _now(now)
    kill = _kill_state(conn)
    rows = _dict_rows(conn.execute(
        f"SELECT {_POLICY_COLUMNS} FROM autonomy_policies"
        " ORDER BY version DESC LIMIT ?", (min(limit, 500),)))
    return [_policy_row_to_dict(row, kill, moment) for row in rows]


def propose_policy(conn: sqlite3.Connection, policy, actor: str = "muse",
                   idempotency_key: str = "",
                   now: datetime | None = None) -> dict:
    """Navrhne novou verzi politiky jako ``draft``; nikdy ji neaktivuje.

    Idempotentní přes ``autonomy_policies.idempotency_key``: stejný
    klíč + stejná normalizovaná politika vrací původní návrh, jiná
    politika se stejným klíčem je konflikt (ValueError). Návrh se
    auditovně eviduje jako rozhodnutí ``policy_propose/needs_owner``.
    """
    _check_actor(actor)
    key = _check_idempotency_key(idempotency_key)
    normalized = validate_policy(policy)
    moment = _now(now)
    policy_json = _canonical_json(normalized)
    if key:
        existing = _one(conn, f"SELECT {_POLICY_COLUMNS} FROM autonomy_policies"
                              " WHERE idempotency_key = ?", (key,))
        if existing is not None:
            if existing["policy_json"] != policy_json:
                raise ValueError(
                    "Idempotency konflikt: klíč už patří jiné politice.")
            return _policy_row_to_dict(existing, _kill_state(conn), moment)
    with conn:
        row = _one(conn, "SELECT COALESCE(MAX(version), 0) AS v"
                         " FROM autonomy_policies")
        version = int(row["v"]) + 1
        cursor = conn.execute(
            "INSERT INTO autonomy_policies (version, status, policy_json,"
            " created_by, created_at, idempotency_key)"
            " VALUES (?, 'draft', ?, ?, ?, ?)",
            (version, policy_json, actor, _fmt(moment), key))
        policy_id = cursor.lastrowid
        sanitized = {"policy": normalized, "version": version}
        _record_decision(
            conn, policy_id=policy_id, policy_version=version,
            action="policy_propose", entity_type="autonomy_policy",
            entity_id=policy_id, decision="needs_owner",
            reasons=["policy_proposed_awaiting_owner_activation"],
            sanitized_inputs=sanitized,
            inputs_hash=_inputs_hash("policy_propose", "autonomy_policy",
                                     policy_id, actor, sanitized),
            actor=actor,
            idempotency_key=f"policy_propose:{key}" if key else None,
            now=moment)
    created = _one(conn, f"SELECT {_POLICY_COLUMNS} FROM autonomy_policies"
                         " WHERE id = ?", (policy_id,))
    return _policy_row_to_dict(created, _kill_state(conn), moment)


def _find_policy(conn, policy_id, version) -> dict:
    if version is not None:
        row = _one(conn, f"SELECT {_POLICY_COLUMNS} FROM autonomy_policies"
                         " WHERE version = ?", (version,))
    elif isinstance(policy_id, int) and not isinstance(policy_id, bool):
        row = _one(conn, f"SELECT {_POLICY_COLUMNS} FROM autonomy_policies"
                         " WHERE id = ?", (policy_id,))
    else:
        raise ValueError("Zadej policy_id (int) nebo version=...")
    if row is None:
        raise ValueError("Politika neexistuje.")
    return row


def _require_owner(authority, what: str) -> None:
    if not isinstance(authority, OwnerAuthority):
        raise PermissionError(
            f"{what} smí jen majitel přes GUI (OwnerAuthority),"
            " ne řetězcový parametr ani muse.")


def activate_policy(conn: sqlite3.Connection, policy_id=None,
                    authority: OwnerAuthority | None = None, *,
                    version: int | None = None,
                    now: datetime | None = None) -> dict:
    """Aktivuje draft politiku; jen majitel (OwnerAuthority).

    Předchozí aktivní politika se označí ``superseded``, nové se
    nastaví ``expires_at = nyní + valid_days``. Opakovaná aktivace
    téže aktivní politiky majitelem prodlouží platnost. Superseded/
    disabled politiku aktivovat nelze (navrhni novou verzi).
    Aktivace při zapnutém kill switchi je možná, ale politika není
    použitelná, dokud majitel kill switch neuvolní.
    """
    _require_owner(authority, "Aktivovat politiku")
    moment = _now(now)
    row = _find_policy(conn, policy_id, version)
    if row["status"] not in ("draft", "active"):
        raise ValueError(
            f"Politiku ve stavu {row['status']} nelze aktivovat;"
            " navrhni novou verzi.")
    policy = validate_policy(json.loads(row["policy_json"]))
    kill = _kill_state(conn)
    expires = _fmt(moment + timedelta(days=policy["valid_days"]))
    with conn:
        conn.execute(
            "UPDATE autonomy_policies SET status = 'superseded',"
            " superseded_at = ? WHERE status = 'active' AND id != ?",
            (_fmt(moment), row["id"]))
        conn.execute(
            "UPDATE autonomy_policies SET status = 'active',"
            " activated_by = 'owner', activated_at = ?, expires_at = ?,"
            " superseded_at = NULL, kill_switch = ?,"
            " kill_switch_reason = ? WHERE id = ?",
            (_fmt(moment), expires, 1 if kill["kill_switch"] else 0,
             kill["kill_switch_reason"] if kill["kill_switch"] else None,
             row["id"]))
        sanitized = {"version": row["version"], "expires_at": expires,
                     "kill_switch": kill["kill_switch"]}
        _record_decision(
            conn, policy_id=row["id"], policy_version=row["version"],
            action="policy_activate", entity_type="autonomy_policy",
            entity_id=row["id"], decision="allow",
            reasons=["policy_activated_by_owner"],
            sanitized_inputs=sanitized,
            inputs_hash=_inputs_hash("policy_activate", "autonomy_policy",
                                     row["id"], "owner", sanitized),
            actor="owner", idempotency_key=None, now=moment)
    return get_policy(conn, now=moment)


def disable_policy(conn: sqlite3.Connection, policy_id=None,
                   authority: OwnerAuthority | None = None, *,
                   version: int | None = None,
                   now: datetime | None = None) -> dict:
    """Zakáže politiku (draft i aktivní); jen majitel. Muse má kill switch."""
    _require_owner(authority, "Zakázat politiku")
    moment = _now(now)
    row = _find_policy(conn, policy_id, version)
    with conn:
        conn.execute(
            "UPDATE autonomy_policies SET status = 'disabled' WHERE id = ?",
            (row["id"],))
        sanitized = {"version": row["version"]}
        _record_decision(
            conn, policy_id=row["id"], policy_version=row["version"],
            action="policy_disable", entity_type="autonomy_policy",
            entity_id=row["id"], decision="deny",
            reasons=["policy_disabled_by_owner"],
            sanitized_inputs=sanitized,
            inputs_hash=_inputs_hash("policy_disable", "autonomy_policy",
                                     row["id"], "owner", sanitized),
            actor="owner", idempotency_key=None, now=moment)
    disabled = _one(conn, f"SELECT {_POLICY_COLUMNS} FROM autonomy_policies"
                          " WHERE id = ?", (row["id"],))
    return _policy_row_to_dict(disabled, _kill_state(conn), moment)


def engage_kill_switch(conn: sqlite3.Connection, reason: str,
                       actor: str = "muse",
                       now: datetime | None = None) -> dict:
    """Zapne globální kill switch; smí muse/system/owner (nouzová brzda).

    Funguje i bez aktivní politiky (stav drží ``autonomy_state``).
    Důvod je povinný a nesmí obsahovat tajemství. Vrací stav.
    """
    _check_actor(actor)
    if not isinstance(reason, str) or not reason.strip() \
            or len(reason) > 500 or _is_secret_like(reason) \
            or _SECRET_VALUE_RE.search(reason):
        raise ValueError("Důvod kill switche je povinný (max 500 znaků,"
                         " bez tajemství).")
    reason = reason.strip()
    moment = _now(now)
    active = _one(conn, "SELECT id, version FROM autonomy_policies"
                        " WHERE status = 'active' LIMIT 1")
    with conn:
        conn.execute(
            "INSERT INTO autonomy_state (id, kill_switch,"
            " kill_switch_reason, updated_by, updated_at)"
            " VALUES (1, 1, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET kill_switch = 1,"
            " kill_switch_reason = excluded.kill_switch_reason,"
            " updated_by = excluded.updated_by,"
            " updated_at = excluded.updated_at",
            (reason, actor, _fmt(moment)))
        conn.execute(
            "UPDATE autonomy_policies SET kill_switch = 1,"
            " kill_switch_reason = ? WHERE status = 'active'", (reason,))
        sanitized = {"reason": reason}
        _record_decision(
            conn, policy_id=active["id"] if active else None,
            policy_version=active["version"] if active else None,
            action="kill_switch_engage", entity_type="autonomy_state",
            entity_id=1, decision="deny",
            reasons=["kill_switch_engaged"], sanitized_inputs=sanitized,
            inputs_hash=_inputs_hash("kill_switch_engage", "autonomy_state",
                                     1, actor, sanitized),
            actor=actor, idempotency_key=None, now=moment)
    return _kill_state(conn)


def release_kill_switch(conn: sqlite3.Connection,
                        authority: OwnerAuthority | None = None,
                        reason: str = "",
                        now: datetime | None = None) -> dict:
    """Uvolní kill switch; jen majitel (OwnerAuthority). Vrací stav."""
    _require_owner(authority, "Uvolnit kill switch")
    if reason and (not isinstance(reason, str) or len(reason) > 500
                   or _is_secret_like(reason)):
        raise ValueError("Důvod uvolnění nesmí obsahovat tajemství.")
    moment = _now(now)
    was_engaged = _kill_state(conn)["kill_switch"]
    active = _one(conn, "SELECT id, version FROM autonomy_policies"
                        " WHERE status = 'active' LIMIT 1")
    with conn:
        conn.execute(
            "INSERT INTO autonomy_state (id, kill_switch,"
            " kill_switch_reason, updated_by, updated_at)"
            " VALUES (1, 0, NULL, 'owner', ?)"
            " ON CONFLICT(id) DO UPDATE SET kill_switch = 0,"
            " kill_switch_reason = NULL, updated_by = 'owner',"
            " updated_at = excluded.updated_at", (_fmt(moment),))
        conn.execute(
            "UPDATE autonomy_policies SET kill_switch = 0,"
            " kill_switch_reason = NULL WHERE status = 'active'")
        sanitized = {"reason": reason, "was_engaged": was_engaged}
        _record_decision(
            conn, policy_id=active["id"] if active else None,
            policy_version=active["version"] if active else None,
            action="kill_switch_release", entity_type="autonomy_state",
            entity_id=1, decision="allow",
            reasons=["kill_switch_released_by_owner" if was_engaged
                     else "kill_switch_already_released"],
            sanitized_inputs=sanitized,
            inputs_hash=_inputs_hash("kill_switch_release", "autonomy_state",
                                     1, "owner", sanitized),
            actor="owner", idempotency_key=None, now=moment)
    return _kill_state(conn)


def list_decisions(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    """Nejnovější auditní rozhodnutí (včetně návrhů a kill switche)."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit musí být kladné celé číslo.")
    rows = _dict_rows(conn.execute(
        "SELECT * FROM autonomy_decisions ORDER BY id DESC LIMIT ?",
        (min(limit, 500),)))
    return [_decision_row_to_dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Evaluate: brána autonomních akcí
# ---------------------------------------------------------------------------

_CATEGORY_ACTIONS = ("research", "generation", "candidate_select",
                     "composition", "delivery", "draft", "publish")
_REQUIRE_CATEGORY_OR_THEME = ("generation", "draft", "publish")
_TEXT_FIELDS = ("text", "title", "description", "category", "theme",
                "motif", "prompt", "name", "tags")


def _context_number(context: dict, aliases: tuple[str, ...],
                    canonical: str, needs: list[str]):
    """Číslo z kontextu; chybějící = None, neplatné/záporné = needs_owner."""
    for alias in aliases:
        if alias in context and context[alias] is not None:
            value = context[alias]
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value) or value < 0:
                needs.append(f"invalid_context:{canonical}")
                return None
            return float(value)
    return None


def _context_bool(context: dict, field: str, needs: list[str]):
    if field not in context or context[field] is None:
        return None
    if not isinstance(context[field], bool):
        needs.append(f"invalid_context:{field}")
        return None
    return context[field]


def _forbidden_hit(policy: dict, context: dict) -> str | None:
    terms = [term.lower() for term in policy["forbidden_terms"]]
    if not terms:
        return None
    haystacks = []
    for field in _TEXT_FIELDS:
        value = context.get(field)
        if isinstance(value, str):
            haystacks.append(value.lower())
        elif isinstance(value, (list, tuple)):
            haystacks.extend(str(item).lower() for item in value)
    for term in terms:
        if any(term in haystack for haystack in haystacks):
            return term
    return None


def _evaluate_rules(action: str, context: dict,
                    current: dict) -> tuple[list[str], list[str]]:
    """Vrátí (deny_reasons, needs_owner_reasons) pro danou akci a politiku."""
    policy = current["policy"]
    deny: list[str] = []
    needs: list[str] = []

    hit = _forbidden_hit(policy, context)
    if hit is not None:
        deny.append(f"forbidden_term:{hit}")

    if not current["usable"]:
        # Bez použitelné politiky se další pravidla nevyhodnocují jako
        # allow; důvody z get_policy (no_active/expired/disabled/
        # not_enabled/kill_switch) stačí a akce čeká na majitele.
        needs.extend(current["reasons"] or ["policy_not_usable"])
        return deny, needs

    if action not in policy["allowed_actions"]:
        needs.append(f"action_not_allowed:{action}")
    if action == "draft" and not policy["auto_draft"]:
        needs.append("auto_draft_disabled")
    if action == "publish" and not policy["auto_publish"]:
        needs.append("auto_publish_disabled")
    if action == "price_change" and not policy["auto_price_change"]:
        needs.append("auto_price_change_disabled")
    if action == "scheduler":
        target = context.get("scheduled_action") or context.get("target_action")
        if target is not None and target not in policy["allowed_actions"]:
            needs.append(f"scheduled_action_not_allowed:{target}")

    # Kategorie / téma.
    if action in _CATEGORY_ACTIONS:
        present = {}
        for field, allowed_field in (("category", "allowed_categories"),
                                     ("theme", "allowed_themes")):
            value = context.get(field)
            if value is None or value == "":
                continue
            if not isinstance(value, str):
                needs.append(f"invalid_context:{field}")
                continue
            present[field] = value
            allowed = {item.lower() for item in policy[allowed_field]}
            if value.strip().lower() not in allowed:
                needs.append(f"{field}_not_allowed:{value.strip()[:80]}")
        if action in _REQUIRE_CATEGORY_OR_THEME and not present:
            needs.append("category_or_theme_missing")

    # Neurony a finance (chybějící used_* = 0; kumulativní strop
    # navíc hlídá quota ledger generování, politika je druhá brána).
    estimate = _context_number(
        context, ("neuron_estimate", "estimated_neurons", "neurons"),
        "neuron_estimate", needs)
    if action == "generation" and estimate is None \
            and "invalid_context:neuron_estimate" not in needs:
        needs.append("neuron_estimate_missing")
    if estimate is not None:
        used_today = _context_number(
            context, ("used_today", "neurons_used_today"), "used_today",
            needs) or 0.0
        used_week = _context_number(
            context, ("used_week", "neurons_used_week"), "used_week",
            needs) or 0.0
        if used_today + estimate > policy["daily_neuron_cap"]:
            deny.append("neuron_daily_cap_exceeded")
        if used_week + estimate > policy["weekly_neuron_cap"]:
            deny.append("neuron_weekly_cap_exceeded")
    cost = _context_number(context, ("cost_eur",), "cost_eur", needs)
    if cost is not None:
        used_eur = _context_number(
            context, ("financial_used_eur", "used_eur", "spent_eur"),
            "financial_used_eur", needs) or 0.0
        if used_eur + cost > policy["financial_cap_eur"]:
            deny.append("financial_cap_exceeded")

    # Skóre / marže / QC minima.
    score_rules = (
        ("opportunity_score", ("opportunity_score",),
         policy["min_opportunity_score"], action == "candidate_select"),
        ("margin_percent", ("margin_percent",),
         policy["min_margin_percent"], action == "publish"),
        ("qc_score", ("qc_score",), policy["min_qc_score"],
         policy["min_qc_score"] > 0
         and action in ("delivery", "draft", "publish")),
    )
    for field, aliases, minimum, required in score_rules:
        value = _context_number(context, aliases, field, needs)
        if value is None:
            if required and f"invalid_context:{field}" not in needs:
                needs.append(f"{field}_missing")
        elif value < minimum:
            deny.append(f"{field}_below_min")

    # Cena a její změna.
    price = _context_number(
        context, ("new_price_eur", "price_eur", "price"), "price_eur", needs)
    if action in ("draft", "publish", "price_change") and price is None \
            and "invalid_context:price_eur" not in needs:
        needs.append("price_missing")
    if price is not None and action in ("draft", "publish", "price_change"):
        if price < policy["price_min_eur"] or price > policy["price_max_eur"]:
            deny.append("price_out_of_band")
    if action == "price_change":
        change = _context_number(
            context, ("price_change_percent",), "price_change_percent", needs)
        if change is None and price is not None:
            old_price = _context_number(
                context, ("old_price_eur", "current_price_eur"),
                "old_price_eur", needs)
            if old_price is None:
                if "invalid_context:old_price_eur" not in needs:
                    needs.append("old_price_missing")
            elif old_price == 0:
                needs.append("invalid_context:old_price_eur")
            else:
                change = abs(price - old_price) / old_price * 100.0
        if change is not None and change > policy["price_max_change_percent"]:
            deny.append("price_change_exceeds_max_percent")

    # Blokery: výslovné blokery zastaví každou následkovou akci.
    consequential = action not in ("sync", "snapshot", "research",
                                   "scheduler", "backup")
    blockers = context.get("blockers")
    no_blockers = _context_bool(context, "no_blockers", needs)
    if isinstance(blockers, (list, tuple)):
        no_blockers = len(blockers) == 0
    elif isinstance(blockers, (int, float)) and not isinstance(blockers, bool):
        no_blockers = blockers == 0
    elif blockers is not None and no_blockers is None:
        needs.append("invalid_context:blockers")
    if consequential and no_blockers is False:
        deny.append("blockers_present")

    # Podmínky draft/publish (a licence pro delivery).
    disclosure = context.get("ai_disclosure")
    if isinstance(disclosure, str):
        disclosure = bool(disclosure.strip())
    elif disclosure is not None and not isinstance(disclosure, bool):
        needs.append("invalid_context:ai_disclosure")
        disclosure = None
    condition_rules = []
    if action in ("draft", "publish", "delivery"):
        condition_rules.append(
            ("license_complete", policy["require_license_complete"],
             _context_bool(context, "license_complete", needs)))
    if action in ("draft", "publish"):
        condition_rules.append(
            ("delivery_verified", policy["require_delivery_verified"],
             _context_bool(context, "delivery_verified", needs)))
        condition_rules.append(
            ("ai_disclosure", policy["require_ai_disclosure"], disclosure))
        condition_rules.append(
            ("no_blockers", policy["require_no_blockers"], no_blockers))
    for field, required, value in condition_rules:
        if not required:
            continue
        if value is None:
            if f"invalid_context:{field}" not in needs \
                    and not (field == "no_blockers" and consequential
                             and no_blockers is False):
                needs.append(f"{field}_missing")
        elif value is False and f"{field}_false" not in deny \
                and not (field == "no_blockers"
                         and "blockers_present" in deny):
            deny.append(f"{field}_false")

    return deny, needs


def evaluate(conn: sqlite3.Connection, action: str, context: dict | None = None,
             entity_type: str = "", entity_id=None, actor: str = "muse",
             idempotency_key: str = "", record: bool = True,
             now: datetime | None = None) -> dict:
    """Vyhodnotí autonomní akci proti aktivní politice a auditovně ji zapíše.

    Vrací dict s ``decision`` (allow/deny/needs_owner), ``reasons``,
    ``policy_id``/``policy_version``, ``inputs_hash``,
    ``decision_id`` (None při ``record=False``) a
    ``idempotent_replay``. Vstupy se před uložením sanitizují
    (tajemství pryč, omezená velikost); hash je deterministický
    z akce, entity, actora a sanitizovaného kontextu.

    Idempotence: stejný klíč + stejný hash vrací původní rozhodnutí
    bez nového záznamu, stejný klíč + jiný hash je ValueError.
    Neznámá akce/actor je ValueError; chybějící tabulky v15 se
    projeví jako sqlite chyba (fail-closed, žádné allow bez auditu).
    """
    if action not in ACTIONS:
        raise ValueError(f"Neznámá akce: {action!r} (povolené: {ACTIONS}).")
    _check_actor(actor)
    if context is None:
        context = {}
    if not isinstance(context, dict):
        raise ValueError("context musí být dict.")
    if not isinstance(entity_type, str) or len(entity_type) > 80:
        raise ValueError("entity_type musí být řetězec do 80 znaků.")
    if entity_id is not None and (isinstance(entity_id, bool)
                                  or not isinstance(entity_id, (int, str))
                                  or (isinstance(entity_id, str)
                                      and len(entity_id) > 128)):
        raise ValueError("entity_id musí být int, krátký řetězec, nebo None.")
    key = _check_idempotency_key(idempotency_key)
    moment = _now(now)
    sanitized = _sanitize(context)
    inputs_hash = _inputs_hash(action, entity_type, entity_id, actor, sanitized)

    existing = _find_by_idempotency(conn, key)
    if existing is not None:
        if existing["inputs_hash"] != inputs_hash \
                or existing["action"] != action:
            raise ValueError(
                "Idempotency konflikt: klíč už patří jinému rozhodnutí.")
        return {"decision": existing["decision"],
                "reasons": existing["reasons"],
                "policy_id": existing["policy_id"],
                "policy_version": existing["policy_version"],
                "inputs_hash": existing["inputs_hash"],
                "decision_id": existing["id"], "action": action,
                "entity_type": existing["entity_type"],
                "entity_id": existing["entity_id"],
                "actor": existing["actor"], "idempotent_replay": True,
                "kill_switch": _kill_state(conn)["kill_switch"],
                "policy_status": get_policy(conn, now=moment)["status"]}

    current = get_policy(conn, now=moment)
    deny, needs = _evaluate_rules(action, context, current)
    decision = "deny" if deny else "needs_owner" if needs else "allow"
    reasons = deny + needs
    if decision == "allow":
        reasons = ["policy_allows_action"]
    decision_id = None
    if record:
        try:
            with conn:
                decision_id = _record_decision(
                    conn, policy_id=current["policy_id"],
                    policy_version=current["version"], action=action,
                    entity_type=entity_type, entity_id=entity_id,
                    decision=decision, reasons=reasons,
                    sanitized_inputs=sanitized, inputs_hash=inputs_hash,
                    actor=actor, idempotency_key=key, now=moment)
        except sqlite3.IntegrityError:
            # Souběžný zápis se stejným klíčem: replay, nebo konflikt.
            raced = _find_by_idempotency(conn, key)
            if raced is not None and raced["inputs_hash"] == inputs_hash:
                return evaluate(conn, action, context,
                                entity_type=entity_type, entity_id=entity_id,
                                actor=actor, idempotency_key=idempotency_key,
                                record=record, now=moment)
            raise ValueError(
                "Idempotency konflikt: klíč už patří jinému rozhodnutí.")
    return {"decision": decision, "reasons": reasons,
            "policy_id": current["policy_id"],
            "policy_version": current["version"],
            "inputs_hash": inputs_hash, "decision_id": decision_id,
            "action": action, "entity_type": entity_type,
            "entity_id": entity_id, "actor": actor,
            "idempotent_replay": False,
            "kill_switch": current["kill_switch"],
            "policy_status": current["status"]}


# ---------------------------------------------------------------------------
# Evidence autonomního schválení pro publikační bránu koordinátora
# ---------------------------------------------------------------------------

def record_policy_approval(conn: sqlite3.Connection, listing_id: int,
                           evaluation: dict, actor: str = "muse",
                           idempotency_key: str = "",
                           now: datetime | None = None) -> dict:
    """Eviduje autonomní allow pro draft/publish jako autonomy_decision.

    Nikdy nevytváří řádek v ``approvals`` ani ``decided_by='owner'``.
    ``evaluation`` má být čerstvý výstup :func:`evaluate`; funkce
    znovu ověří, že politika je stále použitelná, verze souhlasí,
    kill switch je vypnutý a akce je politikou povolená, jinak
    PermissionError. Už zaznamenané rozhodnutí (``decision_id``)
    se ověří a vrátí bez duplicity; nezaznamenané (``record=False``)
    se zapíše s odvozeným idempotency klíčem.
    """
    _check_actor(actor)
    if isinstance(listing_id, bool) or not isinstance(listing_id, int):
        raise ValueError("listing_id musí být int.")
    if not isinstance(evaluation, dict):
        raise ValueError("evaluation musí být dict z evaluate().")
    action = evaluation.get("action")
    if action not in ("draft", "publish"):
        raise ValueError("Policy approval platí jen pro draft/publish.")
    if evaluation.get("decision") != "allow":
        raise PermissionError(
            "Autonomní schválení lze evidovat jen pro rozhodnutí allow.")
    inputs_hash = evaluation.get("inputs_hash")
    if not isinstance(inputs_hash, str) or not inputs_hash:
        raise ValueError("evaluation postrádá inputs_hash z evaluate().")
    moment = _now(now)
    current = get_policy(conn, now=moment)
    policy = current["policy"]
    auto_ok = policy["auto_draft"] if action == "draft" \
        else policy["auto_publish"]
    if not current["usable"] or not auto_ok \
            or action not in policy["allowed_actions"] \
            or evaluation.get("policy_version") != current["version"] \
            or evaluation.get("policy_id") != current["policy_id"]:
        raise PermissionError(
            "Politika už není použitelná nebo nesouhlasí s evaluací;"
            " autonomní schválení se neeviduje.")

    decision_id = evaluation.get("decision_id")
    if decision_id is not None:
        row = _one(conn, "SELECT * FROM autonomy_decisions WHERE id = ?",
                   (decision_id,))
        if row is None or row["decision"] != "allow" \
                or row["action"] != action \
                or row["inputs_hash"] != inputs_hash \
                or row["entity_type"] != "listings" \
                or row["entity_id"] != listing_id:
            raise PermissionError(
                "Zaznamenané rozhodnutí neodpovídá listingu/akci/hashi.")
        return {"decision_id": row["id"], "action": action,
                "listing_id": listing_id,
                "policy_id": row["policy_id"],
                "policy_version": row["policy_version"],
                "inputs_hash": inputs_hash, "already_recorded": True}

    key = _check_idempotency_key(idempotency_key) or (
        f"policy-approval:{action}:{listing_id}:{inputs_hash[:32]}")
    existing = _find_by_idempotency(conn, key)
    if existing is not None:
        if existing["inputs_hash"] != inputs_hash \
                or existing["action"] != action:
            raise ValueError(
                "Idempotency konflikt: klíč už patří jinému rozhodnutí.")
        return {"decision_id": existing["id"], "action": action,
                "listing_id": listing_id,
                "policy_id": existing["policy_id"],
                "policy_version": existing["policy_version"],
                "inputs_hash": inputs_hash, "already_recorded": True}
    sanitized = _sanitize(evaluation.get("inputs") or
                          {"listing_id": listing_id, "action": action,
                           "source_inputs_hash": inputs_hash})
    reasons = list(evaluation.get("reasons") or ["policy_allows_action"])
    if "policy_approval_recorded" not in reasons:
        reasons.append("policy_approval_recorded")
    with conn:
        new_id = _record_decision(
            conn, policy_id=current["policy_id"],
            policy_version=current["version"], action=action,
            entity_type="listings", entity_id=listing_id, decision="allow",
            reasons=reasons, sanitized_inputs=sanitized,
            inputs_hash=inputs_hash, actor=actor, idempotency_key=key,
            now=moment)
    return {"decision_id": new_id, "action": action,
            "listing_id": listing_id, "policy_id": current["policy_id"],
            "policy_version": current["version"],
            "inputs_hash": inputs_hash, "already_recorded": False}


def verify_policy_decision(conn: sqlite3.Connection, decision_id: int, *,
                           action: str, listing_id: int,
                           inputs_hash: str | None = None,
                           now: datetime | None = None) -> dict | None:
    """Ověří evidované autonomní allow pro bránu koordinátora, jinak None.

    Rozhodnutí musí být allow pro danou akci a listing, případně
    souhlasit hash, a politika, pod kterou vzniklo, musí být stále
    aktivní a použitelná (kill switch/expirace/supersede bránu
    znovu zavřou). Náhrada za falešné owner schválení to není:
    majitelovo schválení dál ověřuje ``manager.audit``.
    """
    if action not in ("draft", "publish"):
        raise ValueError("Policy decision platí jen pro draft/publish.")
    row = _one(conn, "SELECT * FROM autonomy_decisions WHERE id = ?",
               (decision_id,))
    if row is None or row["decision"] != "allow" or row["action"] != action \
            or row["entity_type"] != "listings" \
            or row["entity_id"] != listing_id:
        return None
    if inputs_hash is not None and row["inputs_hash"] != inputs_hash:
        return None
    current = get_policy(conn, now=_now(now))
    if not current["usable"] or row["policy_id"] != current["policy_id"] \
            or row["policy_version"] != current["version"]:
        return None
    return _decision_row_to_dict(row)
