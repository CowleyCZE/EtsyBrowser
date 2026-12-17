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

# Nástroje, které něco zapisují na disk (lokální záloha) — nejsou read-only.
WRITE_TOOLS = frozenset({"manager_backup_database"})


def build_mcp(settings: MCPSettings | None = None):
    """Postaví FastMCP instanci s registrovanými nástroji servisní vrstvy."""
    from fastmcp import FastMCP

    mcp = FastMCP(
        name="EtsyBrowser",
        instructions=(
            "EtsyBrowser — řídicí vrstva pro výrobu a prodej digitálních produktů "
            "na Etsy. Čtecí nástroje jsou jen pro čtení; publikace, změny cen a "
            "mazání vyžadují schválení majitele (schvalovací brány manager/)."
        ),
    )
    for name, fn in service_layer.TOOLS.items():
        mcp.tool(
            fn,
            name=name,
            annotations={"readOnlyHint": name not in WRITE_TOOLS},
        )
    return mcp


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
