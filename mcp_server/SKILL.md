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
  Brány nejdou vypnout žádnou env proměnnou. Živé Etsy nástroje a destruktivní akce (draft, aktivace, update/
  deaktivace listingu, Selenium uploader, mazání produktu/fronty/
  šablony/vazby/klíčového slova, obnova DB) mají dvoufázové potvrzení: nejdřív `dry_run=True` (plná předkontrola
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
- Celkem 204 nástrojů (R94/W83/X20/D7): výroba (výzkum, generování,
  fronta, prompty/témata), produkty/mockupy (úprava, bulk, delivery
  URL, editor šablon, render z explicitního zdroje), manager zápisy
  (CRUD, licenční evidence, evidence přímého generování/provenance, dávky/kandidáti/kontaktní list/retence, lokální kompozice/tisk/mockupy, Cloudflare kvóta/diagnostika/hlídané generování, lokalizace, verze/vazby, zálohy) a živý
  Etsy/ostatní (update/deaktivace, taxonomie, nastavení netajných
  voleb, CSV, migrace, dashboard), přenos souborů (chunk upload do
  fronty/produktu/importů s karanténou a hashem, download
  s offset/limitem, JPEG náhledy; tajemství nikdy) a vzdálená
  seed poplatků/API snapshoty/listing health (body 132–134),
  aktualizace (`etsybrowser_system_update` dvoufázově, ff-only,
  jen na výslovný pokyn majitele) a cloud záloha
  (`manager_cloud_backup_status` R, `manager_cloud_backup_run`
  X dvoufázově; soukromý klíč ani rclone token nikdy přes MCP). Pokrytí GUI rout:
  `docs/mcp-pokryti-gui.md`. Výjimky majitele: rozhodování schválení,
  OAuth, tajné hodnoty, Selector Recorder, schválení lokalizace.
- Kompozice po upscale prochází QC bránou bodu 131: auto režim při
  QC selhání/timeoutu/chybě Real-ESRGANu evidovaně fallbackuje na
  Lanczos, explicitní Real-ESRGAN selhání odmítne. Seed poplatků je
  `manager_fee_rates_seed_cz` (W, dry-run/idempotency, konflikt bez
  přepsání), denní API snapshoty jsou
  `manager_listing_api_snapshots_collect` (X dvoufázově, jen čtení
  Etsy API) + list/increments (R) a health je
  `manager_listing_health` (R, bez automatických změn).
- Detailní dokumentace: `docs/mcp-a-ai-konektory.md` a
  `docs/qc-poplatky-snapshoty-health.md` v repozitáři.
