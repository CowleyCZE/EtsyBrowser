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
    "manager_cloud_backup_status": "R",
    "manager_cloud_backup_run": "X",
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
    # Bod 113 výroba
    # R
    "research_prompt": "R",
    "queue_list": "R",
    "queue_thumbnail": "R",
    "queue_crops": "R",
    "queue_crop_preview": "R",
    "mockup_backgrounds_list": "R",
    "prompts_get": "R",
    "topics_list": "R",
    # W
    "research_import": "W",
    "queue_order_set": "W",
    "queue_archive": "W",
    "queue_upload": "W",
    "prompts_save": "W",
    "topics_save": "W",
    # X
    "research_start": "X",
    "research_build_bundle": "X",
    "generation_bundle_start": "X",
    "generation_variants_start": "X",
    "generation_solo_start": "X",
    "generation_topics_start": "X",
    "generation_list_start": "X",
    # D
    "queue_delete": "D",
    # Bod 114 produkty a mockupy
    # R
    "products_export_csv": "R",
    "product_media_list": "R",
    "product_media_get": "R",
    "warehouse_health": "R",
    "mockup_art_sources": "R",
    "mockup_render_source": "R",
    "mockup_template_get": "R",
    # W
    "product_create": "W",
    "product_update": "W",
    "products_bulk_zip": "W",
    "product_delivery_url_set": "W",
    "product_archive_zip": "W",
    "mockup_save_source_to_product": "W",
    "mockup_template_save": "W",
    # X
    "products_bulk_draft": "X",
    # D
    "product_delete": "D",
    "product_remove_unverified_link": "D",
    "mockup_template_remove": "D",
    # Bod 115 manager zápisy
    # R
    "manager_niche_detail": "R",
    "manager_ai_recommendations_list": "R",
    "manager_competitor_price_history": "R",
    "manager_content_list": "R",
    "manager_channel_report": "R",
    "manager_price_simulate": "R",
    "manager_checklist_get": "R",
    "manager_license_evidence_verify": "R",
    "manager_generation_evidence_verify": "R",
    "manager_generation_batches_list": "R",
    "manager_generation_batch_detail": "R",
    "manager_generation_candidates_list": "R",
    "manager_generation_candidate_detail": "R",
    "manager_generation_candidate_thumbnail": "R",
    "manager_generation_retention_preview": "R",
    "manager_generation_fonts_list": "R",
    "manager_generation_upscaler_diagnostics": "R",
    "manager_generation_cloudflare_diagnostics": "R",
    "manager_generation_quota_status": "R",
    "manager_generation_quota_estimate": "R",
    "manager_listing_versions_list": "R",
    "manager_listing_links_list": "R",
    "manager_backup_verify": "R",
    "manager_cloud_backup_verify": "R",
    "manager_pending_sync_list": "R",
    "manager_listing_api_snapshots_list": "R",
    "manager_listing_api_snapshots_increments": "R",
    "manager_listing_health": "R",
    # Bod 144 Gemini Deep Research (ruční rešerše, bez sítě/API)
    "manager_gemini_research_prompt": "R",
    "manager_gemini_research_list": "R",
    # W
    "manager_keyword_add": "W",
    "manager_keyword_update": "W",
    "manager_niche_add": "W",
    "manager_niche_link_keyword": "W",
    "manager_niche_link_research": "W",
    "manager_idea_create": "W",
    "manager_idea_score": "W",
    "manager_ai_recommendation_add": "W",
    "manager_competitor_import": "W",
    "manager_experiment_create": "W",
    "manager_experiment_baseline": "W",
    "manager_experiment_close": "W",
    "manager_campaign_create": "W",
    "manager_content_plan": "W",
    "manager_content_mark_published": "W",
    "manager_content_results": "W",
    "manager_seasonal_event_add": "W",
    "manager_cost_add": "W",
    "manager_fee_rate_add": "W",
    "manager_price_propose": "W",
    "manager_analytics_import_orders": "W",
    "manager_analytics_import_traffic": "W",
    "manager_checklist_create": "W",
    "manager_checklist_complete_item": "W",
    "manager_checklist_access_link": "W",
    "manager_checklist_mark_ready": "W",
    "manager_license_evidence_add": "W",
    "manager_license_evidence_add_pollinations": "W",
    "manager_generation_evidence_record": "W",
    "manager_generation_candidate_select": "W",
    "manager_generation_candidate_reject": "W",
    "manager_generation_asset_evidence_add": "W",
    "manager_generation_provenance_export": "W",
    "manager_generation_batch_create": "W",
    "manager_generation_batch_record": "W",
    "manager_generation_candidate_checks_set": "W",
    "manager_generation_contact_sheet_create": "W",
    "manager_generation_retention_cleanup": "W",
    "manager_generation_font_register": "W",
    "manager_generation_compose_candidate": "W",
    "manager_generation_mockups_create": "W",
    "manager_generation_cloudflare_generate": "X",
    "manager_localization_create": "W",
    "manager_localization_human_review": "W",
    "manager_listing_version_update": "W",
    "manager_listing_version_restore": "W",
    "manager_listing_adopt": "W",
    "manager_listing_link_mark_verified": "W",
    "manager_listing_link_mark_unverified": "W",
    "manager_pending_sync_resolve": "W",
    "manager_fee_rates_seed_cz": "W",
    "manager_gemini_research_import": "W",
    "manager_listing_api_snapshots_collect": "X",
    # D
    "manager_keyword_delete": "D",
    "manager_db_restore": "D",
    # Bod 116 živý Etsy a ostatní
    # R
    "etsy_listing_files": "R",
    "etsy_taxonomy": "R",
    "etsy_test_connection": "R",
    "settings_get": "R",
    "csv_products_get": "R",
    "migration_preview": "R",
    "dashboard": "R",
    "print_sizes_get": "R",
    "fallback_log_list": "R",
    "selectors_status": "R",
    # W
    "settings_update": "W",
    "csv_products_save": "W",
    "csv_import_warehouse": "W",
    "csv_etsy_export": "W",
    "migration_start": "W",
    "print_sizes_update": "W",
    # X
    "etsy_update_listing": "X",
    "etsy_deactivate_listing": "X",
    "selenium_uploader_start": "X",
    # Bod 117 přenos souborů
    "file_list": "R",
    "file_download": "R",
    "file_preview": "R",
    "file_upload_begin": "W",
    "file_upload_chunk": "W",
    "file_upload_commit": "W",
    "file_upload_abort": "W",
    # Bod 118 vzdálená aktualizace
    "etsybrowser_system_update_status": "R",
    "etsybrowser_system_update": "X",
    # Body 135–142 autonomie/pipeline/delivery/scheduler/objednávky/
    # QC/experimenty/listing operace
    "manager_autonomy_policy_get": "R",
    "manager_autonomy_policy_propose": "W",
    "manager_autonomy_decisions_list": "R",
    "manager_autonomy_evaluate": "R",
    "manager_autonomy_kill_switch_engage": "W",
    "manager_pipeline_start": "W",
    "manager_pipeline_status": "R",
    "manager_pipeline_list": "R",
    "manager_pipeline_advance": "X",
    "manager_pipeline_retry": "W",
    "manager_pipeline_cancel": "W",
    "manager_delivery_preview": "R",
    "manager_delivery_upload": "X",
    "manager_delivery_revoke": "X",
    "manager_delivery_list": "R",
    "manager_scheduler_status": "R",
    "manager_scheduler_set_enabled": "W",
    "manager_scheduler_run_now": "X",
    "manager_watchdog_status": "R",
    "manager_watchdog_run": "W",
    "manager_orders_collect": "X",
    "manager_orders_list": "R",
    "manager_reviews_list": "R",
    "manager_order_issues_list": "R",
    "manager_accounting_export": "R",
    "manager_visual_qc_diagnostics": "R",
    "manager_visual_qc_analyze": "R",
    "manager_visual_qc_rank": "R",
    "manager_experiment_propose": "W",
    "manager_experiment_list": "R",
    "manager_experiment_plan": "R",
    "manager_experiment_apply": "X",
    "manager_experiment_evaluate": "W",
    "manager_experiment_rollback": "X",
    "manager_repricing_proposal": "R",
    "manager_shop_sections_list": "R",
    "manager_shop_section_manage": "X",
    "manager_listing_inventory_get": "R",
    "manager_listing_inventory_update": "X",
    "manager_listing_media_operation": "X",
    "manager_listing_renew": "X",
    "manager_fx_usd_eur": "R",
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
    "etsy_deactivate_listing",
    "etsy_update_listing",
    "manager_db_restore",
    "manager_keyword_delete",
    "mockup_template_remove",
    "product_delete",
    "product_remove_unverified_link",
    "products_bulk_draft",
    "queue_delete",
    "selenium_uploader_start",
    "etsybrowser_system_update",
    "manager_cloud_backup_run",
    "manager_generation_retention_cleanup",
    "manager_generation_cloudflare_generate",
    "manager_listing_api_snapshots_collect",
    "manager_pipeline_advance",
    "manager_delivery_upload",
    "manager_delivery_revoke",
    "manager_scheduler_run_now",
    "manager_orders_collect",
    "manager_experiment_apply",
    "manager_experiment_rollback",
    "manager_shop_section_manage",
    "manager_listing_inventory_update",
    "manager_listing_media_operation",
    "manager_listing_renew",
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
    "etsy_deactivate_listing",
    "etsy_listing_files",
    "etsy_taxonomy",
    "etsy_test_connection",
    "etsy_update_listing",
    "generation_bundle_start",
    "generation_list_start",
    "generation_solo_start",
    "generation_topics_start",
    "generation_variants_start",
    "products_bulk_draft",
    "research_build_bundle",
    "research_start",
    "selenium_uploader_start",
    "etsybrowser_system_update",
    "manager_cloud_backup_run",
    "manager_generation_cloudflare_generate",
    "manager_listing_api_snapshots_collect",
    "manager_pipeline_advance",
    "manager_delivery_upload",
    "manager_delivery_revoke",
    "manager_scheduler_run_now",
    "manager_orders_collect",
    "manager_experiment_apply",
    "manager_experiment_rollback",
    "manager_shop_sections_list",
    "manager_shop_section_manage",
    "manager_listing_inventory_get",
    "manager_listing_inventory_update",
    "manager_listing_media_operation",
    "manager_listing_renew",
    "manager_fx_usd_eur",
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
        "destructiveHint": risk == "D" or tool in {
            "jobs_cancel", "manager_generation_retention_cleanup"},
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
                    "authorization", "data_base64", "image_base64")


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
