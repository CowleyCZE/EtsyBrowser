---
name: etsybrowser-mcp
description: Práce s řídicí vrstvou EtsyBrowser přes MCP/OpenAPI server (port 8765). Použij, když má AI klient volat nástroje EtsyBrowseru — čtení dat, výroba a příprava produktů, zápisy se schvalovacími branami.
---

# EtsyBrowser MCP server

Lokální řídicí vrstva pro výrobu a prodej digitálních produktů na Etsy.
Server běží na `http://127.0.0.1:8765` (`/mcp` Streamable HTTP, `/api/v1/*`
REST + `/openapi.json`, `/health`). Přístup chrání Bearer token
(`Authorization: Bearer <MCP_API_TOKEN>`).

## Jak začít

1. Ověř dostupnost: `GET /health` (bez token).
2. Nástrojem `search` (argument `query`) najdi relevantní data a nástroje.
3. Nástrojem `fetch_resource` (argument `uri`) načti konkrétní zdroj:
   `etsybrowser://product/<kind>/<folder>`, `etsybrowser://research/<id>`,
   `etsybrowser://rules/pravidla`, `etsybrowser://tools/catalog`.

## Pravidla

- **Publikace, změna ceny a mazání bez schválení majitele jsou zakázané.**
  Brány nejdou vypnout žádnou env proměnnou. Živé Etsy nástroje
  `start_etsy_draft`, `etsy_activate_listing` a `etsy_delete_draft`
  mají dvoufázové potvrzení: nejdřív `dry_run=True` (plná předkontrola
  s blokery, vrátí jednorázový `confirm_token` na 5 minut), pak živé
  provedení se stejnými argumenty a `confirm_token` — a to jen po
  schválení majitele (30 dní, jednorázové, licenční evidence povinná).
  Ostatní zápisy (importy, zálohy, mockup save, generování, sync,
  transition, price change, jobs_cancel) mají volitelný `dry_run`
  a `idempotency_key` proti duplicitám. Schválení zadává jen majitel
  v GUI; přes MCP lze jen žádat (`manager_request_approval`).
- Každé volání se audituje (`etsybrowser_audit_list`); zápis bez
  auditu se neprovede. Katalog nástrojů s risk třídami:
  `docs/mcp-tool-catalog.json`.
- Neznámá data označuj za neznámá; recenze konkurence nejsou prodeje.
- Dlouhé operace (SEO, obrázky, nahrání draftu, sync) se spouštějí jako
  úlohy: `start_*` vrací `job_id`, stav a výsledek čti přes `job_result`.
- Výstupy jsou čistý JSON bez tajemství. Citlivé údaje nikdy nepřeposílej
  do promptů třetích stran.
- Detailní dokumentace: `docs/mcp-a-ai-konektory.md` v repozitáři.
