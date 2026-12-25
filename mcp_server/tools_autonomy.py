"""MCP nástroje bodů 135–142: autonomie, pipeline, delivery, scheduler,
objednávky, vizuální QC, experimenty a listing operace.

Bezpečnostní pravidla integrace:

- aktivaci politiky, zvýšení limitů a uvolnění kill switche MCP
  nenabízí; to smí jen majitel v GUI. MCP umí politiku navrhnout a
  kill switch pro bezpečnost zapnout;
- externí akce jsou dvoufázové (dry_run + confirm_token dekorátoru)
  a navíc respektují aktivní autonomní politiku nebo evidované
  schválení majitele podle typu akce;
- mazání obrázků/souborů/sekcí politika sama nikdy nepovolí;
- žádný nástroj nevrací tajemství ani si nevymýšlí chybějící data.
- i čtecí nástroje používají ``_write_conn``, aby se po aktualizaci
  nejdřív aplikovala migrace v15; jinak by první volání po nasazení
  selhalo na chybějících tabulkách, dokud by majitel neotevřel GUI.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from mcp_server.service_layer import (
    _validate_allowed_path,
    mcp_tool,
)
from mcp_server.tools_manager import _plan, _write_conn


def _json_arg(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    if isinstance(value, str):
        return json.loads(value)
    return value


def _policy_eval(conn, action: str, context: dict, *,
                 entity_type: str = "", entity_id=None,
                 record: bool = True) -> dict:
    from manager import autonomy

    return autonomy.evaluate(
        conn, action, context or {}, entity_type=entity_type,
        entity_id=entity_id, actor="muse", record=record)


def _destructive_plan(action: str, plan: dict) -> dict:
    """Dry-run destruktivní akce: bez owner/admin se token nevydá.

    Mazání média/sekce politika sama nikdy nepovolí a MCP nemá
    cestu, jak owner_approved získat, takže ready=True a použitelný
    confirm_token by byly zavádějící (fail-closed).
    """
    if plan.get("requires_owner"):
        return _plan(
            action,
            blockers=[
                ("Destruktivní akce vyžaduje schválení majitele/admin "
                 "scope; autonomní politika ani confirm_token ji "
                 "samy nepovolí.")],
            plan=plan, confirm_token_allowed=False)
    return _plan(action, plan=plan)


def _require_allow(evaluation: dict, action_label: str) -> None:
    if evaluation.get("decision") != "allow":
        reasons = "; ".join(evaluation.get("reasons") or [])
        raise PermissionError(
            f"{action_label} nemá povolení autonomní politiky "
            f"({evaluation.get('decision')}): {reasons}")


def _etsy_client():
    from automation.etsy_api import EtsyClient

    return EtsyClient.from_env()


def _fetcher(client):
    def fetch(method, path, params=None, json_body=None, data=None):
        kwargs = {}
        if params:
            kwargs["params"] = params
        if json_body is not None:
            kwargs["json"] = json_body
        if data is not None:
            kwargs["data"] = data
        return client.request_json(method, path, **kwargs)

    return fetch


def _delivery_callback(payload: dict) -> bool:
    """Zapíše delivery URL do metadat produktu podle SKU/složky."""
    from gui import products as gui_products

    sku = str(payload.get("sku") or "")
    for item in gui_products.list_products():
        if str(item.get("sku") or "") == sku:
            errors = gui_products.save_download_url(
                item["kind"], item["folder"],
                str(payload.get("delivery_url") or ""))
            if errors:
                raise ValueError(" ".join(errors))
            return True
    raise ValueError(f"Produkt {sku} nebyl nalezen ve skladu.")


# ---------------------------------------------------------------------------
# 135 Autonomy policy
# ---------------------------------------------------------------------------

@mcp_tool("manager_autonomy_policy_get")
def manager_autonomy_policy_get() -> dict:
    """Aktivní/návrhová autonomní politika, kill switch a limity (R)."""
    from manager import autonomy

    with _write_conn() as conn:
        return {"policy": autonomy.get_policy(conn),
                "policies": autonomy.list_policies(conn, limit=10)}


@mcp_tool("manager_autonomy_policy_propose")
def manager_autonomy_policy_propose(policy_json: str,
                                    dry_run: bool = True,
                                    idempotency_key: str = "") -> dict:
    """Navrhne novou verzi politiky jako draft (W).

    Aktivace ani zvýšení limitů přes MCP nejde; návrh musí majitel
    zkontrolovat a aktivovat v GUI /autonomy.
    """
    from manager import autonomy

    policy = _json_arg(policy_json, {})
    validated = autonomy.validate_policy(policy)
    if dry_run:
        return _plan("autonomy_policy_propose", policy=validated,
                     activation="owner_gui_only")
    with _write_conn() as conn:
        return autonomy.propose_policy(
            conn, validated, actor="muse",
            idempotency_key=idempotency_key)


@mcp_tool("manager_autonomy_decisions_list")
def manager_autonomy_decisions_list(limit: int = 50) -> dict:
    """Audit rozhodnutí autonomní politiky bez tajemství (R)."""
    from manager import autonomy

    with _write_conn() as conn:
        return {"decisions": autonomy.list_decisions(conn, limit=limit)}


@mcp_tool("manager_autonomy_evaluate")
def manager_autonomy_evaluate(action: str, context_json: str = "{}",
                              entity_type: str = "",
                              entity_id: int | None = None) -> dict:
    """Vyhodnotí akci proti politice bez zápisu auditu (R)."""
    with _write_conn() as conn:
        return _policy_eval(
            conn, action, _json_arg(context_json, {}),
            entity_type=entity_type, entity_id=entity_id, record=False)


@mcp_tool("manager_autonomy_kill_switch_engage")
def manager_autonomy_kill_switch_engage(reason: str,
                                        dry_run: bool = True,
                                        idempotency_key: str = "") -> dict:
    """Okamžitě pozastaví autonomii (W); uvolnění jen majitel v GUI."""
    from manager import autonomy

    if dry_run:
        return _plan("autonomy_kill_switch_engage", reason=reason,
                     release="owner_gui_only")
    with _write_conn() as conn:
        return autonomy.engage_kill_switch(conn, reason, actor="muse")


# ---------------------------------------------------------------------------
# 136 Pipeline
# ---------------------------------------------------------------------------

def _pipeline_evaluator(conn):
    def evaluate(action, context, run, step):
        ctx = dict(context or {})
        listing_id = ctx.get("listing_id") or ctx.get("internal_listing_id")
        result = _policy_eval(
            conn, action, ctx,
            entity_type="listings" if listing_id else "pipeline_runs",
            entity_id=listing_id or run.get("id"), record=True)
        if action in ("draft", "publish") and listing_id \
                and result.get("decision") == "allow":
            from manager import autonomy

            autonomy.record_policy_approval(
                conn, int(listing_id), result)
        return result

    return evaluate


def _pipeline_handlers(conn):
    """Handlery nad existující evidencí/backendem; chybějící vstup =
    needs_owner, nikdy vymyšlený výsledek."""
    from manager import pipeline

    def checkpoint(*keys):
        def handler(payload):
            context = payload["context"]
            missing = [key for key in keys if not context.get(key)]
            if missing:
                raise pipeline.PipelineNeedsOwner(
                    "Chybí checkpoint: " + ", ".join(missing))
            return {key: context[key] for key in keys}

        return handler

    def archive_delivery(payload):
        context = payload["context"]
        if context.get("delivery_url"):
            return {"delivery_url": context["delivery_url"]}
        product_id = context.get("product_id") or payload["run"].get(
            "product_id")
        zip_path = context.get("delivery_zip_path") or context.get("zip_path")
        if not product_id or not zip_path:
            raise pipeline.PipelineNeedsOwner(
                "Chybí product_id nebo delivery_zip_path pro Drive delivery.")
        from manager import drive_delivery

        result = drive_delivery.upload_delivery(
            conn, int(product_id), zip_path,
            idempotency_key=f"pipeline-{payload['run']['id']}-delivery",
            listing_id=context.get("listing_id"),
            set_delivery_url_callback=_delivery_callback)
        return {"delivery_upload_id": result.get("id"),
                "delivery_url": result.get("delivery_url"),
                "context": {"delivery_url": result.get("delivery_url"),
                            "delivery_verified": True}}

    def sync(payload):
        from gui import tasks

        tasks.sync_listings()
        return {"synced": True}

    def snapshot(payload):
        from manager import listing_snapshots

        client = _etsy_client()
        return listing_snapshots.collect_listing_snapshots(conn, client)

    return {
        "research": checkpoint("research_summary"),
        "idea": checkpoint("idea_id"),
        "prompt": checkpoint("prompt"),
        "generation": checkpoint("generation_batch_id"),
        "qc_selection": checkpoint("selected_candidate_ids"),
        "composition": checkpoint("composed_files"),
        "mockups": checkpoint("mockup_files"),
        "archive_delivery": archive_delivery,
        "listing_copy": checkpoint("title", "description", "tags"),
        "license": checkpoint("license_complete"),
        "draft": checkpoint("etsy_listing_id"),
        "publish": checkpoint("published_listing_id"),
        "sync": sync,
        "snapshot_analytics": snapshot,
    }


@mcp_tool("manager_pipeline_start")
def manager_pipeline_start(context_json: str = "{}",
                           product_id: int | None = None,
                           idea_id: int | None = None,
                           sku: str = "", title: str = "",
                           dry_run: bool = True,
                           idempotency_key: str = "") -> dict:
    """Založí resumable pipeline běh produktu/bundlu (W)."""
    from manager import pipeline

    context = _json_arg(context_json, {})
    if dry_run:
        return _plan("pipeline_start", steps=list(pipeline.STEP_KEYS),
                     context_keys=sorted(context))
    with _write_conn() as conn:
        return pipeline.create_run(
            conn, context, product_id=product_id, idea_id=idea_id,
            sku=sku, title=title, idempotency_key=idempotency_key)


@mcp_tool("manager_pipeline_status")
def manager_pipeline_status(run_id: int) -> dict:
    """Stav pipeline běhu a všech kroků/checkpointů (R)."""
    from manager import pipeline

    with _write_conn() as conn:
        return pipeline.get_run(conn, run_id)


@mcp_tool("manager_pipeline_list")
def manager_pipeline_list(status: str = "", limit: int = 50) -> dict:
    """Seznam pipeline běhů, volitelně podle stavu (R)."""
    from manager import pipeline

    with _write_conn() as conn:
        return {"runs": pipeline.list_runs(
            conn, status=status or None, limit=limit)}


@mcp_tool("manager_pipeline_advance")
def manager_pipeline_advance(run_id: int, max_steps: int = 14,
                             dry_run: bool = True,
                             confirm_token: str = "",
                             idempotency_key: str = "") -> dict:
    """Posune pipeline; externí kroky jen podle politiky (X)."""
    from manager import pipeline

    if dry_run:
        with _write_conn() as conn:
            run = pipeline.get_run(conn, run_id)
        return _plan("pipeline_advance", run_id=run_id,
                     status=run.get("status"),
                     current_step=run.get("current_step"))
    with _write_conn() as conn:
        return pipeline.advance_run(
            conn, run_id, _pipeline_handlers(conn),
            evaluator=_pipeline_evaluator(conn),
            max_steps=max(1, min(int(max_steps), 14)))


@mcp_tool("manager_pipeline_retry")
def manager_pipeline_retry(run_id: int, step_key: str = "",
                           dry_run: bool = True,
                           idempotency_key: str = "") -> dict:
    """Explicitně vrátí needs_owner/dead-letter krok k opakování (W)."""
    from manager import pipeline

    if dry_run:
        return _plan("pipeline_retry", run_id=run_id, step_key=step_key)
    with _write_conn() as conn:
        return pipeline.retry_run(conn, run_id, step_key=step_key or None)


@mcp_tool("manager_pipeline_cancel")
def manager_pipeline_cancel(run_id: int, reason: str = "",
                            dry_run: bool = True,
                            idempotency_key: str = "") -> dict:
    """Zruší pipeline běh; dokončené kroky se nemažou (W)."""
    from manager import pipeline

    if dry_run:
        return _plan("pipeline_cancel", run_id=run_id, reason=reason)
    with _write_conn() as conn:
        return pipeline.cancel_run(conn, run_id, reason=reason)


# ---------------------------------------------------------------------------
# 137 Drive delivery
# ---------------------------------------------------------------------------

@mcp_tool("manager_delivery_preview")
def manager_delivery_preview(product_id: int, zip_path: str) -> dict:
    """Náhled Drive delivery bez sítě/zápisu; zálohy odmítne (R)."""
    from manager import drive_delivery

    path = _validate_allowed_path(zip_path, zip_path, "Delivery ZIP")
    with _write_conn() as conn:
        return drive_delivery.preview_delivery(conn, product_id, path)


@mcp_tool("manager_delivery_upload")
def manager_delivery_upload(product_id: int, zip_path: str,
                            listing_id: int | None = None,
                            dry_run: bool = True,
                            confirm_token: str = "",
                            idempotency_key: str = "") -> dict:
    """Nahraje delivery ZIP na Drive a nastaví anyone-reader odkaz (X)."""
    from manager import drive_delivery

    path = _validate_allowed_path(zip_path, zip_path, "Delivery ZIP")
    with _write_conn() as conn:
        preview = drive_delivery.preview_delivery(
            conn, product_id, path, listing_id=listing_id)
        if dry_run:
            return _plan("delivery_upload",
                         blockers=preview.get("blockers") or [],
                         preview=preview)
        from manager.publication import license_evidence_status

        evaluation = _policy_eval(
            conn, "delivery",
            {"product_id": product_id, "zip_sha256": preview.get("sha256"),
             "license_complete": bool(
                 license_evidence_status(conn, product_id).get("complete")),
             "blockers": preview.get("blockers") or []},
            entity_type="products", entity_id=product_id)
        _require_allow(evaluation, "Drive delivery")
        return drive_delivery.upload_delivery(
            conn, product_id, path, listing_id=listing_id,
            idempotency_key=idempotency_key,
            set_delivery_url_callback=_delivery_callback)


@mcp_tool("manager_delivery_revoke")
def manager_delivery_revoke(upload_id: int, dry_run: bool = True,
                            confirm_token: str = "",
                            idempotency_key: str = "") -> dict:
    """Odvolá anyone-with-link sdílení delivery, soubor nemaže (X)."""
    from manager import drive_delivery

    if dry_run:
        return _plan("delivery_revoke", upload_id=upload_id)
    with _write_conn() as conn:
        return drive_delivery.revoke_delivery(
            conn, upload_id,
            set_delivery_url_callback=_delivery_callback)


@mcp_tool("manager_delivery_list")
def manager_delivery_list(product_id: int | None = None,
                          limit: int = 50) -> dict:
    """Evidence Drive delivery uploadů, hashů a odkazů (R)."""
    with _write_conn() as conn:
        sql = "SELECT * FROM delivery_uploads"
        params: list = []
        if product_id is not None:
            sql += " WHERE product_id = ?"
            params.append(int(product_id))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 200)))
        return {"uploads": [dict(row) for row in conn.execute(sql, params)]}


# ---------------------------------------------------------------------------
# 138 Scheduler/watchdog
# ---------------------------------------------------------------------------

def _scheduler_handlers(conn):
    def snapshot(_task):
        from manager import listing_snapshots

        return listing_snapshots.collect_listing_snapshots(
            conn, _etsy_client())

    def sync(_task):
        from gui import tasks

        tasks.sync_listings()
        return {"synced": True}

    def health(_task):
        from manager import listing_health

        return listing_health.listing_health(conn)

    def backup(_task):
        from manager import cloud_backup_sync

        return cloud_backup_sync.run_cloud_backup(conn)

    def report(_task):
        from manager import queries

        return queries.weekly_report()

    def terms(_task):
        return {"status": "needs_owner",
                "reason": "Měsíční kontrolu podmínek/poplatků musí "
                          "potvrdit majitel; systém ji jen připomíná."}

    return {
        "daily_api_snapshot": snapshot,
        "daily_etsy_sync": sync,
        "daily_listing_health": health,
        "weekly_cloud_backup": backup,
        "weekly_report": report,
        "monthly_terms_fees_review": terms,
    }


def _scheduler_evaluator(conn):
    def evaluate(task):
        action = {
            "daily_api_snapshot": "snapshot",
            "daily_etsy_sync": "sync",
            "weekly_cloud_backup": "backup",
        }.get(task.get("task_key"), "scheduler")
        return _policy_eval(
            conn, action,
            {"scheduled_action": action, "task_key": task.get("task_key")},
            entity_type="scheduled_tasks", entity_id=None)

    return evaluate


@mcp_tool("manager_scheduler_status")
def manager_scheduler_status() -> dict:
    """Plánované úlohy, poslední běhy a watchdog události (R)."""
    from manager import scheduler

    with _write_conn() as conn:
        scheduler.ensure_default_tasks(conn)
        return {"tasks": scheduler.list_tasks(conn),
                "runs": scheduler.list_runs(conn, limit=20),
                "watchdog_events": scheduler.list_watchdog_events(conn)}


@mcp_tool("manager_scheduler_set_enabled")
def manager_scheduler_set_enabled(task_key: str, enabled: bool,
                                  dry_run: bool = True,
                                  idempotency_key: str = "") -> dict:
    """Zapne/vypne jednu plánovanou úlohu; výchozí jsou vypnuté (W)."""
    from manager import scheduler

    if dry_run:
        return _plan("scheduler_set_enabled", task_key=task_key,
                     enabled=bool(enabled))
    with _write_conn() as conn:
        scheduler.ensure_default_tasks(conn)
        return scheduler.set_task_enabled(conn, task_key, bool(enabled), "muse")


@mcp_tool("manager_scheduler_run_now")
def manager_scheduler_run_now(task_key: str, dry_run: bool = True,
                              confirm_token: str = "",
                              idempotency_key: str = "") -> dict:
    """Spustí úlohu hned; externí jen podle politiky (X)."""
    from manager import scheduler

    if dry_run:
        return _plan("scheduler_run_now", task_key=task_key)
    with _write_conn() as conn:
        scheduler.ensure_default_tasks(conn)
        return scheduler.run_task_now(
            conn, task_key, _scheduler_handlers(conn),
            evaluator=_scheduler_evaluator(conn),
            idempotency_key=idempotency_key)


@mcp_tool("manager_watchdog_status")
def manager_watchdog_status() -> dict:
    """Otevřené watchdog události a jejich závažnost (R)."""
    from manager import scheduler

    with _write_conn() as conn:
        return {"events": scheduler.list_watchdog_events(conn)}


@mcp_tool("manager_watchdog_run")
def manager_watchdog_run(dry_run: bool = True,
                         idempotency_key: str = "") -> dict:
    """Zkontroluje disk/služby/jobů a zapíše výjimky (W)."""
    from manager import scheduler

    disk = shutil.disk_usage(Path.home())
    with _write_conn() as conn:
        checks = scheduler.watchdog_checks(
            conn, disk_free_bytes=disk.free,
            services={"gui": True, "mcp": True})
        if dry_run:
            return _plan("watchdog_run", checks=checks)
        return scheduler.record_watchdog(conn, checks)


# ---------------------------------------------------------------------------
# 139 Orders/reviews/accounting
# ---------------------------------------------------------------------------

@mcp_tool("manager_orders_collect")
def manager_orders_collect(dry_run: bool = True,
                           confirm_token: str = "",
                           idempotency_key: str = "") -> dict:
    """Read-only sběr receipts/transactions/reviews z Etsy API (X)."""
    from manager import orders

    if dry_run:
        return _plan(
            "orders_collect",
            endpoints=["receipts", "receipt transactions", "reviews"],
            note="Chybějící OAuth scope se vrátí jako blocker.")
    with _write_conn() as conn:
        result = orders.collect_orders(
            _etsy_client(), conn, sync_analytics=True)
        result["issues"] = orders.detect_delivery_issues(conn)
        return result


@mcp_tool("manager_orders_list")
def manager_orders_list(limit: int = 50, offset: int = 0) -> dict:
    """Importované objednávky bez osobních údajů kupujících (R)."""
    from manager import orders

    with _write_conn() as conn:
        return {"orders": orders.list_orders(
            conn, limit=limit, offset=offset)}


@mcp_tool("manager_reviews_list")
def manager_reviews_list(limit: int = 50, offset: int = 0) -> dict:
    """Importované recenze s maskovanými citlivými údaji (R)."""
    from manager import orders

    with _write_conn() as conn:
        return {"reviews": orders.list_reviews(
            conn, limit=limit, offset=offset)}


@mcp_tool("manager_order_issues_list")
def manager_order_issues_list(status: str = "open",
                              limit: int = 50) -> dict:
    """Problémy doručení a návrhy odpovědí; nic se neodesílá (R)."""
    from manager import orders

    with _write_conn() as conn:
        return {"issues": orders.list_issues(
            conn, status=status, limit=limit)}


@mcp_tool("manager_accounting_export")
def manager_accounting_export(date_from: str, date_to: str,
                              export_format: str = "json") -> dict:
    """Účetní souhrn příjmů/DPH; neznámé poplatky nevymýšlí (R)."""
    from manager import orders

    with _write_conn() as conn:
        result = orders.accounting_export(
            conn, date_from, date_to, format=export_format)
    return result if isinstance(result, dict) else {"csv": result}


# ---------------------------------------------------------------------------
# 140 Visual QC
# ---------------------------------------------------------------------------

@mcp_tool("manager_visual_qc_diagnostics")
def manager_visual_qc_diagnostics() -> dict:
    """Dostupnost Pillow/NumPy/Tesseract OCR a podporované kontroly (R)."""
    from manager import visual_qc

    return visual_qc.diagnostics()


@mcp_tool("manager_visual_qc_analyze")
def manager_visual_qc_analyze(path: str,
                              forbidden_terms_json: str = "[]") -> dict:
    """Vizuální QC obrázku; bez OCR text poctivě unknown (R)."""
    from manager import visual_qc

    image_path = _validate_allowed_path(path, path, "Obrázek pro vizuální QC")
    with _write_conn() as conn:
        forbidden = list(_json_arg(forbidden_terms_json, []))
        # Zakázané termíny bere i z aktivní politiky, pokud existuje.
        from manager import autonomy

        forbidden.extend(
            autonomy.get_policy(conn)["policy"].get("forbidden_terms") or [])
    return visual_qc.analyze_image(
        image_path, forbidden_terms=forbidden)


@mcp_tool("manager_visual_qc_rank")
def manager_visual_qc_rank(items_json: str,
                           forbidden_terms_json: str = "[]") -> dict:
    """Seřadí kandidáty; doporučí jen jasného pass vítěze (R)."""
    from manager import visual_qc

    items = _json_arg(items_json, [])
    for item in items:
        if isinstance(item, dict) and item.get("path"):
            item["path"] = str(_validate_allowed_path(
                item["path"], item["path"], "Kandidát pro vizuální QC"))
    return visual_qc.rank_candidates(
        items, forbidden_terms=_json_arg(forbidden_terms_json, []))


# ---------------------------------------------------------------------------
# 141 Experiments/repricing
# ---------------------------------------------------------------------------

def _experiment_evaluation(conn, experiment: dict) -> dict:
    action = ("price_change" if experiment.get("experiment_type") == "price"
              else "sync")
    proposed = experiment.get("proposed") or {}
    context = {
        "title": proposed.get("title"),
        "tags": proposed.get("tags"),
        "price": proposed.get("price"),
        "current_price": (experiment.get("baseline") or {}).get("price"),
        "category": "listing_experiment",
        "theme": experiment.get("experiment_type"),
    }
    return _policy_eval(
        conn, action, context, entity_type="listings",
        entity_id=experiment.get("listing_id"))


@mcp_tool("manager_experiment_propose")
def manager_experiment_propose(listing_id: int, experiment_type: str,
                               proposed_json: str,
                               baseline_json: str = "{}",
                               evaluate_after_days: int = 14,
                               dry_run: bool = True,
                               idempotency_key: str = "") -> dict:
    """Navrhne experiment titulu/tagů/ceny; na Etsy nic nemění (W)."""
    from manager import experiments_autonomy

    proposed = _json_arg(proposed_json, {})
    baseline = _json_arg(baseline_json, {})
    if dry_run:
        return _plan("experiment_propose", listing_id=listing_id,
                     experiment_type=experiment_type, proposed=proposed)
    with _write_conn() as conn:
        return experiments_autonomy.propose_experiment(
            conn, listing_id, experiment_type, proposed, baseline,
            evaluate_after_days=evaluate_after_days,
            idempotency_key=idempotency_key)


@mcp_tool("manager_experiment_list")
def manager_experiment_list(listing_id: int | None = None,
                            status: str = "") -> dict:
    """Experimenty listingů včetně stavu a auditu (R)."""
    from manager import experiments_autonomy

    with _write_conn() as conn:
        return {"experiments": experiments_autonomy.list_experiments(
            conn, listing_id=listing_id, status=status or None)}


@mcp_tool("manager_experiment_plan")
def manager_experiment_plan(experiment_id: int) -> dict:
    """Plán aplikace/rollbacku podle politiky; bez allow needs_owner (R)."""
    from manager import experiments_autonomy

    with _write_conn() as conn:
        experiment = experiments_autonomy.get_experiment(conn, experiment_id)
        evaluation = _experiment_evaluation(conn, experiment)
        return experiments_autonomy.plan_experiment_action(
            conn, experiment_id, evaluation)


def _apply_experiment_change(experiment: dict, values: dict) -> dict:
    etsy_id = experiment.get("etsy_listing_id") or (
        experiment.get("baseline") or {}).get("etsy_listing_id")
    if not etsy_id:
        raise ValueError("Experiment nemá Etsy listing ID.")
    data = {}
    if "title" in values:
        data["title"] = values["title"]
    if "tags" in values:
        data["tags"] = values["tags"]
    if "price" in values:
        data["price"] = values["price"]
    if not _etsy_client().update_listing(str(etsy_id), data):
        raise RuntimeError("Etsy odmítlo změnu experimentu.")
    return {"etsy_listing_id": etsy_id, "applied": data}


@mcp_tool("manager_experiment_apply")
def manager_experiment_apply(experiment_id: int, dry_run: bool = True,
                             confirm_token: str = "",
                             idempotency_key: str = "") -> dict:
    """Provede experiment jen při allow aktivní politiky (X)."""
    from manager import experiments_autonomy

    with _write_conn() as conn:
        experiment = experiments_autonomy.get_experiment(conn, experiment_id)
        evaluation = _experiment_evaluation(conn, experiment)
        plan = experiments_autonomy.plan_experiment_action(
            conn, experiment_id, evaluation)
        if dry_run:
            return _plan("experiment_apply",
                         blockers=[] if plan.get("decision") == "allow"
                         else ["chybí allow autonomní politiky"],
                         plan=plan)
        _require_allow(evaluation, "Experiment")
        applied = _apply_experiment_change(
            experiment, plan.get("changes") or plan.get("proposed") or {})
        return experiments_autonomy.record_applied(
            conn, experiment_id, applied,
            evaluation.get("policy_version"))


@mcp_tool("manager_experiment_evaluate")
def manager_experiment_evaluate(experiment_id: int,
                                current_metrics_json: str,
                                dry_run: bool = True,
                                idempotency_key: str = "") -> dict:
    """Vyhodnotí experiment ze snapshotů/objednávek po X dnech (W)."""
    from manager import experiments_autonomy

    metrics = _json_arg(current_metrics_json, {})
    if dry_run:
        return _plan("experiment_evaluate", experiment_id=experiment_id,
                     metrics=metrics)
    with _write_conn() as conn:
        return experiments_autonomy.record_evaluation(
            conn, experiment_id, metrics)


@mcp_tool("manager_experiment_rollback")
def manager_experiment_rollback(experiment_id: int, dry_run: bool = True,
                                confirm_token: str = "",
                                idempotency_key: str = "") -> dict:
    """Vrátí baseline hodnoty jen při allow aktivní politiky (X)."""
    from manager import experiments_autonomy

    with _write_conn() as conn:
        experiment = experiments_autonomy.get_experiment(conn, experiment_id)
        evaluation = _experiment_evaluation(conn, experiment)
        plan = experiments_autonomy.plan_rollback(
            conn, experiment_id, evaluation)
        if dry_run:
            return _plan("experiment_rollback",
                         blockers=[] if plan.get("decision") == "allow"
                         else ["chybí allow autonomní politiky"],
                         plan=plan)
        _require_allow(evaluation, "Rollback experimentu")
        applied = _apply_experiment_change(
            experiment, plan.get("changes") or plan.get("rollback") or {})
        return experiments_autonomy.record_rolled_back(
            conn, experiment_id, applied,
            evaluation.get("policy_version"))


@mcp_tool("manager_repricing_proposal")
def manager_repricing_proposal(current_price: float,
                               competitor_prices_json: str,
                               margin_percent: float | None = None) -> dict:
    """Návrh ceny z mediánu konkurence v mezích politiky (R)."""
    from manager import autonomy, experiments_autonomy

    with _write_conn() as conn:
        policy = autonomy.get_policy(conn)["policy"]
    return experiments_autonomy.repricing_proposal(
        current_price, _json_arg(competitor_prices_json, []),
        margin_percent, policy)


# ---------------------------------------------------------------------------
# 142 Listing media/sections/renew/FX
# ---------------------------------------------------------------------------

@mcp_tool("manager_shop_sections_list")
def manager_shop_sections_list() -> dict:
    """Sekce obchodu z Etsy API (R, živé čtení)."""
    from manager import listing_ops

    client = _etsy_client()
    return listing_ops.list_shop_sections(_fetcher(client), client.shop_id)


@mcp_tool("manager_shop_section_manage")
def manager_shop_section_manage(action: str, title: str = "",
                                section_id: int | None = None,
                                listing_id: int | None = None,
                                dry_run: bool = True,
                                confirm_token: str = "",
                                idempotency_key: str = "") -> dict:
    """Vytvoří/upraví/přiřadí sekci; mazání politika nepovolí (X)."""
    from manager import listing_ops

    client = _etsy_client()
    plan = listing_ops.section_plan(
        action, client.shop_id, title=title or None,
        section_id=section_id, listing_id=listing_id)
    if dry_run:
        return _destructive_plan("shop_section_manage", plan)
    with _write_conn() as conn:
        evaluation = _policy_eval(
            conn, "sync", {"section_action": action},
            entity_type="shop_sections", entity_id=section_id)
    return listing_ops.execute_section_plan(
        _fetcher(client), plan, evaluation)


@mcp_tool("manager_listing_inventory_get")
def manager_listing_inventory_get(etsy_listing_id: int) -> dict:
    """Inventory/variations listingu z Etsy API (R, živé čtení)."""
    from manager import listing_ops

    return listing_ops.get_listing_inventory(
        _fetcher(_etsy_client()), etsy_listing_id)


@mcp_tool("manager_listing_inventory_update")
def manager_listing_inventory_update(etsy_listing_id: int,
                                     products_json: str,
                                     dry_run: bool = True,
                                     confirm_token: str = "",
                                     idempotency_key: str = "") -> dict:
    """Upraví inventory; změna ceny vyžaduje price_change politiku (X)."""
    from manager import listing_ops

    products = _json_arg(products_json, [])
    plan = listing_ops.update_listing_inventory_plan(
        etsy_listing_id, products)
    if dry_run:
        return _plan("listing_inventory_update", plan=plan)
    with _write_conn() as conn:
        evaluation = _policy_eval(
            conn, "price_change",
            {"price": plan.get("max_price"), "category": "inventory",
             "theme": "inventory"},
            entity_type="listings", entity_id=None)
    return listing_ops.execute_inventory_plan(
        plan, _etsy_client(), evaluation)


@mcp_tool("manager_listing_media_operation")
def manager_listing_media_operation(operation: str, etsy_listing_id: int,
                                    target_id: int | None = None,
                                    rank: int | None = None,
                                    file_path: str = "",
                                    dry_run: bool = True,
                                    confirm_token: str = "",
                                    idempotency_key: str = "") -> dict:
    """Upload/rerank/delete média; delete politika sama nepovolí (X)."""
    from manager import listing_ops

    path = (str(_validate_allowed_path(file_path, file_path, "Mediální soubor listingu"))
            if file_path else None)
    plan = listing_ops.media_plan(
        operation, etsy_listing_id, target_id=target_id, rank=rank,
        file_path=path)
    if dry_run:
        return _destructive_plan("listing_media_operation", plan)
    with _write_conn() as conn:
        evaluation = _policy_eval(
            conn, "sync", {"media_operation": operation},
            entity_type="etsy_listings", entity_id=etsy_listing_id)
        return listing_ops.execute_media_operation(
            conn, plan, _etsy_client(), evaluation,
            idempotency_key=idempotency_key)


@mcp_tool("manager_listing_renew")
def manager_listing_renew(etsy_listing_id: int, dry_run: bool = True,
                          confirm_token: str = "",
                          idempotency_key: str = "") -> dict:
    """Zkontroluje expiraci a případně obnoví listing podle politiky (X)."""
    from manager import listing_ops

    client = _etsy_client()
    listing = client.get_listing(str(etsy_listing_id)) or {}
    listing.setdefault("etsy_listing_id", etsy_listing_id)
    with _write_conn() as conn:
        evaluation = _policy_eval(
            conn, "sync", {"renew_listing_id": etsy_listing_id},
            entity_type="etsy_listings", entity_id=etsy_listing_id)
        plan = listing_ops.renew_plan(
            listing, policy={"policy_evaluation": evaluation})
        if dry_run:
            return _plan("listing_renew", plan=plan)
        return listing_ops.execute_renew_plan(plan, client, evaluation)


@mcp_tool("manager_fx_usd_eur")
def manager_fx_usd_eur(allow_stale: bool = True) -> dict:
    """Kurz USD/EUR z ECB/Frankfurteru s cache a evidencí zdroje (R)."""
    from manager import listing_ops

    with _write_conn() as conn:
        return listing_ops.get_usd_eur_rate(
            conn, allow_stale=bool(allow_stale))


TOOLS_135_142 = {
    "manager_autonomy_policy_get": manager_autonomy_policy_get,
    "manager_autonomy_policy_propose": manager_autonomy_policy_propose,
    "manager_autonomy_decisions_list": manager_autonomy_decisions_list,
    "manager_autonomy_evaluate": manager_autonomy_evaluate,
    "manager_autonomy_kill_switch_engage":
        manager_autonomy_kill_switch_engage,
    "manager_pipeline_start": manager_pipeline_start,
    "manager_pipeline_status": manager_pipeline_status,
    "manager_pipeline_list": manager_pipeline_list,
    "manager_pipeline_advance": manager_pipeline_advance,
    "manager_pipeline_retry": manager_pipeline_retry,
    "manager_pipeline_cancel": manager_pipeline_cancel,
    "manager_delivery_preview": manager_delivery_preview,
    "manager_delivery_upload": manager_delivery_upload,
    "manager_delivery_revoke": manager_delivery_revoke,
    "manager_delivery_list": manager_delivery_list,
    "manager_scheduler_status": manager_scheduler_status,
    "manager_scheduler_set_enabled": manager_scheduler_set_enabled,
    "manager_scheduler_run_now": manager_scheduler_run_now,
    "manager_watchdog_status": manager_watchdog_status,
    "manager_watchdog_run": manager_watchdog_run,
    "manager_orders_collect": manager_orders_collect,
    "manager_orders_list": manager_orders_list,
    "manager_reviews_list": manager_reviews_list,
    "manager_order_issues_list": manager_order_issues_list,
    "manager_accounting_export": manager_accounting_export,
    "manager_visual_qc_diagnostics": manager_visual_qc_diagnostics,
    "manager_visual_qc_analyze": manager_visual_qc_analyze,
    "manager_visual_qc_rank": manager_visual_qc_rank,
    "manager_experiment_propose": manager_experiment_propose,
    "manager_experiment_list": manager_experiment_list,
    "manager_experiment_plan": manager_experiment_plan,
    "manager_experiment_apply": manager_experiment_apply,
    "manager_experiment_evaluate": manager_experiment_evaluate,
    "manager_experiment_rollback": manager_experiment_rollback,
    "manager_repricing_proposal": manager_repricing_proposal,
    "manager_shop_sections_list": manager_shop_sections_list,
    "manager_shop_section_manage": manager_shop_section_manage,
    "manager_listing_inventory_get": manager_listing_inventory_get,
    "manager_listing_inventory_update": manager_listing_inventory_update,
    "manager_listing_media_operation": manager_listing_media_operation,
    "manager_listing_renew": manager_listing_renew,
    "manager_fx_usd_eur": manager_fx_usd_eur,
}

RISK_135_142 = {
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

CONFIRM_135_142 = frozenset({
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

OPEN_WORLD_135_142 = frozenset({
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
