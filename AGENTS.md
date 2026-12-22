## MCP/OpenAPI server (mcp_server/, port 8765)

Hybridní server pro AI klienty (FastMCP `>=2.12,<3` dle requirements.txt): `/mcp` (Streamable HTTP), `/api/v1/*` REST
s `/openapi.json`, `/health`. Přístup chrání Bearer token (`MCP_API_TOKEN`
v `.env`); publikace, změna ceny a mazání procházejí schvalovacími branami
(`MCP_REQUIRE_APPROVAL_FOR_PUBLISH=true` jako výchozí, rozhoduje jen majitel
v GUI). Napojení klientů a Cloudflare Tunnel: `docs/mcp-a-ai-konektory.md`,
přenositelný návod pro agenty: `mcp_server/SKILL.md`. Zápisy vždy nejdřív
s `dry_run=True` (jen živé Etsy nástroje draft/aktivace/mazání,
u draftu a aktivace jako plná předkontrola s blokery; ostatní zápisy
dry-run nemají); živé provedení jen po schválení majitele.
