## MCP/OpenAPI server (mcp_server/, port 8765)

Hybridní server pro AI klienty (FastMCP `>=2.12,<3` dle requirements.txt): `/mcp` (Streamable HTTP), `/api/v1/*` REST
s `/openapi.json`, `/health`. Přístup chrání scopes R/W/X/D podle klíčů
`MCP_READ_KEY`/`MCP_WRITE_KEY`/`MCP_ADMIN_KEY` v `.env` (legacy
`MCP_API_TOKEN` = write; bez klíče 503, fail-closed; bod 110);
publikace, změna ceny a mazání procházejí schvalovacími branami, které
nejdou vypnout env proměnnou (rozhoduje jen majitel v GUI). Ven se
vystavuje jen `/mcp` přes Tailscale Serve (`deploy/muse-setup.sh`,
návod `docs/muse-ovladani-navod.md`); katalog nástrojů
`docs/mcp-tool-catalog.json`. Napojení klientů:
`docs/mcp-a-ai-konektory.md`, přenositelný návod pro agenty:
`mcp_server/SKILL.md`. Živé Etsy akce a mazání dvoufázově: nejdřív
`dry_run=True` (předkontrola s blokery + `confirm_token`), živé
provedení jen po schválení majitele; ostatní zápisy mají volitelný
`dry_run` a `idempotency_key`.
