## MCP/OpenAPI server (mcp_server/, port 8765)

Hybridní server pro AI klienty: `/mcp` (Streamable HTTP), `/api/v1/*` REST
s `/openapi.json`, `/health`. Přístup chrání Bearer token (`MCP_API_TOKEN`
v `.env`); publikace, změna ceny a mazání procházejí schvalovacími branami
(`MCP_REQUIRE_APPROVAL_FOR_PUBLISH=true` jako výchozí, rozhoduje jen majitel
v GUI). Napojení klientů a Cloudflare Tunnel: `docs/mcp-a-ai-konektory.md`,
přenositelný návod pro agenty: `mcp_server/SKILL.md`. Zápisy vždy nejdřív
s `dry_run=True` (jen živé Etsy nástroje draft/aktivace/mazání,
u draftu a aktivace jako plná předkontrola s blokery; ostatní zápisy
dry-run nemají); živé provedení jen po schválení majitele.

## Optional Feature Guides

When users request features beyond the base template, check for available recipes in `.kilocode/recipes/`.

### Available Recipes

| Recipe       | File                                | When to Use                                           |
| ------------ | ----------------------------------- | ----------------------------------------------------- |
| Add Database | `.kilocode/recipes/add-database.md` | When user needs data persistence (users, posts, etc.) |

### How to Use Recipes

1. Read the recipe file when the user requests the feature
2. Follow the step-by-step instructions
3. Update the memory bank after implementing the feature

## Memory Bank Maintenance

After completing the user's request, update the relevant memory bank files:

- `.kilocode/rules/memory-bank/context.md` - Current state and recent changes
- Other memory bank files as needed when architecture, tech stack, or project goals change
