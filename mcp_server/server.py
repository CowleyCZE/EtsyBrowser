"""Hybridní MCP + OpenAPI server na portu 8765 (MCP-2).

Vystavuje servisní vrstvu (`mcp_server/service_layer.py`) dvěma cestami:
- MCP Streamable HTTP na `/mcp` (stateless, pro AI klienty — ChatGPT, Le Chat…),
- paralelní REST endpointy `/api/v1/<nástroj>` s `/openapi.json`.

Společná `/health` bez autentizace pro watchdog. Zápis i volání nástrojů
jsou chráněny Bearer tokenem z `MCP_API_TOKEN` (prázdný token = jen lokální
použití; server ho v tom případě zapíše do logu). Spuštění HTTP:
`python -m mcp_server.server`; stdio pro lokální CLI klienty: `python -m mcp_server`.
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from mcp_server import service_layer
from mcp_server.service_layer import MCPSettings, load_settings

# Nástroje, které něco zapisují (lokální soubory, zálohy, fronta úloh
# nebo živé Etsy) — nejsou read-only.
WRITE_TOOLS = frozenset({
    "manager_backup_database",
    "manager_cloud_backup",
    "manager_import_products",
    "manager_import_product_files",
    "manager_import_research_runs",
    "mockup_save_to_product",
    "start_seo_generation",
    "start_image_generation",
    "manager_request_approval",
    "manager_transition_idea_to_production",
    "manager_apply_price_change",
    "start_etsy_draft",
    "start_etsy_sync",
    "jobs_cancel",
    "etsy_activate_listing",
    "etsy_delete_draft",
})

# Čtecí nástroje, které na výslovné vyžádání sahají na síť (bod 104):
# gui_diagnostics je výchozí offline a ani se sítí nic nezapisuje ani
# negeneruje, proto zůstává readOnlyHint=True, ale openWorldHint=True.
OPEN_WORLD_TOOLS = frozenset({
    "gui_diagnostics",
})


def build_mcp(settings: MCPSettings | None = None):
    """Postaví FastMCP instanci s nástroji a resources (MCP-2 a MCP-3)."""
    from fastmcp import FastMCP

    mcp = FastMCP(
        name="EtsyBrowser",
        instructions=(
            "EtsyBrowser — řídicí vrstva pro výrobu a prodej digitálních produktů "
            "na Etsy. Čtecí nástroje jsou jen pro čtení; publikace, změny cen a "
            "mazání vyžadují schválení majitele (schvalovací brány manager/). "
            "Nástroje `search` a `fetch_resource` slouží k průzkumu dostupných dat."
        ),
    )
    for name, fn in service_layer.TOOLS.items():
        mcp.tool(
            fn,
            name=name,
            annotations={"readOnlyHint": name not in WRITE_TOOLS,
                         "openWorldHint": name in OPEN_WORLD_TOOLS},
        )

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
    token = settings.api_token
    if not token:
        service_layer.logger.warning(
            "MCP server běží BEZ Bearer tokenu (MCP_API_TOKEN prázdné) — "
            "používej ho jen lokálně, před vystavením ven token nastav.")

    @app.middleware("http")
    async def bearer_guard(request: Request, call_next):
        path = request.url.path
        protected = path.startswith("/mcp") or path.startswith("/api/v1")
        if token and protected:
            header = request.headers.get("authorization", "")
            if header != f"Bearer {token}":
                return JSONResponse({"detail": "Chybí nebo nesedí Bearer token."},
                                    status_code=401)
        return await call_next(request)

    @app.get("/health")
    def health() -> dict:
        """Stav serveru pro watchdog (bez autentizace, bez tajemství)."""
        return {"ok": True, "service": "mcp_server",
                "tools": len(service_layer.TOOLS),
                "mcp_path": "/mcp", "auth": bool(token)}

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
    service_layer.logger.info("MCP server startuje na %s:%s (GUI zůstává na 8080)",
                              settings.host, settings.port)
    uvicorn.run(create_app, host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    run_http()
