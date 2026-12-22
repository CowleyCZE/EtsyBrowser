"""Hybridní MCP + OpenAPI server na portu 8765 (MCP-2, bod 110/111).

Vystavuje servisní vrstvu (`mcp_server/service_layer.py`) dvěma cestami:
- MCP Streamable HTTP na `/mcp` (stateless, pro AI klienty),
- paralelní REST endpointy `/api/v1/<nástroj>` s `/openapi.json`.

Bezpečnost (bod 110): scopes R/W/X/D podle klíčů MCP_READ_KEY /
MCP_WRITE_KEY / MCP_ADMIN_KEY (legacy MCP_API_TOKEN = write),
fail-closed autentizace (bez klíče 503; neautentizovaný režim jen
výslovně MCP_ALLOW_UNAUTHENTICATED_LOCAL=1 + loopback), Host/Origin
allowlist (loopback + MCP_ALLOWED_HOSTS, např. MagicDNS host),
rate limit a limit těla, /docs a /openapi.json jen pro admin klíč.
Přes Tailscale Serve se vystavuje jen cesta /mcp (bod 111).
`/health` je minimální a bez autentizace pro watchdog.
Spuštění HTTP: `python -m mcp_server.server`; stdio pro lokální
CLI klienty: `python -m mcp_server`.
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from mcp_server import access, service_layer
from mcp_server.service_layer import MCPSettings, load_settings

# Kompatibilita: zápisové nástroje a nástroje sahající na síť.
WRITE_TOOLS = frozenset(
    name for name, risk in access.TOOL_RISK.items() if risk != "R")
OPEN_WORLD_TOOLS = access.OPEN_WORLD_TOOLS

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# Musí pojmout base64 1MiB chunku file_upload_chunk (~1,4 MB) + obálku.
MAX_BODY_BYTES = 2_097_152
RATE_LIMIT_PER_MINUTE = 120

_rate_buckets: Dict[str, deque] = defaultdict(deque)


def _hostname(raw: str) -> str:
    """Hostname z hlavičky Host/Origin bez portu, malými písmeny."""
    value = (raw or "").strip().lower()
    if "://" in value:
        value = urlparse(value).hostname or ""
        return value
    if value.startswith("["):
        return value[1:].split("]")[0]
    return value.split(":")[0]


def _allowed_hosts(settings: MCPSettings) -> frozenset:
    extra = {_hostname(part) for part in
             settings.allowed_hosts.replace(";", ",").split(",")
             if part.strip()}
    return LOOPBACK_HOSTS | extra


def _is_loopback_client(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in LOOPBACK_HOSTS or host == "testclient"


def _rate_limited(key: str) -> bool:
    now = time.monotonic()
    bucket = _rate_buckets[key]
    while bucket and bucket[0] < now - 60:
        bucket.popleft()
    if len(bucket) >= RATE_LIMIT_PER_MINUTE:
        return True
    bucket.append(now)
    return False


def build_mcp(settings: MCPSettings | None = None):
    """Postaví FastMCP instanci s nástroji, resources a scope filtrem."""
    from fastmcp import FastMCP
    from fastmcp.exceptions import ToolError
    from fastmcp.server.middleware import Middleware

    settings = settings or load_settings()
    mcp = FastMCP(
        name="EtsyBrowser",
        instructions=(
            "EtsyBrowser — řídicí vrstva pro výrobu a prodej digitálních produktů "
            "na Etsy. Nástroje mají risk třídy R (čtení), W (lokální zápis), "
            "X (externí/živé Etsy) a D (destruktivní, jen admin klíč). "
            "Publikace, změny cen a mazání vyžadují schválení majitele "
            "(schvalovací brány manager/, rozhoduje jen majitel v GUI); "
            "živé Etsy akce a mazání navíc dvoufázové potvrzení: nejdřív "
            "dry_run=True, pak stejné argumenty s confirm_token z dry-runu. "
            "Na začátku sezení zavolej etsybrowser_health."
        ),
    )
    for name, fn in service_layer.TOOLS.items():
        mcp.tool(fn, name=name, annotations=access.annotations_for(name))

    def _scope_from_headers() -> Optional[str]:
        """Scope z Authorization hlavičky aktuálního HTTP requestu."""
        try:
            from fastmcp.server.dependencies import get_http_headers
            headers = get_http_headers() or {}
        except Exception:  # noqa: BLE001 - mimo HTTP (stdio) = lokální
            return access.current_scope.get()
        auth = headers.get("authorization", "")
        presented = auth[7:].strip() if auth.lower().startswith("bearer ") \
            else ""
        scope = access.resolve_scope(settings, presented)
        if scope is not None:
            return scope
        # Neautentizovaný lokální režim řeší HTTP middleware contextvar.
        return access.current_scope.get()

    class ScopeMiddleware(Middleware):
        """tools/list filtruje podle scope, tools/call scope vynutí."""

        async def on_list_tools(self, context, call_next):
            tools = await call_next(context)
            scope = _scope_from_headers()
            if scope is None:
                return tools
            return [tool for tool in tools
                    if access.scope_allows(scope, tool.name)]

        async def on_call_tool(self, context, call_next):
            scope = _scope_from_headers()
            name = getattr(context.message, "name", "")
            if scope is not None and not access.scope_allows(scope, name):
                raise ToolError(
                    f"Scope {scope} nemá oprávnění pro nástroj {name} "
                    f"(risk třída {access.TOOL_RISK.get(name, '?')}).")
            token = access.current_scope.set(scope)
            try:
                return await call_next(context)
            finally:
                access.current_scope.reset(token)

    mcp.add_middleware(ScopeMiddleware())
    _register_resources(mcp)
    return mcp


def _register_resources(mcp) -> None:
    """MCP Resources: pravidla, katalog produktů, historie úloh, přehled analytiky."""
    from pathlib import Path

    @mcp.resource("etsybrowser://rules/pravidla",
                  name="Pravidla organizace dat",
                  description="Závazný protokol pojmenování SKU a struktury produktových složek.",
                  mime_type="text/markdown")
    def rules() -> str:
        path = Path(__file__).resolve().parent.parent / "pravidla.md"
        return path.read_text(encoding="utf-8-sig") if path.is_file() else ""

    @mcp.resource("etsybrowser://products/catalog",
                  name="Katalog produktů",
                  description="Seznam produktů skladu (Singles/Bundles) jako JSON.",
                  mime_type="application/json")
    def catalog() -> list:
        result = service_layer.products_list()
        return result.data if result.ok and isinstance(result.data, list) else []

    @mcp.resource("etsybrowser://jobs/history",
                  name="Historie úloh",
                  description="Stav a historie úloh GUI jako JSON.",
                  mime_type="application/json")
    def jobs_history() -> list:
        result = service_layer.jobs_status(limit=50)
        return result.data if result.ok and isinstance(result.data, list) else []

    @mcp.resource("etsybrowser://analytics/overview",
                  name="Přehled řídicí vrstvy",
                  description="Přehled produktů a počtů řídicí vrstvy jako JSON.",
                  mime_type="application/json")
    def analytics_overview() -> dict:
        result = service_layer.manager_overview()
        return result.data if isinstance(result.data, dict) else {}


class ToolCallBody(BaseModel):
    """Tělo volání REST nástroje: pojmenované argumenty servisní funkce."""

    arguments: Dict[str, Any] = {}


def create_app() -> FastAPI:
    """Postaví hybridní aplikaci: REST + OpenAPI + MCP mount + health."""
    settings = load_settings()
    mcp = build_mcp(settings)
    mcp_app = mcp.http_app(path="/mcp", stateless_http=True)

    app = FastAPI(
        title="EtsyBrowser MCP/OpenAPI server",
        description="Servisní vrstva EtsyBrowseru pro AI klienty (MCP-2).",
        version="1.0.0",
        lifespan=mcp_app.lifespan,
    )
    app.state.mcp_settings = settings
    if not access.any_key_configured(settings):
        service_layer.logger.warning(
            "MCP server nemá žádný klíč (MCP_READ_KEY/WRITE_KEY/"
            "ADMIN_KEY); chráněné cesty vrací 503 (fail-closed). "
            "Klíče vygeneruje deploy/muse-setup.sh.")

    @app.middleware("http")
    async def security_guard(request: Request, call_next):
        path = request.url.path
        allowed = _allowed_hosts(settings)
        host = _hostname(request.headers.get("host", ""))
        if host and host not in allowed:
            return JSONResponse(
                {"detail": f"Host {host} není na allowlistu "
                           "(MCP_ALLOWED_HOSTS)."}, status_code=403)
        origin = request.headers.get("origin", "")
        if origin and _hostname(origin) not in allowed:
            return JSONResponse(
                {"detail": "Origin není na allowlistu."}, status_code=403)
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > MAX_BODY_BYTES:
            return JSONResponse(
                {"detail": "Tělo požadavku je příliš velké."},
                status_code=413)
        client = request.client.host if request.client else "?"
        if _rate_limited(f"{client}:{path.split('/')[1] if '/' in path[1:] else ''}"):
            return JSONResponse(
                {"detail": "Příliš mnoho požadavků, zpomal."},
                status_code=429)

        protected = (path.startswith("/mcp")
                     or path.startswith("/api/v1")
                     or path in ("/docs", "/redoc", "/openapi.json"))
        if not protected:
            return await call_next(request)

        if not access.any_key_configured(settings):
            local_ok = (settings.allow_unauthenticated_local
                        and settings.host in LOOPBACK_HOSTS
                        and _is_loopback_client(request))
            if not local_ok:
                return JSONResponse(
                    {"detail": "MCP server nemá nakonfigurovaný žádný "
                               "klíč; spusť deploy/muse-setup.sh "
                               "(fail-closed, bod 110)."},
                    status_code=503)
            scope: Optional[str] = "admin"
        else:
            auth = request.headers.get("authorization", "")
            presented = auth[7:].strip() \
                if auth.lower().startswith("bearer ") else ""
            scope = access.resolve_scope(settings, presented)
            if scope is None:
                return JSONResponse(
                    {"detail": "Chybí nebo nesedí Bearer klíč."},
                    status_code=401)
        if path in ("/docs", "/redoc", "/openapi.json") \
                and scope != "admin":
            return JSONResponse(
                {"detail": "Dokumentace API vyžaduje admin klíč."},
                status_code=403)
        if path.startswith("/api/v1/"):
            tool_name = path[len("/api/v1/"):].split("/")[0]
            if tool_name in service_layer.TOOLS and \
                    not access.scope_allows(scope, tool_name):
                return JSONResponse(
                    {"detail": f"Scope {scope} nemá oprávnění pro "
                               f"nástroj {tool_name} (risk třída "
                               f"{access.TOOL_RISK.get(tool_name)})."},
                    status_code=403)
        token = access.current_scope.set(scope)
        try:
            return await call_next(request)
        finally:
            access.current_scope.reset(token)

    @app.get("/health")
    def health() -> dict:
        """Minimální stav pro watchdog (bez autentizace, bez tajemství).

        Bohatý stav je autentizovaný nástroj etsybrowser_health;
        přes Tailscale Serve se vystavuje jen /mcp, ne /health.
        """
        return {"ok": True, "service": "mcp_server", "mcp_path": "/mcp"}

    @app.post("/api/v1/{tool_name}")
    def call(tool_name: str, body: ToolCallBody) -> dict:
        """Zavolá nástroj servisní vrstvy podle jména s JSON argumenty."""
        if tool_name not in service_layer.TOOLS:
            raise HTTPException(status_code=404,
                                detail=f"Neznámý nástroj: {tool_name}")
        result = service_layer.call_tool(tool_name, body.arguments)
        return result.model_dump()

    # MCP Streamable HTTP endpoint; mount musí být poslední, aby /health
    # a /api/v1 měly přednost.
    app.mount("/", mcp_app)
    return app


def run_http() -> None:
    """Spustí HTTP server (uvicorn) podle nastavení z prostředí."""
    import uvicorn

    settings = load_settings()
    if settings.allow_unauthenticated_local \
            and settings.host not in LOOPBACK_HOSTS:
        raise SystemExit(
            "MCP_ALLOW_UNAUTHENTICATED_LOCAL=1 je povolený jen s "
            "loopback hostem (MCP_SERVER_HOST=127.0.0.1); odmítám "
            "start na ne-loopback adrese bez autentizace.")
    service_layer.logger.info("MCP server startuje na %s:%s (GUI zůstává na 8080)",
                              settings.host, settings.port)
    uvicorn.run(create_app, host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    run_http()
