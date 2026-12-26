"""Servisní vrstva MCP serveru (MCP-1): typované funkce nad stávajícími moduly.

Každý nástroj vrací :class:`MCPToolResult` (JSON bez tajemství), volání se
audituje do ``change_log`` databáze řídicí vrstvy a loguje přes
``src/logger.py``. Konfigurace se čte z proměnných prostředí po
``gui.core.reload_env()`` (``MCP_SERVER_HOST``, ``MCP_SERVER_PORT``,
``MCP_API_TOKEN``, ``MCP_REQUIRE_APPROVAL_FOR_PUBLISH``).
"""

from __future__ import annotations

import functools
import inspect
import json
import os
import time
from typing import Any, Callable, Dict, List, Optional

from pydantic import BaseModel

from src.logger import setup_logger

logger = setup_logger("mcp_server")

_PROCESS_START = time.monotonic()

SENSITIVE_ARG_MARKS = ("token", "secret", "password", "key", "credential",
                       "data_base64", "image_base64")
_ARGS_SUMMARY_LIMIT = 500


class MCPSettings(BaseModel):
    """Nastavení MCP serveru načtené z prostředí (.env)."""

    host: str = "127.0.0.1"
    port: int = 8765
    # Legacy MCP_API_TOKEN se migruje jako write klíč (bod 110).
    api_token: str = ""
    read_key: str = ""
    write_key: str = ""
    admin_key: str = ""
    allowed_hosts: str = ""
    allow_unauthenticated_local: bool = False
    require_approval_for_publish: bool = True


def load_settings() -> MCPSettings:
    """Načte nastavení serveru z prostředí; .env načte přes core.reload_env()."""
    from gui import core  # lokální import: gui.core nemá vedlejší efekty importu

    try:
        core.reload_env()
    except Exception:  # noqa: BLE001 - chybějící/.env soubor nesmí shodit server
        logger.exception("MCP server: .env nelze načíst, pokračuji s výchozími hodnotami")

    port_raw = os.environ.get("MCP_SERVER_PORT", "").strip()
    try:
        port = int(port_raw) if port_raw else 8765
    except ValueError:
        logger.warning("MCP server: neplatné MCP_SERVER_PORT=%r, používám 8765", port_raw)
        port = 8765
    require = os.environ.get("MCP_REQUIRE_APPROVAL_FOR_PUBLISH", "true").strip().lower()
    allow_local = os.environ.get(
        "MCP_ALLOW_UNAUTHENTICATED_LOCAL", "").strip().lower()
    settings = MCPSettings(
        host=os.environ.get("MCP_SERVER_HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=port,
        api_token=os.environ.get("MCP_API_TOKEN", "").strip(),
        read_key=os.environ.get("MCP_READ_KEY", "").strip(),
        write_key=os.environ.get("MCP_WRITE_KEY", "").strip(),
        admin_key=os.environ.get("MCP_ADMIN_KEY", "").strip(),
        allowed_hosts=os.environ.get("MCP_ALLOWED_HOSTS", "").strip(),
        allow_unauthenticated_local=allow_local in ("1", "true", "yes"),
        require_approval_for_publish=require not in ("0", "false", "no"),
    )
    if settings.api_token and not (settings.read_key or settings.write_key
                                   or settings.admin_key):
        logger.warning(
            "MCP_API_TOKEN je legacy klíč a funguje jako write scope "
            "(R+W+X, nikdy D); přejdi na MCP_READ_KEY/WRITE_KEY/"
            "ADMIN_KEY přes deploy/muse-setup.sh a legacy token smaž.")
    if not settings.require_approval_for_publish:
        logger.warning(
            "MCP_REQUIRE_APPROVAL_FOR_PUBLISH=false už brány publikace/"
            "mazání nevypíná (bod 110); proměnnou můžeš z .env smazat.")
    return settings


class MCPToolResult(BaseModel):
    """Jednotná obálka výsledku nástroje (JSON bez tajemství)."""

    ok: bool
    tool: str
    data: Any = None
    error: str = ""
    audited: bool = False
    duration_ms: int = 0


def _safe_arg(name: str, value: Any) -> Any:
    """Hodnota argumentu pro audit; citlivé názvy se maskují úplně."""
    low = name.lower()
    if any(mark in low for mark in SENSITIVE_ARG_MARKS):
        return "***"
    text = value if isinstance(value, (str, int, float, bool, type(None))) else str(value)
    if isinstance(text, str) and len(text) > 200:
        text = text[:200] + "…"
    return text


def _args_summary(bound: inspect.BoundArguments) -> str:
    try:
        payload = {k: _safe_arg(k, v) for k, v in bound.arguments.items()}
        return json.dumps(payload, ensure_ascii=False, default=str)[:_ARGS_SUMMARY_LIMIT]
    except Exception:  # noqa: BLE001 - audit nesmí shodit volání
        return "<nelze serializovat>"


def _db_path():
    """Cesta k databázi řídicí vrstvy (respektuje MANAGER_DB_PATH)."""
    from manager.backup import manager_db_path

    return manager_db_path()


def _refresh_paths() -> None:
    """Sjednotí cesty skladu/fronty s GUI nastavením (bod 102).

    Před každým nástrojem se znovu přečte config.json; změna cest
    v GUI Nastavení se tak projeví v MCP bez restartu. Načtený
    super_robot dostane tytéž cesty (fronta generování).
    """
    try:
        from gui import core
        core.refresh_paths()
        import sys
        sr = sys.modules.get("automation.super_robot")
        if sr is not None:
            cfg = core.read_config()
            paths = cfg.get("paths") if isinstance(cfg, dict) else {}
            if isinstance(paths, dict) and any(
                    str(v or "").strip() for v in paths.values()):
                sr._apply_paths(paths)
    except Exception:  # noqa: BLE001 - cesty nesmí shodit nástroj
        logger.exception("MCP: cesty z config.json nelze obnovit")


def _connect_readonly_db():
    """Read-only spojení na existující DB; nic nezakládá (bod 102).

    Čtecí nástroje bez DB odmítnou s návodem na import místo toho,
    aby db.connect() vytvořil prázdný soubor a GUI pak řešilo
    prázdnou DB místo „DB neexistuje“.
    """
    import sqlite3
    from pathlib import Path

    path = Path(_db_path())
    if not path.is_file() or path.stat().st_size == 0:
        raise PermissionError(
            f"Databáze řídicí vrstvy chybí ({path}); čtecí nástroj ji "
            "nezakládá. Nejdřív importuj produkty (manager_import_products "
            "nebo GUI /manager → Import).")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _connect_existing_db():
    """Spojení na existující DB; chybějící/prázdnou nezakládá (bod 95).

    db.connect() by soubor vytvořil a prázdná DB by pak obcházela
    fail-closed brány. Zápisové/živé nástroje proto bez DB odmítnou.
    """
    from manager import db

    path = _db_path()
    if not path.is_file() or path.stat().st_size == 0:
        raise PermissionError(
            f"Databáze řídicí vrstvy chybí ({path}); nejdřív importuj "
            "produkty v GUI /manager, akce se bez evidence neprovádí.")
    return db.connect(path)


def _audit_call(tool: str, summary: str, ok: bool, error: str) -> bool:
    """Zapíše volání nástroje do change_log; best-effort, nikdy nevyhodí výjimku."""
    try:
        import sqlite3

        from manager import audit, db

        path = _db_path()
        if not path.is_file():
            return False
        conn = db.connect(path)
        try:
            conn.execute("SELECT 1 FROM change_log LIMIT 1")
        except sqlite3.Error:
            conn.close()
            return False
        try:
            audit.log_change(
                conn,
                actor="mcp_server",
                entity_type="mcp_tool",
                entity_id=0,
                field="call",
                new_value=tool,
                reason=(f"ok; {summary}" if ok else f"chyba: {error}; {summary}"),
            )
        finally:
            conn.close()
        return True
    except Exception:  # noqa: BLE001 - audit nesmí shodit volání nástroje
        logger.exception("MCP server: volání %s se nepodařilo auditovat", tool)
        return False


def mcp_tool(name: str) -> Callable:
    """Dekorátor: scope, confirm/idempotence, audit, obálka výsledku.

    Pořadí pojistek (bod 110): scope volajícího → idempotentní
    replay → confirm_token u D/živých Etsy akcí → fail-closed audit
    „started“ u W/X/D → provedení → audit výsledku. Dry-run
    confirm nástrojů vydá confirm_token do výsledku.
    """

    def decorator(fn: Callable) -> Callable:
        signature = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> MCPToolResult:
            from mcp_server import access

            start = time.monotonic()
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            arguments = dict(bound.arguments)
            summary = _args_summary(bound)
            scope = access.current_scope.get()
            risk = access.TOOL_RISK.get(name, "W")
            dry_run = bool(arguments.get("dry_run", False))
            idem_key = str(arguments.get("idempotency_key") or "")

            def finish(ok: bool, data: Any, error: str,
                       audited: bool) -> MCPToolResult:
                return MCPToolResult(
                    ok=ok, tool=name, data=data, error=error,
                    audited=audited,
                    duration_ms=int((time.monotonic() - start) * 1000))

            def refuse(error: str) -> MCPToolResult:
                audited = access.audit_record(
                    tool=name, scope=scope, phase="refused",
                    arguments=arguments, ok=False, error=error,
                    idempotency_key=idem_key)
                _audit_call(name, summary, False, error)
                return finish(False, None, error, audited)

            if not access.scope_allows(scope, name):
                return refuse(
                    f"Scope {scope} nemá oprávnění pro nástroj {name} "
                    f"(risk třída {risk}); destruktivní nástroje "
                    "vyžadují admin klíč.")
            if idem_key and not dry_run:
                try:
                    replay = access.idempotency_lookup(
                        idem_key, name, arguments)
                except ValueError as exc:
                    return refuse(str(exc))
                if replay is not None:
                    data = dict(replay) if isinstance(replay, dict) \
                        else replay
                    if isinstance(data, dict):
                        data["idempotent_replay"] = True
                    audited = access.audit_record(
                        tool=name, scope=scope, phase="replay",
                        arguments=arguments, ok=True,
                        idempotency_key=idem_key)
                    return finish(True, data, "", audited)
            if name in access.CONFIRM_TOOLS and not dry_run:
                problem = access.consume_confirm_token(
                    str(arguments.get("confirm_token") or ""), name,
                    arguments, scope)
                if problem:
                    return refuse(problem)
            if risk in ("W", "X", "D") and not dry_run:
                # Audit fail-closed: bez záznamu se akce neprovede.
                if not access.audit_record(
                        tool=name, scope=scope, phase="started",
                        arguments=arguments,
                        idempotency_key=idem_key):
                    return finish(
                        False, None,
                        "Audit MCP volání nelze zapsat; akce se "
                        "neprovádí (fail-closed, bod 110). Zkontroluj "
                        "zápis do data/mcp_audit.jsonl.", False)
            ok, data, error = True, None, ""
            try:
                _refresh_paths()
                data = fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - nástroj nikdy nepropadne výjimkou
                ok = False
                error = f"{type(exc).__name__}: {exc}"
                logger.exception("MCP nástroj %s selhal", name)
            if ok and dry_run and name in access.CONFIRM_TOOLS \
                    and isinstance(data, dict) \
                    and data.get("confirm_token_allowed") is not False:
                data = {**data, **access.issue_confirm_token(
                    name, arguments, scope)}
            duration = int((time.monotonic() - start) * 1000)
            audited = access.audit_record(
                tool=name, scope=scope,
                phase="dry_run" if dry_run else "completed",
                arguments=arguments, ok=ok, error=error,
                duration_ms=duration, idempotency_key=idem_key)
            _audit_call(name, summary, ok, error)
            if ok and idem_key and not dry_run and isinstance(data, dict):
                access.idempotency_store(idem_key, name, arguments, data)
            return finish(ok, data, error, audited)

        return wrapper

    return decorator


# ---------------------------------------------------------------------------
# Řídicí vrstva (manager/)
# ---------------------------------------------------------------------------

@mcp_tool("manager_overview")
def manager_overview(category: str = "", status: str = "", period: str = "") -> dict:
    """Přehled produktů řídicí vrstvy s filtry kategorie/stav/období."""
    from manager import queries

    return queries.overview(category=category, status=status, period=period)


@mcp_tool("manager_opportunity_queue")
def manager_opportunity_queue() -> dict:
    """Fronta příležitostí seřazená podle skóre."""
    from manager import queries

    return queries.opportunity_queue()


@mcp_tool("manager_pending_approvals")
def manager_pending_approvals() -> dict:
    """Seznam čekajících schválení bran (výroba/publikace/cena/mazání)."""
    from manager import queries

    return queries.pending_approvals()


@mcp_tool("manager_analytics_dashboard")
def manager_analytics_dashboard(period_start: str = "", period_end: str = "") -> dict:
    """KPI dashboard a diagnostická hypotézy za období."""
    from manager import queries

    return queries.analytics_dashboard(period_start=period_start, period_end=period_end)


@mcp_tool("manager_weekly_report")
def manager_weekly_report(period_start: str, period_end: str) -> str:
    """Týdenní report generovaný z databáze (markdown)."""
    from manager import analytics, db

    conn = _connect_readonly_db()
    try:
        return analytics.weekly_report(conn, period_start, period_end)
    finally:
        conn.close()


@mcp_tool("manager_monitoring")
def manager_monitoring() -> dict:
    """Provozní monitoring: databáze, úlohy, zálohy, disk, klíče/tokenu (ano/ne)."""
    from manager import monitoring

    return monitoring.run_monitoring()


@mcp_tool("manager_backup_database")
def manager_backup_database(dry_run: bool = False,
                            idempotency_key: str = "") -> dict:
    """Vytvoří lokální zálohu databáze řídicí vrstvy a vrátí její cestu.

    dry_run=True jen ověří existenci databáze, zálohu nevytvoří.
    """
    from manager import backup

    if dry_run:
        path = _db_path()
        return {"dry_run": True, "action": "backup_database",
                "db_exists": path.is_file(), "db_path": str(path)}

    target = backup.backup_database()
    return {"backup_path": str(target)}


@mcp_tool("manager_seasonal_calendar")
def manager_seasonal_calendar(country: str, year: int) -> dict:
    """Sezónní kalendář země se zpětnými termíny výroby a publikace."""
    from manager import db, planning

    conn = _connect_readonly_db()
    try:
        events = planning.seasonal_calendar(conn, country=country, year=year)
    finally:
        conn.close()
    return {"country": country, "year": year, "events": events}


@mcp_tool("manager_publication_blockers")
def manager_publication_blockers(listing_id: int) -> dict:
    """Vrátí blokery publikace listingu (licence, schválení, neověřená vazba)."""
    from manager import db, publication

    conn = _connect_readonly_db()
    try:
        blockers = publication.publication_blockers(conn, listing_id)
    finally:
        conn.close()
    return {"listing_id": listing_id, "blockers": blockers}


@mcp_tool("manager_list_experiments")
def manager_list_experiments(status: Optional[str] = None) -> dict:
    """Seznam experimentů (volitelně filtrovaný podle stavu)."""
    from manager import db, planning

    conn = _connect_readonly_db()
    try:
        experiments = planning.list_experiments(conn, status=status)
    finally:
        conn.close()
    return {"experiments": experiments}


@mcp_tool("manager_price_recommendation")
def manager_price_recommendation(country: str, currency: str = "EUR",
                                 costs: float = 0.0,
                                 target_margin_percent: float = 30.0,
                                 niche_id: Optional[int] = None,
                                 fx_rates: Optional[dict] = None) -> dict:
    """Tržní a interní doporučená cena odděleně (nad potvrzenými sazbami)."""
    from manager import db, pricing

    conn = _connect_readonly_db()
    try:
        return pricing.price_recommendation(
            conn, country=country, currency=currency, costs=costs,
            target_margin_percent=target_margin_percent,
            niche_id=niche_id, fx_rates=fx_rates)
    finally:
        conn.close()


@mcp_tool("manager_costs")
def manager_costs(product_id: Optional[int] = None) -> dict:
    """Evidence nákladů produktu (licence, assety, software, reklama)."""
    from manager import db, pricing

    conn = _connect_readonly_db()
    try:
        rows = pricing.list_costs(conn, product_id=product_id)
        totals = pricing.total_costs(conn, product_id=product_id)
    finally:
        conn.close()
    return {"costs": rows, "totals": totals}


@mcp_tool("manager_keywords")
def manager_keywords(niche_id: Optional[int] = None) -> dict:
    """Evidence klíčových slov (volitelně jen dané nikhily)."""
    from manager import db, opportunities

    conn = _connect_readonly_db()
    try:
        rows = opportunities.list_keywords(conn, niche_id=niche_id)
    finally:
        conn.close()
    return {"keywords": rows}


@mcp_tool("manager_license_status")
def manager_license_status(product_id: int) -> dict:
    """Stav licenční evidence produktu (blokery publikace z licencí)."""
    from manager import db, publication

    conn = _connect_readonly_db()
    try:
        status = publication.license_evidence_status(conn, product_id)
    finally:
        conn.close()
    return status


# ---------------------------------------------------------------------------
# GUI vrstva: produkty, mockupy, diagnostika, výzkumy, úlohy
# ---------------------------------------------------------------------------

@mcp_tool("mockup_templates")
def mockup_templates() -> List[dict]:
    """Seznam šablon editoru mockupů s rámem, licencí a použitelností.

    usable_for_creation=True jen s rámem z editoru a ověřenou
    licenční evidencí (bod 143); takové šablony lze při vytváření
    vybrat jménem přes stored_mockup_templates.
    """
    from gui import mockups

    return mockups.list_templates()

@mcp_tool("products_list")
def products_list(query: str = "", status: str = "") -> List[dict]:
    """Seznam produktů skladu (Singles/Bundles) s filtry."""
    from gui import products

    return products.list_products(query=query, status=status)


@mcp_tool("product_detail")
def product_detail(kind: str, folder: str) -> dict:
    """Detail produktu skladu podle typu (single/bundle) a názvu složky."""
    from gui import products

    return products.get_product(kind, folder)


@mcp_tool("gui_diagnostics")
def gui_diagnostics(network: bool = False) -> List[dict]:
    """Diagnostika GUI: klíče, token, konfigurace; výchozí je offline.

    Bez parametru jen lokální kontroly přítomnosti klíčů (žádná síť,
    žádný zápis). ``network=True`` navíc ověří klíče negenerujícími
    GET dotazy (Groq /models, OpenRouter /key, Pollinations
    /account/balance) — nic negeneruje ani nespotřebuje kredity.
    """
    from gui import diagnostics

    return diagnostics.run_checks(network=network)


@mcp_tool("etsy_status")
def etsy_status() -> dict:
    """Stav připojení k Etsy podle lokálních souborů (bez volání API)."""
    from gui import core, tasks

    return {"token": core.token_status(), "data_available": tasks.etsy_data_available()}


@mcp_tool("research_list")
def research_list(limit: int = 8) -> List[dict]:
    """Seznam uložených výzkumů trhu (nejnovější první)."""
    from gui import tasks

    return tasks.list_researches(limit=limit)


@mcp_tool("research_detail")
def research_detail(research_id: str) -> Optional[dict]:
    """Detail jednoho uloženého výzkumu podle id."""
    from gui import tasks

    return tasks.get_research(research_id)


@mcp_tool("research_settings")
def research_settings() -> dict:
    """Nastavení průzkumu trhu z config.json (výchozí cena, rozsah, kurzy)."""
    from gui import tasks

    return tasks.research_settings()


@mcp_tool("generation_estimate")
def generation_estimate(image_count: int = 5, with_research: bool = True,
                        width: int = 1280, height: int = 1920) -> dict:
    """Odhad času, rozsahu a Cloudflare neuronů bez síťového volání."""
    from gui import tasks

    return tasks.generation_estimate(
        image_count=image_count, with_research=with_research,
        width=width, height=height)


@mcp_tool("jobs_status")
def jobs_status(limit: int = 20) -> List[dict]:
    """Seznam úloh (stav, průběh, chyby) z fronty úloh GUI."""
    from src.jobs import get_manager

    return get_manager().list(limit=limit)


# ---------------------------------------------------------------------------
# Vyhledávání a načítání zdrojů (MCP-3, kompatibilita s ChatGPT Deep Research)
# ---------------------------------------------------------------------------

@mcp_tool("search")
def search(query: str, limit: int = 10) -> List[dict]:
    """Prohledá katalog produktů, výzkumy a dostupné nástroje podle dotazu.

    Vrací záznamy {"type", "id", "title", "snippet"}; `id` lze předat
    nástroji :func:`fetch_resource`. Žádná tajemství ani obsah souborů.
    """
    q = (query or "").strip().lower()
    if not q:
        return []
    limit = max(1, min(int(limit), 50))
    results: List[dict] = []

    def matches(text: Any) -> bool:
        return bool(text) and q in str(text).lower()

    # Produkty skladu (Singles/Bundles)
    try:
        from gui import products as gui_products

        for product in gui_products.list_products():
            if matches(product.get("sku")) or matches(product.get("title")) \
                    or matches(product.get("folder")):
                results.append({
                    "type": "product",
                    "id": f"etsybrowser://product/{product.get('kind', '')}/{product.get('folder', '')}",
                    "title": product.get("title") or product.get("folder"),
                    "snippet": f"SKU {product.get('sku')}, stav {product.get('status', '?')}",
                })
    except Exception:  # noqa: BLE001 - hledání nesmí spadnout na chybějícím skladu
        logger.exception("MCP search: katalog produktů nelze přečíst")

    # Uložené výzkumy
    try:
        from gui import tasks

        for research in tasks.list_researches(limit=100):
            if matches(research.get("id")) or matches(research.get("theme")) \
                    or matches(research.get("title")):
                results.append({
                    "type": "research",
                    "id": f"etsybrowser://research/{research.get('id', '')}",
                    "title": research.get("theme") or research.get("id"),
                    "snippet": f"Výzkum z {research.get('date', '?')}",
                })
    except Exception:  # noqa: BLE001
        logger.exception("MCP search: výzkumy nelze přečíst")

    # Dostupné nástroje (podle jména a popisu, jen v rozsahu scope)
    from mcp_server import access
    scope = access.current_scope.get()
    for name, fn in TOOLS.items():
        if not access.scope_allows(scope, name):
            continue
        if matches(name) or matches((fn.__doc__ or "").splitlines()[0]
                                    if fn.__doc__ else ""):
            results.append({
                "type": "tool",
                "id": f"tool:{name}",
                "title": name,
                "snippet": (fn.__doc__ or "").strip().splitlines()[0]
                if fn.__doc__ else "",
            })

    return results[:limit]


@mcp_tool("fetch_resource")
def fetch_resource(uri: str) -> dict:
    """Načte zdroj podle `id` z nástroje `search` (URI etsybrowser://…).

    Podporuje produkty, výzkumy, dokument pravidel a přehled nástrojů.
    Vrací {"uri", "type", "content"}; pravidla jen jako text bez tajemství.
    """
    from pathlib import Path

    clean = (uri or "").strip()
    if clean.startswith("etsybrowser://product/"):
        rest = clean[len("etsybrowser://product/"):]
        kind, _, folder = rest.partition("/")
        result = product_detail(kind, folder)
        if not result.ok:
            raise ValueError(result.error or "Produkt nelze načíst.")
        return {"uri": clean, "type": "product", "content": result.data}
    if clean.startswith("etsybrowser://research/"):
        research_id = clean[len("etsybrowser://research/"):]
        result = research_detail(research_id)
        if not result.ok:
            raise ValueError(result.error or "Výzkum nelze načíst.")
        return {"uri": clean, "type": "research", "content": result.data}
    if clean == "etsybrowser://rules/pravidla":
        path = Path(__file__).resolve().parent.parent / "pravidla.md"
        text = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
        return {"uri": clean, "type": "rules", "content": text}
    if clean == "etsybrowser://tools/catalog":
        from mcp_server import access
        scope = access.current_scope.get()
        return {"uri": clean, "type": "tools",
                "content": [{"name": name,
                             "risk": access.TOOL_RISK.get(name),
                             "description": (fn.__doc__ or "").strip().splitlines()[0]
                             if fn.__doc__ else ""}
                            for name, fn in TOOLS.items()
                            if access.scope_allows(scope, name)]}
    raise ValueError(f"Neznámé URI zdroje: {uri}")


# ---------------------------------------------------------------------------
# Výrobní a přípravné nástroje (MCP-4): import, kalkulace, zálohy, generování
# ---------------------------------------------------------------------------

def _allowed_roots() -> list:
    """Povolené kořeny pro cesty importů/exportů z MCP (bod 102).

    Cesty z nastavení GUI (sklad, fronta, archiv), výzkumy, datová
    složka projektu, složka databáze a výslovné přepisy prostředí
    (MANAGER_WAREHOUSE_DIR, ETSYBROWSER_ALLOWED_ROOTS oddělené
    os.pathsep). Libovolná cesta od klienta (např. /etc) se odmítne.
    """
    from pathlib import Path

    from gui import core, tasks

    roots = [core.WAREHOUSE_DIR, core.TO_EDIT_DIR.parent, core.ARCHIVE_DIR,
             tasks.RESEARCH_DIR, core.PROJECT_ROOT / "data",
             Path(_db_path()).parent]
    warehouse_env = os.environ.get("MANAGER_WAREHOUSE_DIR", "").strip()
    if warehouse_env:
        roots.append(Path(warehouse_env))
    for raw in os.environ.get("ETSYBROWSER_ALLOWED_ROOTS", "").split(os.pathsep):
        if raw.strip():
            roots.append(Path(raw.strip()))
    resolved = []
    for root in roots:
        try:
            resolved.append(Path(root).resolve())
        except OSError:
            continue
    return resolved


def _validate_allowed_path(raw: str, default, purpose: str):
    """Cesta importu/exportu uvnitř povolených kořenů, jinak ValueError."""
    from pathlib import Path

    candidate = Path(str(raw).strip()).expanduser() if str(raw or "").strip() \
        else Path(default)
    if not candidate.is_absolute():
        from gui import core
        candidate = core.PROJECT_ROOT / candidate
    resolved = candidate.resolve()
    for root in _allowed_roots():
        if resolved == root or root in resolved.parents:
            return resolved
    raise ValueError(
        f"{purpose} {resolved} je mimo povolené kořeny "
        f"({', '.join(str(r) for r in _allowed_roots())}). Cestu nastav "
        "v GUI Nastavení, nebo kořen povol přes ETSYBROWSER_ALLOWED_ROOTS.")


def _import_conn():
    """Spojení pro import jako GUI: migrace založí DB na prázdném
    prostředí (bod 102), teprve pak importuje."""
    from manager import db

    path = _db_path()
    db.migrate(path)
    return db.connect(path)


@mcp_tool("manager_import_products")
def manager_import_products(warehouse_root: str = "", dry_run: bool = False,
                            idempotency_key: str = "") -> dict:
    """Import produktových složek do databáze (idempotentní, jako GUI).

    Bez warehouse_root použije sklad z nastavení GUI; zadaná cesta
    musí být uvnitř povolených kořenů. Na prázdném prostředí import
    nejdřív založí databázi migrací.
    """
    from gui import core
    from manager import importer

    root = _validate_allowed_path(warehouse_root, core.WAREHOUSE_DIR,
                                  "Sklad pro import")
    if dry_run:
        return {"dry_run": True, "action": "manager_import_products", "root": str(root),
                "root_exists": root.is_dir()}
    conn = _import_conn()
    try:
        return importer.import_products(conn, root)
    finally:
        conn.close()


@mcp_tool("manager_import_product_files")
def manager_import_product_files(warehouse_root: str = "", dry_run: bool = False,
                                 idempotency_key: str = "") -> dict:
    """Import souborů produktů do Product_Files (idempotentní, jako GUI)."""
    from gui import core
    from manager import importer

    root = _validate_allowed_path(warehouse_root, core.WAREHOUSE_DIR,
                                  "Sklad pro import souborů")
    if dry_run:
        return {"dry_run": True, "action": "manager_import_product_files", "root": str(root),
                "root_exists": root.is_dir()}
    conn = _import_conn()
    try:
        return importer.import_product_files(conn, root)
    finally:
        conn.close()


@mcp_tool("manager_import_research_runs")
def manager_import_research_runs(directory: str = "", dry_run: bool = False,
                                 idempotency_key: str = "") -> dict:
    """Import uložených výzkumů do Research_Runs (idempotentní, jako GUI)."""
    from gui import tasks
    from manager import importer

    root = _validate_allowed_path(directory, tasks.RESEARCH_DIR,
                                  "Složka výzkumů pro import")
    if dry_run:
        return {"dry_run": True, "action": "manager_import_research_runs", "root": str(root),
                "root_exists": root.is_dir()}
    conn = _import_conn()
    try:
        return importer.import_research_runs(conn, root)
    finally:
        conn.close()


@mcp_tool("manager_price_calculate")
def manager_price_calculate(price: float, country: str = "CZ",
                            currency: str = "EUR", shipping: float = 0.0,
                            discount_percent: float = 0.0, costs: float = 0.0,
                            fx_rates: Optional[dict] = None) -> dict:
    """Poplatky a čistý příspěvek nad potvrzenými sazbami (bez nich odmítne)."""
    from manager import db, pricing

    conn = _connect_readonly_db()
    try:
        return pricing.calculate(conn, price=price, country=country,
                                 currency=currency, shipping=shipping,
                                 discount_percent=discount_percent,
                                 costs=costs, fx_rates=fx_rates)
    finally:
        conn.close()


@mcp_tool("manager_cloud_backup")
def manager_cloud_backup(export_dir: str = "",
                         dry_run: bool = False,
                         idempotency_key: str = "") -> dict:
    """Vytvoří lokální ověřitelný balíček zálohy DB, skladu a dat.

    Balíček obsahuje databázi, sklad, archiv, frontu, šablony mockupů,
    výzkumy, registry a sanitizovanou konfiguraci. Je-li nastavený
    veřejný klíč zálohy, výsledek je šifrovaný ``.zip.enc``; jinak
    vznikne lokální ZIP a výsledek to výslovně označí. Nahrání na
    Google Drive dělá ``manager_cloud_backup_run``.
    """
    from dataclasses import replace

    from manager import cloud_backup, cloud_backup_sync

    settings = cloud_backup_sync.backup_settings()
    target = _validate_allowed_path(
        export_dir, settings.export_dir, "Exportní složka zálohy")
    settings = replace(settings, export_dir=target)
    preview = cloud_backup_sync.local_backup_preview(settings)
    if dry_run:
        return {"dry_run": True, "action": "cloud_backup",
                "export_dir": str(target), **preview}
    sources = cloud_backup_sync.backup_sources(settings)
    report = cloud_backup.create_export_bundle_with_report(
        db_path=settings.db_path,
        export_dir=target,
        extra_items=[(item["source"], item["arc_prefix"])
                     for item in sources["items"]],
        generated_files=sources["generated_files"],
        public_key_path=(settings.public_key_path
                         if preview["public_key_configured"] else None),
        manifest_metadata={
            "sources": preview["sources"],
            "missing_optional_sources":
                preview["missing_optional_sources"],
            "missing_required_sources":
                preview["missing_required_sources"],
            "complete": preview["complete"],
        })
    warnings = list(preview["blockers"])
    if not preview["encrypted"]:
        warnings.append(
            "Balíček není šifrovaný, protože veřejný klíč zálohy "
            "není nastavený; nenahrávej ho do cloudu.")
    return {**report, "complete": preview["complete"],
            "sources": preview["sources"], "warnings": warnings}


@mcp_tool("manager_cloud_backup_status")
def manager_cloud_backup_status() -> dict:
    """Stav šifrované zálohy na Google Drive a testu obnovy (R).

    Jen lokální kontrola: připravenost rclone a veřejného klíče,
    poslední ověřené nahrání, selhání, retence a test obnovy.
    Soukromý klíč ani OAuth token se nevrací.
    """
    from manager import cloud_backup_sync

    return cloud_backup_sync.backup_status()


@mcp_tool("manager_cloud_backup_run")
def manager_cloud_backup_run(dry_run: bool = True,
                             confirm_token: str = "",
                             idempotency_key: str = "") -> dict:
    """Nahraje šifrovanou zálohu na Google Drive (X, dvoufázově).

    dry_run=True (výchozí) vrátí zdroje, velikost, cílovou složku,
    retenci a blokery a vydá confirm_token. Živý běh vytvoří
    šifrovaný balíček DB+skladu+dat, nahraje ho přes rclone,
    porovná vzdálenou velikost a SHA-256 a až potom smaže starší
    verze podle retence 8 týdenních + 6 měsíčních kotev.
    """
    from manager import cloud_backup_sync

    settings = cloud_backup_sync.backup_settings()
    if dry_run:
        preview = cloud_backup_sync.preview_backup(settings)
        return {"dry_run": True, "action": "manager_cloud_backup_run",
                **preview}
    return cloud_backup_sync.run_backup(settings)


@mcp_tool("mockup_render_preview")
def mockup_render_preview(template: str, full: bool = False) -> dict:
    """Vykreslí náhled mockupu se zvoleným obrázkem jako base64 JPEG."""
    import base64

    from gui import mockups

    data = mockups.render(template, full=full)
    return {"template": template, "media_type": "image/jpeg",
            "size_bytes": len(data), "data_base64": base64.b64encode(data).decode("ascii")}


@mcp_tool("mockup_save_to_product")
def mockup_save_to_product(kind: str, folder: str, template: str,
                           dry_run: bool = False,
                           idempotency_key: str = "") -> dict:
    """Uloží vykreslený mockup do 02_Marketing_Assets produktu (lokální zápis).

    dry_run=True jen ověří produkt a šablonu, nic neukládá.
    """
    from gui import mockups

    if dry_run:
        from gui import products as gui_products
        product = gui_products.get_product(kind, folder)
        templates = {item.get("name") for item in mockups.list_templates()}
        return {"dry_run": True, "action": "mockup_save_to_product",
                "sku": product.get("sku"), "template": template,
                "template_exists": template in templates}

    path = mockups.save_to_product(kind, folder, template)
    return {"saved_path": str(path)}


def _seo_prompt(theme: str, visual_style: str) -> str:
    """Prompt pro SEO texty — stejná struktura jako super_robot.generate_seo_text."""
    extra = f" (visual style: {visual_style})" if visual_style else ""
    return (f"Write Etsy Listing Info for: {theme}{extra}\n"
            "Output Structure:\n"
            "TITLE: (SEO friendly, plain text, max 140 characters, no emojis)\n"
            "DESCRIPTION: (Sales copy, plain text, 150-300 words, mention instant "
            "digital download and the included print sizes; do NOT mention AI)\n"
            "TAGS: (13 tags comma separated, each max 20 characters)\n")


@mcp_tool("start_seo_generation")
def start_seo_generation(theme: str, visual_style: str = "",
                         dry_run: bool = False,
                         idempotency_key: str = "") -> dict:
    """Spustí generování SEO textů (Groq) jako úlohu; vrací job_id.

    Výsledek úlohy je {"title", "description", "tags"}; nic se nezapisuje
    do skladu ani na Etsy (publikace až přes schvalovací brány, MCP-5).
    """
    if dry_run:
        return {"dry_run": True, "action": "seo_generation",
                "theme": theme, "provider": "groq",
                "groq_key_configured": bool(
                    os.environ.get("GROQ_API_KEY", "").strip())}
    from src import jobs

    def run() -> dict:
        from automation import super_robot as sr

        client = sr.make_groq_client()
        if client is None:
            raise RuntimeError("Groq klíč není nastavený (GROQ_API_KEY v .env).")
        content = sr.groq_complete(client, _seo_prompt(theme, visual_style))
        seo = sr.parse_seo_text(content)
        if not (seo.get("tags") or seo.get("title") or seo.get("description")):
            raise RuntimeError("Groq nevrátil použitelné SEO texty.")
        return seo  # strukturovaný JSON výsledek úlohy (bod 101)

    job = jobs.get_manager().submit("MCP: generování SEO textů (Groq)", run)
    return {"job_id": job.id}


@mcp_tool("start_image_generation")
def start_image_generation(prompt: str, width: int = 0, height: int = 0,
                           model: str = "", seed: int = 0,
                           dry_run: bool = False,
                           idempotency_key: str = "") -> dict:
    """Spustí generování obrázku (Pollinations) jako úlohu; vrací job_id.

    Model je kanonické ID (prázdné = POLLINATIONS_MODEL / výchozí
    black-forest-labs/flux.1-schnell), seed 0 = náhodný. Výsledek úlohy je
    {"image_path", "evidence_path", "metadata"}; obrázek jde do vstupní
    fronty _To_Edit a vedle něj doklad původu .pollinations.json.
    """
    if dry_run:
        return {"dry_run": True, "action": "image_generation",
                "provider": "pollinations", "width": width,
                "height": height, "model": model or "(výchozí)",
                "pollinations_key_configured": bool(
                    os.environ.get("POLLINATIONS_API_KEY", "").strip())}
    from src import jobs

    def run() -> str:
        import os
        from datetime import datetime

        from automation import super_robot as sr

        img, metadata = sr.generate_image(
            prompt, width or None, height or None,
            model=model or None, seed=seed or None, return_metadata=True)
        if img is None:
            raise RuntimeError("Generování obrázku selhalo (klíč/připojení); "
                               "podrobnosti jsou v logu úlohy.")
        # Fronta z nastavení GUI (bod 102), ne zachycená cesta robota.
        from gui import core
        _refresh_paths()
        queue_dir = str(core.TO_EDIT_DIR)
        os.makedirs(queue_dir, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = sr._unique_path(
            queue_dir, f"pollinations_mcp_{stamp}_seed{metadata['seed']}.png")
        img.save(path)
        evidence = sr.write_provenance_sidecar(path, metadata)
        return {"image_path": path, "evidence_path": evidence,
                "metadata": metadata}  # strukturovaný výsledek (bod 101)

    job = jobs.get_manager().submit("MCP: generování obrázku (Pollinations)", run)
    return {"job_id": job.id}


@mcp_tool("job_result")
def job_result(job_id: str) -> dict:
    """Stav a výsledek úlohy spuštěné přes start_* nástroje (podle job_id)."""
    from src.jobs import get_manager

    job = get_manager().get(job_id)
    if job is None:
        raise ValueError(f"Úloha nenalezena: {job_id}")
    result: Any = job.result
    if isinstance(result, str):
        try:
            result = json.loads(result)  # start_* úlohy vrací dict jako JSON string
        except ValueError:
            pass
    return {"job_id": job.id, "name": job.name, "status": job.status,
            "progress": job.progress, "message": job.message,
            "error": job.error, "result": result}


# --- Sdílené úlohy GUI+MCP (bod 101) -------------------------------------
# jobs_status/job_result zůstávají kvůli kompatibilitě; nové nástroje
# jobs_list/jobs_get/jobs_cancel/jobs_log pracují nad sdílenou SQLite
# frontou, takže vidí i úlohy z GUI a umí je zrušit.

@mcp_tool("jobs_list")
def jobs_list(limit: int = 20) -> List[dict]:
    """Seznam úloh ze sdílené fronty GUI+MCP (stav, průběh, stuck)."""
    from src.jobs import get_manager

    return get_manager().list(limit=limit)


@mcp_tool("jobs_get")
def jobs_get(job_id: str) -> dict:
    """Detail jedné úlohy ze sdílené fronty včetně strukturovaného výsledku."""
    from src.jobs import get_manager

    job = get_manager().get(job_id)
    if job is None:
        raise ValueError(f"Úloha nenalezena: {job_id}")
    return job.to_dict()


@mcp_tool("jobs_cancel")
def jobs_cancel(job_id: str, dry_run: bool = False,
                idempotency_key: str = "") -> dict:
    """Zruší úlohu ve sdílené frontě (i spuštěnou z GUI) přes DB příznak.

    dry_run=True jen vrátí stav úlohy, neruší ji.
    """
    from src.jobs import get_manager

    if dry_run:
        job = get_manager().get(job_id)
        return {"dry_run": True, "job_id": job_id,
                "status": job.status if job is not None else None,
                "exists": job is not None}

    cancelled = get_manager().cancel(job_id)
    job = get_manager().get(job_id)
    return {"job_id": job_id, "cancel_requested": cancelled,
            "status": job.status if job is not None else None}


@mcp_tool("jobs_log")
def jobs_log(job_id: str, tail: int = 400) -> dict:
    """Poslední řádky logu úlohy ze sdílené fronty (i z GUI procesu)."""
    from src.jobs import get_manager

    job = get_manager().get(job_id)
    if job is None:
        raise ValueError(f"Úloha nenalezena: {job_id}")
    data = job.to_dict(with_log=True, log_tail=max(1, min(int(tail), 3000)))
    return {"job_id": job.id, "status": job.status, "log": data["log"],
            "log_truncated": data["log_truncated"]}


# ---------------------------------------------------------------------------
# Zápisové/publikační nástroje s vynucením schvalovacích bran (MCP-5)
#
# Živé Etsy akce (draft/aktivace/mazání) mají dry_run=True jako
# výchozí — u draftu a aktivace jako plnou předkontrolu s blokery
# (bod 103); ostatní zápisové nástroje dry-run nemají. Brány
# (30denní jednorázová schválení, licenční evidence) už vynucuje kód
# v manager/ a automation/etsy_api.py — MCP přidává předkontrolu
# dle MCP_REQUIRE_APPROVAL_FOR_PUBLISH jako druhou vrstvu obrany.
# Rozhodnutí o schváleních MCP nevystavuje — ta patří majiteli.
# ---------------------------------------------------------------------------

def _require_settings() -> MCPSettings:
    return load_settings()


def _internal_listing_id(conn, etsy_listing_id: int) -> Optional[int]:
    row = conn.execute("SELECT id FROM listings WHERE etsy_listing_id = ?",
                       (int(etsy_listing_id),)).fetchone()
    return row[0] if row else None


@mcp_tool("manager_request_approval")
def manager_request_approval(approval_type: str, entity_type: str, entity_id: int,
                             note: Optional[str] = None,
                             dry_run: bool = False,
                             idempotency_key: str = "") -> dict:
    """Založí žádost o schválení majitele (výroba/publikace/cena/mazání).

    Rozhodnutí smí jen majitel (GUI /manager → Schválení); toto jen
    zařadí žádost do fronty a zapíše ji do auditu.
    """
    from manager import audit, db

    if dry_run:
        return {"dry_run": True, "action": "request_approval",
                "approval_type": approval_type,
                "entity_type": entity_type, "entity_id": int(entity_id)}
    conn = _connect_existing_db()
    try:
        approval_id = audit.request_approval(
            conn, approval_type=approval_type, entity_type=entity_type,
            entity_id=int(entity_id), requested_by="mcp_server", note=note)
    finally:
        conn.close()
    return {"approval_id": approval_id, "status": "pending"}


@mcp_tool("manager_transition_idea_to_production")
def manager_transition_idea_to_production(idea_id: int, actor: str = "mcp_server",
                                          dry_run: bool = False,
                                          idempotency_key: str = "") -> dict:
    """Převede příležitost do výroby; bez schválené brány výroby odmítne.

    dry_run=True jen ověří existenci příležitosti a bránu výroby.
    """
    from manager import audit, db, opportunities

    if dry_run:
        conn = _connect_readonly_db()
        try:
            row = conn.execute("SELECT id FROM product_ideas WHERE id = ?",
                               (int(idea_id),)).fetchone()
            approved = audit.has_approval(
                conn, approval_type="production",
                entity_type="product_ideas", entity_id=int(idea_id))
        finally:
            conn.close()
        return {"dry_run": True, "idea_id": int(idea_id),
                "exists": row is not None,
                "production_approval": approved,
                "ready": row is not None and approved}

    conn = _connect_existing_db()
    try:
        opportunities.transition_idea_to_production(conn, int(idea_id), actor=actor)
    finally:
        conn.close()
    return {"idea_id": int(idea_id), "state": "in_production"}


@mcp_tool("manager_apply_price_change")
def manager_apply_price_change(listing_id: int, approval_id: int,
                               dry_run: bool = False,
                               idempotency_key: str = "") -> dict:
    """Provede schválenou změnu ceny v lokální evidenci (brána ceny, bod 41).

    Bez schválené brány majitele pro přesně tuto cenu odmítne a nic
    nemění; na Etsy se nic neposílá (živé provedení čeká na majitele).
    """
    from manager import db, pricing

    if dry_run:
        conn = _connect_readonly_db()
        try:
            row = conn.execute(
                "SELECT id, approval_type, decision FROM approvals "
                "WHERE id = ?", (int(approval_id),)).fetchone()
        finally:
            conn.close()
        return {"dry_run": True, "listing_id": int(listing_id),
                "approval_id": int(approval_id),
                "approval_exists": row is not None,
                "approval_type": row[1] if row else None,
                "decision": row[2] if row else None}
    conn = _connect_existing_db()
    try:
        result = pricing.apply_price_change(conn, listing_id=int(listing_id),
                                            approval_id=int(approval_id),
                                            actor="mcp_server")
    finally:
        conn.close()
    return result


def _draft_blockers(kind: str, folder: str, product: dict) -> list:
    """Plná předkontrola draftu (body 103 a 125): vazba, připravenost, brány.

    Stejné kontroly, jaké pak vynutí GUI cesta a brána v etsy_api,
    aby dry-run i živé spuštění hlásily blokery předem, ne až jako
    selhání úlohy.
    """
    blockers: list = []
    preview = product.get("preview") or {}
    blockers.extend(preview.get("issues") or [])
    existing = product.get("effective_listing_id")
    if existing:
        blockers.append(
            f"produkt už má evidovanou vazbu na Etsy (listing_id "
            f"{existing}); druhé nahrání by vytvořilo duplicitní draft")
    from gui import core
    if core.db_links().get("db_error"):
        blockers.append(
            "databázi řídicí vrstvy nelze přečíst, vazbu ani schválení "
            "nelze ověřit")
        return blockers
    # Brána schválení: evidovaný produkt potřebuje výrobu/publikaci;
    # chybějící DB při produktu ve skladu create stejně zablokuje
    # (fail closed bodu 95), dry-run to hlásí předem.
    from pathlib import Path

    db_path = Path(_db_path())
    if not db_path.is_file() or db_path.stat().st_size == 0:
        blockers.append(
            "databáze řídicí vrstvy chybí a produkt je ve skladu; "
            "nejdřív importuj produkty, ať platí schvalovací brány")
        return blockers
    from manager import audit

    conn = _connect_readonly_db()
    try:
        row = conn.execute(
            "SELECT id, idea_id FROM products WHERE sku = ?",
            (product.get("sku"),)).fetchone()
        if row is None:
            blockers.append(
                "produkt není v databázi řídicí vrstvy; nejdřív ho "
                "importuj, ať platí schvalovací brány")
            return blockers
        product_id, idea_id = row[0], row[1]
        listing_row = conn.execute(
            "SELECT id FROM listings WHERE product_id = ? "
            "ORDER BY id LIMIT 1", (product_id,)).fetchone()
        from manager import publication

        approved = (
            (idea_id is not None and audit.has_approval(
                conn, approval_type="production",
                entity_type="product_ideas", entity_id=idea_id))
            or (listing_row is not None and audit.has_approval(
                conn, approval_type="publication",
                entity_type="listings", entity_id=listing_row[0]))
            or (listing_row is not None and publication.autonomy_allow(
                conn, listing_row[0], "draft") is not None))
        if not approved:
            blockers.append(
                "chybí platné schválení výroby/publikace majitelem "
                "nebo rozhodnutí autonomní politiky (žádost přes "
                "manager_request_approval, rozhodnutí jen majitel v GUI)")
        # Bod 125: publikovatelný draft přímého generování vyžaduje
        # úplný původ, výběr majitele, kryté hashe a AI disclosure
        # v popisu. Legacy explicitní draft se tím nemění.
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        if {"generation_runs", "generation_candidates"} <= tables:
            from manager import generation_evidence

            blockers.extend(
                generation_evidence.publishable_draft_blockers(
                    conn, product_id,
                    description=product.get("description")))
    finally:
        conn.close()
    return blockers


@mcp_tool("start_etsy_draft")
def start_etsy_draft(kind: str, folder: str, dry_run: bool = True,
                     confirm_token: str = "",
                     idempotency_key: str = "") -> dict:
    """Nahraje produkt na Etsy jako draft (API, bez zveřejnění); vrací job_id.

    dry_run=True (výchozí) je plná předkontrola (bod 103): existující
    vazba, připravenost produktu (preview issues vč. incomplete
    bundlu) a schvalovací brány — vrací ``blockers`` a ``ready``
    bez spuštění úlohy a bez volání Etsy. Živé spuštění s blokery
    odmítne stejně; bez blokerů spustí úlohu jako GUI.
    """
    from gui import products as gui_products
    from src import jobs

    product = gui_products.get_product(kind, folder)
    blockers = _draft_blockers(kind, folder, product)
    plan = {"action": "create_draft", "kind": kind, "folder": folder,
            "sku": product.get("sku"), "title": product.get("title"),
            "existing_listing_id": product.get("effective_listing_id"),
            "preview_issues": (product.get("preview") or {}).get("issues", []),
            "blockers": blockers, "ready": not blockers, "job": None}
    if dry_run:
        plan["dry_run"] = True
        return plan
    if blockers:
        raise PermissionError(
            "Draft se nevytváří, předkontrola našla blokery: "
            + "; ".join(blockers))
    job = jobs.get_manager().submit(
        "MCP: nahrání draftu na Etsy",
        lambda: _draft_job(str(gui_products.product_dir(kind, folder))))
    plan["job"] = {"job_id": job.id}
    return plan


def _draft_job(product_dir: str) -> str:
    from gui import tasks

    tasks.publish_draft(product_dir)
    return "Draft byl nahrán na Etsy (nebo úloha popisuje chybu v logu)."


@mcp_tool("start_etsy_sync")
def start_etsy_sync(dry_run: bool = False,
                    idempotency_key: str = "") -> dict:
    """Stáhne listingy z Etsy a aktualizuje lokální evidenci; vrací job_id.

    dry_run=True jen ověří přítomnost Etsy tokenu, úlohu nespustí.
    """
    if dry_run:
        from gui import core
        return {"dry_run": True, "action": "etsy_sync",
                "token": core.token_status()}
    from src import jobs

    from gui import tasks

    job = jobs.get_manager().submit("MCP: synchronizace listingů z Etsy",
                                    tasks.sync_listings)
    return {"job_id": job.id}


def _activation_context(etsy_listing_id: int) -> dict:
    """Kontext aktivace jako GUI (bod 103): vazba, soubory, brány, složka."""
    from pathlib import Path

    from manager import publication

    conn = _connect_existing_db()
    try:
        columns = {row[1] for row in conn.execute(
            "PRAGMA table_info(listings)")}
        files_expr = "files_uploaded" if "files_uploaded" in columns else "NULL"
        verified_expr = ("link_verified_at"
                         if "link_verified_at" in columns else "NULL")
        row = conn.execute(
            "SELECT l.id, l.product_id, l.state, "
            f"{files_expr}, {verified_expr}, p.sku, p.product_folder_path "
            "FROM listings l JOIN products p ON p.id = l.product_id "
            "WHERE l.etsy_listing_id = ?", (int(etsy_listing_id),)).fetchone()
        if row is None:
            return {"evidenced": False, "blockers": [
                "listing není evidovaný v řídicí vrstvě — aktivace "
                "se neprovádí (nejdřív import/synchronizace)"]}
        (internal, product_id, state, db_files, verified_at, sku,
         folder_path) = row
        blockers = publication.publication_blockers(conn, internal)
    finally:
        conn.close()
    # Složka produktu: z DB, jinak dohledat ve skladu podle vazby.
    folder = None
    if folder_path and Path(folder_path).is_dir():
        folder = Path(folder_path)
    else:
        try:
            from gui import products as gui_products
            for item in gui_products.list_products():
                if str(item.get("effective_listing_id")) == str(etsy_listing_id):
                    folder = gui_products.product_dir(
                        item["kind"], item["folder"])
                    break
        except Exception:  # noqa: BLE001 - složka je jen jedna z evidencí
            folder = None
    metadata_files = None
    metadata_state = None
    if folder is not None:
        try:
            meta = json.loads(
                (folder / "03_Metadata" / "listing_data.json")
                .read_text(encoding="utf-8"))
            etsy_meta = meta.get("etsy") or {}
            metadata_files = etsy_meta.get("files_uploaded")
            metadata_state = etsy_meta.get("state")
            if etsy_meta.get("needs_completion"):
                blockers.append(
                    "draft je označen needs_completion (nedokončený "
                    "upload); nejdřív ho dokonči na Etsy")
        except (OSError, ValueError):
            blockers.append("metadata produktu nelze přečíst")
    files_uploaded = bool(db_files) and metadata_files is not False
    if metadata_files is True:
        files_uploaded = True
    if not files_uploaded and not any(
            "digitální soubory" in b for b in blockers):
        blockers.append(
            "digitální soubory nejsou nahrané na Etsy "
            "(files_uploaded=false)")
    if not verified_at:
        blockers.append(
            "vazba na Etsy není ověřená synchronizací/API; nejdřív "
            "spusť synchronizaci s Etsy")
    return {"evidenced": True, "internal_listing_id": internal,
            "product_id": product_id, "sku": sku, "state": state,
            "files_uploaded": files_uploaded,
            "link_verified": bool(verified_at),
            "product_dir": str(folder) if folder else None,
            "metadata_state": metadata_state, "blockers": blockers}


@mcp_tool("etsy_activate_listing")
def etsy_activate_listing(etsy_listing_id: int, dry_run: bool = True,
                          confirm_token: str = "",
                          idempotency_key: str = "") -> dict:
    """Zveřejní draft (state=active) stejnou cestou jako GUI (bod 103).

    Předkontrola i živé provedení kontrolují nahrané digitální
    soubory (files_uploaded v metadatech i DB), ověřenou vazbu
    a publikační bránu (licence + schválení majitele); nastavení
    MCP_REQUIRE_APPROVAL_FOR_PUBLISH bránu neobchází. Provedení jde
    přes super_robot.activate_etsy_listing jako GUI úloha, takže po
    aktivaci ukazují active metadata i databáze. dry_run=True
    (výchozí) vrací blokery bez volání Etsy.
    """
    context = _activation_context(etsy_listing_id)
    preview = {"action": "activate_listing",
               "etsy_listing_id": etsy_listing_id, **context,
               "ready": not context["blockers"]}
    if dry_run:
        preview["dry_run"] = True
        return preview
    if context["blockers"]:
        raise PermissionError(
            "Aktivace odmítnuta předkontrolou jako v GUI: "
            + "; ".join(context["blockers"]))
    if context.get("product_dir"):
        from gui import tasks
        ok = tasks.activate_listing(context["product_dir"])
        if not ok:
            raise RuntimeError(
                "Aktivace listingu selhala (podrobnosti v logu úlohy).")
    else:
        from automation.etsy_api import EtsyClient
        client = EtsyClient.from_env()
        if not client.update_listing_state(str(etsy_listing_id), "active"):
            raise RuntimeError("Aktivace listingu selhala (podrobnosti v logu).")
    after = _activation_context(etsy_listing_id)
    return {"action": "activate_listing",
            "etsy_listing_id": etsy_listing_id, "activated": True,
            "state": after.get("state"),
            "metadata_state": after.get("metadata_state"),
            "files_uploaded": after.get("files_uploaded")}


def audit_has_publication(conn, internal_listing_id: int) -> bool:
    """Platné nespotřebované schválení publikace pro listing."""
    from manager import audit

    return audit.has_approval(conn, approval_type="publication",
                              entity_type="listings",
                              entity_id=internal_listing_id)


@mcp_tool("etsy_delete_draft")
def etsy_delete_draft(etsy_listing_id: int, dry_run: bool = True,
                      confirm_token: str = "",
                      idempotency_key: str = "") -> dict:
    """Smaže draft z Etsy; jen se schválenou bránou mazání majitele.

    dry_run=True (výchozí) vrátí stav bran bez volání Etsy. Mazání
    navíc vyžaduje schválení deletion (30 dní, jednorázové), které
    zadává jen majitel.
    """
    from manager import audit, db

    conn = _connect_existing_db()
    try:
        internal = _internal_listing_id(conn, etsy_listing_id)
        preview = {"action": "delete_draft", "etsy_listing_id": etsy_listing_id,
                   "evidenced": internal is not None}
        approval_ok = internal is not None and audit.has_approval(
            conn, approval_type="deletion", entity_type="listings",
            entity_id=internal)
        preview["deletion_approval"] = approval_ok
        if dry_run:
            return preview
        # Brána mazání nejde vypnout env proměnnou (bod 110).
        if not approval_ok:
            raise PermissionError(
                "Mazání draftu bez schválené brány mazání majitele je zakázané.")
    finally:
        conn.close()

    from automation.etsy_api import EtsyClient

    client = EtsyClient.from_env()
    ok = client.delete_draft_listing(str(etsy_listing_id))
    if not ok:
        raise RuntimeError("Smazání draftu selhalo (podrobnosti v logu).")
    return {"action": "delete_draft", "etsy_listing_id": etsy_listing_id,
            "deleted": True}


# ---------------------------------------------------------------------------
# Etsy API v3 — jen čtení; živé volání, v testech se mockuje
# ---------------------------------------------------------------------------

@mcp_tool("etsy_shop_info")
def etsy_shop_info() -> dict:
    """Informace o obchodě z Etsy API v3 (živé volání)."""
    from automation.etsy_api import EtsyClient

    client = EtsyClient.from_env()
    return dict(client.get_shop_info() or {})


@mcp_tool("etsy_listing")
def etsy_listing(listing_id: int) -> dict:
    """Detail jednoho listingu z Etsy API v3 (živé volání)."""
    from automation.etsy_api import EtsyClient

    client = EtsyClient.from_env()
    return dict(client.get_listing(str(listing_id)) or {})


@mcp_tool("etsy_shop_listings")
def etsy_shop_listings(state: str = "active", limit: int = 50, offset: int = 0) -> dict:
    """Seznam listingů obchodu z Etsy API v3 (živé volání)."""
    from automation.etsy_api import EtsyClient

    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    client = EtsyClient.from_env()
    listings = client.get_shop_listings(state=state, limit=limit, offset=offset) or []
    return {"state": state, "count": len(listings), "listings": listings}



# ---------------------------------------------------------------------------
# Health a audit (body 110/111)
# ---------------------------------------------------------------------------

def _probe_gui_port(port: int) -> bool:
    """True jen když na portu odpovídá skutečné EtsyBrowser GUI.

    Samotná TCP/HTTP odpověď nestačí: na výchozím portu 8080 může
    běžet cizí služba (na notebooku majitele SearXNG) a GUI pak
    běží na fallback portu. Identita se ověřuje podle titulku
    a značky v HTML odpovědi kořenové stránky.
    """
    import http.client

    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
        try:
            conn.request("GET", "/", headers={"Accept": "text/html"})
            response = conn.getresponse()
            body = response.read(65536).decode("utf-8", "ignore")
        finally:
            conn.close()
    except OSError:
        return False
    return response.status == 200 and "EtsyBrowser" in body \
        and ("<title>" in body or 'class="brand"' in body)


def _gui_health(root) -> dict:
    """Skutečný port a dostupnost GUI (identita, ne jen odpověď).

    Kandidáti: port z runtime souboru ``data/gui-runtime.json``
    (zapisuje GUI při startu), pak preferovaný port z ``GUI_PORT``
    a fallback rozsah jako v ``gui/__main__.py``. ``reachable`` je
    True jen pro port s ověřenou identitou EtsyBrowser GUI.
    """
    from pathlib import Path

    preferred_raw = os.environ.get("GUI_PORT", "").strip()
    preferred = int(preferred_raw) if preferred_raw.isdigit() else 8080
    candidates: list[int] = []
    try:
        runtime = json.loads(
            (Path(root) / "data" / "gui-runtime.json").read_text(
                encoding="utf-8"))
        runtime_port = int(runtime.get("port") or 0)
        if 0 < runtime_port < 65536:
            candidates.append(runtime_port)
    except (OSError, ValueError, AttributeError):
        pass
    candidates.extend(range(preferred, preferred + 50))
    seen: set[int] = set()
    for port in candidates:
        if port in seen:
            continue
        seen.add(port)
        if _probe_gui_port(port):
            return {"port": port, "preferred_port": preferred,
                    "reachable": True, "identity_verified": True}
    return {"port": candidates[0] if candidates else preferred,
            "preferred_port": preferred, "reachable": False,
            "identity_verified": False}


@mcp_tool("etsybrowser_health")
def etsybrowser_health() -> dict:
    """Stav serveru a projektu bez tajemství (bod 111).

    Commit, uptime, DB schéma/integrita, GUI dostupnost, Etsy token
    ano/ne, volné místo na disku, úlohy, scope volajícího a stav
    bran. Žádné hodnoty klíčů ani tokenů.
    """
    import shutil
    import sqlite3
    from pathlib import Path

    from gui import core
    from mcp_server import access

    settings = load_settings()
    root = Path(core.PROJECT_ROOT)
    commit = ""
    try:
        head = (root / ".git" / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref:"):
            ref = root / ".git" / head[4:].strip()
            commit = ref.read_text(encoding="utf-8").strip()[:12] \
                if ref.is_file() else ""
        else:
            commit = head[:12]
    except OSError:
        commit = ""
    db_info: dict = {"exists": False, "schema_version": None,
                     "integrity": None}
    db_path = Path(_db_path())
    if db_path.is_file() and db_path.stat().st_size > 0:
        db_info["exists"] = True
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                row = conn.execute(
                    "SELECT COALESCE(MAX(version), 0) "
                    "FROM schema_migrations").fetchone()
                db_info["schema_version"] = row[0] if row else None
                check = conn.execute(
                    "PRAGMA quick_check").fetchone()
                db_info["integrity"] = check[0] if check else None
            finally:
                conn.close()
        except sqlite3.Error as exc:
            db_info["integrity"] = f"chyba: {exc}"
    gui_info = _gui_health(root)
    try:
        usage = shutil.disk_usage(root)
        disk = {"free_bytes": usage.free, "total_bytes": usage.total}
    except OSError:
        disk = {"free_bytes": None, "total_bytes": None}
    jobs_info: dict = {"running": 0, "queued": 0, "stuck": 0}
    try:
        from src.jobs import get_manager
        for job in get_manager().list(limit=100):
            status = job.get("status")
            if status in jobs_info:
                jobs_info[status] += 1
    except Exception:  # noqa: BLE001 - health nesmí spadnout na úlohách
        logger.exception("health: úlohy nelze přečíst")
    pending = None
    if db_info["exists"]:
        try:
            conn = _connect_readonly_db()
            try:
                row = conn.execute(
                    "SELECT COUNT(*) FROM approvals "
                    "WHERE decision = 'pending'").fetchone()
                pending = row[0] if row else None
            finally:
                conn.close()
        except Exception:  # noqa: BLE001
            pending = None
    token = core.token_status()
    return {
        "ok": True,
        "service": "etsybrowser-mcp",
        "commit": commit or None,
        "uptime_seconds": int(time.monotonic() - _PROCESS_START),
        "scope": access.current_scope.get() or "local",
        "tools_visible": len(access.tools_for_scope(
            access.current_scope.get())),
        "db": db_info,
        "gui": gui_info,
        "etsy_token_configured": token.get("state") != "missing",
        "disk": disk,
        "jobs": jobs_info,
        "gates": {
            "approval_gates_enforced": True,
            "env_bypass_possible": False,
            "pending_approvals": pending,
        },
        "keys_configured": {
            "read": bool(settings.read_key),
            "write": bool(settings.write_key),
            "admin": bool(settings.admin_key),
            "legacy_token": bool(settings.api_token),
        },
    }


@mcp_tool("etsybrowser_audit_list")
def etsybrowser_audit_list(cursor: int = 0, limit: int = 50) -> dict:
    """Strukturovaný audit MCP volání od kurzoru (bod 110).

    Záznamy: čas, nástroj, risk třída, scope, fáze, maskované
    argumenty, výsledek a doba. Kurzor = číslo řádku JSONL auditu.
    """
    from mcp_server import access

    return access.read_audit(cursor=cursor, limit=limit)


TOOLS: Dict[str, Callable] = {
    "etsybrowser_health": etsybrowser_health,
    "etsybrowser_audit_list": etsybrowser_audit_list,
    "manager_overview": manager_overview,
    "manager_opportunity_queue": manager_opportunity_queue,
    "manager_pending_approvals": manager_pending_approvals,
    "manager_analytics_dashboard": manager_analytics_dashboard,
    "manager_weekly_report": manager_weekly_report,
    "manager_monitoring": manager_monitoring,
    "manager_backup_database": manager_backup_database,
    "manager_seasonal_calendar": manager_seasonal_calendar,
    "manager_publication_blockers": manager_publication_blockers,
    "manager_list_experiments": manager_list_experiments,
    "manager_price_recommendation": manager_price_recommendation,
    "manager_costs": manager_costs,
    "manager_keywords": manager_keywords,
    "manager_license_status": manager_license_status,
    "mockup_templates": mockup_templates,
    "products_list": products_list,
    "product_detail": product_detail,
    "gui_diagnostics": gui_diagnostics,
    "etsy_status": etsy_status,
    "research_list": research_list,
    "research_detail": research_detail,
    "research_settings": research_settings,
    "generation_estimate": generation_estimate,
    "jobs_status": jobs_status,
    "etsy_shop_info": etsy_shop_info,
    "etsy_listing": etsy_listing,
    "etsy_shop_listings": etsy_shop_listings,
    "search": search,
    "fetch_resource": fetch_resource,
    "manager_import_products": manager_import_products,
    "manager_import_product_files": manager_import_product_files,
    "manager_import_research_runs": manager_import_research_runs,
    "manager_price_calculate": manager_price_calculate,
    "manager_cloud_backup": manager_cloud_backup,
    "manager_cloud_backup_status": manager_cloud_backup_status,
    "manager_cloud_backup_run": manager_cloud_backup_run,
    "mockup_render_preview": mockup_render_preview,
    "mockup_save_to_product": mockup_save_to_product,
    "start_seo_generation": start_seo_generation,
    "start_image_generation": start_image_generation,
    "job_result": job_result,
    "jobs_list": jobs_list,
    "jobs_get": jobs_get,
    "jobs_cancel": jobs_cancel,
    "jobs_log": jobs_log,
    "manager_request_approval": manager_request_approval,
    "manager_transition_idea_to_production": manager_transition_idea_to_production,
    "manager_apply_price_change": manager_apply_price_change,
    "start_etsy_draft": start_etsy_draft,
    "start_etsy_sync": start_etsy_sync,
    "etsy_activate_listing": etsy_activate_listing,
    "etsy_delete_draft": etsy_delete_draft,
}

# Nástroje bodů 113–116 (výroba, produkty/mockupy, manager zápisy,
# živý Etsy a ostatní) žijí v samostatných modulech; import na konci
# souboru, aby moduly mohly použít mcp_tool a helpery definované výše.
# Risk třídy/confirm/open-world jsou v access.py (hlídá katalog test).
from mcp_server import (  # noqa: E402
    tools_autonomy,
    tools_etsy,
    tools_files,
    tools_manager,
    tools_production,
    tools_products,
    tools_system,
)

TOOLS.update(tools_production.TOOLS_113)
TOOLS.update(tools_products.TOOLS_114)
TOOLS.update(tools_manager.TOOLS_115)
TOOLS.update(tools_etsy.TOOLS_116)
TOOLS.update(tools_files.TOOLS_117)
TOOLS.update(tools_system.TOOLS_118)
TOOLS.update(tools_autonomy.TOOLS_135_142)


def call_tool(name: str, arguments: Optional[dict] = None) -> MCPToolResult:
    """Zavolá registrovaný nástroj podle jména; neznámé jméno = chyba, ne výjimka."""
    fn = TOOLS.get(name)
    if fn is None:
        return MCPToolResult(ok=False, tool=name,
                             error=f"Neznámý nástroj: {name}")
    try:
        return fn(**(arguments or {}))
    except TypeError as exc:
        return MCPToolResult(ok=False, tool=name,
                             error=f"{type(exc).__name__}: {exc}")
