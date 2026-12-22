"""Přístupová vrstva MCP serveru (bod 110): scopes, audit, potvrzení.

Risk třídy nástrojů podle vzoru Inzerty:
- ``R`` čtení (vč. živého čtení Etsy API),
- ``W`` lokální zápis,
- ``X`` externí akce (Etsy zápis, AI API se spotřebou kvóty),
- ``D`` destruktivní.

Klíče: ``MCP_READ_KEY`` = R, ``MCP_WRITE_KEY`` = R+W+X,
``MCP_ADMIN_KEY`` = R+W+X+D. Starý ``MCP_API_TOKEN`` se migruje jako
write klíč (R+W+X, nikdy D) s varováním v logu; prázdný klíč nikdy
neznamená „bez autentizace“ (fail-closed, viz server.py).

Dvoufázové potvrzení: dry-run destruktivní/živé Etsy akce vydá
jednorázový ``confirm_token`` (platnost 5 minut) vázaný na nástroj,
hash argumentů a scope volajícího; živé provedení bez platného
tokenu se odmítne. ``idempotency_key`` na zápisech: opakované volání
se stejným klíčem a argumenty vrátí uložený úspěšný výsledek místo
duplicitního provedení.

Audit: strukturovaný JSONL záznam (``data/mcp_audit.jsonl``, přepis
``MCP_AUDIT_PATH``) pro každé volání; u W/X/D je zápis záznamu
„started“ podmínkou provedení (fail-closed), čtení auditu přes
nástroj ``etsybrowser_audit_list``. Argumenty se maskují rekurzivně.
"""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import setup_logger

logger = setup_logger("mcp_server.access")

# Risk třída každého nástroje; registr TOOLS v service_layer musí
# přesně odpovídat (hlídá test katalogu docs/mcp-tool-catalog.json).
TOOL_RISK: Dict[str, str] = {
    # R — čtení
    "etsybrowser_health": "R",
    "etsybrowser_audit_list": "R",
    "manager_overview": "R",
    "manager_opportunity_queue": "R",
    "manager_pending_approvals": "R",
    "manager_analytics_dashboard": "R",
    "manager_weekly_report": "R",
    "manager_monitoring": "R",
    "manager_seasonal_calendar": "R",
    "manager_publication_blockers": "R",
    "manager_list_experiments": "R",
    "manager_price_recommendation": "R",
    "manager_costs": "R",
    "manager_keywords": "R",
    "manager_license_status": "R",
    "mockup_templates": "R",
    "products_list": "R",
    "product_detail": "R",
    "gui_diagnostics": "R",
    "etsy_status": "R",
    "research_list": "R",
    "research_detail": "R",
    "research_settings": "R",
    "generation_estimate": "R",
    "jobs_status": "R",
    "jobs_list": "R",
    "jobs_get": "R",
    "jobs_log": "R",
    "job_result": "R",
    "search": "R",
    "fetch_resource": "R",
    "manager_price_calculate": "R",
    "mockup_render_preview": "R",
    "etsy_shop_info": "R",
    "etsy_listing": "R",
    "etsy_shop_listings": "R",
    # W — lokální zápis
    "manager_backup_database": "W",
    "manager_import_products": "W",
    "manager_import_product_files": "W",
    "manager_import_research_runs": "W",
    "manager_cloud_backup": "W",
    "mockup_save_to_product": "W",
    "jobs_cancel": "W",
    "manager_request_approval": "W",
    "manager_transition_idea_to_production": "W",
    "manager_apply_price_change": "W",
    # X — externí / kvóta
    "start_seo_generation": "X",
    "start_image_generation": "X",
    "start_etsy_draft": "X",
    "start_etsy_sync": "X",
    "etsy_activate_listing": "X",
    # D — destruktivní
    "etsy_delete_draft": "D",
}

SCOPE_RISK = {
    "read": frozenset({"R"}),
    "write": frozenset({"R", "W", "X"}),
    "admin": frozenset({"R", "W", "X", "D"}),
}

# Nástroje vyžadující dvoufázové potvrzení (D + živé Etsy zápisy).
CONFIRM_TOOLS = frozenset({
    "etsy_delete_draft",
    "etsy_activate_listing",
    "start_etsy_draft",
})

# Nástroje sahající na síť / externí svět (openWorldHint).
OPEN_WORLD_TOOLS = frozenset({
    "gui_diagnostics",
    "etsy_shop_info",
    "etsy_listing",
    "etsy_shop_listings",
    "start_seo_generation",
    "start_image_generation",
    "start_etsy_draft",
    "start_etsy_sync",
    "etsy_activate_listing",
    "etsy_delete_draft",
})

CONFIRM_TTL_SECONDS = 300

# Scope aktuálního HTTP volání; nastavuje middleware v server.py.
# None = lokální volání v procesu (stdio, GUI, testy) — důvěryhodný
# majitelův proces, scope se nevynucuje, audit actor je "local".
current_scope: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "mcp_current_scope", default=None)


def scope_allows(scope: Optional[str], tool: str) -> bool:
    """Smí daný scope volat nástroj? Lokální volání (None) smí vše."""
    if scope is None:
        return True
    risk = TOOL_RISK.get(tool)
    if risk is None:
        return False
    return risk in SCOPE_RISK.get(scope, frozenset())


def tools_for_scope(scope: Optional[str]) -> list:
    """Jména nástrojů viditelných pro scope (tools/list filtr)."""
    return [name for name in TOOL_RISK if scope_allows(scope, name)]


def annotations_for(tool: str) -> dict:
    """Pravdivé MCP anotace podle risk třídy."""
    risk = TOOL_RISK.get(tool, "W")
    return {
        "readOnlyHint": risk == "R",
        "destructiveHint": risk == "D" or tool == "jobs_cancel",
        "idempotentHint": risk == "R",
        "openWorldHint": tool in OPEN_WORLD_TOOLS,
    }


def resolve_scope(settings, presented: str) -> Optional[str]:
    """Scope pro předložený Bearer klíč; porovnání konstantním časem.

    Pořadí admin → write → read → legacy token (write). Prázdný
    předložený i prázdný nakonfigurovaný klíč nikdy nesedí.
    """
    if not presented:
        return None
    candidates = (
        ("admin", settings.admin_key),
        ("write", settings.write_key),
        ("read", settings.read_key),
        ("write", settings.api_token),  # migrace MCP_API_TOKEN
    )
    for scope, key in candidates:
        if key and hmac.compare_digest(presented, key):
            return scope
    return None


def any_key_configured(settings) -> bool:
    return bool(settings.read_key or settings.write_key
                or settings.admin_key or settings.api_token)


# ---------------------------------------------------------------------------
# Maskování a hash argumentů
# ---------------------------------------------------------------------------

_SENSITIVE_MARKS = ("token", "secret", "password", "key", "credential",
                    "authorization")


def mask_value(name: str, value: Any) -> Any:
    """Rekurzivně maskovaná hodnota argumentu pro audit (bod 110)."""
    low = str(name).lower()
    if any(mark in low for mark in _SENSITIVE_MARKS):
        return "***"
    if isinstance(value, dict):
        return {str(k): mask_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_value(name, v) for v in value[:20]]
    if isinstance(value, str):
        return value[:200] + ("…" if len(value) > 200 else "")
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:200]


def args_hash(tool: str, arguments: Dict[str, Any]) -> str:
    """Hash argumentů pro vazbu confirm_tokenu/idempotence.

    confirm_token a idempotency_key se do hashe nepočítají; dry_run
    ano ne — token z dry-runu musí sedět na živé volání se stejnými
    věcnými argumenty.
    """
    relevant = {k: v for k, v in arguments.items()
                if k not in ("confirm_token", "idempotency_key", "dry_run")}
    payload = json.dumps({"tool": tool, "args": relevant},
                         ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Strukturovaný audit (JSONL, fail-closed pro W/X/D)
# ---------------------------------------------------------------------------

_audit_lock = threading.Lock()


def audit_path() -> Path:
    raw = os.environ.get("MCP_AUDIT_PATH", "").strip()
    if raw:
        return Path(raw)
    from gui import core

    return core.PROJECT_ROOT / "data" / "mcp_audit.jsonl"


def audit_record(*, tool: str, scope: Optional[str], phase: str,
                 arguments: Dict[str, Any], ok: Optional[bool] = None,
                 error: str = "", duration_ms: Optional[int] = None,
                 idempotency_key: str = "") -> bool:
    """Připíše strukturovaný audit záznam; False = zápis selhal."""
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tool": tool,
        "risk": TOOL_RISK.get(tool, "?"),
        "scope": scope or "local",
        "phase": phase,
        "args": {k: mask_value(k, v) for k, v in arguments.items()},
        "args_hash": args_hash(tool, arguments)[:16],
    }
    if ok is not None:
        record["ok"] = ok
    if error:
        record["error"] = error[:500]
    if duration_ms is not None:
        record["duration_ms"] = duration_ms
    if idempotency_key:
        record["idempotency_key"] = idempotency_key[:64]
    try:
        path = audit_path()
        with _audit_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        return True
    except OSError:
        logger.exception("MCP audit: záznam pro %s nelze zapsat", tool)
        return False


def read_audit(cursor: int = 0, limit: int = 50) -> dict:
    """Čte audit od kurzoru (číslo řádku); vrací záznamy a nový kurzor."""
    limit = max(1, min(int(limit), 200))
    cursor = max(0, int(cursor))
    path = audit_path()
    if not path.is_file():
        return {"records": [], "cursor": 0, "total": 0}
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    records = []
    for line in lines[cursor:cursor + limit]:
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return {"records": records,
            "cursor": min(cursor + limit, len(lines)),
            "total": len(lines)}


# ---------------------------------------------------------------------------
# Dvoufázové potvrzení a idempotence
# ---------------------------------------------------------------------------

_confirm_lock = threading.Lock()
_confirm_tokens: Dict[str, dict] = {}


def issue_confirm_token(tool: str, arguments: Dict[str, Any],
                        scope: Optional[str]) -> dict:
    """Vydá jednorázový confirm_token pro živé provedení akce."""
    token = secrets.token_urlsafe(32)
    expires = time.time() + CONFIRM_TTL_SECONDS
    with _confirm_lock:
        _purge_confirm_tokens()
        _confirm_tokens[token] = {
            "tool": tool,
            "args_hash": args_hash(tool, arguments),
            "scope": scope or "local",
            "expires": expires,
        }
    return {"confirm_token": token,
            "confirm_expires_in_seconds": CONFIRM_TTL_SECONDS}


def _purge_confirm_tokens() -> None:
    now = time.time()
    for token in [t for t, v in _confirm_tokens.items()
                  if v["expires"] < now]:
        del _confirm_tokens[token]


def consume_confirm_token(token: str, tool: str,
                          arguments: Dict[str, Any],
                          scope: Optional[str]) -> Optional[str]:
    """Ověří a spotřebuje token; None = OK, jinak důvod odmítnutí."""
    if not token:
        return ("živé provedení vyžaduje confirm_token z dry-runu "
                "(dvoufázové potvrzení, bod 110); nejdřív zavolej "
                "nástroj s dry_run=True")
    with _confirm_lock:
        _purge_confirm_tokens()
        entry = _confirm_tokens.pop(token, None)
    if entry is None:
        return ("confirm_token je neplatný, expirovaný nebo už "
                "použitý; zopakuj dry_run a použij nový token")
    if entry["tool"] != tool:
        return "confirm_token patří jinému nástroji; zopakuj dry_run"
    if entry["args_hash"] != args_hash(tool, arguments):
        return ("argumenty se liší od dry-runu, na který byl "
                "confirm_token vydán; zopakuj dry_run se stejnými "
                "argumenty")
    if entry["scope"] != (scope or "local"):
        return "confirm_token byl vydán pro jiný scope; zopakuj dry_run"
    return None


_idem_lock = threading.Lock()


def _idempotency_path() -> Path:
    raw = os.environ.get("MCP_IDEMPOTENCY_PATH", "").strip()
    if raw:
        return Path(raw)
    return audit_path().parent / "mcp_idempotency.json"


def _load_idempotency() -> dict:
    path = _idempotency_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def idempotency_lookup(key: str, tool: str,
                       arguments: Dict[str, Any]) -> Optional[dict]:
    """Uložený úspěšný výsledek pro klíč, nebo None.

    Stejný klíč s jinými argumenty = ValueError (záměna).
    """
    if not key:
        return None
    with _idem_lock:
        entry = _load_idempotency().get(key)
    if entry is None:
        return None
    if entry.get("tool") != tool or \
            entry.get("args_hash") != args_hash(tool, arguments):
        raise ValueError(
            "idempotency_key už byl použit pro jiný nástroj/argumenty; "
            "zvol nový klíč")
    return entry.get("result")


def idempotency_store(key: str, tool: str, arguments: Dict[str, Any],
                      result: dict) -> None:
    """Uloží úspěšný výsledek pro replay; zápis atomicky, max 500."""
    if not key:
        return
    with _idem_lock:
        data = _load_idempotency()
        data[key] = {"tool": tool,
                     "args_hash": args_hash(tool, arguments),
                     "result": result,
                     "ts": datetime.now(timezone.utc).isoformat(
                         timespec="seconds")}
        if len(data) > 500:
            for old in sorted(data, key=lambda k: data[k].get("ts", ""))[
                    :len(data) - 500]:
                del data[old]
        path = _idempotency_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            logger.exception("MCP idempotence: výsledek nelze uložit")
