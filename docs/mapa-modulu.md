# Mapa modulů EtsyBrowser

Stav k 26. 12. 2026 (audit ETS-02), podle skutečné struktury repozitáře.
Provozní pravidla pro agenty jsou v `AGENTS.md`, podrobnosti v README a `docs/`.

## Přehled vrstev

| Vrstva | Kde | Co dělá |
|---|---|---|
| Výkonné jádro | `automation/`, `src/` | generování produktů, mockupy, SEO, sklad, Etsy API, Selenium fallback |
| Řídicí vrstva (AI Etsy Manager) | `manager/` | SQLite evidence: produkty, příležitosti, schválení, ceny, objednávky, analytika, autonomie |
| GUI | `gui/` | lokální webové rozhraní (port 8080) nad jádrem i managerem |
| MCP/OpenAPI server | `mcp_server/` | nástroje pro AI klienty (port 8765), scopes R/W/X/D |
| OAuth | `oauth/` | získání Etsy tokenu (`get_etsy_token.py`) |
| Nasazení | `deploy/`, `start.sh` | systemd služby, Tailscale Serve, zálohy |
| Testy | `tests/` | offline pytest, síť blokuje `tests/conftest.py` |

## Produkty a výroba

- `automation/super_robot.py` — hlavní výrobní pipeline: generování obrázků,
  tiskové soubory, mockupy, SEO texty, vytvoření bundlů i jednotlivých
  produktů, drafty a aktivace přes Etsy API.
- `automation/cloudflare_ai.py`, `automation/model_registry.py` — generování
  obrázků (Cloudflare) a registr modelů; `automation/market_research.py` —
  průzkum trhu; `automation/migrate_products.py` — migrace produktů.
- `automation/etsy_api.py` — klient oficiálního Etsy Open API v3 (hlavní cesta).
- `src/` — podpůrné moduly: `uploader.py` (Selenium fallback upload),
  `fill_csv.py` (CSV pro upload), `print_sizes.py` (tiskové velikosti a ořez),
  `jobs.py` (fronta úloh), `path_safety.py`, `fallback_log.py` (evidence
  použití Selenium fallbacku), `selector_recorder.py`, `browser_utils.py`,
  `etsy_enums.py`, `logger.py`, `progress.py`.
- Šablony mockupů: `automation/1_Mockup_Sablony/`; editor mockupů v GUI
  (`gui/mockups.py`, šablony z editoru vč. licenční evidence).

## SEO

- Generování titulků/popisů/tagů je v `automation/super_robot.py`
  (`generate_seo_text`, `_bundle_seo`): Groq s retry a fallbackem — při
  selhání se tagy doplní z tématu/klíčových slov, produkt dostane
  `seo_generated: false` a varování a náhled publikace v GUI neúplné SEO
  blokuje (bod B-10, viz rozhodnutí o PR #2 v `docs/rozhodnuti-pr2.md`).
- SEO a verze listingů v řídicí vrstvě: `manager/listing_ops.py`,
  `manager/listing_health.py`, `manager/listing_snapshots.py`,
  `manager/listing_links.py`, `manager/text.py`.

## Objednávky a účetní export

- `manager/orders.py` — objednávky, recenze a účetní export z Etsy Open API v3
  (bod 139, migrace v15): idempotentní import receipts/transactions/reviews
  (scope `transactions_r`), peníze v minor units s měnou, osobní údaje se
  neukládají (maskování, jméno jen iniciály), navržené odpovědi kupujícím se
  nikdy automaticky neodesílají. Modul sám nevolá síť — fetcher injektuje
  koordinátor nad `automation.etsy_api.EtsyClient`.
- Analytika a import CSV exportů z Etsy: `manager/analytics.py`,
  GUI stránka Analytika (`/manager/analytics`).

## Řídicí vrstva (`manager/`)

- `db.py` — SQLite schéma a migrace (`data/manager.db`, přepis
  `MANAGER_DB_PATH`); `queries.py`, `importer.py` — dotazy a importy.
- `opportunities.py`, `planning.py`, `product_types.py`, `pricing.py` —
  příležitosti a skóre, plánování, typy produktů, ceny a náklady.
- `audit.py`, `publication.py`, `pending_sync.py` — schvalovací brány, audit,
  publikace a synchronizace.
- `monitoring.py`, `cloudflare_quota.py`, `gemini_research.py` — monitoring,
  kvóty, ruční rešerše (Gemini Deep Research).
- `backup.py`, `cloud_backup.py`, `cloud_backup_sync.py`,
  `drive_delivery.py` — zálohy (lokální i Google Drive) a doručení souborů.
- `composition.py`, `visual_qc.py` — lokální kompozice tisku a vizuální QC.
- `atomic_json.py` — atomické zápisy JSON.

## Autonomní nástroje

- `manager/autonomy.py` — autonomní politika a kill switch (výchozí vypnutá,
  aktivuje jen majitel v GUI `/manager/autonomy`).
- `manager/pipeline.py`, `manager/scheduler.py`, `manager/scheduler_tick.py`,
  `manager/experiments_autonomy.py` — autonomní pipeline, scheduler/watchdog,
  experimenty.
- Souhrn: `docs/autonomie-a-provoz.md`.

## GUI (`gui/`)

- `app.py` — routy a stránky; `core.py` — konfigurace a cesty; `products.py` —
  sklad produktů a náhled publikace; `mockups.py` — mockupy a editor;
  `csvtools.py` — CSV nástroje; `sync.py` — synchronizace; `tasks.py` —
  úlohy a fronta; `diagnostics.py` — diagnostika; `watchdog.py` — hlídání
  fronty. Šablony v `gui/templates/`, statické soubory v `gui/static/`.

## MCP server (`mcp_server/`)

- `server.py` — hybridní server: MCP Streamable HTTP `/mcp`, REST
  `/api/v1/<nástroj>`, `/openapi.json`, `/health` (port 8765).
- `access.py` — scopes R/W/X/D a klíče; `service_layer.py` — sdílená vrstva.
- Nástroje podle oblastí: `tools_production.py`, `tools_products.py`,
  `tools_manager.py`, `tools_etsy.py`, `tools_files.py`, `tools_system.py`,
  `tools_autonomy.py`. Katalog: `docs/mcp-tool-catalog.json`, návod pro
  agenty: `mcp_server/SKILL.md`.
