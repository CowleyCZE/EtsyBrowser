"""FastAPI aplikace: lokální GUI pro EtsyBrowser (GUI-0 až GUI-3)."""

from __future__ import annotations

import logging
import os
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import sys

from . import core, csvtools, diagnostics, mockups, products, sync, tasks, watchdog

RECORDER_DEFAULT_URL = "https://www.etsy.com/your/shops/me/tools/listings/create"

if str(core.PROJECT_ROOT) not in sys.path:  # i při spuštění přes `uvicorn gui.app:app`
    sys.path.insert(0, str(core.PROJECT_ROOT))
from src import jobs  # noqa: E402

BASE_DIR = Path(__file__).resolve().parent
LOCAL_HOSTS = {"127.0.0.1", "localhost"}

logger = logging.getLogger("gui")
app = FastAPI(title="EtsyBrowser GUI", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

NAV = [
    ("/", "Přehled"),
    ("/generate", "Generovat"),
    ("/products", "Sklad produktů"),
    ("/manager", "Řídicí vrstva"),
    ("/manager/opportunities", "Příležitosti"),
    ("/manager/research", "Rešerše (Gemini)"),
    ("/manager/approvals", "Schválení"),
    ("/manager/candidates", "Kandidáti"),
    ("/manager/analytics", "Analytika"),
    ("/manager/health", "Stav listingů"),
    ("/manager/monitoring", "Monitoring"),
    ("/manager/autonomy", "Autonomie"),
    ("/health", "Co doplnit"),
    ("/diagnostics", "Diagnostika"),
    ("/mockups", "Mockupy"),
    ("/uploader", "Selenium upload"),
    ("/migrate", "Migrace"),
    ("/jobs", "Úlohy"),
    ("/etsy", "Etsy připojení"),
    ("/settings", "Nastavení"),
]


def active_href(path: str) -> str:
    """Aktivní položka navigace = nejdelší odpovídající href (jen jedna)."""
    matches = [href for href, _ in NAV
               if path == href or (href != "/" and path.startswith(href + "/"))]
    return max(matches, key=len) if matches else ""


def render(request: Request, name: str, **ctx):
    ctx.setdefault("nav", NAV)
    ctx.setdefault("path", request.url.path)
    ctx.setdefault("active_href", active_href(ctx["path"]))
    ctx["flash"] = request.query_params.get("msg")
    ctx["flash_kind"] = request.query_params.get("kind", "ok")
    status_code = ctx.pop("status_code", 200)
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def redirect(path: str, msg: Optional[str] = None, kind: str = "ok") -> RedirectResponse:
    if msg:
        path += ("&" if "?" in path else "?") + f"msg={quote(msg)}&kind={kind}"
    return RedirectResponse(path, status_code=303)


# --- Ochrana lokální aplikace (DNS rebinding / cizí weby posílající POST) ---
# CSRF: double-submit token. GET nastaví cookie csrf_token, formuláře
# ji přes JS v base.html pošlou jako skryté pole csrf_token (nebo
# hlavičku X-CSRF-Token); POST bez shody se odmítne. Cookie není
# HttpOnly právě proto, aby ji JS mohl přečíst; SameSite=Strict.
CSRF_COOKIE = "csrf_token"


@app.middleware("http")
async def local_only(request: Request, call_next):
    host = request.headers.get("host", "").rsplit(":", 1)[0].strip("[]")
    if host not in LOCAL_HOSTS:
        return PlainTextResponse("Přístup povolen jen z localhost.", status_code=403)
    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin and urlparse(origin).hostname not in LOCAL_HOSTS:
            return PlainTextResponse("Neplatný původ požadavku.", status_code=403)
        cookie_token = request.cookies.get(CSRF_COOKIE, "")
        sent_token = request.headers.get("x-csrf-token", "")
        if not sent_token:
            # Tělo přečíst a přehrát dál, aby handler viděl formulář.
            body = await request.body()

            async def receive():
                return {"type": "http.request", "body": body,
                        "more_body": False}

            request._receive = receive
            form = await request.form()
            sent_token = str(form.get("csrf_token", ""))
            request._receive = receive
        if not cookie_token or not secrets.compare_digest(
                cookie_token, sent_token):
            return PlainTextResponse(
                "Chybí nebo nesouhlasí CSRF token; obnov stránku "
                "a akci zopakuj.", status_code=403)
    response = await call_next(request)
    if request.method == "GET" and not request.cookies.get(CSRF_COOKIE):
        response.set_cookie(
            CSRF_COOKIE, secrets.token_urlsafe(32), path="/",
            samesite="strict", httponly=False)
    return response


@app.exception_handler(Exception)
async def friendly_error(request: Request, exc: Exception):
    logger.exception("Neošetřená chyba na %s", request.url.path)
    return HTMLResponse(
        templates.get_template("error.html").render(
            request=request, nav=NAV, path=request.url.path, active_href=active_href(request.url.path), flash=None, flash_kind="ok",
            message=f"{type(exc).__name__}: {exc}",
        ),
        status_code=500,
    )


# --- GUI-1: Přehled ---
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    return render(request, "dashboard.html", d=core.dashboard_data(), jobs=jobs.get_manager().list(5))


# --- Řídicí vrstva: přehledy z databáze (body 26, 33, 44, 46, 75, 77) ---
# Poškozená databáze ani neplatné období nesmí skončit 500 s textem
# výjimky: dotazy vrací db_error/period_error a stránka je ukáže
# srozumitelně (chybová stránka, resp. upozornění nad formulářem).
_MANAGER_DB_ERROR = (
    "Databázi řídicí vrstvy se nepodařilo přečíst – soubor může být "
    "poškozený nebo nepřístupný. Obnov ji ze zálohy podle "
    "docs/zalohovani-databaze.md, případně zkontroluj cestu "
    "MANAGER_DB_PATH. Stav ověří stránka Monitoring."
)


def _manager_error_page(request: Request, message: str):
    return HTMLResponse(
        templates.get_template("error.html").render(
            request=request, nav=NAV, path=request.url.path, active_href=active_href(request.url.path), flash=None,
            flash_kind="ok", message=message,
        ),
        status_code=200,
    )


def _manager_render(request: Request, name: str, data: dict, **ctx):
    """Vykreslí stránku řídicí vrstvy; db_error = chybová stránka,
    period_error = upozornění (flash) nad stránkou."""
    if data.get("db_error"):
        return _manager_error_page(request, data["db_error"])
    ctx.update(d=data, nav=NAV, path=request.url.path, active_href=active_href(request.url.path),
               flash=data.get("period_error") or request.query_params.get("msg"),
               flash_kind="warn" if data.get("period_error")
               else request.query_params.get("kind", "ok"))
    return templates.TemplateResponse(request, name, ctx)


@app.get("/manager", response_class=HTMLResponse)
def manager_page(request: Request, category: str = "", status: str = "", period: str = ""):
    from manager import queries as manager_queries
    try:
        data = manager_queries.overview(category=category, status=status, period=period)
    except Exception:  # noqa: BLE001 - stránka nesmí spadnout na výjimce
        logger.exception("Přehled řídicí vrstvy selhal")
        return _manager_error_page(request, _MANAGER_DB_ERROR)
    return _manager_render(request, "manager.html", data, category=category,
                           status=status, period=period)


@app.post("/manager/import", response_class=HTMLResponse)
def manager_import(request: Request):
    """Import skladu a výzkumů do řídicí vrstvy přímo z GUI (body 23-25).

    Bez tohoto tlačítka nešlo databázi řídicí vrstvy vůbec založit:
    importní funkce existovaly jen jako knihovní volání. Import je
    idempotentní, zdrojové soubory jen čte (nic nemaže ani nepřesouvá)
    a report včetně nesrovnalostí se ukáže hned na stránce, aby šel
    použít jako inventář lokálního skladu (body 1, 5 a 6).
    """
    from manager import db as manager_db, importer, queries as manager_queries

    db_path = manager_queries.manager_db_path()
    try:
        manager_db.migrate(db_path)
        conn = manager_db.connect(db_path)
        try:
            report = {
                "products": importer.import_products(conn, core.WAREHOUSE_DIR),
                "files": importer.import_product_files(conn, core.WAREHOUSE_DIR),
                "research": importer.import_research_runs(conn, tasks.RESEARCH_DIR),
            }
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - srozumitelná chyba místo 500
        logger.exception("Import skladu do řídicí vrstvy selhal")
        return _manager_error_page(
            request,
            "Import skladu do řídicí vrstvy se nezdařil. Zkontroluj cestu "
            "ke skladu v Nastavení a stránku Monitoring; podrobnosti "
            "najdeš v konzoli, kde GUI běží.")
    data = manager_queries.overview()
    return _manager_render(request, "manager.html", data, category="",
                           status="", period="", import_report=report)


# --- Řídicí vrstva: Gemini Deep Research, ruční rešerše (bod 144) ---
@app.get("/manager/research", response_class=HTMLResponse)
def manager_research_page(request: Request, template_kind: str = "trend",
                          topic: str = "", market: str = "",
                          language: str = ""):
    """Generátor zadání + importér zprávy + seznam uložených rešerší.

    Běh Deep Research je ruční v prohlížeči majitele (free plán, žádné
    API); stránka jen připraví zadání a uloží hotovou zprávu do
    research_runs. Seznam se čte read-only, databázi nezakládá.
    """
    from manager import gemini_research, queries as manager_queries

    market = market.strip() or gemini_research.DEFAULT_MARKET
    language = language.strip() or gemini_research.DEFAULT_LANGUAGE
    prompt = ""
    if topic.strip():
        try:
            prompt = gemini_research.build_prompt(
                template_kind, topic, market=market, language=language)
        except ValueError as exc:
            return redirect("/manager/research", str(exc), "bad")
    db_path = manager_queries.manager_db_path()
    db_exists = db_path.is_file() and db_path.stat().st_size > 0
    reports = []
    if db_exists:
        from manager import db as manager_db

        try:
            conn = manager_db.connect(db_path)
            try:
                reports = gemini_research.list_reports(conn, limit=20)
            finally:
                conn.close()
        except Exception:  # noqa: BLE001 - stránka nesmí spadnout
            logger.exception("Seznam Gemini rešerší selhal")
            return _manager_error_page(request, _MANAGER_DB_ERROR)
    return render(
        request, "manager_research.html",
        templates=gemini_research.template_kinds(),
        template_kind=template_kind, topic=topic, market=market,
        language=language, prompt=prompt, reports=reports,
        db_exists=db_exists, today=datetime.now().date().isoformat())


@app.post("/manager/research/import")
async def manager_research_import(request: Request):
    """Uloží zprávu z Gemini Deep Research do research_runs (bod 144).

    Text z formuláře, nebo nahraný export .md/.txt (soubor má
    přednost). Validace i idempotence jsou v manager.gemini_research;
    chyba se ukáže jako flash, ne 500.
    """
    from manager import (db as manager_db, gemini_research,
                         queries as manager_queries)

    form = await request.form()
    report_text = str(form.get("report_text", ""))
    upload = form.get("report_file")
    if upload is not None and getattr(upload, "filename", ""):
        raw = await upload.read()
        if len(raw) > gemini_research.MAX_REPORT_CHARS * 4:
            return redirect(
                "/manager/research",
                "Nahraný soubor je příliš velký; zkrať zprávu, nebo ji "
                "vlož jako text.", "bad")
        try:
            report_text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return redirect(
                "/manager/research",
                "Soubor nejde přečíst jako UTF-8 text; exportuj zprávu "
                "z Google Docs jako Markdown/text, nebo ji vlož ručně.",
                "bad")
    db_path = manager_queries.manager_db_path()
    try:
        manager_db.migrate(db_path)
        conn = manager_db.connect(db_path)
        try:
            result = gemini_research.import_report(
                conn,
                query=str(form.get("query", "")),
                report_text=report_text,
                run_at=str(form.get("run_at", "")),
                template_kind=str(form.get("template_kind", "")),
                market=str(form.get("market", "")),
                language=str(form.get("language", "")),
                imported_via="gui")
        finally:
            conn.close()
    except ValueError as exc:
        return redirect("/manager/research", str(exc), "bad")
    except Exception:  # noqa: BLE001 - srozumitelná chyba místo 500
        logger.exception("Import Gemini rešerše selhal")
        return redirect("/manager/research", _MANAGER_DB_ERROR, "bad")
    if result["duplicate"]:
        message = (f"Rešerše #{result['research_run_id']} už v databázi "
                   "je; duplicita nevznikla.")
    else:
        message = (f"Rešerše uložena jako výzkum "
                   f"#{result['research_run_id']} "
                   f"({len(result['source_urls'])} zdrojů).")
    if result["sources_missing"]:
        message += (" Pozor: zpráva nemá URL zdrojů — citace doplň "
                    "a ověř ručně.")
        return redirect("/manager/research", message, "warn")
    return redirect("/manager/research", message)


# --- Řídicí vrstva: fronta příležitostí podle skóre (bod 33) ---
@app.get("/manager/opportunities", response_class=HTMLResponse)
def manager_opportunities_page(request: Request):
    from manager import queries as manager_queries
    try:
        data = manager_queries.opportunity_queue()
    except Exception:  # noqa: BLE001 - stránka nesmí spadnout na výjimce
        logger.exception("Fronta příležitostí selhala")
        return _manager_error_page(request, _MANAGER_DB_ERROR)
    return _manager_render(request, "opportunities.html", data)


# --- Řídicí vrstva: schvalovací akce majitele (vylepšení 1) ---
@app.get("/manager/approvals", response_class=HTMLResponse)
def manager_approvals_page(request: Request):
    from manager import queries as manager_queries
    try:
        data = manager_queries.pending_approvals()
    except Exception:  # noqa: BLE001 - stránka nesmí spadnout na výjimce
        logger.exception("Stránka schválení selhala")
        return _manager_error_page(request, _MANAGER_DB_ERROR)
    return _manager_render(request, "approvals.html", data)


@app.post("/manager/approvals/{approval_id}/decide")
async def manager_approval_decide(request: Request, approval_id: int):
    """Rozhodnutí majitele; zápisová akce, migrace smí běžet zde."""
    from manager import audit, db as manager_db, queries as manager_queries
    form = await request.form()
    decision = str(form.get("decision", ""))
    note = str(form.get("note", "")).strip() or None
    db_path = manager_queries.manager_db_path()
    if not db_path.is_file():
        return redirect("/manager/approvals",
                        "Databáze řídicí vrstvy zatím neexistuje.", "bad")
    try:
        manager_db.migrate(db_path)
        conn = manager_db.connect(db_path)
        try:
            # Jediné produkční místo s owner_authority(): routa je
            # chráněná localhost Host checkem a CSRF middlewarem.
            audit.decide_approval(conn, approval_id, decision=decision,
                                  authority=audit.owner_authority(), note=note)
        finally:
            conn.close()
    except (ValueError, PermissionError) as exc:
        return redirect("/manager/approvals", str(exc), "bad")
    except Exception:  # noqa: BLE001 - srozumitelná chyba místo 500
        logger.exception("Rozhodnutí o schválení %s selhalo", approval_id)
        return redirect("/manager/approvals", _MANAGER_DB_ERROR, "bad")
    label = "schváleno" if decision == "approved" else "zamítnuto"
    return redirect("/manager/approvals",
                    f"Schválení #{approval_id} bylo {label}.")


# --- Autonomie a provoz (body 135–142) ---
def _autonomy_conn(write=False):
    from manager import db as manager_db, queries as manager_queries

    db_path = manager_queries.manager_db_path()
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return None
    if write:
        manager_db.migrate(db_path)
    return manager_db.connect(db_path)


@app.get("/manager/autonomy", response_class=HTMLResponse)
def manager_autonomy_page(request: Request):
    """Politika/pipeline/delivery/scheduler/objednávky/QC/experimenty."""
    import json as _json

    data = {"db_exists": False}
    conn = _autonomy_conn(write=True)
    if conn is None:
        return render(request, "autonomy.html", d=data)
    try:
        from manager import (autonomy, experiments_autonomy, orders,
                             pipeline, scheduler, visual_qc)

        scheduler.ensure_default_tasks(conn)
        conn.commit()
        policy = autonomy.get_policy(conn)
        fx_row = conn.execute(
            "SELECT base_currency, quote_currency, rate, source, "
            "fetched_at FROM fx_rates ORDER BY fetched_at DESC LIMIT 1"
        ).fetchone()
        data = {
            "db_exists": True,
            "policy": policy,
            "policy_json": _json.dumps(
                policy["policy"], ensure_ascii=False, indent=2),
            "policies": autonomy.list_policies(conn, limit=20),
            "decisions": autonomy.list_decisions(conn, limit=30),
            "pipeline_runs": pipeline.list_runs(conn, limit=30),
            "delivery_uploads": [dict(row) for row in conn.execute(
                "SELECT * FROM delivery_uploads ORDER BY id DESC LIMIT 30")],
            "tasks": scheduler.list_tasks(conn),
            "watchdog_events": scheduler.list_watchdog_events(conn),
            "orders": orders.list_orders(conn, limit=20),
            "reviews": orders.list_reviews(conn, limit=20),
            "order_issues": orders.list_issues(conn, limit=30),
            "visual_qc": visual_qc.diagnostics(),
            "experiments": experiments_autonomy.list_experiments(conn),
            "fx": dict(fx_row) if fx_row else None,
        }
    except Exception:  # noqa: BLE001 - stránka nesmí spadnout na výjimce
        logger.exception("Stránka autonomie selhala")
        return _manager_error_page(request, _MANAGER_DB_ERROR)
    finally:
        conn.close()
    return render(request, "autonomy.html", d=data)


async def _autonomy_action(request: Request, action):
    conn = _autonomy_conn(write=True)
    if conn is None:
        return redirect("/manager/autonomy",
                        "Databáze řídicí vrstvy zatím neexistuje.", "bad")
    try:
        message = action(conn, await request.form())
        conn.commit()
    except (ValueError, PermissionError) as exc:
        conn.rollback()
        return redirect("/manager/autonomy", str(exc), "bad")
    except Exception:  # noqa: BLE001 - srozumitelná chyba místo 500
        conn.rollback()
        logger.exception("Akce autonomie selhala")
        return redirect("/manager/autonomy", _MANAGER_DB_ERROR, "bad")
    finally:
        conn.close()
    return redirect("/manager/autonomy", message)


@app.post("/manager/autonomy/policy/propose")
async def manager_autonomy_policy_propose(request: Request):
    import json as _json

    from manager import autonomy

    def action(conn, form):
        autonomy.propose_policy(
            conn, _json.loads(str(form.get("policy_json") or "{}")),
            actor="owner")
        return "Návrh politiky byl uložen jako draft; aktivace je samostatná."

    return await _autonomy_action(request, action)


@app.post("/manager/autonomy/policy/{policy_id}/activate")
async def manager_autonomy_policy_activate(request: Request, policy_id: int):
    from manager import audit, autonomy

    def action(conn, form):
        autonomy.activate_policy(
            conn, policy_id, authority=audit.owner_authority())
        return f"Politika #{policy_id} byla majitelem aktivována."

    return await _autonomy_action(request, action)


@app.post("/manager/autonomy/policy/{policy_id}/disable")
async def manager_autonomy_policy_disable(request: Request, policy_id: int):
    from manager import audit, autonomy

    def action(conn, form):
        autonomy.disable_policy(
            conn, policy_id, authority=audit.owner_authority())
        return f"Politika #{policy_id} byla vypnuta."

    return await _autonomy_action(request, action)


@app.post("/manager/autonomy/kill-switch/engage")
async def manager_autonomy_kill_engage(request: Request):
    from manager import autonomy

    def action(conn, form):
        autonomy.engage_kill_switch(
            conn, str(form.get("reason") or ""), actor="owner")
        return "Kill switch je zapnutý; autonomie je pozastavená."

    return await _autonomy_action(request, action)


@app.post("/manager/autonomy/kill-switch/release")
async def manager_autonomy_kill_release(request: Request):
    from manager import audit, autonomy

    def action(conn, form):
        autonomy.release_kill_switch(
            conn, authority=audit.owner_authority())
        return "Kill switch byl majitelem uvolněn."

    return await _autonomy_action(request, action)


@app.post("/manager/autonomy/scheduler/{task_key}/toggle")
async def manager_autonomy_scheduler_toggle(request: Request, task_key: str):
    from manager import scheduler

    def action(conn, form):
        scheduler.ensure_default_tasks(conn)
        enabled = str(form.get("enabled") or "0") == "1"
        scheduler.set_task_enabled(conn, task_key, enabled, "owner")
        return f"Úloha {task_key} byla {'zapnuta' if enabled else 'vypnuta'}."

    return await _autonomy_action(request, action)


# --- Řídicí vrstva: kandidáti přímého generování (bod 126) ---
def _candidate_roots():
    return [core.WAREHOUSE_DIR, core.TO_EDIT_DIR.parent, core.ARCHIVE_DIR,
            tasks.RESEARCH_DIR, core.PROJECT_ROOT / "data"]


def _optional_int(value):
    text = str(value or "").strip()
    if not text:
        return None
    parsed = int(text)
    if parsed <= 0:
        raise ValueError("ID musí být kladné celé číslo.")
    return parsed


def _candidates_redirect(product_id=None, batch_id=None, status="",
                         msg=None, kind="ok"):
    params = []
    if product_id:
        params.append(f"product_id={int(product_id)}")
    if batch_id:
        params.append(f"batch_id={int(batch_id)}")
    if status:
        params.append(f"status={quote(status)}")
    path = "/manager/candidates"
    if params:
        path += "?" + "&".join(params)
    return redirect(path, msg, kind)


@app.get("/manager/candidates", response_class=HTMLResponse)
def manager_candidates_page(request: Request, product_id: str = "",
                            batch_id: str = "", status: str = "",
                            cf_count: str = "8", cf_width: str = "1280",
                            cf_height: str = "1920"):
    """Kontaktní list kandidátů a lidský výběr majitele (bod 126)."""
    from manager import cloudflare_quota, composition
    from manager import db as manager_db, generation_evidence
    from manager import queries as manager_queries

    data = {"db_exists": False, "schema_ready": False, "products": [],
            "batches": [], "candidates": [], "retention": None,
            "fonts": [], "font_errors": [], "upscaler": None,
            "stored_mockup_templates": [],
            "print_sizes": core.print_sizes_settings(core.read_config()),
            "cloudflare": None, "cloudflare_estimate": None,
            "cloudflare_error": "",
            "db_error": "", "period_error": ""}
    try:
        font_registry = composition.list_fonts(
            allowed_roots=_candidate_roots())
        data["fonts"] = font_registry["fonts"]
        data["font_errors"] = font_registry["errors"]
        data["upscaler"] = composition.upscaler_diagnostics(
            core.read_config(), allowed_roots=_candidate_roots())
        data["stored_mockup_templates"] = mockups.list_templates()
    except Exception:  # noqa: BLE001 - stránka nesmí spadnout
        logger.exception("Diagnostika kompozice selhala")
    try:
        selected_product = _optional_int(product_id)
        selected_batch = _optional_int(batch_id)
    except ValueError:
        selected_product = selected_batch = None
        data["period_error"] = "Filtr produktu/dávky musí být kladné ID."
    selected_status = status.strip().lower()
    db_path = manager_queries.manager_db_path()
    data["db_exists"] = db_path.is_file()
    try:
        env_info = core.cloudflare_env_values()
        quota_conn = manager_db.connect(db_path) \
            if data["db_exists"] else None
        try:
            data["cloudflare"] = cloudflare_quota.diagnostics(
                env_info["values"], env_sources=env_info["sources"],
                config=core.read_config(), conn=quota_conn,
                env_file_mode=env_info["env_file_mode"])
            data["cloudflare_estimate"] = \
                cloudflare_quota.estimate_with_quota(
                    quota_conn, count=int(cf_count or 8),
                    width=int(cf_width or 1280),
                    height=int(cf_height or 1920),
                    config=core.read_config())
        finally:
            if quota_conn is not None:
                quota_conn.close()
    except Exception as exc:  # noqa: BLE001 - stránka nesmí spadnout
        data["cloudflare_error"] = str(exc)
    if data["db_exists"]:
        try:
            conn = manager_db.connect(db_path)
            try:
                data["products"] = [dict(row) for row in conn.execute(
                    "SELECT id, sku, name, product_folder_path "
                    "FROM products ORDER BY id DESC LIMIT 200")]
                data["schema_ready"] = \
                    generation_evidence._has_batch_schema(conn)
                if data["schema_ready"]:
                    data["batches"] = generation_evidence.list_generation_batches(
                        conn, product_id=selected_product,
                        limit=50)["batches"]
                    listed = generation_evidence.list_generation_candidates(
                        conn, product_id=selected_product,
                        batch_id=selected_batch,
                        status=selected_status or None, limit=100,
                        allowed_roots=_candidate_roots())
                    data["candidates"] = listed["candidates"]
                    data["candidate_total"] = listed["total"]
                    data["retention"] = generation_evidence.retention_preview(
                        conn, batch_id=selected_batch,
                        product_id=selected_product,
                        allowed_roots=_candidate_roots())
            finally:
                conn.close()
        except Exception:  # noqa: BLE001 - stránka nesmí spadnout
            logger.exception("Stránka kandidátů selhala")
            return _manager_error_page(request, _MANAGER_DB_ERROR)
    return _manager_render(
        request, "candidates.html", data,
        selected_product=selected_product, selected_batch=selected_batch,
        selected_status=selected_status)


@app.post("/manager/candidates/migrate")
def manager_candidates_migrate():
    from manager import db as manager_db, queries as manager_queries

    db_path = manager_queries.manager_db_path()
    if not db_path.is_file():
        return redirect("/manager", "Databáze zatím neexistuje; "
                        "nejdřív importuj sklad.", "bad")
    try:
        manager_db.migrate(db_path)
    except Exception:  # noqa: BLE001
        logger.exception("Migrace databáze kandidátů selhala")
        return _candidates_redirect(msg=_MANAGER_DB_ERROR, kind="bad")
    return _candidates_redirect(
        msg="Databáze byla aktualizována na schéma kandidátů.")


@app.post("/manager/candidates/batches")
async def manager_candidate_batch_create(request: Request):
    from manager import db as manager_db, generation_evidence
    from manager import queries as manager_queries

    form = await request.form()
    db_path = manager_queries.manager_db_path()
    if not db_path.is_file():
        return redirect("/manager", "Databáze zatím neexistuje; "
                        "nejdřív importuj sklad.", "bad")
    try:
        product_id = _optional_int(form.get("product_id"))
        if product_id is None:
            raise ValueError("Vyber produkt dávky.")
        manager_db.migrate(db_path)
        conn = manager_db.connect(db_path)
        try:
            batch = generation_evidence.create_generation_batch(
                conn, product_id,
                original_prompt=str(form.get("original_prompt", "")),
                submitted_prompt=str(form.get("submitted_prompt", "")),
                negative_prompt=str(form.get("negative_prompt", "")),
                title=str(form.get("title", "")),
                theme=str(form.get("theme", "")),
                requested_count=int(form.get("requested_count") or 8),
                retention_days=int(form.get("retention_days") or 14),
                created_by="owner")
        finally:
            conn.close()
    except (TypeError, ValueError, PermissionError) as exc:
        return _candidates_redirect(msg=str(exc), kind="bad")
    except Exception:  # noqa: BLE001
        logger.exception("Založení dávky kandidátů selhalo")
        return _candidates_redirect(msg=_MANAGER_DB_ERROR, kind="bad")
    return _candidates_redirect(
        product_id=batch["product_id"], batch_id=batch["id"],
        msg=f"Dávka kandidátů #{batch['id']} byla založena.")


@app.post("/manager/candidates/{candidate_id}/decide")
async def manager_candidate_decide(request: Request, candidate_id: int):
    """Kontroly a výběr/zamítnutí kandidáta majitelem v GUI."""
    from manager import db as manager_db, generation_evidence
    from manager import queries as manager_queries

    form = await request.form()
    decision = str(form.get("decision", "checks")).strip().lower()
    note = str(form.get("note", "")).strip()
    edits = str(form.get("edits_note", "")).strip() or None
    try:
        product_id = _optional_int(form.get("product_id"))
        batch_id = _optional_int(form.get("batch_id"))
    except ValueError:
        product_id = batch_id = None
    status = str(form.get("status", "")).strip().lower()
    db_path = manager_queries.manager_db_path()
    if not db_path.is_file():
        return redirect("/manager", "Databáze zatím neexistuje.", "bad")
    try:
        manager_db.migrate(db_path)
        conn = manager_db.connect(db_path)
        try:
            checks = {
                key: str(form.get(key, "unknown")).strip().lower()
                for key in generation_evidence.CHECK_KEYS}
            generation_evidence.set_candidate_checks(
                conn, candidate_id, checks, actor="owner")
            if decision == "select":
                generation_evidence.select_candidate(
                    conn, candidate_id, note=note, edits_note=edits,
                    actor="owner")
                message = f"Kandidát #{candidate_id} byl vybrán."
            elif decision == "reject":
                generation_evidence.reject_candidate(
                    conn, candidate_id, reason=note, edits_note=edits,
                    actor="owner")
                message = f"Kandidát #{candidate_id} byl zamítnut."
            elif decision == "checks":
                message = f"Kontroly kandidáta #{candidate_id} byly uloženy."
            else:
                raise ValueError("Neznámé rozhodnutí kandidáta.")
        finally:
            conn.close()
    except (ValueError, PermissionError) as exc:
        return _candidates_redirect(product_id, batch_id, status,
                                    str(exc), "bad")
    except Exception:  # noqa: BLE001
        logger.exception("Rozhodnutí kandidáta %s selhalo", candidate_id)
        return _candidates_redirect(product_id, batch_id, status,
                                    _MANAGER_DB_ERROR, "bad")
    return _candidates_redirect(product_id, batch_id, status, message)


@app.post("/manager/candidates/retention-cleanup")
async def manager_candidates_retention_cleanup(request: Request):
    from manager import db as manager_db, generation_evidence
    from manager import queries as manager_queries

    form = await request.form()
    try:
        product_id = _optional_int(form.get("product_id"))
        batch_id = _optional_int(form.get("batch_id"))
    except ValueError:
        product_id = batch_id = None
    status = str(form.get("status", "")).strip().lower()
    if form.get("confirm") != "on":
        return _candidates_redirect(
            product_id, batch_id, status,
            "Retenční úklid vyžaduje potvrzení zaškrtávátkem.", "bad")
    db_path = manager_queries.manager_db_path()
    if not db_path.is_file():
        return redirect("/manager", "Databáze zatím neexistuje.", "bad")
    try:
        manager_db.migrate(db_path)
        conn = manager_db.connect(db_path)
        try:
            result = generation_evidence.cleanup_retention(
                conn, batch_id=batch_id, product_id=product_id,
                allowed_roots=_candidate_roots(), dry_run=False,
                actor="owner")
        finally:
            conn.close()
    except (ValueError, PermissionError) as exc:
        return _candidates_redirect(product_id, batch_id, status,
                                    str(exc), "bad")
    except Exception:  # noqa: BLE001
        logger.exception("Retenční úklid kandidátů selhal")
        return _candidates_redirect(product_id, batch_id, status,
                                    _MANAGER_DB_ERROR, "bad")
    return _candidates_redirect(
        product_id, batch_id, status,
        f"Retenční úklid smazal {result['deleted_count']} souborů "
        f"({result['deleted_bytes']} B); metadata a hashe zůstaly.")


@app.post("/manager/candidates/fonts")
async def manager_candidate_font_register(request: Request):
    """Registrace licencovaného fontu z GUI (bod 127)."""
    from manager import composition

    form = await request.form()
    entry = {
        key: str(form.get(key, "")).strip()
        for key in ("id", "name", "path", "source", "author", "license",
                    "license_url", "proof_path", "allowed_use",
                    "verified_on", "sha256", "restrictions")
    }
    try:
        result = composition.register_font(
            entry, allowed_roots=_candidate_roots())
    except (ValueError, PermissionError) as exc:
        return _candidates_redirect(msg=str(exc), kind="bad")
    except Exception:  # noqa: BLE001
        logger.exception("Registrace fontu selhala")
        return _candidates_redirect(msg=_MANAGER_DB_ERROR, kind="bad")
    return _candidates_redirect(
        msg=f"Font {result['font']['name']} byl zaregistrován "
            f"(SHA-256 {result['font']['sha256'][:12]}…).")


def _form_float(form, name, default):
    raw = str(form.get(name, "")).strip()
    return float(raw) if raw else default


def _form_int_or_none(form, name):
    raw = str(form.get(name, "")).strip()
    return int(raw) if raw else None


@app.post("/manager/candidates/{candidate_id}/compose")
async def manager_candidate_compose(request: Request, candidate_id: int):
    """Lokální kompozice/tisk vybraného kandidáta z GUI (bod 127)."""
    from manager import composition, db as manager_db
    from manager import queries as manager_queries

    form = await request.form()
    try:
        product_id = _optional_int(form.get("product_id"))
        batch_id = _optional_int(form.get("batch_id"))
    except ValueError:
        product_id = batch_id = None
    status = str(form.get("status", "")).strip().lower()
    db_path = manager_queries.manager_db_path()
    if not db_path.is_file():
        return redirect("/manager", "Databáze zatím neexistuje.", "bad")
    try:
        options = {
            "text_title": str(form.get("text_title", "")).strip(),
            "text_subtitle": str(form.get("text_subtitle", "")).strip(),
            "font_id": str(form.get("font_id", "")).strip() or None,
            "text_position": str(form.get("text_position", "bottom")),
            "text_color": str(form.get("text_color", "#2f2a24")),
            "background_color": str(
                form.get("background_color", "#f7f2e9")),
            "border_fraction": _form_float(form, "border_fraction", 0.035),
            "border_color": str(form.get("border_color", "#ffffff")),
            "focal_x": _form_float(form, "focal_x", 0.5),
            "focal_y": _form_float(form, "focal_y", 0.5),
            "brightness": _form_float(form, "brightness", 1.0),
            "contrast": _form_float(form, "contrast", 1.0),
            "color": _form_float(form, "color", 1.0),
            "sharpness": _form_float(form, "sharpness", 1.0),
            "master_width": _form_int_or_none(form, "master_width"),
            "master_height": _form_int_or_none(form, "master_height"),
            "print_size_tokens": [
                str(value) for value in form.getlist("print_size_token")],
            "upscaler_mode": str(form.get("upscaler_mode", "auto")),
            "mockups": form.get("mockups") == "on",
            "stored_mockup_templates": [
                str(value) for value in
                form.getlist("stored_mockup_template")],
        }
        if not options["print_size_tokens"]:
            options["print_size_tokens"] = None
        manager_db.migrate(db_path)
        conn = manager_db.connect(db_path)
        try:
            result = composition.compose_candidate(
                conn, candidate_id, options,
                image_config=core.read_config(),
                allowed_roots=_candidate_roots())
        finally:
            conn.close()
    except (TypeError, ValueError, PermissionError) as exc:
        return _candidates_redirect(product_id, batch_id, status,
                                    str(exc), "bad")
    except Exception:  # noqa: BLE001
        logger.exception("Kompozice kandidáta %s selhala", candidate_id)
        return _candidates_redirect(product_id, batch_id, status,
                                    _MANAGER_DB_ERROR, "bad")
    comp = result["composition"]
    qc = comp.get("quality_control") or {}
    qc_text = ("QC prošla" if qc.get("passed") else
               f"QC {qc.get('status') or 'neznámá'}")
    fallback = comp.get("upscaler", {}).get("fallback_reason")
    return _candidates_redirect(
        product_id, batch_id, status,
        f"Kompozice kandidáta #{candidate_id} hotová: "
        f"{comp['checks']['master_dimensions'][0]}×"
        f"{comp['checks']['master_dimensions'][1]}, "
        f"{comp['checks']['print_count']} tiskových velikostí, "
        f"upscale {comp['upscaler']['label']}, {qc_text}."
        + (f" Fallback: {fallback}" if fallback else ""))


@app.post("/manager/candidates/{candidate_id}/mockups")
async def manager_candidate_mockups(request: Request, candidate_id: int):
    """Mockupy z masteru kandidáta z GUI (bod 127)."""
    import json as _json

    from manager import composition, db as manager_db
    from manager import queries as manager_queries

    form = await request.form()
    try:
        product_id = _optional_int(form.get("product_id"))
        batch_id = _optional_int(form.get("batch_id"))
    except ValueError:
        product_id = batch_id = None
    status = str(form.get("status", "")).strip().lower()
    db_path = manager_queries.manager_db_path()
    if not db_path.is_file():
        return redirect("/manager", "Databáze zatím neexistuje.", "bad")
    try:
        templates = []
        if str(form.get("template_path", "")).strip():
            config_raw = str(form.get("template_config", "")).strip()
            templates.append({
                "template_path": str(form.get("template_path", "")).strip(),
                "config": _json.loads(config_raw) if config_raw else {},
                "source": str(form.get("template_source", "")).strip(),
                "author": str(form.get("template_author", "")).strip(),
                "license": str(form.get("template_license", "")).strip(),
                "license_url": str(
                    form.get("template_license_url", "")).strip(),
                "proof_path": str(
                    form.get("template_proof_path", "")).strip(),
                "allowed_use": str(
                    form.get("template_allowed_use", "")).strip(),
                "verified_on": str(
                    form.get("template_verified_on", "")).strip(),
                "sha256": str(form.get("template_sha256", "")).strip(),
            })
        manager_db.migrate(db_path)
        conn = manager_db.connect(db_path)
        try:
            result = composition.create_candidate_mockups(
                conn, candidate_id,
                own_scenes=form.get("own_scenes") == "on",
                template_mockups=templates,
                stored_mockup_templates=[
                    str(value) for value in
                    form.getlist("stored_mockup_template")],
                replace_mockups=form.get("replace_mockups") == "on",
                allowed_roots=_candidate_roots())
        finally:
            conn.close()
    except (TypeError, ValueError, PermissionError) as exc:
        return _candidates_redirect(product_id, batch_id, status,
                                    str(exc), "bad")
    except Exception:  # noqa: BLE001
        logger.exception("Mockupy kandidáta %s selhaly", candidate_id)
        return _candidates_redirect(product_id, batch_id, status,
                                    _MANAGER_DB_ERROR, "bad")
    return _candidates_redirect(
        product_id, batch_id, status,
        f"Mockupy kandidáta #{candidate_id} hotové: "
        f"{len(result['mockups'])} souborů s licenční evidencí.")


@app.get("/manager/candidates/{candidate_id}/thumbnail")
def manager_candidate_thumbnail(candidate_id: int):
    from manager import db as manager_db, generation_evidence
    from manager import queries as manager_queries

    db_path = manager_queries.manager_db_path()
    if not db_path.is_file():
        return Response(status_code=404)
    try:
        conn = manager_db.connect(db_path)
        try:
            data = generation_evidence.candidate_thumbnail_bytes(
                conn, candidate_id, max_side=640,
                allowed_roots=_candidate_roots())
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - miniatura nesmí shodit stránku
        logger.exception("Miniatura kandidáta %s selhala", candidate_id)
        data = None
    if not data:
        return Response(status_code=404)
    return Response(data, media_type="image/jpeg")


@app.get("/manager/candidates/contact-sheet")
def manager_candidates_contact_sheet(batch_id: str = "",
                                     product_id: str = "",
                                     download: str = ""):
    from manager import db as manager_db, generation_evidence
    from manager import queries as manager_queries

    db_path = manager_queries.manager_db_path()
    if not db_path.is_file():
        return Response(status_code=404)
    try:
        selected_batch = _optional_int(batch_id)
        selected_product = _optional_int(product_id)
        conn = manager_db.connect(db_path)
        try:
            data, metadata = generation_evidence.render_contact_sheet_bytes(
                conn, batch_id=selected_batch,
                product_id=selected_product if selected_batch is None else None,
                allowed_roots=_candidate_roots())
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        logger.exception("Kontaktní list kandidátů selhal")
        return Response(status_code=404)
    headers = {}
    if download:
        suffix = metadata.get("batch_id") or metadata.get("product_id") \
            or "candidates"
        headers["Content-Disposition"] = \
            f'attachment; filename="generation-contact-sheet-{suffix}.jpg"'
    return Response(data, media_type="image/jpeg", headers=headers)


# --- Řídicí vrstva: import CSV z GUI (vylepšení 4) ---
async def _manager_csv_import(request: Request, kind: str):
    """Nahrání CSV exportu (návštěvnost/objednávky) do řídicí vrstvy."""
    import tempfile

    from manager import analytics, db as manager_db, queries as manager_queries
    form = await request.form()
    upload = form.get("file")
    source = str(form.get("source", "")).strip() or (
        "shop_manager_stats_snapshot" if kind == "traffic"
        else "shop_manager_export")
    filename = getattr(upload, "filename", "") or ""
    if upload is None or not filename.lower().endswith(".csv"):
        return redirect("/manager/analytics",
                        "Vyber CSV soubor exportu z Etsy.", "bad")
    content = await upload.read()
    if not content or len(content) > 20 * 1024 * 1024:
        return redirect("/manager/analytics",
                        "CSV soubor je prázdný nebo větší než 20 MB.", "bad")
    db_path = manager_queries.manager_db_path()
    tmp_path = None
    try:
        manager_db.migrate(db_path)
        conn = manager_db.connect(db_path)
        try:
            with tempfile.NamedTemporaryFile(
                    "wb", suffix=".csv", delete=False) as tmp:
                tmp.write(content)
                tmp_path = tmp.name
            if kind == "traffic":
                report = analytics.import_traffic_csv(conn, tmp_path,
                                                      source=source)
            else:
                report = analytics.import_orders_csv(conn, tmp_path,
                                                     source=source)
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - srozumitelná chyba místo 500
        logger.exception("Import CSV (%s) selhal", kind)
        return redirect(
            "/manager/analytics",
            f"Import CSV se nezdařil: {type(exc).__name__}. "
            "Zkontroluj formát exportu a stránku Monitoring.", "bad")
    finally:
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)
    summary = ", ".join(f"{key}: {value}" for key, value in report.items())
    label = "návštěvnosti" if kind == "traffic" else "objednávek"
    return redirect("/manager/analytics",
                    f"Import {label} hotový ({summary}).")


@app.post("/manager/analytics/import-traffic")
async def manager_import_traffic(request: Request):
    return await _manager_csv_import(request, "traffic")


@app.post("/manager/analytics/import-orders")
async def manager_import_orders(request: Request):
    return await _manager_csv_import(request, "orders")



# --- Body 132–134: poplatky, API snapshoty a listing health ---
def _manager_readonly_conn(db_path):
    import sqlite3

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _fee_seed_preview(db_path):
    from manager import pricing

    if not db_path.is_file() or db_path.stat().st_size == 0:
        return {"ready": False, "would_insert": 0,
                "skipped_existing": 0, "conflicts": [],
                "unknown": ["databáze řídicí vrstvy chybí"],
                "rates": [dict(rate) for rate in
                          pricing.CONFIRMED_FEE_RATES_CZ],
                "source": pricing.CONFIRMED_FEE_RATES_CZ_SOURCE,
                "valid_from": pricing.CONFIRMED_FEE_RATES_CZ_VALID_FROM}
    conn = _manager_readonly_conn(db_path)
    try:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "fee_rates" not in tables:
            return {"ready": False, "would_insert": 0,
                    "skipped_existing": 0, "conflicts": [],
                    "unknown": ["tabulka fee_rates chybí; databáze "
                                "čeká na migraci"],
                    "rates": [dict(rate) for rate in
                              pricing.CONFIRMED_FEE_RATES_CZ],
                    "source": pricing.CONFIRMED_FEE_RATES_CZ_SOURCE,
                    "valid_from":
                        pricing.CONFIRMED_FEE_RATES_CZ_VALID_FROM}
        result = pricing.seed_confirmed_fee_rates_cz(conn, dry_run=True)
        result["unknown"] = []
        return result
    finally:
        conn.close()


def _api_snapshot_overview(db_path):
    from manager import listing_snapshots

    if not db_path.is_file() or db_path.stat().st_size == 0:
        return {"snapshots": [], "increments": [],
                "unknown": ["databáze řídicí vrstvy chybí"]}
    conn = _manager_readonly_conn(db_path)
    try:
        try:
            snapshots = listing_snapshots.list_snapshots(conn)
            increments = listing_snapshots.snapshot_increments(conn)
        except listing_snapshots.SnapshotTableMissingError as exc:
            return {"snapshots": [], "increments": [],
                    "unknown": [str(exc)]}
        latest = {}
        for row in snapshots:
            latest[row["etsy_listing_id"]] = row
        return {"snapshots": snapshots, "latest": list(latest.values()),
                "increments": increments, "unknown": []}
    finally:
        conn.close()


def _listing_health_overview(db_path):
    from manager import cloud_backup_sync, listing_health
    from mcp_server.tools_manager import _health_delivery_urls

    if not db_path.is_file() or db_path.stat().st_size == 0:
        return {"status": "unknown", "automatic_actions": False,
                "summary": {"products": 0, "listings": 0,
                            "by_status": {}, "next_actions": 0},
                "products": [], "next_actions": [],
                "unknown": ["databáze řídicí vrstvy chybí"],
                "fee_rates": {"status": "unknown",
                              "summary": "Databáze chybí."},
                "backup": {"status": "unknown",
                           "summary": "Databáze chybí."}}
    try:
        backup_status = cloud_backup_sync.backup_status()
    except Exception as exc:  # noqa: BLE001 - stránka nesmí spadnout
        backup_status = {"last_error": f"stav zálohy nelze přečíst: {exc}"}
    conn = _manager_readonly_conn(db_path)
    try:
        return listing_health.listing_health(
            conn, backup_status=backup_status,
            delivery_urls=_health_delivery_urls(conn))
    finally:
        conn.close()


@app.get("/manager/health", response_class=HTMLResponse)
def manager_listing_health_page(request: Request):
    from manager import queries as manager_queries

    db_path = manager_queries.manager_db_path()
    try:
        data = {
            "health": _listing_health_overview(db_path),
            "fee_seed": _fee_seed_preview(db_path),
            "api_snapshots": _api_snapshot_overview(db_path),
            "db_exists": db_path.is_file(),
        }
    except Exception:  # noqa: BLE001 - stránka nesmí spadnout
        logger.exception("Listing health selhal")
        return _manager_error_page(request, _MANAGER_DB_ERROR)
    return render(request, "listing_health.html", d=data)


@app.post("/manager/fee-rates/seed-cz")
async def manager_fee_rates_seed_cz(request: Request):
    """Owner GUI seed potvrzených CZ/EUR poplatků (bod 132)."""
    from manager import db as manager_db, pricing
    from manager import queries as manager_queries

    form = await request.form()
    if form.get("confirm") != "on":
        return redirect(
            "/manager/health",
            "Seed poplatků vyžaduje zaškrtnutí potvrzení.", "bad")
    db_path = manager_queries.manager_db_path()
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return redirect("/manager/health",
                        "Databáze řídicí vrstvy zatím neexistuje.", "bad")
    try:
        manager_db.migrate(db_path)
        conn = manager_db.connect(db_path)
        try:
            result = pricing.seed_confirmed_fee_rates_cz(
                conn, actor="owner")
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        logger.exception("Seed poplatků selhal")
        return redirect("/manager/health", _MANAGER_DB_ERROR, "bad")
    if result["conflicts"]:
        return redirect(
            "/manager/health",
            "Seed nic nevložil: existuje odlišná ručně upravená sazba "
            f"({', '.join(item['fee_type'] for item in result['conflicts'])}).",
            "bad")
    return redirect(
        "/manager/health",
        f"Seed poplatků hotový: vloženo {result['inserted']}, "
        f"ponecháno {result['skipped_existing']}.")


@app.post("/manager/analytics/collect-api-snapshots")
async def manager_collect_api_snapshots(request: Request):
    """Owner GUI read-only sběr API snapshotů (bod 133)."""
    from mcp_server.tools_manager import (
        manager_listing_api_snapshots_collect,
    )

    form = await request.form()
    if form.get("confirm") != "on":
        return redirect(
            "/manager/analytics",
            "Sběr API snapshotů vyžaduje zaškrtnutí potvrzení.", "bad")
    try:
        result = manager_listing_api_snapshots_collect(
            dry_run=False,
            idempotency_key=f"gui-{datetime.now().isoformat(timespec='seconds')}")
    except Exception as exc:  # noqa: BLE001 - srozumitelná chyba
        logger.exception("Sběr API snapshotů selhal")
        return redirect(
            "/manager/analytics",
            f"Sběr API snapshotů se nezdařil: {type(exc).__name__}: {exc}",
            "bad")
    return redirect(
        "/manager/analytics",
        "API snapshoty uložené: "
        f"nové {result['inserted']}, aktualizované {result['updated']}, "
        f"beze změny {result['unchanged']}.")


# --- Řídicí vrstva: KPI dashboard a diagnostika (body 44 a 46) ---
@app.get("/manager/analytics", response_class=HTMLResponse)
def manager_analytics_page(request: Request, period_start: str = "",
                           period_end: str = ""):
    from manager import queries as manager_queries
    try:
        data = manager_queries.analytics_dashboard(period_start, period_end)
        db_path = manager_queries.manager_db_path()
        data["api_snapshots"] = _api_snapshot_overview(db_path)
        data["fee_seed"] = _fee_seed_preview(db_path)
    except Exception:  # noqa: BLE001 - stránka nesmí spadnout na výjimce
        logger.exception("Analytika řídicí vrstvy selhala")
        return _manager_error_page(request, _MANAGER_DB_ERROR)
    return _manager_render(request, "analytics.html", data)


# --- Řídicí vrstva: provozní monitoring (body 75 a 77) ---
@app.get("/manager/monitoring", response_class=HTMLResponse)
def manager_monitoring_page(request: Request):
    from manager import monitoring
    try:
        data = monitoring.run_monitoring(token_file=core.TOKEN_FILE)
    except Exception:  # noqa: BLE001 - monitoring nesmí spadnout
        logger.exception("Monitoring řídicí vrstvy selhal")
        return _manager_error_page(
            request,
            "Provozní monitoring se nepodařilo provést. Podrobnosti "
            "najdeš v konzoli, kde GUI běží; zkontroluj databázi "
            "a složku záloh.")
    return render(request, "monitoring.html", d=data)


# --- GUI-2: Připojení k Etsy ---
@app.get("/etsy", response_class=HTMLResponse)
def etsy_page(request: Request):
    return render(request, "etsy.html", token=core.token_status(), oauth=core.oauth_snapshot(),
                  test=None, shop_id=core.read_env(core.ENV_PATH).get("ETSY_SHOP_ID", ""),
                  sync_report=sync.load_report())


@app.post("/etsy/test", response_class=HTMLResponse)
def etsy_test(request: Request):
    result = core.test_etsy_connection()
    # sync_report stejně jako GET /etsy (bod 106): jinak po testu
    # spojení karta synchronizace ze stránky zmizela.
    return render(request, "etsy.html", token=core.token_status(), oauth=core.oauth_snapshot(),
                  test=result, shop_id=core.read_env(core.ENV_PATH).get("ETSY_SHOP_ID", ""),
                  sync_report=sync.load_report())


@app.post("/etsy/sync")
def etsy_sync():
    """V-4: synchronizace stavů listingů z Etsy do lokálních produktů."""
    job = _start_job("Synchronizace listingů z Etsy", tasks.sync_listings)
    return redirect(f"/jobs/{job.id}")


@app.post("/etsy/connect")
def etsy_connect():
    if not core.start_oauth():
        return redirect("/etsy", "Autorizace už probíhá.", "warn")
    return redirect("/etsy")


# --- GUI-3: Nastavení ---
@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    return render(request, "settings.html", s=core.settings_view(), errors=[])


@app.post("/settings", response_class=HTMLResponse)
async def settings_save(request: Request):
    form = await request.form()
    errors = core.apply_settings(form)
    if errors:
        return render(request, "settings.html", s=core.settings_view(), errors=errors)
    watchdog.restart()
    return redirect("/settings", "Nastavení bylo uloženo.")


# --- GUI-5/7: Generování a vstupní fronta ---
GENERATE_KEYS = ["GROQ_API_KEY", "POLLINATIONS_API_KEY"]


def _start_job(name: str, func, args: tuple = ()):
    return jobs.get_manager().submit(name, func, args=args)


def _generate_page(request: Request, research_id: str = "", import_text: str = "", import_errors=None,
                   prompt_theme: str = "", status_code: int = 200, theme_value: str = ""):
    preview = tasks.get_research(research_id) if research_id else None
    ctx = dict(queue=tasks.queue_files(), active=jobs.get_manager().active_count(),
               missing_bundle=tasks.missing_keys(GENERATE_KEYS), list_info=tasks.prompts_summary(),
               researches=tasks.list_researches(), preview=preview, preview_id=research_id if preview else "",
               preview_missing=tasks.missing_keys(tasks.build_required_keys(preview)) if preview else [],
               import_text=import_text, import_errors=import_errors or [],
               ai_prompt=tasks.ai_prompt(prompt_theme), prompt_theme=prompt_theme, theme_value=theme_value,
               missing_pollinations=tasks.missing_keys(["POLLINATIONS_API_KEY"]),
               pollinations_model=os.getenv("POLLINATIONS_MODEL", "").strip()
               or "black-forest-labs/flux.1-schnell",
               mockup_backgrounds=tasks.mockup_backgrounds(),
               watchdog_on=watchdog.running(),
               estimate=tasks.generation_estimate(
                   preview.get("recommended_image_count", 5) if preview else 5),
               etsy_data=tasks.etsy_data_available(), status_code=status_code)
    return render(request, "generate.html", **ctx)


@app.get("/generate", response_class=HTMLResponse)
def generate_page(request: Request, research: str = "", prompt_theme: str = "", theme: str = ""):
    return _generate_page(request, research_id=research, prompt_theme=" ".join(prompt_theme.split())[:100],
                          theme_value=" ".join(theme.split())[:100])


@app.get("/generate/prompts", response_class=HTMLResponse)
def prompts_editor_page(request: Request):
    return render(request, "prompts.html", text=tasks.load_prompts_text() or "", errors=[],
                  summary=tasks.prompts_summary())


@app.post("/generate/prompts", response_class=HTMLResponse)
async def prompts_editor_save(request: Request):
    form = await request.form()
    text = str(form.get("content", ""))
    errors = tasks.save_prompts_text(text)
    if errors:
        return render(request, "prompts.html", text=text, errors=errors, summary=tasks.prompts_summary())
    return redirect("/generate/prompts", "Soubor data/prompts.json byl uložen.")


@app.get("/generate/research-prompt")
def research_prompt_download(theme: str = ""):
    text = tasks.ai_prompt(" ".join(theme.split())[:100])
    return PlainTextResponse(text, headers={"Content-Disposition": 'attachment; filename="etsy_market_research_prompt.txt"'})


@app.post("/generate/research")
async def generate_research(request: Request):
    """Jen průzkum trhu (bez generování obrazů); výsledek se objeví na stránce Generovat k nahlédnutí."""
    form = await request.form()
    theme = " ".join(str(form.get("theme", "")).split())[:100]
    if not tasks.etsy_data_available() and tasks.missing_keys(["GROQ_API_KEY"]):
        return redirect("/generate", "Pro průzkum doplň v Nastavení ETSY_API_KEY (skutečná data) nebo GROQ_API_KEY (odhad AI).", "bad")
    job = _start_job("Průzkum trhu: " + theme if theme else "Průzkum trhu (výběr nejlepší niky)", tasks.run_market_research, (theme,))
    return redirect(f"/jobs/{job.id}")


@app.post("/generate/research/import", response_class=HTMLResponse)
async def generate_research_import(request: Request):
    """Uloží JSON vložený z libovolné AI jako průzkum a ukáže jeho náhled (bundle se vytvoří až po potvrzení)."""
    form = await request.form()
    text = str(form.get("research_json", ""))
    try:
        rid = tasks.import_research(text)
    except tasks._market().ResearchError as exc:
        return _generate_page(request, import_text=text[:200_000], import_errors=[str(exc)], status_code=400)
    return redirect(f"/generate?research={quote(rid)}", "Průzkum byl načten. Zkontroluj ho níže a potvrď vytvoření bundlu.")


@app.post("/generate/research/{research_id}/build")
async def generate_research_build(request: Request, research_id: str):
    research = tasks.get_research(research_id)
    if research is None:
        return redirect("/generate", "Průzkum nebyl nalezen.", "bad")
    missing = tasks.missing_keys(tasks.build_required_keys(research))
    if missing:
        return redirect(f"/generate?research={quote(research_id)}", "Chybí v Nastavení: " + ", ".join(missing), "bad")
    job = _start_job(f"Bundle z průzkumu: {research['bundle_theme']} ({research['recommended_image_count']} obrazů, "
                     f"{research['recommended_price']:.2f} EUR)", tasks.generate_bundle, ("", research_id))
    return redirect(f"/jobs/{job.id}")


@app.post("/generate/bundle")
async def generate_bundle(request: Request):
    form = await request.form()
    theme = " ".join(str(form.get("theme", "")).split())[:100]
    missing = tasks.missing_keys(GENERATE_KEYS)
    if missing:
        return redirect("/generate", "Chybí v Nastavení: " + ", ".join(missing), "bad")
    name = "Generování bundlu: " + theme if theme else "Generování bundlu (téma z průzkumu trhu)"
    job = _start_job(name, tasks.generate_bundle, (theme,))
    return redirect(f"/jobs/{job.id}")


@app.post("/generate/variants")
async def generate_variants(request: Request):
    """Dávkové varianty návrhu / pozadí mockupů (Pollinations, 2–4 seedy)."""
    form = await request.form()
    prompt = " ".join(str(form.get("prompt", "")).split())[:500]
    purpose = "pozadi" if form.get("purpose") == "pozadi" else "variant"
    try:
        count = int(form.get("count", 3))
    except (TypeError, ValueError):
        count = 3
    if not prompt:
        return redirect("/generate", "Zadej prompt pro varianty.", "bad")
    missing = tasks.missing_keys(["POLLINATIONS_API_KEY"])
    if missing:
        return redirect("/generate", "Chybí v Nastavení: " + ", ".join(missing), "bad")
    label = "pozadí mockupů" if purpose == "pozadi" else "variant návrhu"
    job = _start_job(f"Pollinations: {count}× {label}", tasks.generate_variants,
                     (prompt, count, purpose))
    return redirect(f"/jobs/{job.id}", "Generování variant běží jako úloha.")


@app.post("/generate/upload")
async def generate_upload(request: Request):
    form = await request.form()
    uploads = [f for f in form.getlist("files") if getattr(f, "filename", "")]
    if not uploads:
        return redirect("/generate", "Nevybral(a) jsi žádný soubor.", "warn")
    saved, errors = 0, []
    for upload in uploads[:100]:
        ok, message = tasks.save_upload(upload.filename, upload.file)
        if ok:
            saved += 1
        else:
            errors.append(message)
    text = f"Nahráno {saved} obrázků do fronty."
    if errors:
        text += " Nepodařilo se: " + "; ".join(errors[:5])
    return redirect("/generate", text, "ok" if saved and not errors else "warn")


@app.get("/generate/queue/thumbnail")
def queue_thumbnail(name: str = ""):
    """Miniatura obrázku z vstupní fronty (GUI-7)."""
    data = tasks.queue_thumbnail(name)
    if data is None:
        return Response(status_code=404)
    return Response(data, media_type="image/jpeg")


@app.get("/generate/queue/crops")
def queue_crops(name: str = ""):
    """S-7: přehled ořezů (>30 % obrazu = varování) pro tiskové velikosti souboru z fronty."""
    info = tasks.queue_crop_info(name)
    if info is None:
        return Response(status_code=404)
    return JSONResponse(info)


@app.get("/generate/queue/crop-preview")
def queue_crop_preview(name: str = "", size: str = ""):
    """S-7: miniatura středového ořezu pro danou tiskovou velikost."""
    data = tasks.queue_crop_preview(name, size) if name and size else None
    if data is None:
        return Response(status_code=404)
    return Response(data, media_type="image/jpeg")


@app.post("/generate/queue/delete")
async def queue_delete(request: Request):
    """Odebere jeden soubor z vstupní fronty (S-9)."""
    form = await request.form()
    name = str(form.get("name", ""))
    if not tasks.delete_queue_file(name):
        return _not_found(request)
    return redirect("/generate", f"Soubor {name} byl odebrán z fronty.")


@app.post("/generate/queue/order")
async def generate_queue_order(request: Request):
    """V-11: posune soubor ve frontě výš/níž."""
    form = await request.form()
    direction = "up" if str(form.get("dir", "")) == "up" else "down"
    if not tasks.move_queue_file(str(form.get("name", "")), direction):
        return redirect("/generate", "Soubor se nepodařilo posunout.", "warn")
    return redirect("/generate", "Pořadí fronty bylo upraveno.")


@app.post("/generate/solo")
async def generate_solo(request: Request):
    form = await request.form()
    tasks.save_topics_from_form(form)  # témata z formuláře fronty se uloží před spuštěním
    if not tasks.queue_files():
        return redirect("/generate", "Fronta je prázdná.", "warn")
    try:
        count = min(int(str(form.get("n", "0")) or 0), 500)
    except ValueError:
        count = 0
    selected = [str(form.get(f"file_{i}", "")).replace("\\", "/") for i in range(count) if form.get(f"sel_{i}")]
    if selected:
        job = _start_job(f"Zpracování fronty obrázků (SOLO, {len(selected)} vybráno)",
                         tasks.process_queue, (selected,))
    else:
        job = _start_job("Zpracování fronty obrázků (SOLO)", tasks.process_queue)
    return redirect(f"/jobs/{job.id}")


@app.post("/generate/topics")
async def generate_topics(request: Request):
    form = await request.form()
    count = tasks.save_topics_from_form(form)
    return redirect("/generate", f"Témata byla uložena ({count}).")


@app.post("/generate/list")
def generate_list():
    missing = tasks.missing_keys(GENERATE_KEYS)
    if missing:
        return redirect("/generate", "Chybí v Nastavení: " + ", ".join(missing), "bad")
    if not tasks.prompts_summary():
        return redirect("/generate", "Soubor data/prompts.json chybí nebo je neplatný.", "bad")
    job = _start_job("Generování ze seznamu (prompts.json)", tasks.generate_from_list)
    return redirect(f"/jobs/{job.id}")


@app.post("/generate/archive")
def generate_archive():
    job = _start_job("Archivace vstupní fronty", tasks.archive_queue)
    return redirect(f"/jobs/{job.id}")


# --- GUI-8: Mockupy ---
def _mockups_back(template: str) -> str:
    return "/mockups" + (f"?template={quote(template)}" if template else "")


@app.get("/mockups", response_class=HTMLResponse)
def mockups_page(request: Request, template: str = ""):
    items = mockups.list_templates()
    selected = next((t for t in items if t["name"] == template), None)
    art, label = mockups.art_path()
    sources = []
    for p in products.list_products():
        files = mockups.product_sources(p["kind"], p["folder"])
        if files:
            sources.append({"kind": p["kind"], "folder": p["folder"], "title": p["title"], "files": files})
    return render(request, "mockups.html", items=items, selected=selected,
                  art_label=label if art else None, art_version=mockups.art_version(),
                  has_uploaded=(mockups.PREVIEW_DIR / mockups.ART_NAME).is_file(),
                  queue=tasks.queue_files(), sources=sources)


@app.get("/mockups/template/{name}")
def mockup_template_image(request: Request, name: str):
    try:
        return FileResponse(mockups.template_path(name))
    except FileNotFoundError:
        return _not_found(request)


@app.get("/mockups/art/image")
def mockup_art_image(request: Request):
    art, _ = mockups.art_path()
    if art is None:
        return _not_found(request)
    return FileResponse(art)


@app.get("/mockups/render")
def mockup_render(template: str, download: int = 0):
    try:
        data = mockups.render(template, full=bool(download))
    except FileNotFoundError:
        return PlainTextResponse("Šablona nenalezena.", status_code=404)
    except LookupError as exc:
        return PlainTextResponse(str(exc), status_code=409)
    except Exception as exc:  # noqa: BLE001 - obrázek by se jinak jen rozbil bez vysvětlení
        logger.exception("Chyba při vytváření mockupu %s", template)
        return PlainTextResponse(f"Chyba při vytváření mockupu: {exc}", status_code=500)
    headers = {}
    if download:
        stem = re.sub(r"[^A-Za-z0-9._-]", "_", Path(template).stem)
        headers["Content-Disposition"] = f'attachment; filename="TEST_MOCKUP_{stem}.jpg"'
    return Response(data, media_type="image/jpeg", headers=headers)


@app.post("/mockups/art")
async def mockup_art_upload(request: Request):
    form = await request.form()
    back = _mockups_back(str(form.get("template", "")))
    upload = form.get("file")
    if not getattr(upload, "filename", ""):
        return redirect(back, "Nevybral(a) jsi žádný soubor.", "warn")
    ok, message = mockups.save_art(upload.filename, upload.file)
    if not ok:
        return redirect(back, message, "bad")
    return redirect(back, f"Obrázek „{message}“ je připraven pro náhledy.")


@app.post("/mockups/art/clear")
async def mockup_art_clear(request: Request):
    form = await request.form()
    mockups.clear_art()
    return redirect(_mockups_back(str(form.get("template", ""))), "Nahraný obrázek byl odebrán.")


@app.post("/mockups/art/from-queue")
async def mockup_art_from_queue(request: Request):
    form = await request.form()
    back = _mockups_back(str(form.get("template", "")))
    try:
        mockups.use_source_image(mockups.queue_image_path(str(form.get("name", ""))))
    except FileNotFoundError:
        return redirect(back, "Obrázek ve frontě nenalezen.", "bad")
    return redirect(back, "Obrázek z fronty je připraven pro náhledy.")


@app.post("/mockups/art/from-product")
async def mockup_art_from_product(request: Request):
    form = await request.form()
    back = _mockups_back(str(form.get("template", "")))
    try:
        source = mockups.product_source_path(str(form.get("kind", "")), str(form.get("folder", "")),
                                             str(form.get("filename", "")))
        mockups.use_source_image(source)
    except FileNotFoundError:
        return redirect(back, "Zdrojový obrázek produktu nenalezen.", "bad")
    return redirect(back, "Obrázek z produktu je připraven pro náhledy.")


@app.post("/mockups/save")
async def mockup_save_to_product(request: Request):
    form = await request.form()
    template = str(form.get("template", ""))
    kind, _, folder = str(form.get("dest", "")).partition("|")
    back = _mockups_back(template)
    try:
        name = mockups.save_to_product(kind, folder, template)
    except FileNotFoundError:
        return redirect(back, "Produkt nebo šablona nenalezena.", "bad")
    except LookupError as exc:
        return redirect(back, str(exc), "warn")
    except Exception as exc:  # noqa: BLE001 - důvod ukážeme uživateli
        logger.exception("Chyba při ukládání mockupu k produktu")
        return redirect(back, f"Mockup se nepodařilo uložit: {exc}", "bad")
    return redirect(f"/products/{kind}/{quote(folder)}", f"Mockup „{name}“ byl uložen k produktu.")


# --- GUI-9: Editor šablon ---
def _editor_page(request: Request, name: str, errors=None, mode=None, points=None, category=None, status_code=200):
    try:
        width, height = mockups.template_size(name)
    except FileNotFoundError:
        return _not_found(request)
    saved_mode, saved_points = mockups.editor_points(name)
    entry = mockups._config_index().get(name)
    try:
        license_detail = mockups.template_license(name)
    except Exception:  # noqa: BLE001 - editor nesmí spadnout na licenci
        logger.exception("Licence šablony %s se nepodařila načíst", name)
        license_detail = {"license_status": "invalid", "license": None,
                          "usable_for_creation": False, "blockers": []}
    return templates.TemplateResponse(
        request, "mockup_editor.html",
        {"nav": NAV, "path": request.url.path, "active_href": active_href(request.url.path), "flash": request.query_params.get("msg"),
         "flash_kind": request.query_params.get("kind", "ok"), "errors": errors or [],
         "name": name, "width": width, "height": height,
         "mode": mode or saved_mode, "points": saved_points if points is None else points,
         "cats": mockups.categories(), "category": category or (entry[0] if entry else ""),
         "configured": entry is not None,
         "license_detail": license_detail},
        status_code=status_code,
    )


@app.get("/mockups/editor", response_class=HTMLResponse)
def mockup_editor(request: Request, template: str):
    return _editor_page(request, template)


@app.post("/mockups/editor/save", response_class=HTMLResponse)
async def mockup_editor_save(request: Request):
    form = await request.form()
    name = str(form.get("template", ""))
    category = str(form.get("category_select", ""))
    if category == "__new__":
        category = str(form.get("category_new", ""))
    mode, raw = str(form.get("mode", "")), str(form.get("points", "[]"))
    errors = mockups.save_template_config(name, category, mode, raw)
    if errors:
        parsed = mockups._parse_points(raw)
        return _editor_page(request, name, errors, mode if mode in ("perspective", "rect") else None,
                            parsed, " ".join(category.split()), status_code=400)
    return redirect(_mockups_back(name), "Rám šablony byl uložen. Níže vidíš náhled s novým nastavením.")


@app.post("/mockups/editor/license")
async def mockup_editor_license(request: Request):
    """Licenční evidence uložené šablony z editoru (bod 143)."""
    form = await request.form()
    name = str(form.get("template", ""))
    entry = {
        key: str(form.get(key, "")).strip()
        for key in ("source", "author", "license", "license_url",
                    "proof_path", "allowed_use", "verified_on",
                    "restrictions")
    }
    errors = mockups.save_template_license(name, entry)
    if errors:
        return redirect(
            f"/mockups/editor?template={quote(name)}",
            errors[0], "bad")
    return redirect(
        _mockups_back(name),
        "Licence šablony byla uložena. Šablona je teď použitelná "
        "při vytváření produktů.")


@app.post("/mockups/editor/remove")
async def mockup_editor_remove(request: Request):
    form = await request.form()
    name = str(form.get("template", ""))
    errors = mockups.remove_template_config(name)
    if errors:
        return redirect(_mockups_back(name), errors[0], "bad")
    return redirect(_mockups_back(name), "Konfigurace šablony byla smazána.")


# --- GUI-11: Selenium upload a products.csv ---
UPLOADER_KEYS = ["ETSY_EMAIL", "ETSY_PASSWORD"]


def _uploader_missing_creds():
    """Chybějící přihlašovací údaje Selenium uploaderu (bod 106).

    Jedna kontrola pro UI (disabled tlačítka) i server (přímý POST
    bez údajů se odmítne bez založení úlohy).
    """
    env = core.read_env(core.ENV_PATH)
    cfg = core.read_config()
    return [k for k in UPLOADER_KEYS
            if not (env.get(k) or os.environ.get(k)
                    or cfg.get(k.replace("ETSY_", "").lower()))]


def _uploader_page(request: Request, columns, rows, errors=None, status_code=200):
    cfg = core.read_config()
    creds_missing = _uploader_missing_creds()
    return render(
        request, "uploader.html", columns=columns, rows=rows + [{}], saved_count=len(rows), errors=errors or [],
        fields=csvtools.COLUMNS, extras=csvtools.extra_columns(columns), warnings=csvtools.image_warnings(rows),
        creds_missing=creds_missing, selectors=csvtools.selectors_status(),
        recorder_default_url=RECORDER_DEFAULT_URL,
        headless_default=bool(cfg.get("headless", False)), status_code=status_code,
    )


@app.get("/uploader", response_class=HTMLResponse)
def uploader_page(request: Request):
    columns, rows = csvtools.read_rows()
    return _uploader_page(request, columns, rows)


@app.post("/uploader/csv", response_class=HTMLResponse)
async def uploader_csv_save(request: Request):
    form = await request.form()
    columns, _ = csvtools.read_rows()
    rows = csvtools.form_to_rows(form, columns)
    errors = csvtools.validate_rows(rows)
    if errors:
        return _uploader_page(request, columns, rows, errors, status_code=400)
    csvtools.write_rows(columns, rows)
    return redirect("/uploader", f"Soubor products.csv byl uložen ({core.pocet_produktu(len(rows))}).")


@app.post("/uploader/run")
async def uploader_run(request: Request):
    form = await request.form()
    if form.get("confirm") != "on":
        return redirect("/uploader", "Spuštění je nutné potvrdit zaškrtnutím políčka.", "warn")
    _, rows = csvtools.read_rows()
    if not rows:
        return redirect("/uploader", "products.csv neobsahuje žádné produkty.", "warn")
    errors = csvtools.validate_rows(rows)
    if errors:
        return redirect("/uploader", "Uložený products.csv má chyby: " + " ".join(errors[:3]), "bad")
    missing = _uploader_missing_creds()
    if missing:
        return redirect("/uploader", "Chybí v Nastavení: " + ", ".join(missing), "bad")
    headless = form.get("mode") == "headless"
    job = _start_job(f"Selenium upload na Etsy ({core.pocet_produktu(len(rows))}, {'bez okna' if headless else 'viditelné okno'})",
                     tasks.run_uploader, (headless,))
    return redirect(f"/jobs/{job.id}")


@app.post("/uploader/import")
async def uploader_import_warehouse(request: Request):
    """Doplní products.csv o produkty ze skladu, které v něm ještě nejsou (podle titulku)."""
    columns, rows = csvtools.read_rows()
    added, warehouse_total = csvtools.append_warehouse_rows(columns, rows)
    if added:
        return redirect("/uploader", f"Ze skladu bylo doplněno: {core.pocet_produktu(added)}.")
    if not warehouse_total:
        return redirect("/uploader", "Sklad je prázdný (nebo produkty nemají titulek) – "
                                     "není co doplnit. Nejdřív produkty vytvoř ve Generovat.", "warn")
    return redirect("/uploader", "Ze skladu nebylo co doplnit – produkty už v CSV jsou.", "warn")


@app.post("/uploader/recorder")
async def uploader_recorder_run(request: Request):
    """Spustí Selector Recorder jako úlohu (automatická detekce selektorů formuláře na Etsy)."""
    form = await request.form()
    if form.get("confirm") != "on":
        return redirect("/uploader", "Spuštění Recorderu je nutné potvrdit zaškrtnutím políčka.", "warn")
    url = " ".join(str(form.get("url", "")).split()) or RECORDER_DEFAULT_URL
    if not urlparse(url).scheme in ("http", "https"):
        return redirect("/uploader", "Recorder: adresa musí začínat http:// nebo https://.", "bad")
    # Recorder uložené přihlašovací údaje nepotřebuje (přihlášení
    # je ruční v otevřeném prohlížeči), proto je server nevyžaduje;
    # dřív UI tlačítko bez údajů zakazovalo, což byla nekonzistence
    # opravená v šabloně (bod 106).
    headless = form.get("mode") == "headless"
    job = _start_job(f"Selector Recorder ({'bez okna' if headless else 'viditelné okno'})",
                     tasks.run_selector_recorder, (url, headless))
    return redirect(f"/jobs/{job.id}")


# --- GUI-12: Migrace starých produktů ---
@app.get("/migrate", response_class=HTMLResponse)
def migrate_page(request: Request, source: str = ""):
    from automation import migrate_products

    submitted = bool(source.strip())
    source = source.strip() or migrate_products.default_source()
    exists = os.path.isdir(source)
    plan = migrate_products.plan_migration(source) if exists else []
    return render(request, "migrate.html", source=source, exists=exists, submitted=submitted, plan=plan,
                  todo=sum(1 for p in plan if not p["already_migrated"]))


@app.post("/migrate/run")
async def migrate_run(request: Request):
    from automation import migrate_products

    form = await request.form()
    source = str(form.get("source", "")).strip()
    back = "/migrate?source=" + quote(source)
    if form.get("confirm") != "on":
        return redirect(back, "Spuštění je nutné potvrdit zaškrtnutím políčka.", "warn")
    if not os.path.isdir(source):
        return redirect(back, "Zdrojová složka neexistuje.", "bad")
    # UI tlačítko zakazuje, když není co migrovat; server totéž
    # vynutí i pro přímý POST, bez založení prázdné úlohy (bod 106).
    plan = migrate_products.plan_migration(source)
    if not any(not p["already_migrated"] for p in plan):
        return redirect(back, "Není co migrovat: ve zdrojové složce nejsou "
                        "žádné dosud nezmigrované produkty.", "warn")
    job = _start_job(f"Migrace starých produktů z {source}", tasks.run_migration, (source,))
    return redirect(f"/jobs/{job.id}")


# --- GUI-13: Úlohy ---
@app.get("/jobs", response_class=HTMLResponse)
def jobs_page(request: Request):
    items = jobs.get_manager().list()
    return render(request, "jobs.html", items=items, refresh=any(i["active"] for i in items))


@app.get("/jobs/api")
def jobs_api():
    """JSON stav úloh pro živé obnovování stránky Úlohy bez reloadu (GUI-13)."""
    items = jobs.get_manager().list()
    return JSONResponse({"items": items, "active": any(i["active"] for i in items)})


@app.get("/jobs/{job_id}/api")
def job_api(job_id: str):
    """JSON stav jedné úlohy včetně logu pro živé obnovování detailu (V-1)."""
    job = jobs.get_manager().get(job_id)
    if job is None:
        return JSONResponse({"error": "not_found"}, status_code=404)
    return JSONResponse(job.to_dict(with_log=True))


@app.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_page(request: Request, job_id: str):
    job = jobs.get_manager().get(job_id)
    if job is None:
        return _not_found(request)
    return render(request, "job.html", j=job.to_dict(with_log=True))


@app.post("/jobs/{job_id}/cancel")
def job_cancel(job_id: str):
    if jobs.get_manager().cancel(job_id):
        return redirect(f"/jobs/{job_id}", "Zrušení požadováno, úloha se zastaví při nejbližším kroku.", "warn")
    return redirect(f"/jobs/{job_id}", "Úloha už skončila.", "warn")


@app.get("/jobs/{job_id}/log")
def job_log(request: Request, job_id: str):
    job = jobs.get_manager().get(job_id)
    if job is None:
        return _not_found(request)
    if job.log_path.is_file():
        return FileResponse(job.log_path, media_type="text/plain; charset=utf-8", filename=f"{job.id}.log")
    return PlainTextResponse("\n".join(job.to_dict(with_log=True)["log"]))


# --- Brány řídicí vrstvy pro aktivaci/mazání z GUI (bod 57) ---
# Složka produktu se na záznam v databázi mapuje přes
# etsy.listing_id v listing_data.json (listings.etsy_listing_id),
# jinak přes products.product_folder_path, název složky nebo SKU.
# Aktivace (zveřejnění) bez průchodu publikační bránou
# (manager.publication.assert_can_publish: úplná licenční evidence
# + schválení publikace majitelem) se odmítne – samotný checkbox
# nestačí. Mazání produktu evidovaného v databázi vyžaduje schválení
# typu deletion; neevidovaná složka (bez záznamu v DB) se maže jen
# po potvrzení checkboxem, protože k ní žádná evidence neexistuje.
def _manager_product_and_listing(path: Path, folder: str):
    """(conn, product_id, listing_id) pro složku produktu, nebo
    (None, None, None), když databáze neexistuje. Volající zavírá conn.
    Při poškozené databázi vyhodí výjimku (ošetří volající)."""
    import json as _json
    import sqlite3 as _sqlite3

    from manager import db as manager_db
    from manager import queries as manager_queries

    db_path = manager_queries.manager_db_path()
    if not db_path.is_file():
        return None, None, None
    manager_db.migrate(db_path)
    conn = manager_db.connect(db_path)
    try:
        listing_id = None
        product_id = None
        try:
            meta = _json.loads(
                (path / "03_Metadata" / "listing_data.json")
                .read_text(encoding="utf-8"))
            etsy_id = (meta.get("etsy") or {}).get("listing_id")
        except (OSError, ValueError, AttributeError):
            etsy_id = None
        if etsy_id:
            row = conn.execute(
                "SELECT id, product_id FROM listings "
                "WHERE etsy_listing_id = ?", (etsy_id,)).fetchone()
            if row:
                listing_id, product_id = row[0], row[1]
        if product_id is None:
            sku = folder.split("_")[0]
            for row in conn.execute(
                    "SELECT id, sku, product_folder_path FROM products"):
                folder_path = row[2] or ""
                if (folder_path and Path(folder_path).name == folder) \
                        or row[1] == sku:
                    product_id = row[0]
                    break
        if product_id is not None and listing_id is None:
            row = conn.execute(
                "SELECT id FROM listings WHERE product_id = ? "
                "ORDER BY (etsy_listing_id IS NULL), updated_at DESC, id DESC "
                "LIMIT 1", (product_id,)).fetchone()
            listing_id = row[0] if row else None
        return conn, product_id, listing_id
    except _sqlite3.Error:
        conn.close()
        raise


def _publication_gate_error(path: Path, folder: str) -> Optional[str]:
    """None = aktivace smí pokračovat; jinak český důvod odmítnutí."""
    from manager import publication

    try:
        conn, product_id, listing_id = _manager_product_and_listing(path, folder)
    except Exception:  # noqa: BLE001 - brána při chybě DB nepustí dál
        logger.exception("Publikační brána: databázi nelze přečíst")
        return ("Zveřejnění odmítnuto: databázi řídicí vrstvy nelze "
                "přečíst, publikační bránu proto nelze ověřit. "
                "Zkontroluj stránku Monitoring.")
    if conn is None:
        return ("Zveřejnění odmítnuto: databáze řídicí vrstvy zatím "
                "neexistuje, takže chybí licenční evidence i schválení "
                "publikace. Nejdřív importuj produkty do řídicí vrstvy.")
    try:
        if product_id is None or listing_id is None:
            return ("Zveřejnění odmítnuto: produkt/listing není v evidenci "
                    "řídicí vrstvy, takže chybí licenční evidence "
                    "i schválení publikace. Nejdřív importuj produkty "
                    "do řídicí vrstvy.")
        try:
            publication.assert_can_publish(conn, listing_id)
        except PermissionError as exc:
            return f"Zveřejnění odmítnuto publikační bránou: {exc}"
        return None
    finally:
        conn.close()


def _files_uploaded_error(path: Path, folder: str,
                          product: dict) -> Optional[str]:
    """None = digitální soubory jsou nahrané; jinak důvod odmítnutí.

    UI aktivaci nabízí jen s files_uploaded v metadatech; server
    totéž vynutí i pro přímý POST (bod 106), ale uzná i evidenci
    v databázi řídicí vrstvy (stejně jako MCP aktivace, bod 103).
    """
    if product.get("files_uploaded"):
        return None
    try:
        conn, _product_id, listing_id = _manager_product_and_listing(path, folder)
    except Exception:  # noqa: BLE001 - evidenci nelze ověřit, nepustit dál
        logger.exception("Kontrola files_uploaded: databázi nelze přečíst")
        return ("Zveřejnění odmítnuto: databázi řídicí vrstvy nelze "
                "přečíst, nahrané digitální soubory proto nelze ověřit. "
                "Zkontroluj stránku Monitoring.")
    if conn is not None:
        try:
            if listing_id is not None:
                row = conn.execute(
                    "SELECT files_uploaded FROM listings WHERE id = ?",
                    (listing_id,)).fetchone()
                if row and row[0]:
                    return None
        finally:
            conn.close()
    return ("Zveřejnění odmítnuto: digitální soubory se na Etsy "
            "nenahrály (files_uploaded), draft nelze zveřejnit. "
            "Dokonči ho ručně na Etsy, nebo ho smaž a nahraj znovu.")


def _deletion_gate_error(path: Path, folder: str) -> Optional[str]:
    """None = mazání smí pokračovat; jinak český důvod odmítnutí.

    Brána platí pro produkty evidované v databázi (schválení typu
    deletion pro daný produkt); bez databáze/záznamu stačí checkbox.
    """
    from manager import audit

    try:
        conn, product_id, _listing_id = _manager_product_and_listing(path, folder)
    except Exception:  # noqa: BLE001 - evidenci nelze ověřit, nemazat
        logger.exception("Mazací brána: databázi nelze přečíst")
        return ("Smazání odmítnuto: databázi řídicí vrstvy nelze přečíst, "
                "schválení mazání proto nelze ověřit. Zkontroluj stránku "
                "Monitoring.")
    if conn is None or product_id is None:
        if conn is not None:
            conn.close()
        return None
    try:
        if audit.has_approval(conn, approval_type="deletion",
                              entity_type="products", entity_id=product_id):
            return None
        return ("Smazání odmítnuto: produkt je evidovaný v řídicí vrstvě "
                "a chybí platné schválení mazání majitelem (approval typu "
                "deletion; expirované/spotřebované nestačí). "
                "Samotný checkbox nestačí.")
    finally:
        conn.close()


def _consume_deletion_approval(path: Path, folder: str) -> None:
    """Po úspěšném smazání spotřebuje schválení mazání evidovaného produktu."""
    from manager import audit
    try:
        conn, product_id, _listing_id = _manager_product_and_listing(path, folder)
    except Exception:  # noqa: BLE001 - produkt už je smazaný
        logger.exception("Spotřebování schválení mazání: DB nelze přečíst")
        return
    if conn is None or product_id is None:
        if conn is not None:
            conn.close()
        return
    try:
        approval_id = audit.available_approval(
            conn, approval_type="deletion", entity_type="products",
            entity_id=product_id)
        if approval_id is not None:
            audit.consume_approval(
                conn, approval_id, actor="owner", entity_type="products",
                entity_id=product_id, field="deleted", old_value=folder,
                reason="Produkt smazán z GUI po schválení majitele.")
    except Exception:  # noqa: BLE001 - produkt už je smazaný
        logger.exception("Spotřebování schválení mazání selhalo")
    finally:
        conn.close()


# --- GUI-10: Publikace na Etsy (z detailu produktu) ---
@app.post("/products/{kind}/{folder}/delivery-url")
async def product_delivery_url(request: Request, kind: str, folder: str):
    form = await request.form()
    back = f"/products/{quote(kind)}/{quote(folder)}"
    try:
        errors = products.save_download_url(kind, folder, str(form.get("download_url", "")))
    except FileNotFoundError:
        return _not_found(request)
    if errors:
        return redirect(back, errors[0], "bad")
    return redirect(back, "Odkaz ke stažení byl uložen.")


@app.post("/products/{kind}/{folder}/remove-unverified-link")
async def product_remove_unverified_link(request: Request, kind: str, folder: str):
    """Bod 87: odstranění chybné neověřené vazby (metadata/registr/DB).

    CSRF řeší middleware jako u ostatních POST; navíc je nutné
    potvrzení checkboxem. Ověřenou vazbu odmítne
    manager.listing_links.remove_unverified_link.
    """
    from manager import listing_links

    back = f"/products/{quote(kind)}/{quote(folder)}"
    try:
        path = products.product_dir(kind, folder)
        product = products.get_product(kind, folder)
    except FileNotFoundError:
        return _not_found(request)
    form = await request.form()
    if form.get("confirm") != "on":
        return redirect(back, "Odstranění vazby je nutné potvrdit "
                        "zaškrtnutím políčka.", "warn")
    try:
        result = listing_links.remove_unverified_link(
            path, sku=product["sku"] or folder.split("_")[0],
            registry_path=core.PROJECT_ROOT / "data" / "listing_registry.json")
    except (PermissionError, ValueError) as exc:
        return redirect(back, str(exc), "bad")
    return redirect(
        back, "Neověřená vazba na Etsy byla odstraněna "
        f"(listing_id {', '.join(result['removed_ids'])}); záloha "
        "metadat je vedle listing_data.json. Produkt lze znovu nahrát "
        "jako draft.")


@app.post("/products/{kind}/{folder}/archive-zip")
def product_archive_zip(request: Request, kind: str, folder: str):
    try:
        path = products.product_dir(kind, folder)
    except FileNotFoundError:
        return _not_found(request)
    job = _start_job(f"Příprava ZIPu ke stažení: {folder}", tasks.prepare_archive_zip, (str(path),))
    return redirect(f"/jobs/{job.id}")


@app.post("/products/{kind}/{folder}/publish")
def product_publish(request: Request, kind: str, folder: str):
    try:
        path = products.product_dir(kind, folder)
        product = products.get_product(kind, folder)
    except FileNotFoundError:
        return _not_found(request)
    existing = product["effective_listing_id"]
    if existing:
        source = ("metadata" if product["listing_id"] else
                  "registr" if product["registry_listing_id"] else "databáze")
        warning = (f" Jde o {product['link_warning']}."
                   if product["link_warning"] else "")
        return redirect(f"/products/{quote(kind)}/{quote(folder)}",
                        f"Nahrání zablokováno: produkt už má listing_id {existing} "
                        f"({source}) – druhé nahrání by vytvořilo duplicitní draft.{warning} "
                        "Nejdřív ověř draft na Etsy a obnov lokální vazbu.", "bad")
    if core.db_links().get("db_error"):
        return redirect(f"/products/{quote(kind)}/{quote(folder)}",
                        "Nahrání zablokováno: databázi řídicí vrstvy nelze přečíst, "
                        "takže nelze ověřit, zda produkt už nemá vazbu na Etsy. "
                        "Zkontroluj stránku Monitoring.", "bad")
    # UI tlačítko zakazuje, dokud kontrolní náhled není ready;
    # server totéž vynutí i pro přímý POST, bez úlohy (bod 106).
    if not product["preview"]["ready"]:
        issues = "; ".join(product["preview"]["issues"])
        return redirect(f"/products/{quote(kind)}/{quote(folder)}",
                        "Nahrání zablokováno: produkt není připravený "
                        f"na odeslání na Etsy. {issues}", "bad")
    job = _start_job(f"Nahrání draftu na Etsy: {folder}", tasks.publish_draft, (str(path),))
    return redirect(f"/jobs/{job.id}")


@app.post("/products/{kind}/{folder}/activate")
async def product_activate(request: Request, kind: str, folder: str):
    try:
        path = products.product_dir(kind, folder)
    except FileNotFoundError:
        return _not_found(request)
    form = await request.form()
    if form.get("confirm") != "on":
        return redirect(f"/products/{quote(kind)}/{quote(folder)}", "Zveřejnění je nutné potvrdit zaškrtnutím políčka.", "warn")
    product = products.get_product(kind, folder)
    if product["link_warning"]:
        return redirect(f"/products/{quote(kind)}/{quote(folder)}",
                        f"Zveřejnění odmítnuto: {product['link_warning']}. "
                        "Nejdřív spusť synchronizaci s Etsy.", "bad")
    gate_error = _publication_gate_error(path, folder)
    if gate_error:
        return redirect(f"/products/{quote(kind)}/{quote(folder)}", gate_error, "bad")
    files_error = _files_uploaded_error(path, folder, product)
    if files_error:
        return redirect(f"/products/{quote(kind)}/{quote(folder)}", files_error, "bad")
    job = _start_job(f"Zveřejnění listingu na Etsy: {folder}", tasks.activate_listing, (str(path),))
    return redirect(f"/jobs/{job.id}")


# --- GUI-4: Sklad produktů ---
def _not_found(request: Request):
    return HTMLResponse(
        templates.get_template("error.html").render(
            request=request, nav=NAV, path=request.url.path, active_href=active_href(request.url.path), flash=None, flash_kind="ok",
            message="Produkt nebo soubor nebyl nalezen.",
        ),
        status_code=404,
    )


@app.get("/products", response_class=HTMLResponse)
def products_page(request: Request, q: str = "", status: str = ""):
    return render(request, "products.html", items=products.list_products(q, status), q=q, status=status,
                  bulk_max=tasks.BULK_MAX_ITEMS)


@app.post("/products/bulk")
async def products_bulk(request: Request):
    """V-3: hromadná akce (ZIP / draft na Etsy) nad vybranými produkty jako jedna úloha.

    Serverová validace stejně jako UI (bod 106): jen známá akce,
    limit počtu položek, duplicitní výběr jednou; hromadný draft
    navíc vyžaduje potvrzení checkboxem a předkontrolu vazeb
    a připravenosti každého produktu — blokované produkty se
    vypíšou a úloha se vůbec nezaloží (žádné částečné nahrání).
    """
    form = await request.form()
    action = str(form.get("action", ""))
    items = list(dict.fromkeys(str(v) for v in form.getlist("pick") if str(v)))
    if action not in tasks.BULK_ACTIONS:
        return redirect("/products", f"Neznámá hromadná akce: {action or '(prázdná)'}. "
                        "Povolené akce jsou příprava ZIPů a nahrání draftů.", "bad")
    if not items:
        return redirect("/products", "Nejsou vybrány žádné produkty.", "warn")
    if len(items) > tasks.BULK_MAX_ITEMS:
        return redirect("/products", f"Hromadná akce je omezená na "
                        f"{tasks.BULK_MAX_ITEMS} produktů (vybráno {len(items)}); "
                        "dávku rozděl na menší části.", "bad")
    for item in items:
        kind, _, folder = item.partition("|")
        try:
            products.product_dir(kind, folder)
        except FileNotFoundError:
            return _not_found(request)
    if action == "draft":
        if form.get("confirm") != "on":
            return redirect("/products", "Hromadné nahrání draftů je nutné potvrdit "
                            "zaškrtnutím políčka.", "warn")
        if core.db_links().get("db_error"):
            return redirect("/products", "Hromadné nahrání zablokováno: databázi "
                            "řídicí vrstvy nelze přečíst, takže nelze ověřit vazby "
                            "produktů na Etsy. Zkontroluj stránku Monitoring.", "bad")
        blocked = []
        for item in items:
            kind, _, folder = item.partition("|")
            product = products.get_product(kind, folder)
            if product["effective_listing_id"]:
                blocked.append(f"{folder}: už má listing_id "
                               f"{product['effective_listing_id']} (duplicitní draft)")
            elif not product["preview"]["ready"]:
                blocked.append(f"{folder}: není připravený "
                               f"({'; '.join(product['preview']['issues'])})")
        if blocked:
            return redirect("/products", "Hromadné nahrání draftů zablokováno, "
                            "úloha se nespustila. Blokované produkty: "
                            + " | ".join(blocked), "bad")
    label = "Příprava ZIPů ke stažení" if action == "zip" else "Nahrání draftů na Etsy"
    job = _start_job(f"{label} ({core.pocet_produktu(len(items))})", tasks.bulk_action, (items, action))
    return redirect(f"/jobs/{job.id}")


@app.get("/diagnostics", response_class=HTMLResponse)
def diagnostics_page(request: Request):
    """V-7: rychlá kontrola klíčů, Etsy tokenu, upscaleru a disku."""
    return render(request, "diagnostics.html", checks=diagnostics.run_checks())


@app.get("/health", response_class=HTMLResponse)
def health_page(request: Request):
    """V-5: přehled nekompletních produktů (varování, chybějící části)."""
    return render(request, "health.html", items=products.health_report())


@app.get("/products/export.csv")
def products_export():
    """V-9: přehled všech produktů ke stažení jako CSV."""
    stamp = datetime.now().strftime("%Y%m%d")
    return Response(
        products.export_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="produkty_{stamp}.csv"'},
    )


@app.get("/products/{kind}/{folder}", response_class=HTMLResponse)
def product_page(request: Request, kind: str, folder: str):
    try:
        p = products.get_product(kind, folder)
    except FileNotFoundError:
        return _not_found(request)
    return render(request, "product.html", p=p, errors=[], form=None)


@app.post("/products/{kind}/{folder}", response_class=HTMLResponse)
async def product_save(request: Request, kind: str, folder: str):
    form = await request.form()
    try:
        errors = products.save_product(kind, folder, form)
        p = products.get_product(kind, folder)
    except FileNotFoundError:
        return _not_found(request)
    if errors:
        return render(request, "product.html", p=p, errors=errors, form=dict(form))
    return redirect(f"/products/{quote(kind)}/{quote(folder)}", "Změny byly uloženy.")


@app.post("/products/{kind}/{folder}/delete")
async def product_delete(request: Request, kind: str, folder: str):
    form = await request.form()
    if form.get("confirm") != "on":
        return redirect(f"/products/{quote(kind)}/{quote(folder)}", "Smazání je nutné potvrdit zaškrtnutím políčka.", "warn")
    try:
        path = products.product_dir(kind, folder)
    except FileNotFoundError:
        return _not_found(request)
    gate_error = _deletion_gate_error(path, folder)
    if gate_error:
        return redirect(f"/products/{quote(kind)}/{quote(folder)}", gate_error, "bad")
    try:
        products.delete_product(kind, folder)
    except FileNotFoundError:
        return _not_found(request)
    _consume_deletion_approval(path, folder)
    return redirect("/products", f"Produkt {folder} byl smazán.")


@app.get("/media/{kind}/{folder}/{filename}")
def product_media(request: Request, kind: str, folder: str, filename: str):
    try:
        return FileResponse(products.media_path(kind, folder, filename))
    except FileNotFoundError:
        return _not_found(request)


@app.get("/delivery/{kind}/{folder}/{filename}")
def product_delivery_file(request: Request, kind: str, folder: str, filename: str):
    """Stáhne tiskový/doručený soubor produktu ze složky 04_Delivery (GUI-4)."""
    try:
        return FileResponse(products.delivery_file_path(kind, folder, filename), filename=filename)
    except FileNotFoundError:
        return _not_found(request)
